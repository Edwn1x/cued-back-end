"""
The coach can move, skip or hold any text that goes out on a clock (COACH_MOVES_PINGS_ENABLED).

Production 2026-12-08 (user 110): "i also sign up for barre class which is 45 min long from 6:30 to 7:30". The coach
answered "Have dinner right after barre, since the 7pm reminder lands in the middle of class", and the 7 pm reminder
went out in the middle of class. It could see the reminder and could not touch it: the only tools were cancel (for
good) and a change of wording. The founder: "the ai should have control over all pings that are hard set".

Two things, both the coach's to use:

  update_reminder   any reminder row (theirs, the program's gym ping, a water rhythm): move or skip its NEXT
                    occurrence only, or change its standing time and days. The standing row is untouched by a
                    one-time move: after it fires it re-arms from its own time.
  hold_texts        everything else that runs on a clock (check-ins, the morning briefing, the nightly recap, the
                    Sunday sit-down, follow-ups, gym beats), and optionally reminders too, waits until a time
                    today or tomorrow. A reminder whose slot falls inside the hold arrives when the hold ends if
                    that is within HOLD_DELIVER_LATE_MIN of its slot, and is skipped for that day otherwise. A
                    hold is not lifted by their texts: they asked not to be pinged, not to stop talking.

State for the hold: users.features_introduced["texts_on_hold"] = {"until": iso utc, "reminders": bool, "why": str}.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

KEY = "texts_on_hold"
HOLD_MAX_HOURS = 24
HOLD_DELIVER_LATE_MIN = 180


def enabled() -> bool:
    return bool(getattr(config, "COACH_MOVES_PINGS_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _tz(user):
    from timefmt import resolve_tz
    return resolve_tz(user)


def _clock(dt_naive_utc: datetime, tz) -> str:
    loc = dt_naive_utc.replace(tzinfo=timezone.utc).astimezone(tz)
    return loc.strftime("%a %-I:%M%p").replace("AM", "am").replace("PM", "pm")


# ── the hold ──────────────────────────────────────────────────────────────────

def active_hold(user, now: datetime | None = None) -> dict | None:
    """{'until': naive utc, 'reminders': bool, 'why': str} while a hold is running, else None."""
    if not enabled():
        return None
    feats = getattr(user, "features_introduced", None)
    st = feats.get(KEY) if isinstance(feats, dict) else None
    if not isinstance(st, dict) or not st.get("until"):
        return None
    try:
        until = datetime.fromisoformat(st["until"])
    except Exception:  # noqa: BLE001
        return None
    if until <= (now or _utcnow()):
        return None
    return {"until": until, "reminders": bool(st.get("reminders", True)), "why": str(st.get("why") or "")}


def set_hold(user_id: int, until_local: str, *, reminders: bool = True, why: str | None = None,
             now: datetime | None = None) -> dict:
    """Hold until a local 'HH:MM' (today if still ahead, else tomorrow), or lift with 'now'."""
    from models import get_session, User
    from reminders import parse_local_time
    from sqlalchemy.orm.attributes import flag_modified
    now = now or _utcnow()
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"error": "user not found"}
        feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        if str(until_local or "").strip().lower() in ("now", "off", "lift"):
            had = feats.pop(KEY, None)
            user.features_introduced = feats
            flag_modified(user, "features_introduced")
            session.commit()
            logger.info("TEXTS_HOLD_LIFTED user=%s had=%s", user_id, bool(had))
            return {"lifted": bool(had)}
        hm = parse_local_time(until_local)
        if hm is None:
            return {"error": f"until {until_local!r} not understood: use their local 'HH:MM' (24h), or 'now' to lift"}
        tz = _tz(user)
        local_now = now.replace(tzinfo=timezone.utc).astimezone(tz)
        end = local_now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
        if end <= local_now:
            end += timedelta(days=1)
        if end - local_now > timedelta(hours=HOLD_MAX_HOURS):
            return {"error": f"a hold runs at most {HOLD_MAX_HOURS} hours"}
        until = end.astimezone(timezone.utc).replace(tzinfo=None)
        feats[KEY] = {"until": until.isoformat(), "reminders": bool(reminders), "why": (why or "").strip()[:80],
                      "set_at": now.replace(microsecond=0).isoformat()}
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
        logger.info("TEXTS_HOLD_SET user=%s until=%s reminders=%s why=%r", user_id, until, reminders, (why or "")[:60])
        return {"until": until, "until_local": _clock(until, tz), "reminders": bool(reminders)}
    finally:
        session.close()


def held_reminder_fire_at(user, row, now: datetime, next_for_row) -> datetime | None:
    """When a reminder that came due inside a hold should go instead. None: no hold covers reminders, send as usual.
    `next_for_row(after)` is the row's own re-arm (None for a one-off)."""
    hold = active_hold(user, now)
    if not hold or not hold["reminders"]:
        return None
    late = hold["until"] - row.fire_at
    if row.every_hours:                                  # a rhythm: the first slot after the hold
        return next_for_row(hold["until"]) or hold["until"]
    if late <= timedelta(minutes=HOLD_DELIVER_LATE_MIN) or not row.recur_days:
        return hold["until"] + timedelta(minutes=1)     # a one-off is never lost; a near miss arrives right after
    return next_for_row(hold["until"]) or hold["until"] + timedelta(minutes=1)


