"""
Someone whose wake time varies: the coach reasons about when to text.

"Wake up at 7 or 3pm depending on how late I stayed up." One stored wake time is wrong for this person half
the time, and a "morning" text at 7:15 lands in the middle of their sleep after a 3 am night. Founder,
2026-12-05, on PR #397: "the coach should also use reasoning here to determine when to text."

So the RANGE is kept (features_introduced["wake_varies"] = {early, late, words}), and on every path the coach
gets a block with the facts it needs to reason: the range in their words, when they were last heard from last
night, and whether they have shown up today. The code floor stays the EARLY end (users.wake_time), so nothing
stops the coach texting early on a day it has reason to; whether to is its call.

note(user_id, text)             keep a varying wake answer (setup calls it on every sleep answer)
context_block(user, session)    WHEN THEY ARE UP (it varies)
WAKE_VARIES_ENABLED off = nothing kept, nothing shown.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.wake_varies")

KEY = "wake_varies"
MIN_SPREAD_MIN = 120            # two wake times closer than this are one wake time
NIGHT_SLEEP_H = 7.5             # a starting point for "up till X means up around Y", not a rule
DAY_STARTS_HOUR = 4             # a text before 4 am belongs to the night before

_TIME = r"(noon|midday|\d{1,2})(?::(\d\d))?\s*(am|pm)?"
_WAKE_WORD = r"\b(?:wake|woke|waking|get up|getting up|up)\b"
# "wake up at 7 or 3pm", "up at 8 but sometimes like 1pm", "get up at 6:30 on work days and noon on my days off"
_TWO_RE = re.compile(
    _WAKE_WORD + r"[^.?!\n\d]{0,20}?" + _TIME +
    r"(?P<mid>[^.?!\n\d]{0,40}?\b(?:or|but|and|sometimes|to)\b[^.?!\n\d]{0,25}?)" + _TIME, re.I)


# What may sit between the two wake times. Anything else means the second time is about something else: production
# 2026-12-05 (user 108), "wake up at 9 go to gym 6-9pm depending on the day" was read as waking between 6 and 9,
# and their wake time was stored as 6:00 am.
_BETWEEN_OK = frozenset(
    "or but and to sometimes like around at maybe even on my the work school class classes week weekday weekdays "
    "weekend weekends day days off some other others when i i'm im have got as late early more usually mostly "
    "normally its it's up until till if not no".split())
_CONNECTORS = frozenset("or but and to sometimes".split())


def _between_is_about_waking(mid: str) -> bool:
    words = re.findall(r"[a-z']+", (mid or "").lower())
    if not words or not all(w in _BETWEEN_OK for w in words) or not any(w in _CONNECTORS for w in words):
        return False
    # "on work days", "on class days": a kind of day. "class to 3" is a class, and the time after it is the class's.
    for i, w in enumerate(words):
        if w in ("work", "school", "class", "classes", "week") and (i + 1 >= len(words) or words[i + 1] not in ("day", "days")):
            return False
    return True


def enabled() -> bool:
    return bool(getattr(config, "WAKE_VARIES_ENABLED", False))


def _minutes(hour: str, minute: str | None, ampm: str | None) -> int | None:
    if hour.lower() in ("noon", "midday"):
        return 12 * 60
    h, m = int(hour), int(minute or 0)
    if not (1 <= h <= 12 and 0 <= m < 60) and not (ampm is None and h == 0):
        return None
    ap = (ampm or "").lower()
    if ap == "pm":
        h = h % 12 + 12
    elif ap == "am":
        h = h % 12
    elif h <= 3 or h == 12:
        h = h % 12 + 12          # a wake time of "1" or "3" with no am/pm is the afternoon; "12" is noon
    return h * 60 + m


def parse(text: str) -> dict | None:
    """{"early": "HH:MM", "late": "HH:MM"} when the text gives two wake times at least two hours apart."""
    m = _TWO_RE.search((text or "").replace("’", "'"))
    if not m:
        return None
    if not _between_is_about_waking(m.group("mid")):
        return None
    # "6-9pm" after the match is a span of its own (a gym slot, a shift), not a second wake time.
    if re.match(r"\s*[-–]\s*\d", (text or "")[m.end():] if m.end() <= len(text or "") else ""):
        return None
    g = m.groups()
    a = _minutes(g[0], g[1], g[2])
    b = _minutes(g[-3], g[-2], g[-1])
    if a is None or b is None:
        return None
    lo, hi = min(a, b), max(a, b)
    if hi - lo < MIN_SPREAD_MIN or lo < 3 * 60 or hi > 18 * 60:
        return None
    return {"early": f"{lo // 60:02d}:{lo % 60:02d}", "late": f"{hi // 60:02d}:{hi % 60:02d}"}


def note(user_id: int, text: str) -> bool:
    """Keep a varying wake answer. True when one was found and stored."""
    if not enabled():
        return False
    found = parse(text)
    if not found:
        return False
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if u is None:
            return False
        f = dict(u.features_introduced) if isinstance(u.features_introduced, dict) else {}
        f[KEY] = {**found, "words": " ".join((text or "").split())[:200],
                  "at": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()}
        u.features_introduced = f
        flag_modified(u, "features_introduced")
        # The floor is the early end, and it is theirs, not a guess: the coach can text early when it has reason to.
        u.wake_time = found["early"]
        if hasattr(u, "sleep_estimated"):
            u.sleep_estimated = False
        session.commit()
        logger.info("ONBOARDING_WAKE_VARIES user=%s early=%s late=%s", user_id, found["early"], found["late"])
        return True
    except Exception as e:  # noqa: BLE001 — never cost a setup turn
        logger.warning("WAKE_VARIES_NOTE_FAILED user=%s err=%s", user_id, e)
        return False
    finally:
        session.close()


def _clock(minutes: int) -> str:
    h, m = divmod(int(minutes) % 1440, 60)
    return f"{h % 12 or 12}{f':{m:02d}' if m else ''} {'am' if h < 12 else 'pm'}"


def _hm(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def context_block(user, session, now: datetime | None = None) -> str | None:
    if not enabled() or user is None:
        return None
    try:
        wv = (user.features_introduced or {}).get(KEY) if isinstance(user.features_introduced, dict) else None
        if not isinstance(wv, dict) or not wv.get("early") or not wv.get("late"):
            return None
        from zoneinfo import ZoneInfo
        from models import Message
        try:
            tz = ZoneInfo(user.user_timezone or "America/Los_Angeles")
        except Exception:  # noqa: BLE001
            tz = ZoneInfo("America/Los_Angeles")
        now = now or datetime.now(timezone.utc).replace(tzinfo=None)
        local = now.replace(tzinfo=timezone.utc).astimezone(tz)
        day_start_local = local.replace(hour=DAY_STARTS_HOUR, minute=0, second=0, microsecond=0)
        if local < day_start_local:
            day_start_local -= timedelta(days=1)
        day_start = day_start_local.astimezone(timezone.utc).replace(tzinfo=None)
        early, late = _hm(wv["early"]), _hm(wv["late"])
        head = (f"## WHEN THEY ARE UP (it varies)\nIn their words: \"{wv.get('words', '')}\". So some days they are up "
                f"around {_clock(early)}, some days not until around {_clock(late)}.")
        first_today = (session.query(Message.created_at).filter(Message.user_id == user.id, Message.direction == "in",
                                                                Message.created_at >= day_start, Message.created_at <= now)
                       .order_by(Message.created_at).first())
        if first_today:
            at = first_today[0].replace(tzinfo=timezone.utc).astimezone(tz)
            return f"{head}\nThey are up: their first text today was at {_clock(at.hour * 60 + at.minute)}."
        last = (session.query(Message.created_at).filter(Message.user_id == user.id, Message.direction == "in",
                                                         Message.created_at < day_start)
                .order_by(Message.created_at.desc()).first())
        lines = [head, "You have not heard from them yet today."]
        if last and (day_start - last[0]) < timedelta(hours=14):
            at = last[0].replace(tzinfo=timezone.utc).astimezone(tz)
            last_min = at.hour * 60 + at.minute
            # last night's last text, on a clock where 1 am comes after 11 pm
            up_till = last_min + (1440 if at.hour < 12 else 0)
            guess = int(up_till + NIGHT_SLEEP_H * 60) % 1440
            guess = max(early, min(late, round(guess / 30) * 30))
            if up_till >= 24 * 60 + 30:                    # still texting after 12:30 am
                lines.append(f"The last you heard from them was {_clock(last_min)}. A night's sleep from there puts "
                             f"them up around {_clock(guess)}, not at {_clock(early)}.")
            else:
                lines.append(f"The last you heard from them was {_clock(last_min)}, an ordinary night, which points at "
                             f"the early end ({_clock(early)}).")
        else:
            lines.append("You have nothing from them last night to go on.")
        lines.append(
            "Before you start their day, work out whether they are likely awake: how late they were up, what their "
            "calendar has this morning (a class or a shift means the early time), what day it is. This comes before "
            "MORNING OPEN: a morning text can wait an hour or three and still be a morning text; one that wakes them "
            "is worse than none. If you cannot tell and nothing is time-critical, stay quiet on this check and let "
            "them show up first. Something that IS time-critical (an exam, a shift, a thing they asked to be woken "
            "for) goes at its time regardless.")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a block must never break a turn
        logger.warning("WAKE_VARIES_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
