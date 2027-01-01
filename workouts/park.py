"""
A workout card goes out when they're going, not when they mention going.

Founder, 2026-10-22: "at 2:59pm when he was talking about his workout, the coach shouldn't
have sent the workout card unless he's actually at the gym ready to work out. it's annoying
and comes off as nagging if he just gets it when he's just letting us know."

Who decides "going" vs "mentioning": the coach (founder 2026-12-29). Until then a word list
decided, and it held cards people were asking for: "I got like 30 mins to work out / Let's get
it" at 12:48pm (a tester, usual time 6pm) read as a plan, the card sat parked, and he asked for
yesterday's card instead. The list also missed the curly apostrophe iPhones type ("I’m here",
"let’s go"), which is in about nine of ten inbound texts that have one.

So:
  • the start tool's `for_later` — the coach sets it when they're telling it about a session
    hours off; code builds nothing yet and PARKS the card here; the tool result says so and the
    coach just nods.
  • the next start_workout_session call without `for_later` (they're going, they asked) sends
    the parked card; called with nothing filled in, it sends exactly what was parked.
  • `context_line` — the PARKED block the coach sees, so it doesn't claim "ur card's ready".
The parked entry lives in lift_anchors["_parked_card"] (the pending-card store pattern) and
expires after PARKED_TTL_S.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

_KEY = "_parked_card"
PARKED_TTL_S = 14 * 3600


def _now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def park(user_id: int, *, template_key: str | None, no_anchors: bool = False, exercises: list | None = None,
         reason: str = "", title: str | None = None, place: str | None = None) -> None:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return
        merged = dict(u.lift_anchors or {}) if isinstance(u.lift_anchors, dict) else {}
        merged[_KEY] = {"key": template_key, "no_anchors": bool(no_anchors), "exercises": exercises,
                        "at": _now_utc().isoformat(), "reason": reason}
        if title:
            merged[_KEY]["title"] = title              # the name the coach gave the card waits with it
        if place:
            merged[_KEY]["place"] = place              # and where it's for
        u.lift_anchors = merged
        flag_modified(u, "lift_anchors")
        session.commit()
        logger.info("WORKOUT_CARD_PARKED user=%s key=%s one_off=%s reason=%s", user_id, template_key,
                    bool(exercises), reason)
    finally:
        session.close()


def peek(user_id: int) -> dict | None:
    """The parked card if one is fresh; stale entries read as none."""
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        entry = (u.lift_anchors or {}).get(_KEY) if u and isinstance(u.lift_anchors, dict) else None
    finally:
        session.close()
    if not isinstance(entry, dict):
        return None
    try:
        age = (_now_utc() - datetime.fromisoformat(str(entry.get("at")))).total_seconds()
    except (TypeError, ValueError):
        return None
    return entry if age <= PARKED_TTL_S else None


def pop(user_id: int) -> dict | None:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    entry = peek(user_id)
    session = get_session()
    try:
        u = session.get(User, user_id)
        if u and isinstance(u.lift_anchors, dict) and _KEY in u.lift_anchors:
            u.lift_anchors = {k: v for k, v in u.lift_anchors.items() if k != _KEY}
            flag_modified(u, "lift_anchors")
            session.commit()
    finally:
        session.close()
    return entry


def context_line(user) -> str | None:
    """The block the coach sees while a card is parked."""
    if not getattr(config, "CARD_EARLY_SEND_GATE_ENABLED", True):
        return None
    try:
        entry = peek(user.id)
    except Exception:  # noqa: BLE001
        return None
    if not entry:
        return None
    what = "today's card" + (f" ({entry['key']})" if entry.get("key") else "") + (" — a one-off list" if entry.get("exercises") else "")
    return (f"## CARD PARKED\n{what} is built and WAITING for when they go. When they say they're heading out, "
            f"at the gym or starting, or they ask for it, call start_workout_session without for_later (nothing else "
            f"needed: it sends this one; pass a day or a list only to change it). Until then don't say the card is "
            f"'ready' or 'sent', and don't list exercises or weights; when they bring up the session, one line is "
            f"enough (\"see u at 10:30\").")
