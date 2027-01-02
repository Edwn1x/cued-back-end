"""
The nightly recap: the week at a glance with one line (build plan step 4.2).

Founder, 2026-12-04: "brief end of day recaps just so the user can see some progress or know
what they are working towards" ... "it should be a stat card if possible" ... "this should be by
default no opt in". And: never send a card dry.

sweep() runs every few minutes. For each person with a goal on file it sends, at most once a
local day, the coach's one line for that day and then the progress card (progress_card.py):

  - in the two hours before they usually sleep, and never after 11:30pm whatever their bedtime
    (9 to 10:30pm with no sleep time on file)
  - only on a day something happened: a meal, a session, or a text from them; never on the
    night they finished setup
  - only with a line. The line is the model's; if it comes back empty nothing is sent (in code)
  - the first one says what it is and how to turn it off
  - "stop the recaps" turns it off (handle_text), "recaps back on" turns it on
  - it fades when recaps go unanswered: two in a row, then every other day, then it stops
    until they text
  - inside the heartbeat's own guardrails (quiet hours, a live conversation, the daily budget)

Per-user state lives in users.features_introduced: {"nightly_recap": "off"},
{"nightly_recap_intro": true} and {"nightly_recap_log": [when the last few went, UTC]}.
NIGHTLY_RECAP_ENABLED off = nothing here runs.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config
import went_out

logger = logging.getLogger("cued.recap")

MESSAGE_TYPE = "nightly_recap"
FIRST_NOTE = "This is your nightly recap btw: your week at a glance. Say 'stop the recaps' if you don't want it"
OFF_REPLY = "Ok, no more nightly recaps. Say 'recaps back on' anytime"
ON_REPLY = "Ok, nightly recaps are back on"
WINDOW_BEFORE_SLEEP_MIN = (120, 30)          # from two hours before their sleep time to half an hour before
# It is an evening text whatever their bedtime: never starts after 10pm, never goes after 11:30pm
# (sim 2026-12-04: someone who sleeps at 1:30am got theirs at 12:35am).
LATEST_START_MIN, LATEST_END_MIN = 22 * 60, 23 * 60 + 30
DEFAULT_WINDOW = ((21, 0), (22, 30))         # no sleep time on file
LINE_MAX_CHARS = 220
FADE_EVERY_OTHER_AFTER = 2                   # unanswered recaps in a row before it goes every other day
FADE_STOP_AFTER = 4                          # … before it stops until they text

_OFF_RE = re.compile(r"\b(stop|no more|turn off|pause|quit|cancel|dont send|don'?t send)\b[^.?!\n]{0,24}\b(nightly )?recaps?\b"
                     r"|\brecaps? off\b", re.I)
_ON_RE = re.compile(r"\brecaps?\b[^.?!\n]{0,12}\b(back on|on again)\b|\b(turn|bring|put)\b[^.?!\n]{0,12}\brecaps?\b[^.?!\n]{0,6}\b(back )?on\b"
                    r"|\bstart\b[^.?!\n]{0,12}\brecaps?\b", re.I)


def enabled() -> bool:
    return bool(getattr(config, "NIGHTLY_RECAP_ENABLED", False))


def _naive_utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _prefs(user) -> dict:
    f = getattr(user, "features_introduced", None)
    return dict(f) if isinstance(f, dict) else {}


def is_off(user) -> bool:
    return _prefs(user).get("nightly_recap") == "off"


def _set_pref(user_id: int, **changes) -> None:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return
        f = _prefs(u)
        f.update(changes)
        u.features_introduced = f
        flag_modified(u, "features_introduced")
        session.commit()
    finally:
        session.close()


def handle_text(user_id: int, text: str) -> str | None:
    """'stop the recaps' / 'recaps back on' → the one line to answer with, else None."""
    if not enabled():
        return None
    body = (text or "").strip()
    if len(body) > 80:
        return None
    if _OFF_RE.search(body):
        _set_pref(user_id, nightly_recap="off")
        logger.info("NIGHTLY_RECAP_OFF user=%s", user_id)
        return OFF_REPLY
    if _ON_RE.search(body):
        _set_pref(user_id, nightly_recap="on")
        logger.info("NIGHTLY_RECAP_ON user=%s", user_id)
        return ON_REPLY
    return None


# ── when, and whether ─────────────────────────────────────────────────────────

def _hm(value) -> tuple[int, int] | None:
    try:
        h, m = str(value).strip().split(":")
        return int(h), int(m)
    except Exception:  # noqa: BLE001
        return None


def in_window(user, now: datetime) -> bool:
    """Their local time is inside tonight's recap window."""
    from timefmt import resolve_tz
    local = now.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))
    minute = local.hour * 60 + local.minute
    sleep = _hm(getattr(user, "sleep_time", None))
    if sleep is None:
        (h0, m0), (h1, m1) = DEFAULT_WINDOW
        start, end = _before_quiet(user, now, h0 * 60 + m0, h1 * 60 + m1)
        return start <= minute < end
    s = sleep[0] * 60 + sleep[1]
    if s < 12 * 60:                      # a bedtime after midnight belongs to the evening before
        s += 24 * 60
    if minute < 12 * 60:
        minute += 24 * 60
    start = min(s - WINDOW_BEFORE_SLEEP_MIN[0], LATEST_START_MIN)
    end = min(s - WINDOW_BEFORE_SLEEP_MIN[1], LATEST_END_MIN)
    start, end = _before_quiet(user, now, start, end)
    return start <= minute < end


