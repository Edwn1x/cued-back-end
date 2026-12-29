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
LIST_OFFER = "Say 'list' and I'll text you each day's exercises"
FOOD_QUESTION = "What've you eaten so far today?"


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


LATE_TODAY_MIN = 20 * 60        # with no clock time on the session, "today" stops being offered at 8pm


def first_session(prog: dict, local_now: datetime, *, done_today: bool = False) -> tuple[str, str, str] | None:
    """(weekday key, 'today' | 'tomorrow' | the weekday's name, the program's day for it) of the
    first session of the week they are about to start. Today counts only when it is a training
    day, they have not trained yet and its time has not passed ("first one's today" at 11am for
    an 8am session was wrong to the person reading it, sim 2026-12-04). Pure."""
    days = prog.get("days") or {}
    if not days:
        return None
    for ahead in range(0, 8):
        d = WEEKDAYS[(local_now.weekday() + ahead) % 7]
        if d not in days:
            continue
        if ahead == 0:
            at = _minutes((prog.get("times") or {}).get(d))
            if done_today or local_now.hour * 60 + local_now.minute >= (at if at is not None else LATE_TODAY_MIN):
                continue
        when = "today" if ahead == 0 else "tomorrow" if ahead == 1 else DAY_WORDS[d]
        return d, when, days[d]
    return None


def too_early(user, prog: dict) -> tuple[str, str, str | None] | None:
    """(session time, wake time, weekday or None) when the earliest session of the week starts
    before they are up (or within EARLY_MARGIN_MIN of it), else None. The weekday is named only
    when the days have different times, so "these are at 8am" is never said of a week where one
    day is. Pure."""
    wake = _minutes(getattr(user, "wake_time", None))
    by_day = [(d, t) for d, t in (prog.get("times") or {}).items() if d in WEEKDAYS and _minutes(t) is not None]
    if wake is None or not by_day:
        return None
    day, first = min(by_day, key=lambda x: (_minutes(x[1]), WEEKDAYS.index(x[0])))
    if _minutes(first) < wake + EARLY_MARGIN_MIN and _minutes(first) >= 4 * 60:      # a 1am lifter is not "early"
        return first, getattr(user, "wake_time"), (day if len({t for _d, t in by_day}) > 1 else None)
    return None


def numbers_bubble(user, targets: dict, clamp_note: str | None, reaction: str | None) -> str:
    """Bubble 1: what they said answered (the model's line, when there is one), then the
    numbers in the same words the summary has always used, then how logging works."""
    from onboarding_agent import numbers_sentence, SUMMARY_FOOD_CLAUSE
    numbers = numbers_sentence(user, targets, clamp_note)
    if numbers.startswith("So "):
        numbers = numbers[3:]
    lead = (reaction or "").strip()
    if lead and lead[-1] not in ".!?":
        lead += "."                      # the model's line and code's numbers are two sentences
    if lead and numbers[:1].isdigit():
        numbers = "Your numbers: " + numbers       # after a reaction, a bare "3950 cal…" reads as part of it
    return f"{lead + ' ' if lead else ''}{numbers}. {SUMMARY_FOOD_CLAUSE}"


def week_bubble(user, prog: dict, *, channel: str, local_now: datetime, done_today: bool = False,
                first_label: str | None = None) -> tuple[str, str | None]:
    """Bubble 2 and what its question is about ('time' when the session time is in doubt, else
    None: the days). Exactly one question mark."""
    from workouts.program import describe_week, day_label
    from workouts.start import _when
    from onboarding_agent import _clock
    text = f"Week one: {describe_week(prog)}."
    first = first_session(prog, local_now, done_today=done_today)
    if first:
        # The day is named only when the card builder would pick the same one right now
        # (first_label: it follows what they last trained, not only the calendar). When the two
        # differ the line says when and nothing else, so it cannot contradict the card or the
        # week it sits next to (sim 2026-12-04: "first one's tomorrow, legs" → a pull card).
        from workouts.templates import normalize_template_key
        same = first_label is None or normalize_template_key(first_label) == normalize_template_key(first[2])
        text += f" First one's {first[1]}, {day_label(first[2])}." if same else f" First one's {first[1]}."
    # The goal's week one is often smaller than the full week (sim 2026-12-04: a 6-day week shown
    # right after "this week all u need is 3 sessions" → "Thought u said 3 this week?").
    target = _week_sessions(user)
    if target and 0 < target < len(prog.get("days") or {}):
        text += f" This week the target is {target} of those."
    if channel != "imessage":
        text += f" {LIST_OFFER}."
    early = too_early(user, prog)
    if early:
        # A wake time code guessed from a vague answer is said as a guess, never as their words
        # (sim 2026-12-04: "u said ur up around 9" → "I said 7 or 3 not 9").
        what = f"{early[2]}'s at {_when(early[0])}" if early[2] else f"these are at {_when(early[0])}"
        ask = "Want it later?" if early[2] else "Want them later?"
        if getattr(user, "sleep_estimated", False):
            text += f" I guessed you're up around {_clock(early[1])} though, and {what}. {ask}"
        else:
            text += f" You said you're up at {_clock(early[1])} though, and {what}. {ask}"
        return text, "time"
    text += " Those days work, or want to swap any?" if prog.get("days_source") == "default" else " That work?"
    return text, None


def _start(user) -> list[str] | None:
    try:
        import goals
        return goals.focus(user)
    except Exception:  # noqa: BLE001
        return None


