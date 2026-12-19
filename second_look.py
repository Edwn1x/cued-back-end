"""
A text written outside the coach's full context is checked against what the coach knows before it goes out
(SECOND_LOOK_ENABLED).

Two misses in two days, both in the nightly recap, which is written by a short call that sees the day's log and
the week's target and little else:

  2026-12-13 (user 119)  he had asked the coach that afternoon to leave food out. The recap ended "Tomorrow, just
                         send me a pic of everything you eat"; the coach had to take it back in the morning.
  2026-12-14 (user 108)  she eats most of her food after 9pm, every night of the week on file. The 10:01pm recap
                         said "protein 90g short of target · 380 of 1,850 cal", judging a day that was not over for
                         her.

The founder: "why is the coach not reviewing it and verifying its correct before it sends it out?"

So before such a text goes out, the coach reads it once more with the facts it was written without: what they
asked to leave out, whether day one is still being watched, the last seven days (when they eat, what repeats, how
much is actually known), the training days they named, and the time now. It returns the text exactly as it was,
or the text with only what is wrong fixed, in the same shape. It never adds a new topic and never holds a text.

  facts(user, session)            the block it reads the text against
  check(user_id, text, kind)      the text to send: the fixed one, or the original whenever the look fails,
                                  comes back empty, or would change the shape (a recap keeps its labelled lines)

The coach's own replies have their check inside the reply loop (agent_loop: a turn whose tool results say
something was not done is shown its draft against those results once before it goes).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

MAX_GROWTH = 200          # a fix changes a line; it does not write a second text
_LABEL_RE = re.compile(r"^\s*(?:[\U0001D5D4-\U0001D5ED]|\*\*)", re.MULTILINE)     # 𝗙𝗢𝗢𝗗 / **FOOD** label lines


def enabled() -> bool:
    return bool(getattr(config, "SECOND_LOOK_ENABLED", False))


def _training_days_line(user) -> str:
    try:
        from macro_calculator import training_days_per_week
        from workouts.program import named_days
        named = named_days(user)
        if named:
            return f"## TRAINING DAYS THEY NAMED\n{', '.join(named)}"
        n = training_days_per_week(getattr(user, "workout_days", None), default=0)
        return ("## TRAINING DAYS\nNone named" + (f" (they said {n} a week)" if n else "")
                + ": no day is a rest day or a workout day unless they said so.")
    except Exception:  # noqa: BLE001
        return ""


def recent_thread(session, user, limit: int = 16) -> str:
    """The last messages, oldest first, with their local times: what they said lately (a cup still coming, a class
    they have never mentioned, a request to only track workouts)."""
    from models import Message
    from timefmt import resolve_tz
    tz = resolve_tz(user)
    rows = (session.query(Message).filter(Message.user_id == user.id)
            .order_by(Message.id.desc()).limit(limit).all())[::-1]
    out = []
    for m in rows:
        when = m.created_at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%a %-I:%M%p").lower() if m.created_at else ""
        out.append(f"{when} {'them' if m.direction == 'in' else 'you'}: {' '.join((m.body or '').split())[:240]}")
    return "## THE THREAD (most recent last)\n" + "\n".join(out) if out else ""


def _memory_block(user) -> str:
    """What the coach has saved about them (it knew user 108 lifts without logging; the briefing said "8 days since
    legs" anyway)."""
    from memory import CATEGORIES, render_categories
    cats = [c for c in CATEGORIES if c not in ("food_on_hand",)]
    text, _ids = render_categories(getattr(user, "user_profile_memory", None) or {}, cats)
    return f"## WHAT YOU HAVE SAVED ABOUT THEM\n{text.strip()}" if (text or "").strip() else ""


def facts(user, session, now: datetime | None = None) -> str:
    parts = []
    try:
        from timefmt import resolve_tz
        local = (now or datetime.now(timezone.utc)).astimezone(resolve_tz(user))
        parts.append(f"## NOW\nIt is {local.strftime('%A %-I:%M%p').replace('AM', 'am').replace('PM', 'pm')} their time.")
    except Exception:  # noqa: BLE001
        pass
    for name, fn in (("memory", lambda: _memory_block(user)),
                     ("coaching_scope", lambda: __import__("coaching_scope").context_block(user)),
                     ("day_one", lambda: __import__("day_one").context_block(user, session)),
                     ("week_review", lambda: __import__("week_review").context_block(user, session)),
                     ("eating_day", lambda: (lambda l: f"## THEIR EATING DAY\n{l}" if l else "")(
                         __import__("week_review").eating_day_line(user, session, now.replace(tzinfo=None) if now and now.tzinfo else now))),
                     ("training_days", lambda: _training_days_line(user)),
                     ("thread", lambda: recent_thread(session, user))):
        try:
            block = fn()
            if block:
                parts.append(block)
        except Exception as e:  # noqa: BLE001 — a missing fact must never stop the text
            logger.warning("SECOND_LOOK_FACT_FAILED user=%s part=%s err=%s", getattr(user, "id", None), name, e)
    return "\n\n".join(parts)


def instruction(text: str, kind: str, fact_block: str) -> str:
    return (
        f"This {kind} is about to go to them. It was written without some of what you know about them, which is "
        "below. Read it once more against those facts before it goes.\n\n"
        "<<<\n" + text.strip() + "\n>>>\n\n" + fact_block + "\n\n"
        "Fix only what is wrong:\n"
        "- a statement those facts contradict, or present as certain when they do not support it;\n"
        "- anything they asked you to leave out;\n"
        "- a day judged before it is over for them: if they usually eat later than now, what is logged so far is "
        "not their day: nothing measured against their target (no \"short\", no \"left\", no \"380 of 1,850\"); "
        "what is in so far as a plain number, or nothing about it;\n"
        "- today or a past day stated to be a rest day or a workout day, or a plan stated as agreed, when the facts "
        "do not show it (suggesting what to do tomorrow is fine);\n"
        "- a count or a gap stated as what they did when it is only what was logged (\"it's been 8 days since legs\" "
        "when the log shows nothing since then and they train without logging: \"nothing logged since Dec 6\");\n"
        "- something on their calendar they have never talked about, stated as theirs (\"before English at 3:30\"): "
        "say it as what the calendar shows, or leave it out;\n"
        "- a sentence that does not read as plain English (a repeated or garbled phrase): fix the words only.\n"
        "Anything else stays exactly as written: this is a check, not an edit for style.\n"
        "If nothing is wrong, return the text exactly as it is. If something is, return the whole text with only "
        "that fixed: same format, same labelled lines and bullets. To take something out, remove only that bullet or "
        "sentence and keep every other line, even in the same section. Nothing new added. Return only the text, "
        "nothing about what you checked.")


def _same_shape(before: str, after: str) -> bool:
    """Not a rewrite into something else: no longer than a fix needs, and a labelled text stays labelled (a fix may
    drop a whole section, it may not turn the recap into prose)."""
    if len(after) > len(before) + MAX_GROWTH:
        return False
    if "---" in before and "---" not in after:
        return False                       # its bubbles run together: not a fix
    had, has = len(_LABEL_RE.findall(before)), len(_LABEL_RE.findall(after))
    return has >= 1 if had >= 1 else True


HOLLOW_MAX_WORDS = 3          # what is left of a text after the look, when the look took out everything it said
HOLLOW_MIN_WORDS_BEFORE = 8


def hollowed(before: str, after: str) -> bool:
    """The look took the content out and left a shell: a text of some length came back as a word or three.

    Production 2026-12-18 (user 128): "Morning. If you're training today, the leftover chicken thighs would make a
    good first meal before you go. That's 36g of protein before noon." came back as "Morning." (the chicken was six
    days old), and "Morning." is what she was sent at 11:06am. Judged by size only, not by wording."""
    b, a = (before or "").split(), (after or "").split()
    return len(b) >= HOLLOW_MIN_WORDS_BEFORE and len(a) <= HOLLOW_MAX_WORDS and len(a) < len(b)


def check(user_id: int, text: str, kind: str = "text") -> str:
    """The text to send. Never raises; any failure sends the original."""
    if not enabled() or not (text or "").strip():
        return text
    try:
        from models import get_session, User
        from workouts.review import _call, _system
        session = get_session()
        try:
            user = session.get(User, user_id)
            if user is None:
                return text
            block = facts(user, session)
            name, tz_name = user.name or "them", getattr(user, "user_timezone", None)
        finally:
            session.close()
        out = _call(user_id, f"second_look.{kind}", _system(name, tz_name), instruction(text, kind, block),
                    max_tokens=1500)
        out = (out or "").strip()
        if out.startswith("<<<"):
            out = out[3:]
        if out.endswith(">>>"):
            out = out[:-3]
        out = out.strip()
        if not out:
            logger.info("SECOND_LOOK_EMPTY user=%s kind=%s", user_id, kind)
            return text
        if not _same_shape(text, out):
            logger.info("SECOND_LOOK_REFUSED user=%s kind=%s len=%s was=%s out=%r", user_id, kind, len(out), len(text), out[:300])
            return text
        changed = out != text.strip()
        logger.info("SECOND_LOOK user=%s kind=%s changed=%s%s", user_id, kind, changed,
                    f" before={text[:160]!r} after={out[:160]!r}" if changed else "")
        return out if changed else text
    except Exception as e:  # noqa: BLE001 — the text goes as written
        logger.warning("SECOND_LOOK_FAILED user=%s kind=%s err=%s", user_id, kind, e)
        return text