QUIET_LEAD_MIN = 90


def _before_quiet(user, now: datetime, start: int, end: int) -> tuple[int, int]:
    """The window, moved so it ends when their quiet hours begin. Found by a fourteen-day simulation on 2026-12-05:
    not one recap in two weeks. For anyone without both a wake and a sleep time on file the quiet hours start at
    9 pm, and the window (9:00 to 10:30 pm by default) sat entirely inside them, so the guardrail held it every
    night. With both times on file quiet starts half an hour before their sleep, which is where the window already
    ends, so nothing changes for them."""
    try:
        import heartbeat
        b = heartbeat._quiet_bounds(user, now=now.replace(tzinfo=timezone.utc))
    except Exception:  # noqa: BLE001 — the window as computed
        b = None
    if not b:
        return start, end
    q = int(b[0])
    if q < 12 * 60:                      # quiet that starts after midnight belongs to the evening before
        q += 24 * 60
    if end > q:
        end, start = q, min(start, q - QUIET_LEAD_MIN)
    return start, end


def _evening_day_bounds(user, now: datetime) -> tuple[datetime, datetime]:
    """The local day this evening belongs to (a 12:20am recap window is still last night's day)."""
    from timefmt import resolve_tz, local_day_bounds
    local = now.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))
    if local.hour < 12:
        local -= timedelta(days=1)
    return local_day_bounds(user, now=local.replace(hour=12, minute=0, second=0, microsecond=0))


FOOD_ROWS_SHOWN = 14


def food_rows(user, meals) -> str:
    """What they logged today and when they ate it, for the coach to read: '12:29 pm beef taco meat, 12:29 pm vegan
    taco meat, 12:30 pm Barebells bar, 3:54 pm chili'. Production 2026-12-07 (user 110): the coach was handed
    "6 meals logged" (a count of rows) and said "six meals" about a lunch and a dinner. It gets the rows now and
    does its own counting: things eaten together are one meal."""
    from timefmt import resolve_tz
    tz = resolve_tz(user)
    rows = sorted((m for m in meals if getattr(m, "eaten_at", None)), key=lambda m: m.eaten_at)
    out = []
    for m in rows[:FOOD_ROWS_SHOWN]:
        local = m.eaten_at.replace(tzinfo=timezone.utc).astimezone(tz)
        out.append(f"{local.strftime('%I:%M %p').lstrip('0').lower()} {' '.join((m.description or 'food').split())[:40]}")
    if len(rows) > FOOD_ROWS_SHOWN:
        out.append(f"and {len(rows) - FOOD_ROWS_SHOWN} more")
    return ", ".join(out)


