"""reminder_season — a standing reminder stops when the reason it was set is over, and they are told.

Founder, 2026-12-21: "sarahs and alex's pings that are related to school shouldnt even be going out anymore because
the semester is over". Alex had ten "time for internship or research applications?" a week and "go study" five days a
week, set in November; Sarah a "walk away from the desk" every two hours, set for finals with her finals-week bedtime
(3am). Fall ended Dec 18. Nothing told a reminder that its reason had ended, so each one kept its clock.

How it works now, with no list of words that mean "school":
  1. When a repeating reminder is due, the line is written by the coach (reminders._compose), which reads their day.
     It is now also told where their school year stands (season_line: the school's own calendar on file, or that
     none is), and it may answer `HOLD: <why>` when the reason this reminder exists is over for a stretch, not just
     today. That was already true for one day (`SKIP:`).
  2. A HOLD looks at ALL their standing reminders once (review): which share that reason, until when, and one short
     text telling them, written by the coach. Code holds those rows (reminders.held_until / held_reason), sends the
     text, and keeps what it did on the person (features_introduced["reminders_held"]).
  3. A held reminder comes back by itself on the date (the next term's first day when the calendar knows it), or
     when they ask: update_reminder with resume=true. A later HOLD in the same stretch joins quietly; they were told.

Bounds kept in code: only their own repeating rows, a date at most HOLD_MAX_DAYS away, one telling text per stretch.
REMINDER_SEASON_HOLD_ENABLED off = no HOLD outcome, no school line, nothing held.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.reminder_season")

HOLD_PREFIX = "HOLD:"
KEY = "reminders_held"
MESSAGE_TYPE = "reminders_held"
TOLD_FOR_DAYS = 21            # a HOLD inside this many days of the last text joins it without another text
HOLD_MAX_DAYS = 200


def enabled() -> bool:
    return bool(getattr(config, "REMINDER_SEASON_HOLD_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _day(d: date) -> str:
    return f"{d.strftime('%a %b')} {d.day}"


# ── where their school year stands ───────────────────────────────────────────

def _next_term_start(cal: dict, today: date) -> date | None:
    starts = []
    for t in cal.get("terms") or []:
        try:
            s = date.fromisoformat(str(t.get("instruction_starts") or t["starts"]))
        except Exception:  # noqa: BLE001
            continue
        if s > today:
            starts.append(s)
    return min(starts) if starts else None


def season_line(user, today: date) -> str | None:
    """One line on where their school year stands, for a student; None for anyone else."""
    try:
        import goal_horizon
        if not goal_horizon._is_student(user):
            return None
        cal = goal_horizon._calendar(user)
        if not cal:
            return ("Their school's term dates are not on file. If the thread or their calendar shows the term is over "
                    "(finals done, they're home for break), go by that.")
        import school_week
        now = [p for p in school_week.periods(cal) if p["from"] <= today <= p["to"]]
        nxt = _next_term_start(cal, today)
        terms = [t for t in cal.get("terms") or [] if str(t.get("starts")) <= today.isoformat() <= str(t.get("ends"))]
        if now:
            p = now[-1]
            line = f"Their school's calendar: it is {p['name']} now, {_day(p['from'])} to {_day(p['to'])} ({p['means']})."
        elif terms:
            return (f"Their school's calendar: {terms[0]['name']} is on, until "
                    f"{_day(date.fromisoformat(str(terms[0]['ends'])))}.")
        else:
            line = "Their school's calendar: no term is on right now."
        return line + (f" Classes start again {_day(nxt)}." if nxt else "")
    except Exception as e:  # noqa: BLE001 — a missing line costs the line, never the reminder
        logger.warning("REMINDER_SEASON_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


ORIGIN_BEFORE, ORIGIN_AFTER, ORIGIN_LINES = timedelta(minutes=15), timedelta(minutes=5), 14


def origin(user, row) -> str | None:
    """When the reminder was set and the conversation it came from: the reason it exists, in their words. Alex, Nov 17:
    "School ends on the 14th of December" was said two minutes after his study pings were set, and saved nowhere."""
    created = getattr(row, "created_at", None)
    if not created:
        return None
    try:
        from models import get_session, Message
        from reminders import _tz
        tz = _tz(user.user_timezone)
        session = get_session()
        try:
            msgs = (session.query(Message)
                    .filter(Message.user_id == user.id, Message.created_at >= created - ORIGIN_BEFORE,
                            Message.created_at <= created + ORIGIN_AFTER, ~Message.body.like("[%"))
                    .order_by(Message.created_at).limit(40).all())
        finally:
            session.close()
        if not msgs:
            return None
        if len(msgs) > ORIGIN_LINES:                     # the lines nearest the moment it was set
            msgs = sorted(sorted(msgs, key=lambda m: abs((m.created_at - created).total_seconds()))[:ORIGIN_LINES],
                          key=lambda m: m.created_at)
        when = created.replace(tzinfo=timezone.utc).astimezone(tz)
        lines = [f"- {'THEM' if m.direction == 'in' else 'YOU'}: {' '.join((m.body or '').split())[:220]}" for m in msgs]
        return f"Set {_day(when.date())}. The conversation it came from:\n" + "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        logger.warning("REMINDER_ORIGIN_FAILED user=%s id=%s err=%s", getattr(user, "id", None), getattr(row, "id", None), e)
        return None


INSTRUCTION = (
    " One more way to answer, for when the reason this reminder exists is OVER for a stretch, not just today: it was set "
    "for their classes, studying, exams or a school routine and their term is over (see the line on their school year), "
    "or it was set to get them through something that has now ended. Then reply with exactly `" + HOLD_PREFIX + " <the "
    "reason it's over, a few words>`: it stops until the next term or until they ask for it, and they are told. Their "
    "everyday things (water, the gym, food, medication, chores, sleep) are not over because the semester is: those go "
    "out as usual.")


def parse_hold(text: str) -> str | None:
    t = (text or "").strip()
    return t[len(HOLD_PREFIX):].strip()[:160] or "its reason is over" if t.upper().startswith(HOLD_PREFIX) else None


# ── a held row ───────────────────────────────────────────────────────────────

def is_held(row) -> bool:
    return bool(getattr(row, "held_reason", None))


def release_due(row, now: datetime) -> bool:
    """Its date has come: clear the hold so this occurrence goes out."""
    if is_held(row) and row.held_until and now >= row.held_until:
        logger.info("REMINDER_HOLD_ENDED user=%s id=%s reason=%r", row.user_id, row.id, row.held_reason)
        row.held_reason = row.held_until = None
        return True
    return False


def resume(user_id: int, reminder_id: int) -> dict:
    """Bring a held reminder back now (update_reminder resume=true)."""
    from models import get_session, Reminder, User
    from reminders import _next_for_row, _tz, describe
    session = get_session()
    try:
        row = session.get(Reminder, reminder_id)
        if not row or row.user_id != user_id or not row.active:
            return {"error": "no active reminder with that id"}
        if not is_held(row):
            return {"error": "that one isn't on hold"}
        user = session.get(User, user_id)
        tz = _tz(user.user_timezone if user else None)
        row.held_reason = row.held_until = None
        row.fire_at = _next_for_row(user, row, tz, after=_utcnow()) or row.fire_at
        session.commit()
        logger.info("REMINDER_HOLD_RESUMED user=%s id=%s", user_id, reminder_id)
        return {"ok": describe(row, tz, user)}
    finally:
        session.close()


def context_lines(user, rows, tz) -> list[str]:
    """For the REMINDERS block: what is on hold, so the coach can say so and bring one back."""
    out = []
    for r in rows:
        if is_held(r):
            until = (r.held_until.replace(tzinfo=timezone.utc).astimezone(tz).date() if r.held_until else None)
            out.append(f"- ON HOLD ({r.held_reason}; " + (f"back by itself {_day(until)}" if until else "until they ask")
                       + f", and they were told): '{r.text}' [id {r.id}]. To bring it back now: update_reminder with "
                         "resume=true.")
    return out


# ── the hold ─────────────────────────────────────────────────────────────────

def _local_midnight_utc(d: date, tz) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def _review(user, rows, trigger, why: str, season: str | None, tz) -> dict | None:
    """One coach call over every standing reminder: which to hold, until when, and the text that tells them."""
    from agent_loop import _join_text, _voice_prompt, stable_cache_control
    from llm_client import make_client
    from reminders import describe, _day_context
    listing = "\n".join(f"- id {r.id}: '{r.text}' ({describe(r, tz, user)}; set {r.created_at:%b %-d}, sent {r.sent_count or 0} times)"
                        for r in rows)
    today = datetime.now(tz).strftime("%A %b %-d, %Y")
    day = _day_context(user, trigger)
    ask = (f"Today is {today}. Their reminder '{trigger.text}' [id {trigger.id}] was due, and you judged its reason over "
           f"for now: {why}.\n" + (f"{season}\n" if season else "") +
           f"\nAll of {user.name}'s standing reminders:\n{listing}\n\n"
           "Which of them are over for the SAME reason (set for the same thing that has ended)? Keep everything that is "
           "part of their everyday life whatever the season (water, the gym, food, medication, chores, sleep). Then write "
           "ONE short text to them in your voice: which pings you're pausing, in a few words not a list of ids, until "
           "when if you know, and that they can keep any of them by saying so. No question beyond that, no greeting.\n"
           "Answer with JSON only: {\"hold\": [ids], \"until\": \"YYYY-MM-DD\" or null (the day they come back: the next "
           "term's first day of classes when the line above names it; null when you don't know), \"text\": \"...\"}")
    system = [{"type": "text", "text": _voice_prompt(), "cache_control": stable_cache_control()}]
    if day:
        system.append({"type": "text", "text": "## THEIR DAY SO FAR (from the log and the thread)\n" + day})
    resp = make_client().messages.create(model=config.AGENT_LOOP_MODEL, max_tokens=1500, thinking={"type": "adaptive"},
                                         output_config={"effort": "low"}, system=system,
                                         messages=[{"role": "user", "content": ask}])
    try:
        from cost_tracking import track
        track(user.id, "reminder.season", config.AGENT_LOOP_MODEL, resp)
    except Exception:  # noqa: BLE001
        pass
    raw = _join_text(resp.content) or ""
    m = re.search(r"\{.*\}", raw, re.S)
    return json.loads(m.group(0)) if m else None


def hold_for(user, trigger, why: str, session, now: datetime | None = None) -> int:
    """The coach said `trigger`'s reason is over. Hold it and whatever shares the reason; tell them once.
    Returns how many rows were held. Uses the caller's session and commits."""
    from sqlalchemy.orm.attributes import flag_modified
    from models import Reminder
    from reminders import _tz, _next_for_row
    now = now or _utcnow()
    tz = _tz(user.user_timezone)
    today = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
    feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
    told = feats.get(KEY) or {}
    try:
        told_at = datetime.fromisoformat(told["at"]) if told.get("at") else None
    except ValueError:
        told_at = None

    def until_from(value) -> datetime | None:
        try:
            d = date.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
        return _local_midnight_utc(d, tz) if today < d <= today + timedelta(days=HOLD_MAX_DAYS) else None

    def hold(row, until, reason):
        row.held_reason, row.held_until = reason[:160], until
        row.deferred_since = None
        row.fire_at = _next_for_row(user, row, tz, after=max(now, until or now)) or row.fire_at

    if told_at and now - told_at < timedelta(days=TOLD_FOR_DAYS):
        # Same stretch: it joins the ones already held, without another text.
        hold(trigger, until_from(told.get("until")), why)
        told["ids"] = sorted(set(told.get("ids") or []) | {trigger.id})
        feats[KEY] = told
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
        logger.info("REMINDER_HELD user=%s id=%s why=%r joined=1", user.id, trigger.id, why)
        return 1

    rows = (session.query(Reminder)
            .filter(Reminder.user_id == user.id, Reminder.active.is_(True), Reminder.held_reason.is_(None),
                    (Reminder.recur_days.isnot(None)) | (Reminder.every_hours.isnot(None)))
            .order_by(Reminder.id).all())
    season = season_line(user, today)
    try:
        out = _review(user, rows, trigger, why, season, tz) or {}
    except Exception as e:  # noqa: BLE001
        logger.warning("REMINDER_SEASON_REVIEW_FAILED user=%s err=%s", user.id, e)
        out = {}
    ids = {int(i) for i in out.get("hold") or [] if str(i).isdigit()} | {trigger.id}
    text = " ".join(str(out.get("text") or "").split())
    if not text:
        text = (f"Pausing the '{trigger.text}' reminder since {why}. Say the word if you want it back.")
    until = until_from(out.get("until"))
    if until is None:
        import goal_horizon
        cal = goal_horizon._calendar(user)
        nxt = _next_term_start(cal, today) if cal else None
        until = _local_midnight_utc(nxt, tz) if nxt and (nxt - today).days <= HOLD_MAX_DAYS else None
    held = [r for r in rows if r.id in ids] or [trigger]
    for r in held:
        hold(r, until, why)
    feats[KEY] = {"at": now.isoformat(), "ids": [r.id for r in held], "why": why,
                  "until": (until.replace(tzinfo=timezone.utc).astimezone(tz).date().isoformat() if until else None)}
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()
    from sms import send_sms
    send_sms(user.phone, text, user_id=user.id, message_type=MESSAGE_TYPE)
    logger.info("REMINDER_HELD user=%s ids=%s why=%r until=%s text=%r", user.id, [r.id for r in held], why, until, text[:120])
    return len(held)