def context_block(user, now: datetime | None = None) -> str | None:
    hold = active_hold(user, now)
    if not hold:
        return None
    what = ("Nothing you or code starts goes out before then, and reminders that fall inside it arrive when it "
            "ends" if hold["reminders"] else
            "Check-ins, briefings, recaps and follow-ups wait until then; their reminders still go at their times")
    return (f"## TEXTS ON HOLD until {_clock(hold['until'], _tz(user))}"
            + (f" ({hold['why']})" if hold["why"] else "") + f"\nYou set this. {what}. Your replies to their texts "
            "are not held. Lift it early with hold_texts(until='now') if their plans change.")


# ── tools ─────────────────────────────────────────────────────────────────────

HOLD_TEXTS_TOOL = {
    "name": "hold_texts",
    "description": (
        "Hold everything that goes out on a clock until a time today or tomorrow: your check-ins, the morning "
        "briefing, the nightly recap, the Sunday sit-down, follow-ups, gym pings, and (unless you say otherwise) "
        "their reminders and water pings. Use it when they tell you about a stretch where a text would land badly "
        "and it is not on a connected calendar: a class or exam, a shift, a flight, a date, a nap, 'don't text me "
        "till 8'. A reminder whose time falls inside the hold arrives when the hold ends, or is skipped for that "
        "day if that would be hours late. Your replies to their texts are never held. `until` is their local "
        "'HH:MM' (24h); 'now' lifts a hold. For ONE reminder, use update_reminder with `once` instead: it is more "
        "exact. For days off training use pause_training; for stopping texts altogether, stop_all_texts."),
    "input_schema": {"type": "object", "properties": {
        "until": {"type": "string", "description": "their local time 'HH:MM' (24h) when texts may go again, or 'now' to lift"},
        "include_reminders": {"type": "boolean", "description": "default true. false = only your own texts wait; reminders they set still go at their times"},
        "why": {"type": "string", "description": "a few words: 'barre class', 'flight to LA'"},
    }, "required": ["until"]},
}


def tools() -> list[dict]:
    return [HOLD_TEXTS_TOOL] if enabled() else []


def handle_hold_texts(user_id: int, tool_input: dict, **_kw) -> str:
    if not enabled():
        return "error: not available"
    r = set_hold(user_id, (tool_input or {}).get("until"),
                 reminders=(tool_input or {}).get("include_reminders", True) is not False,
                 why=(tool_input or {}).get("why"))
    if "error" in r:
        return f"error: {r['error']}"
    if "lifted" in r:
        return "ok: the hold is lifted, texts go at their usual times again" if r["lifted"] else "ok: nothing was on hold"
    return (f"ok: nothing on a clock goes out before {r['until_local']}"
            + ("" if r["reminders"] else " (their own reminders still go at their times)")
            + ". Tell them in a few words, e.g. 'I'll leave you alone till then'.")


UPDATE_REMINDER_TOOL_FULL = {
    "name": "update_reminder",
    "description": (
        "Change a reminder (ids are in the REMINDERS block): any of them, including the program's gym ping and a "
        "water rhythm. Four things it can do.\n"
        "  text: what it SAYS, keeping its time and days. Use it the moment something a standing reminder carries "
        "changes (you swap a move they can't do, change a dose) so the next one says the new thing.\n"
        "  once: its NEXT occurrence only. {\"time\": \"19:45\"} moves just that one; {\"skip\": true} drops just "
        "that one. The standing reminder is untouched and goes back to its own time afterwards. Use this when "
        "today is different: they have a class through their 7 pm dinner reminder, they are training at 4 instead "
        "of 1 today, they already ate. If you tell them a reminder will land at a bad time, fix it here in the "
        "same turn; do not just warn them.\n"
        "  time / days: the STANDING time ('HH:MM') or days from now on. For the program's gym ping the standing "
        "schedule is adjust_program; `once` works on it here.\n"
        "  resume: true brings back one that is ON HOLD (paused because its reason was over, e.g. a school routine "
        "over the break) right away.\n"
        "Stopping one for good is cancel_reminder."),
    "input_schema": {"type": "object", "properties": {
        "reminder_id": {"type": "integer"},
        "text": {"type": "string", "description": "the whole new reminder text"},
        "once": {"type": "object", "description": "the next occurrence only",
                 "properties": {"time": {"type": "string", "description": "their local 'HH:MM' (24h) for that one occurrence"},
                                "skip": {"type": "boolean"}}},
        "time": {"type": "string", "description": "new standing local time 'HH:MM' (24h)"},
        "days": {"type": "array", "items": {"type": "string"}, "description": "new standing days, e.g. ['mon','wed']"},
        "resume": {"type": "boolean", "description": "true: bring back a reminder that is ON HOLD"},
    }, "required": ["reminder_id"]},
}