def something_happened(session, user, d0: datetime, d1: datetime) -> str | None:
    """What happened today, as facts for the coach (the food rows with their times, a session), or None."""
    from models import Meal, Message, Workout, WorkoutSession
    meals = (session.query(Meal).filter(Meal.user_id == user.id, Meal.deleted_at.is_(None),
                                        Meal.eaten_at >= d0, Meal.eaten_at < d1).all())
    card = (session.query(WorkoutSession.id).filter(WorkoutSession.user_id == user.id, WorkoutSession.status == "done",
                                                    WorkoutSession.finished_at >= d0, WorkoutSession.finished_at < d1).first())
    logged = (session.query(Workout.id).filter(Workout.user_id == user.id, Workout.deleted_at.is_(None),
                                               Workout.completed.is_(True), Workout.date >= d0, Workout.date < d1).first())
    texted = (session.query(Message.id).filter(Message.user_id == user.id, Message.direction == "in",
                                               Message.created_at >= d0, Message.created_at < d1).first())
    bits = []
    if meals:
        cal = sum(m.calories or 0 for m in meals)
        pro = sum(m.protein_g or 0 for m in meals)
        listing = food_rows(user, meals)
        bits.append(f"food logged ({cal} cal, {pro}g protein in all), each item with when they ate it: {listing}"
                    if listing else f"food logged ({cal} cal, {pro}g protein in all)")
    if card or logged:
        bits.append("a session done")
    if texted and not bits:
        bits.append("they texted but logged nothing")
    return "; ".join(bits) or None


def _log(user) -> list[datetime]:
    """When the last few recaps went (naive UTC), oldest first."""
    out = []
    for iso in _prefs(user).get("nightly_recap_log") or []:
        try:
            out.append(datetime.fromisoformat(iso))
        except Exception:  # noqa: BLE001
            continue
    return sorted(out)


def _unanswered_streak(session, user) -> tuple[int, datetime | None]:
    """(recaps in a row with no text from them afterwards, when the last recap went)."""
    from models import Message
    recaps = list(reversed(_log(user)))                  # newest first
    if not recaps:
        return 0, None
    streak, upper = 0, None
    for at in recaps:
        q = session.query(Message.id).filter(Message.user_id == user.id, Message.direction == "in", Message.created_at > at)
        if upper is not None:
            q = q.filter(Message.created_at < upper)
        if q.first() is not None:
            break
        streak += 1
        upper = at
    return streak, recaps[0]


def due(session, user, now: datetime) -> tuple[bool, str]:
    """(send tonight, why / what happened today)."""
    import goals
    if not enabled():
        return False, "off"
    if (user.onboarding_step or 0) < 3 or not user.active or getattr(user, "opted_out", False):
        return False, "not_active"
    if goals.get(user) is None or not goals.enabled():
        return False, "no_goal"
    if is_off(user):
        return False, "turned_off"
    if not in_window(user, now):
        return False, "outside_window"
    d0, d1 = _evening_day_bounds(user, now)
    if any(at >= d0 for at in _log(user)):
        return False, "sent_today"
    try:
        import coach_recap
        if coach_recap.declined_tonight(user, d0):
            return False, "coach_declined_today"         # the coach read the evening and chose no recap (coach_recap.py)
    except Exception:  # noqa: BLE001
        pass
    try:
        import sunday_review
        if sunday_review.blocks_recap(user, d0):
            return False, "sunday_review_today"          # the Sunday ask or its card went today
    except Exception:  # noqa: BLE001
        pass
    done = getattr(user, "onboarding_completed_at", None)
    if done is not None and done >= d0:
        return False, "setup_today"                      # the night they signed up there is no week to look at yet
    note = something_happened(session, user, d0, d1)
    if not note:
        return False, "nothing_happened"
    # The whole day, not only the food and "a session" (day_recap.py): the line can name what they did.
    try:
        import day_recap
        if day_recap.enabled():
            note = day_recap.today_note(session, user, d0, d1) or note
    except Exception as e:  # noqa: BLE001 — the short note still goes
        logger.warning("NIGHTLY_RECAP_DAY_FACTS_FAILED user=%s err=%s", user.id, e)
    streak, last = _unanswered_streak(session, user)
    if streak >= FADE_STOP_AFTER:
        return False, f"faded_stop streak={streak}"
    if streak >= FADE_EVERY_OTHER_AFTER and last is not None and now - last < timedelta(hours=36):
        return False, f"faded_every_other streak={streak}"
    return True, note


