"""
Setup closes with "here's your week one" (build plan step 3.2, 2026-12-04).

Today's close is a reaction bubble, a long summary with a link, three program bubbles (the
week, every exercise, how progression works), and on their next text a connect offer, a water
offer, the card pitch, the card and its tour: 7 to 10 texts in one go, three of them asking
something (build simulations, 2026-12-04). Someone who asked for a workout from the gym got
"got any number at all?", the feature rundown and a connect offer before the card.

For the people the one loop is on for (intake.in_cohort) and WEEK_ONE_CLOSE_ENABLED:

  bubble 1   their reaction (if any) and the numbers, code-authored as before
  bubble 2   week one: the days, when the first session is, ONE question

The exercise list lives on the card; someone on SMS is told how to get it as text. "How it
moves" waits for the first card (its intro already says it). A session set before they are
awake is asked about instead of locked. When a workout is owed (the early exit), bubble 1 goes
and then the workout as a live session on starting guesses (the card on iMessage, texts on
SMS), with nothing in between.

Bubble 2 is sent as the program brief's message type, so the code that answers "yes" / a list
of days / a swap (workouts.program.handle_days_reply) and the setup sequence's "wait for their
answer" both work unchanged.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.week_one")

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_WORDS = {"mon": "monday", "tue": "tuesday", "wed": "wednesday", "thu": "thursday", "fri": "friday",
             "sat": "saturday", "sun": "sunday"}
EARLY_MARGIN_MIN = 30          # a session less than this after they wake is "before they are awake"
LIST_OFFER = "say 'list' and i'll text u each day's exercises"
FOOD_QUESTION = "what've u eaten so far today?"


def enabled_for(user) -> bool:
    if not getattr(config, "WEEK_ONE_CLOSE_ENABLED", False):
        return False
    import intake
    return intake.in_cohort(user)


def _channel(user_id) -> str:
    from sms import _resolve_channel
    return _resolve_channel(user_id)


def _minutes(hhmm) -> int | None:
    try:
        h, m = str(hhmm).strip().split(":")
        return int(h) * 60 + int(m)
    except Exception:  # noqa: BLE001 — "evening", None
        return None


def _local_now(user) -> datetime:
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("America/Los_Angeles")
    return datetime.now(timezone.utc).astimezone(tz).replace(tzinfo=None)


def first_session(prog: dict, local_now: datetime, *, done_today: bool = False) -> tuple[str, str, str] | None:
    """(weekday key, 'today' | 'tomorrow' | the weekday's name, day key) of the first session of
    the week they are about to start. Today counts when it is a training day, its time has not
    passed and they have not already trained. Pure."""
    days = prog.get("days") or {}
    if not days:
        return None
    for ahead in range(0, 8):
        d = WEEKDAYS[(local_now.weekday() + ahead) % 7]
        if d not in days:
            continue
        if ahead == 0:
            at = _minutes((prog.get("times") or {}).get(d))
            if done_today or (at is not None and local_now.hour * 60 + local_now.minute >= at):
                continue
        when = "today" if ahead == 0 else "tomorrow" if ahead == 1 else DAY_WORDS[d]
        return d, when, days[d]
    return None


def too_early(user, prog: dict) -> tuple[str, str] | None:
    """(session time, wake time) when the earliest session of the week starts before they are
    up (or within EARLY_MARGIN_MIN of it), else None. Pure."""
    wake = _minutes(getattr(user, "wake_time", None))
    times = sorted({t for t in (prog.get("times") or {}).values() if _minutes(t) is not None}, key=_minutes)
    if wake is None or not times:
        return None
    first = times[0]
    if _minutes(first) < wake + EARLY_MARGIN_MIN and _minutes(first) >= 4 * 60:      # a 1am lifter is not "early"
        return first, getattr(user, "wake_time")
    return None


def numbers_bubble(user, targets: dict, clamp_note: str | None, reaction: str | None) -> str:
    """Bubble 1: what they said answered (the model's line, when there is one), then the
    numbers in the same words the summary has always used, then how logging works."""
    from onboarding_agent import numbers_sentence, SUMMARY_FOOD_CLAUSE
    numbers = numbers_sentence(user, targets, clamp_note)
    if numbers.startswith("so "):
        numbers = numbers[3:]
    lead = (reaction or "").strip()
    if lead and lead[-1] not in ".!?":
        lead += "."                      # the model's line and code's numbers are two sentences
    return f"{lead + ' ' if lead else ''}{numbers}. {SUMMARY_FOOD_CLAUSE}"


def week_bubble(user, prog: dict, *, channel: str, local_now: datetime, done_today: bool = False) -> tuple[str, str | None]:
    """Bubble 2 and what its question is about ('time' when the session time is in doubt, else
    None: the days). Exactly one question mark."""
    from workouts.program import describe_week, day_label
    from workouts.start import _when
    from onboarding_agent import _clock
    text = f"week one: {describe_week(prog)}."
    first = first_session(prog, local_now, done_today=done_today)
    if first:
        text += f" first one's {first[1]}, {day_label(first[2])}."
    if channel != "imessage":
        text += f" {LIST_OFFER}."
    early = too_early(user, prog)
    if early:
        # A wake time code guessed from a vague answer is said as a guess, never as their words
        # (sim 2026-12-04: "u said ur up around 9" → "I said 7 or 3 not 9").
        if getattr(user, "sleep_estimated", False):
            text += f" i guessed ur up around {_clock(early[1])} tho, and these are at {_when(early[0])}. want them later?"
        else:
            text += f" u said ur up at {_clock(early[1])} tho, and these are at {_when(early[0])}. want them later?"
        return text, "time"
    text += " those days work, or wanna swap any?" if prog.get("days_source") == "default" else " that work?"
    return text, None


def _trained_today(user_id: int, local_now: datetime, user) -> bool:
    """They already logged a session today (so the first session of the plan is not today)."""
    try:
        at = getattr(user, "split_pointer_at", None)
        if at is None:
            return False
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
        return at.replace(tzinfo=timezone.utc).astimezone(tz).date() == local_now.date()
    except Exception:  # noqa: BLE001
        return False


def send_close(user_id: int, targets: dict, *, clamp_note: str | None, reaction: str | None, early: bool) -> str:
    """Send the close. Returns what went: 'card' (numbers, then the first card), 'week' (numbers
    and the week), 'numbers' (the week could not be built), or 'food' (food-only: one bubble)."""
    from models import get_session, User
    from sms import send_sms
    from onboarding_agent import _is_nutrition_only
    session = get_session()
    try:
        user = session.get(User, user_id)
        session.expunge(user)
    finally:
        session.close()
    phone = user.phone
    b1 = numbers_bubble(user, targets, clamp_note, reaction)
    wants_program = bool(user.workout_days) and not _is_nutrition_only(user) \
        and (getattr(user, "coaching_branch", None) or "") != "nutrition_only"
    if not wants_program:
        send_sms(phone, f"{b1}. {FOOD_QUESTION}", user_id=user_id, message_type="onboarding")
        logger.info("WEEK_ONE_CLOSE user=%s kind=food", user_id)
        return "food"

    prog = None
    try:
        from workouts.program import apply_program
        prog = apply_program(user_id, source="brief")
    except Exception as e:  # noqa: BLE001 — the numbers still go
        logger.warning("WEEK_ONE_PROGRAM_FAILED user=%s err=%s", user_id, e)

    if early:
        # A workout is owed: the numbers, then the card on starting guesses. No lift ask, no
        # rundown, no offer in between (sim 2026-12-04: three texts stood between them and it).
        send_sms(phone, b1, user_id=user_id, message_type="onboarding")
        result = _send_owed_workout(user_id)
        logger.info("WEEK_ONE_CLOSE user=%s kind=card card=%s", user_id, result)
        return "card"

    if not prog:
        send_sms(phone, b1, user_id=user_id, message_type="onboarding")
        logger.info("WEEK_ONE_CLOSE user=%s kind=numbers", user_id)
        return "numbers"

    local_now = _local_now(user)
    channel = _channel(user_id)
    b2, ask = week_bubble(user, prog, channel=channel, local_now=local_now,
                          done_today=_trained_today(user_id, local_now, user))
    _mark(user_id, ask=ask, list_offered=(channel != "imessage"))
    from workouts.program import BRIEF_TYPE
    send_sms(phone, b1, user_id=user_id, message_type="onboarding")
    send_sms(phone, b2, user_id=user_id, message_type=BRIEF_TYPE)
    logger.info("WEEK_ONE_CLOSE user=%s kind=week ask=%s channel=%s", user_id, ask or "days", channel)
    return "week"


def _send_owed_workout(user_id: int) -> str:
    """The workout they asked for, as a LIVE session (not the at-home setup card, whose intro
    says "tap it now so ur set for 6pm" and "nothing to do rn" to someone standing in a gym —
    sim 2026-12-04). iMessage: the extension line, the plan, the card. SMS: the exercises as
    texts (today's early exit sent an SMS user the rundown and no workout). Weights are starting
    guesses: no stop to ask what they lift."""
    if not config.START_WORKOUT_TOOL_ENABLED:
        return "skipped:start_tool_off"
    try:
        from workouts.start import start_workout_session, send_defaults_note
        r = start_workout_session(user_id, no_anchors=True)
        send_defaults_note(user_id, r)
        return str(r.get("surface"))
    except ValueError as e:          # split not mapped to days, a session already open
        logger.info("WEEK_ONE_WORKOUT_SKIPPED user=%s why=%s", user_id, e)
        return f"skipped:{e}"
    except Exception as e:  # noqa: BLE001 — the numbers went; the coach still has the start tool
        logger.warning("WEEK_ONE_WORKOUT_FAILED user=%s err=%s", user_id, e)
        return "failed"


def _mark(user_id: int, *, ask: str | None, list_offered: bool) -> None:
    """Note on the stored program what bubble 2 asked and offered, for the code that reads the reply."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        user = session.get(User, user_id)
        prog = dict(user.program or {})
        if ask:
            prog["ask"] = ask
        if list_offered:
            prog["list_offered"] = True
        user.program = prog
        flag_modified(user, "program")
        session.commit()
    finally:
        session.close()


def exercise_list(prog: dict) -> str:
    """'push = bench press, …. pull = …' — the bubble the old brief always sent, on request."""
    from workouts.program import day_label
    lines = []
    for key in dict.fromkeys(prog.get("cycle") or []):
        ex = (prog.get("exercises") or {}).get(key) or []
        if ex:
            lines.append(f"{day_label(key)} = {', '.join(ex)}")
    return ". ".join(lines)