def _week_sessions(user) -> int | None:
    """The sessions in this week's target on their goal, when there is one (goals.py)."""
    try:
        import goals
        g = goals.get(user) if goals.enabled() else None
        n = ((g or {}).get("week") or {}).get("sessions")
        return n if isinstance(n, int) else None
    except Exception:  # noqa: BLE001
        return None


def _card_view(user) -> tuple[bool, str | None]:
    """(they already trained today, the day the first card would be) by the card builder's own
    rules, so the week bubble cannot disagree with the card that follows it."""
    try:
        from workouts.start import trained_today, infer_template
        return bool(trained_today(user)), infer_template(user)
    except Exception as e:  # noqa: BLE001
        logger.info("WEEK_ONE_CARD_VIEW_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return False, None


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
    import goals as _goals
    food = _goals.food_now(user)
    # They asked for food to be left out (coaching_scope.py): no numbers, no "text me what you eat". What is left of the first bubble is the
    # coach's own line answering what they said (on the loop path it has already gone, so nothing is sent).
    b1 = numbers_bubble(user, targets, clamp_note, reaction) if food else (reaction or "").strip()
    # Day one is for watching (day_one.py): the close asks to see a normal day of eating, in the founder's words,
    # and gives no number. The coach shares the numbers once it has seen a day.
    import day_one
    watching = food and day_one.enabled()
    if watching:
        lead = (reaction or "").strip()
        if lead and lead[-1] not in ".!?":
            lead += "."
        b1 = f"{lead + ' ' if lead else ''}{day_one.close_line(user, targets=targets)}"
        day_one.start(user_id)

    def _send_b1():
        if b1:
            send_sms(phone, b1, user_id=user_id, message_type="onboarding")
    wants_program = bool(user.workout_days) and not _is_nutrition_only(user) \
        and (getattr(user, "coaching_branch", None) or "") != "nutrition_only"
    try:
        import what_they_train
        # Their training is something else (what_they_train.py): no lifting week is built or recited at the close.
        wants_program = wants_program and what_they_train.lifting(user)
    except Exception:  # noqa: BLE001
        pass
    # What week one starts with (goals.py). Training not in it: no week of sessions is recited and no
    # program is built now; it comes when training joins the plan.
    start = _start(user)
    if start is not None and "training" not in start and not early:
        if "food" in start:
            send_sms(phone, b1, user_id=user_id, message_type="onboarding")
        logger.info("WEEK_ONE_CLOSE user=%s kind=%s start=%s", user_id, "numbers" if "food" in start else "quiet", "+".join(start))
        return "numbers" if "food" in start else "quiet"
    prog = None
    if wants_program:
        try:
            from workouts.program import apply_program
            prog = apply_program(user_id, source="brief")
        except Exception as e:  # noqa: BLE001 — the numbers still go
            logger.warning("WEEK_ONE_PROGRAM_FAILED user=%s err=%s", user_id, e)

    if early:
        # A workout is owed (also to someone here mostly for food: they asked): the numbers, then
        # the workout on starting guesses. No lift ask, no rundown, no offer in between (sim
        # 2026-12-04: three texts stood between them and it). The week exists but has not been
        # shown; the PROGRAM block tells the coach so (ask="later").
        if prog:
            _mark(user_id, ask="later", list_offered=False)
        _send_b1()
        result = _send_owed_workout(user_id)
        logger.info("WEEK_ONE_CLOSE user=%s kind=card card=%s", user_id, result)
        return "card"

    if not wants_program:
        if food and not watching:
            send_sms(phone, f"{b1}. {FOOD_QUESTION}", user_id=user_id, message_type="onboarding")
        else:
            _send_b1()                               # the day-one line already asks for their food
        logger.info("WEEK_ONE_CLOSE user=%s kind=%s", user_id, "food" if food else "quiet")
        return "food" if food else "quiet"

    if not prog:
        _send_b1()
        logger.info("WEEK_ONE_CLOSE user=%s kind=numbers food=%s", user_id, food)
        return "numbers"

    local_now = _local_now(user)
    channel = _channel(user_id)
    done_today, first_label = _card_view(_fresh(user_id))
    b2, ask = week_bubble(user, prog, channel=channel, local_now=local_now,
                          done_today=done_today, first_label=first_label)
    _mark(user_id, ask=ask, list_offered=(channel != "imessage"))
    from workouts.program import BRIEF_TYPE
    _send_b1()
    # The plan card (plan_card.py, on for the trial list): their week as a card and the coach's line under it, before
    # the week's text so that text's one question is still the last thing on the floor.
    try:
        import plan_card
        plan_card.send(user_id, close="week", numbers=said_numbers(b1, user))
    except Exception as e:  # noqa: BLE001 — never cost them the week
        logger.warning("PLAN_CARD_FAILED user=%s err=%s", user_id, e)
    send_sms(phone, b2, user_id=user_id, message_type=BRIEF_TYPE)
    logger.info("WEEK_ONE_CLOSE user=%s kind=week ask=%s channel=%s", user_id, ask or "days", channel)
    return "week"


def said_numbers(text: str | None, user) -> bool:
    """Whether the close's first bubble gave their calorie number (a close still watching their first day does not,
    and nothing after it may)."""
    cal = getattr(user, "calorie_target", None)
    t = text or ""
    return bool(cal) and (f"{int(cal):,}" in t or str(int(cal)) in t)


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


def _fresh(user_id: int):
    """The row as apply_program left it (the program and its mirrors), detached."""
    from models import get_session, User
    session = get_session()
    try:
        user = session.get(User, user_id)
        session.expunge(user)
        return user
    finally:
        session.close()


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