# ── the line ──────────────────────────────────────────────────────────────────

def _left_out(user) -> str:
    try:
        import coaching_scope
        return coaching_scope.note(user)
    except Exception:  # noqa: BLE001
        return ""


def tomorrow_training(user, now: datetime | None = None) -> str:
    """What their program has for tomorrow, as one fact for the recap writer; "" when they have no program or
    training is not part of what they are doing. It is the same line the coach's own context carries, worked out
    from what they have logged, so the cycle has already rolled past a day done out of order.

    Production 2026-12-17 (user 103, push / pull / legs on Mon / Wed / Fri, legs done on Tuesday): the 8:04pm recap
    said "TOMORROW: legs at the gym" because Friday is the legs slot; three minutes later a check-in, which does see
    this line, sent "Correction: tomorrow is push, not legs."."""
    try:
        import goals
        from workouts import program
        if not goals.trains_now(user):
            return ""
        prog = program.build_program(user)
        at = (now or datetime.now(timezone.utc))
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        ctx = program.program_context(user, prog, now=at + timedelta(days=1))
        line = next((l for l in ctx.splitlines() if l.startswith("- today ")), "")
        if not line:
            return ""
        return ("Tomorrow in their program (worked out in code from what they have logged): "
                + line[len("- today "):].split("; next:")[0].strip() + ".")
    except Exception as e:  # noqa: BLE001 — a missing fact never stops the recap
        logger.info("NIGHTLY_RECAP_TOMORROW_UNKNOWN user=%s err=%s", getattr(user, "id", None), e)
        return ""


def write_line(user, progress: dict, today_note: str) -> str | None:
    """The coach's one line for tonight's card. None when the model gives nothing usable."""
    import goals
    import week_progress
    from workouts.review import _call, _system
    g = goals.get(user) or {}
    instruction = (
        "Write the ONE line that goes with their nightly recap card. The card is a picture of their week against "
        "its target and it follows your line, so do not re-list what's on it.\n\n"
        f"Their goal: \"{g.get('destination')}\". This week's target: {((g.get('week') or {}).get('text')) or 'none set'}.\n"
        f"So far this week: {week_progress.line(progress)}.\n"
        f"Today: {today_note}.\n"
        + _left_out(user) + "\n"
        "The food list is one item per thing logged, not one per meal: items eaten at about the same time are one "
        "meal, so count meals yourself if you mention how many.\n"
        "One short line, at most two short sentences, about TODAY in the light of the week: what went right, or the "
        "one thing that would make tomorrow easier. A day with nothing logged is unknown, not a miss: never tell "
        "them off for it, never say they ate nothing. No question unless it is the only natural thing to say. No "
        "greeting, no sign-off, no list, no '---'. If today went badly, say one true kind thing and stop.")
    try:
        return _call(user.id, "recap.line", _system(user.name or "them", getattr(user, "user_timezone", None)), instruction,
                     max_tokens=500)
    except Exception as e:  # noqa: BLE001 — no line means no card
        logger.warning("NIGHTLY_RECAP_LINE_FAILED user=%s err=%s", user.id, e)
        return None


