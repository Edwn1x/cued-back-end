"""
Which of their Google calendars the coach reads, and the coach's way to change it (GCAL_SHOWN_CALENDARS_ONLY_ENABLED).

Production 2026-12-13 (user 133), eight minutes after sign-up: connecting Google Calendar brought in 1,247 events.
Twelve were his. The other 1,235 sat on two calendars he owns and keeps switched off in his own Google Calendar: a
fraternity's class schedule and commitments, every entry titled with another member's name. The coach was about
to plan his week around ten other people's classes.

The sync (integrations/gcal_sync.py) now reads their main calendar and the ones THEY keep switched on. That is
their own choice, already made in Google; nothing here guesses from a calendar's name or who owns it. What it
found is kept on the integration row (meta['gcal_calendars']), and this module:

  context_block       tells the coach which calendars it is reading and which it is not, by name
  set_calendar_use    lets the coach start or stop reading one when THEY ask ("use my club calendar too",
                      "ignore the holidays one"); it is saved (meta['gcal_use']) and a sync runs right away
"""
from __future__ import annotations

import logging
import threading

import config

logger = logging.getLogger(__name__)

SOURCE = "gcal"


def enabled() -> bool:
    return bool(getattr(config, "GCAL_SHOWN_CALENDARS_ONLY_ENABLED", False)) and bool(getattr(config, "GCAL_ENABLED", False))


def _rows(user_id: int, session) -> list:
    from models import Integration
    return (session.query(Integration).filter(Integration.user_id == user_id, Integration.provider == SOURCE,
                                              Integration.status == "connected").order_by(Integration.id).all())


def calendars(user_id: int, session) -> list[dict]:
    """[{'id', 'name', 'use', 'shown', 'primary', 'row'}] across their connected Google accounts."""
    out = []
    for integ in _rows(user_id, session):
        for cid, c in ((integ.meta or {}).get("gcal_calendars") or {}).items():
            if isinstance(c, dict):
                out.append({"id": cid, "name": c.get("name") or cid, "use": bool(c.get("use")), "shown": bool(c.get("shown")),
                            "primary": bool(c.get("primary")), "row": integ.id})
    return out


def _label(c: dict) -> str:
    return "their main calendar" if c["primary"] else f"'{c['name']}'"


def context_block(user, session) -> str | None:
    if not enabled():
        return None
    try:
        cals = calendars(user.id, session)
    except Exception as e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("CALENDAR_USE_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    skipped = [c for c in cals if not c["use"]]
    if not skipped:
        return None
    reading = [c for c in cals if c["use"]]
    return ("## WHICH OF THEIR GOOGLE CALENDARS YOU ARE READING\n"
            f"- reading: {', '.join(_label(c) for c in reading) or 'none'}\n"
            f"- NOT reading: {', '.join(_label(c) for c in skipped)}. These are on their Google account but switched off "
            "in their own Google Calendar (or they asked you to leave them out), so nothing on them is in the events "
            "you see: they may belong to a group, a club or other people.\n"
            "If they ask you to plan around one of those, or to stop reading one you are reading, set_calendar_use "
            "does it. Do not offer the list unprompted; mention it when their schedule looks wrong or thin to them.")


SET_CALENDAR_USE_TOOL = {
    "name": "set_calendar_use",
    "description": (
        "Start or stop reading one of the calendars on their Google account. Use it when THEY ask: \"use my club "
        "calendar too\", \"you can ignore the holidays one\", \"those aren't my classes, that's my frat's "
        "calendar\". `calendar` is its name as listed in WHICH OF THEIR GOOGLE CALENDARS YOU ARE READING (a part "
        "of the name is enough). The change is saved and their events are refreshed within a minute. Their main "
        "calendar cannot be switched off here; disconnecting Google does that."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "calendar": {"type": "string", "description": "The calendar's name, or a distinctive part of it."},
            "use": {"type": "boolean", "description": "true: read it. false: stop reading it."},
            "their_words": {"type": "string", "description": "What they said, verbatim and short."},
        },
        "required": ["calendar", "use", "their_words"],
    },
}


def set_use(user_id: int, name: str, use: bool) -> dict:
    from models import get_session, Integration
    from sqlalchemy.orm.attributes import flag_modified
    want = " ".join(str(name or "").lower().split())
    if len(want) < 2:
        return {"ok": False, "error": "calendar is the name of one of their calendars"}
    session = get_session()
    try:
        cals = calendars(user_id, session)
        if not cals:
            return {"ok": False, "error": "no calendar list on file yet: their Google calendar has not synced since this was switched on"}
        exact = [c for c in cals if c["name"].lower() == want]
        hits = exact or [c for c in cals if want in c["name"].lower()]
        if not hits:
            return {"ok": False, "error": "no calendar by that name. Theirs are: " + ", ".join(f"'{c['name']}'" for c in cals)}
        if len(hits) > 1:
            return {"ok": False, "error": "more than one matches: " + ", ".join(f"'{c['name']}'" for c in hits) + ". Ask which"}
        c = hits[0]
        if c["primary"] and not use:
            return {"ok": False, "error": "that is their main calendar; it stays on while Google is connected"}
        integ = session.get(Integration, c["row"])
        m = dict(integ.meta or {})
        m["gcal_use"] = {**(m.get("gcal_use") or {}), c["id"]: bool(use)}
        known = dict(m.get("gcal_calendars") or {})
        if c["id"] in known:
            known[c["id"]] = {**known[c["id"]], "use": bool(use)}
            m["gcal_calendars"] = known
        integ.meta = m
        flag_modified(integ, "meta")
        session.commit()
    finally:
        session.close()
    logger.info("CALENDAR_USE_SET user=%s calendar=%r use=%s", user_id, c["name"], use)
    return {"ok": True, "name": c["name"], "use": bool(use)}


def handle_set_calendar_use(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not available"
    ti = tool_input or {}
    r = set_use(user_id, ti.get("calendar"), ti.get("use") is True)
    if not r.get("ok"):
        return f"error: {r.get('error')}"

    def _sync():
        try:
            from integrations import gcal_sync
            gcal_sync.sync_user(user_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("CALENDAR_USE_SYNC_FAILED user=%s err=%s", user_id, e)
    threading.Thread(target=_sync, daemon=True).start()
    if r["use"]:
        return (f"ok: reading '{r['name']}' from now on. Its events arrive within a minute; do not describe what is on "
                "it until you can see them.")
    return f"ok: no longer reading '{r['name']}'. Its events are being removed from what you see."


def tools() -> list[dict]:
    return [SET_CALENDAR_USE_TOOL] if enabled() else []
