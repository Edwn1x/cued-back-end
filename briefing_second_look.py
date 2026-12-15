"""
A deadline the coach left out of a morning briefing gets a second look by the coach (BRIEFING_SECOND_LOOK_ENABLED).

Until now code checked each briefing against the calendar and, when a deadline was missing, appended its own line:
"also: X due today by 4:00pm", "heads up: X due Tuesday by 7:00pm + Y due Wednesday by 4:00pm". Production
2026-12-12 (user 51), a Saturday in finals week: the coach wrote about Monday's 61C final and left out the C104
final on Tuesday and a "CS 70 HW Due" entry on Wednesday. Code added both back as "data c104 final exam due Tuesday
by 7:00pm + cs 70 homework due Wednesday by 4:00pm". An exam worded as "due", and a weekly homework entry left over
from classes that ended on Dec 4, which the coach had every reason to skip. The day before, in reading week:
"cs70 discussion (Friday = quiz) due today by 4:00pm". Founder: "whats the fix for this?"

The check stays; what it does changes. The coach is shown its own text, what it left out and what each of those
IS (an exam, a one-time deadline, an entry that repeats every week on their calendar), with the school calendar
note beside it. It returns the text unchanged, or the text with the item worked in, in its own words.

  look()   the final text, or None when no second look could be had (the caller then falls back to code's line for
           something due TODAY only; a later deadline is simply left out).
  safe     a rewrite that loses the weather or the water line the first text had is refused: the first text goes.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

MAX_GROWTH = 320          # a second look adds a sentence, not a second briefing


def _facts(parts: dict, left_out: list[str]) -> list[str]:
    facts = parts.get("due_facts") or {}
    return [f"- {t}: {facts.get(t) or 'on their calendar'}" for t in left_out]


def _school_note(user) -> str:
    try:
        import school_week
        from timefmt import resolve_tz
        today = datetime.now(timezone.utc).astimezone(resolve_tz(user)).date()
        return school_week.note(user, today) or ""
    except Exception as e:  # noqa: BLE001
        logger.warning("BRIEFING_SECOND_LOOK_SCHOOL_NOTE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return ""


def instruction(msg: str, parts: dict, left_out: list[str], school_note: str = "") -> str:
    school = f"\nWhat the school calendar says about this week:\n{school_note}\n" if school_note else ""
    return (
        "This is the morning text you just wrote for them:\n<<<\n" + msg.strip() + "\n>>>\n\n"
        "These are on their calendar and not in it:\n" + "\n".join(_facts(parts, left_out)) + "\n" + school +
        "\nTake one more look and decide, for each, whether it belongs in this morning's text.\n"
        "- Something due or happening TODAY almost always belongs.\n"
        "- Something later in the week belongs when it should change what today looks like (an exam two days "
        "out, a project due tomorrow). You may already have covered the nearest one; a second and third are "
        "worth a few words only if they matter today.\n"
        "- An entry that repeats every week is a class routine. When classes have ended, or the week is exams or "
        "a break, it is very likely left over and does not belong.\n\n"
        "If nothing belongs, return your text exactly as it is. If something does, return the whole text again "
        "with it worked in, in your own words and where it reads naturally. An exam is taken at a time (\"your "
        "C104 final is Tuesday at 7\"); only an assignment is \"due\". Change nothing else: same bubbles, '---' "
        "between them as before, same weather and water lines. Return only the text, nothing about your decision.")


def look(user_id: int, msg: str, parts: dict, left_out: list[str]) -> str | None:
    """The coach's final text for this briefing, or None when the second look failed or was refused."""
    try:
        from models import get_session, User
        from workouts.review import _call, _system
        import heartbeat
        session = get_session()
        try:
            user = session.get(User, user_id)
            if user is None:
                return None
            name, tz_name = user.name or "them", getattr(user, "user_timezone", None)
            school = _school_note(user)
        finally:
            session.close()
        text = _call(user_id, "briefing.second_look", _system(name, tz_name),
                     instruction(msg, parts, left_out, school), max_tokens=900)
        text = (text or "").strip().strip("<>").strip()
        if not text:
            logger.info("BRIEFING_SECOND_LOOK_EMPTY user=%s", user_id)
            return None
        if len(text) > len(msg) + MAX_GROWTH:
            logger.info("BRIEFING_SECOND_LOOK_REFUSED user=%s why=too_long len=%s was=%s", user_id, len(text), len(msg))
            return None
        had = {i for i, _ in heartbeat._briefing_drops(msg, parts)}
        has = {i for i, _ in heartbeat._briefing_drops(text, parts)}
        lost = {i for i in ("weather", "water") if i in has and i not in had}
        if lost:
            logger.info("BRIEFING_SECOND_LOOK_REFUSED user=%s why=lost_%s", user_id, "_".join(sorted(lost)))
            return None
        added = [t for t in left_out if heartbeat._mentions_title(text, t)]
        logger.info("BRIEFING_SECOND_LOOK user=%s left_out=%r added=%r changed=%s", user_id, left_out, added,
                    text != msg.strip())
        return text
    except Exception as e:  # noqa: BLE001 — the caller falls back
        logger.warning("BRIEFING_SECOND_LOOK_FAILED user=%s err=%s", user_id, e)
        return None