# ── the whole day, in labelled lines (founder 2026-12-09/10) ───────────────────

RECAP_MAX_CHARS = 900          # past this it is the wall of text again; the one line goes instead
# A text with bold capitals is sent to a green-bubble phone 67 characters a segment, and carriers refuse a message
# past about ten segments (sms_encoding.py). Under this it is at most nine.
RECAP_MAX_CHARS_SMS = 560


def layout_enabled() -> bool:
    """The nightly text as the labelled recap (FOOD / TRAINING / ALSO / TOMORROW) the founder approved on 12-09
    for a recap on ask. Needs the day's facts (day_recap) to be on too."""
    if not getattr(config, "NIGHTLY_RECAP_LAYOUT_ENABLED", False):
        return False
    try:
        import day_recap
        return day_recap.enabled()
    except Exception:  # noqa: BLE001
        return False


def write_recap(user, progress: dict, today_note: str) -> str | None:
    """The coach's recap of their day as labelled lines (not laid out yet). None when the model gives nothing."""
    import day_recap
    import goals
    import week_progress
    from workouts.review import _call, _system
    g = goals.get(user) or {}
    instruction = (
        "Write tonight's recap of their day. It goes out as one text, followed by a card that is a picture of their "
        "WEEK against its target, so do not list the week's numbers.\n\n"
        f"Their goal: \"{g.get('destination')}\". This week's target: {((g.get('week') or {}).get('text')) or 'none set'}.\n"
        f"So far this week: {week_progress.line(progress)}.\n\n"
        f"Their day, from the log:\n{today_note}\n"
        + (lambda t: t + "\n" if t else "")(tomorrow_training(user))
        + _left_out(user) + "\n"
        + day_recap.how_text(totals="text") + "\n"
        "A day with no food logged is unknown, not a miss: leave the food line out, never tell them off for it, never "
        "say they ate nothing. A line with nothing to say is left out. No greeting, no sign-off, no '---', nothing "
        "before the first labelled line.")
    try:
        return _call(user.id, "recap.day", _system(user.name or "them", getattr(user, "user_timezone", None)), instruction,
                     max_tokens=1200)
    except Exception as e:  # noqa: BLE001 — the one line is the fallback
        logger.warning("NIGHTLY_RECAP_DAY_FAILED user=%s err=%s", user.id, e)
        return None


def shape_recap(raw: str | None, *, max_chars: int = RECAP_MAX_CHARS) -> str | None:
    """Lay the labelled lines out for a phone. None (the caller sends the one line instead) when what came back
    is not a labelled recap: fewer than two sections, or long enough to be a wall of text."""
    import day_recap
    lines = [l.rstrip() for l in (raw or "").replace("---", "\n").split("\n")]
    sections = [l for l in lines if day_recap._SECTION_RE.match(l)]
    if len(sections) < 2:
        return None
    text = day_recap.layout("\n".join(l for l in lines if l.strip()))
    return text if len(text) <= max_chars else None