MOVE_PAST_MIDNIGHT_HOURS = 6


def move_next(user_id: int, reminder_id: int, local_time: str, now: datetime | None = None) -> dict:
    """The next occurrence only, at another time on the day it was due. The standing row is untouched."""
    from models import get_session, Reminder, User
    from reminders import parse_local_time
    hm = parse_local_time(local_time)
    if hm is None:
        return {"error": f"time {local_time!r} not understood: use their local 'HH:MM' (24h)"}
    now = now or _utcnow()
    session = get_session()
    try:
        row = session.get(Reminder, reminder_id)
        if not row or row.user_id != user_id or not row.active:
            return {"error": "no active reminder with that id"}
        tz = _tz(session.get(User, user_id))
        due_local = max(row.fire_at, now).replace(tzinfo=timezone.utc).astimezone(tz)
        new_local = due_local.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
        new = new_local.astimezone(timezone.utc).replace(tzinfo=None)
        if new <= now:
            # A late reminder moved a little later lands after midnight ("11:50 pm" to "12:35 am"): that clock time
            # on the day it was due is long gone, but the next one is what was meant. Only when it is close (within
            # MOVE_PAST_MIDNIGHT_HOURS of when it was due); anything further is still an error the coach can act on.
            nxt_local = (new_local + timedelta(days=1))
            nxt = nxt_local.astimezone(timezone.utc).replace(tzinfo=None)
            if nxt - max(row.fire_at, now) <= timedelta(hours=MOVE_PAST_MIDNIGHT_HOURS):
                new = nxt
            else:
                return {"error": f"{_clock(new, tz)} has already passed: pick a later time, or skip this one"}
        old = row.fire_at
        row.fire_at = new
        row.deferred_since = None
        session.commit()
        logger.info("REMINDER_MOVED_ONCE user=%s id=%s from=%s to=%s", user_id, reminder_id, old, new)
        return {"id": row.id, "was": _clock(old, tz), "now": _clock(new, tz)}
    finally:
        session.close()


def skip_next(user_id: int, reminder_id: int, now: datetime | None = None) -> dict:
    """Drop the next occurrence only. A one-off has no next one: that is a cancel."""
    from models import get_session, Reminder, User
    from reminders import _next_for_row
    now = now or _utcnow()
    session = get_session()
    try:
        row = session.get(Reminder, reminder_id)
        if not row or row.user_id != user_id or not row.active:
            return {"error": "no active reminder with that id"}
        if not (row.recur_days or row.every_hours):
            return {"error": "this is a one-off, so there is no next one to go back to: cancel_reminder drops it"}
        user = session.get(User, user_id)
        tz = _tz(user)
        old = row.fire_at
        nxt = _next_for_row(user, row, tz, after=max(row.fire_at, now))
        if nxt is None:
            return {"error": "could not compute the one after"}
        row.fire_at = nxt
        row.deferred_since = None
        session.commit()
        logger.info("REMINDER_SKIPPED_ONCE user=%s id=%s skipped=%s next=%s", user_id, reminder_id, old, nxt)
        return {"id": row.id, "skipped": _clock(old, tz), "next": _clock(nxt, tz)}
    finally:
        session.close()


def retime(user_id: int, reminder_id: int, local_time: str | None = None, days=None) -> dict:
    """The standing time and/or days of a reminder, in place (same id, same text, same count)."""
    from models import get_session, Reminder, User
    from reminders import gym_hours_adjuster, next_fire_at, parse_days, parse_local_time
    session = get_session()
    try:
        row = session.get(Reminder, reminder_id)
        if not row or row.user_id != user_id or not row.active:
            return {"error": "no active reminder with that id"}
        if row.every_hours:
            return {"error": "this one runs on an interval, not a time: set_reminder with every_hours replaces its rhythm; `once` moves or skips the next ping"}
        if row.source == "program":
            return {"error": "the program's gym ping follows their program: adjust_program changes the standing time or days; `once` moves or skips the next one"}
        new_time = row.local_time
        if local_time not in (None, ""):
            hm = parse_local_time(local_time)
            if hm is None:
                return {"error": f"time {local_time!r} not understood: use their local 'HH:MM' (24h)"}
            new_time = f"{hm[0]:02d}:{hm[1]:02d}"
        new_days = row.recur_days
        if days not in (None, "", []):
            new_days = parse_days(days)
            if not new_days:
                return {"error": f"days {days!r} not understood: use mon/tue/wed/thu/fri/sat/sun"}
        user = session.get(User, user_id)
        tz = _tz(user)
        fire = next_fire_at(tz, new_time, new_days, adjust=gym_hours_adjuster(user, row.text))
        if fire is None:
            return {"error": "could not compute a next time"}
        old = (row.local_time, row.recur_days)
        row.local_time, row.recur_days, row.fire_at, row.deferred_since = new_time, new_days, fire, None
        session.commit()
        logger.info("REMINDER_RETIMED user=%s id=%s from=%s to=%s", user_id, reminder_id, old, (new_time, new_days))
        return {"id": row.id, "next": _clock(fire, tz)}
    finally:
        session.close()
