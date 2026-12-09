"""
How long they have been up, for the coach's check-ins (PROBABLY_ASLEEP_FACT_ENABLED).

Production 2026-12-08 (user 42): "Have you eaten anything today?" went out at 2:13 am. That was inside his stated
waking hours (wake 1 pm, sleep 4 am), so no rule stopped it, but his first and only text that day was at 7:49 am,
eighteen hours earlier, and he had not answered anything since. Two earlier check-ins that night had held off on
their own ("another text now would just stack"); the third sent.

This is a FACT for the coach, not a block (founder, 12-08: "we have to be careful on the execution"). Their stated
quiet hours stay the only hard rule. The line shows only in the small hours (midnight to 5 am on their clock) and
only after eight hours or more of silence from them. Someone who texted forty minutes ago at 1 am gets no line. It
claims nothing it cannot see: the hour, how long they have said nothing, and how many texts went unanswered.

Off: nothing is shown, but a tick where the line WOULD have shown is logged (ASLEEP_FACT_SHADOW), so the rule can be
read against real nights before the coach sees it.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

SMALL_HOURS = (0, 5)       # local hours the fact can show in: after midnight, before five
QUIET_MIN_H = 8            # and they have said nothing for at least this long (6 caught a night owl who answered)


def enabled() -> bool:
    return bool(getattr(config, "PROBABLY_ASLEEP_FACT_ENABLED", False))


def facts(session, user, now: datetime) -> dict | None:
    """{'local', 'last_in', 'quiet_h', 'since', 'sleep'} when it is worth saying, else None. `now` is naive UTC.

    Replayed over 45 days of real check-ins before this was written: a first version keyed on "hours up since their
    first text" fired on 45 of them, nearly all daytime morning briefings, because a long overnight silence read as
    being up all night. What is actually known is narrower: the hour on their clock, and how long they have said
    nothing. That replay, at eight hours of silence, finds three check-ins, none answered within the hour (2:13 am after
18 hours; 12:19 am after 80; 12:21 am after 10). At six hours it also caught a night owl who answered in minutes."""
    from models import Message
    from timefmt import resolve_tz
    local = now.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))
    if not (SMALL_HOURS[0] <= local.hour < SMALL_HOURS[1]):
        return None
    row = (session.query(Message.created_at).filter(Message.user_id == user.id, Message.direction == "in",
                                                    Message.created_at <= now)
           .order_by(Message.created_at.desc()).first())
    if not row or not row[0]:
        return None
    quiet_h = (now - row[0]).total_seconds() / 3600
    if quiet_h < QUIET_MIN_H:
        return None
    since = (session.query(Message.id).filter(Message.user_id == user.id, Message.direction == "out",
                                              Message.created_at > row[0], Message.created_at <= now,
                                              Message.message_type.notin_(("water_reminder",))).count())
    return {"local": local, "last_in": row[0], "quiet_h": quiet_h, "since": since,
            "sleep": getattr(user, "sleep_time", None)}


def render(user, f: dict) -> str:
    from timefmt import resolve_tz
    tz = resolve_tz(user)
    last = f["last_in"].replace(tzinfo=timezone.utc).astimezone(tz)
    when = last.strftime("%-I:%M %p").lower() + ("" if last.date() == f["local"].date() else f" {last.strftime('%A')}")
    sleep = ""
    try:
        h, m = str(f["sleep"]).split(":")[:2]
        sleep = (f" Their stated bedtime is {datetime(2000, 1, 1, int(h), int(m)).strftime('%-I:%M %p').lower()}, "
                 "so their quiet hours have not started, but that is when they go down on a late night, not proof "
                 "they are up.")
    except Exception:  # noqa: BLE001
        pass
    unanswered = (f" {f['since']} text{'s' if f['since'] != 1 else ''} from you since then got no answer." if f["since"] else "")
    return ("## PROBABLY ASLEEP (code-computed; your call)\n"
            f"It is {f['local'].strftime('%-I:%M %p').lower()} for them. Their last text was at {when}, "
            f"{f['quiet_h']:.0f} hours ago.{unanswered}{sleep} Someone that quiet at this hour is more likely asleep "
            "than waiting on a text, and a text now is the first thing they see when they wake. Unless it cannot "
            "wait, hold it for the morning.")


def block(session, user, now: datetime | None = None) -> str | None:
    """The line for this tick, or None. Logs a would-have-shown tick while switched off."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        f = facts(session, user, now)
    except Exception as e:  # noqa: BLE001 — a fact must never cost a tick
        logger.warning("ASLEEP_FACT_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    if not f:
        return None
    if not enabled():
        logger.info("ASLEEP_FACT_SHADOW user=%s local=%s quiet_h=%.1f unanswered=%s", user.id, f["local"].strftime("%H:%M"),
                    f["quiet_h"], f["since"])
        return None
    logger.info("ASLEEP_FACT_SHOWN user=%s local=%s quiet_h=%.1f unanswered=%s", user.id, f["local"].strftime("%H:%M"),
                f["quiet_h"], f["since"])
    return render(user, f)