def _one_bubble(text: str | None) -> str:
    t = (text or "").strip()
    t = re.split(r"\s*---\s*|\n\s*\n", t)[0].strip()
    t = " ".join(t.split())
    if len(t) > LINE_MAX_CHARS:
        cut = t[:LINE_MAX_CHARS]
        t = cut[:max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? ")) + 1].strip() or cut.rsplit(" ", 1)[0]
    return t


@went_out.sent_by(MESSAGE_TYPE)
def send(user_id: int, today_note: str, now: datetime) -> bool:
    """The line, then the card. Nothing at all when there is no line."""
    import stat_cards
    import week_progress
    from models import get_session, User
    from sms import send_sms
    # The coach writes it, for the people this is on for (coach_recap.py): with its whole context, or not at all.
    # Only when no decision comes back (an error, a cut-off answer) is it written below, the way it always was.
    try:
        import coach_recap
        if coach_recap.on(user_id):
            done = coach_recap.send(user_id, now)
            if done is not None:
                return done
            logger.info("NIGHTLY_RECAP_COACH_NO_DECISION user=%s — written the old way", user_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("NIGHTLY_RECAP_COACH_FAILED user=%s err=%s", user_id, e)
    session = get_session()
    try:
        user = session.get(User, user_id)
        progress = week_progress.progress(user, session, now=now)
        first = not _prefs(user).get("nightly_recap_intro")
        session.expunge(user)
    finally:
        session.close()
    line, laid_out = None, False
    if layout_enabled():
        try:
            import sms as _sms
            on_sms = _sms._resolve_channel(user_id) != "imessage"
        except Exception:  # noqa: BLE001 — unknown channel: hold to the tighter limit
            on_sms = True
        line = shape_recap(write_recap(user, progress, today_note),
                           max_chars=RECAP_MAX_CHARS_SMS if on_sms else RECAP_MAX_CHARS)
        laid_out = bool(line)
        if not laid_out:
            logger.info("NIGHTLY_RECAP_LAYOUT_FELL_BACK user=%s — sending the one line", user_id)
    if not line:
        line = _one_bubble(write_line(user, progress, today_note))
    if not line:
        logger.info("NIGHTLY_RECAP_SKIPPED user=%s reason=no_line", user_id)
        return False
    try:
        import second_look                     # read once more against what the coach knows (second_look.py)
        line = second_look.check(user_id, line, "nightly recap") or line
    except Exception as e:  # noqa: BLE001 — the recap goes as written
        logger.warning("NIGHTLY_RECAP_SECOND_LOOK_FAILED user=%s err=%s", user_id, e)
    if first and laid_out:
        line = f"{line}\n\n{FIRST_NOTE}"            # its own line under the recap
    elif first:
        # The note is its own sentence: a line that ends without a full stop ran straight into it
        # ("…that's the whole target this is your nightly recap btw", simulated 2026-12-05).
        line = f"{line if line[-1:] in '.!?' else line + '.'} {FIRST_NOTE}"
    send_sms(user.phone, line, user_id=user_id, message_type=MESSAGE_TYPE)
    log = [at.isoformat() for at in _log(user)][-7:] + [now.replace(microsecond=0).isoformat()]
    _set_pref(user_id, nightly_recap_log=log, **({"nightly_recap_intro": True} if first else {}))
    try:
        stat_cards.send_stat_card(user_id, "progress", now_utc=now.replace(tzinfo=timezone.utc))
    except Exception as e:  # noqa: BLE001 — the line went; a refused card is logged, not retried tonight
        logger.warning("NIGHTLY_RECAP_CARD_FAILED user=%s err=%s", user_id, e)
    logger.info("NIGHTLY_RECAP_SENT user=%s first=%s layout=%s", user_id, first, laid_out)
    return True


def sweep(now: datetime | None = None) -> int:
    if not enabled():
        return 0
    now = now or _naive_utcnow()
    from heartbeat import guardrail_reason
    from models import get_session, User
    session = get_session()
    todo = []
    try:
        users = session.query(User).filter(User.active.is_(True), User.onboarding_step >= 3,
                                           User.goal_record.isnot(None)).all()
        for u in users:
            ok, why = due(session, u, now)
            if not ok:
                continue
            reason = guardrail_reason(u, session, now=now)
            if reason:
                logger.info("NIGHTLY_RECAP_HELD user=%s reason=%s", u.id, reason)
                continue
            todo.append((u.id, why))
    finally:
        session.close()
    sent = 0
    for uid, note in todo:
        try:
            sent += 1 if send(uid, note, now) else 0
        except Exception as e:  # noqa: BLE001
            logger.warning("NIGHTLY_RECAP_FAILED user=%s err=%s", uid, e)
    return sent
