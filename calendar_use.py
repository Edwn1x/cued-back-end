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
  send_ask / on_vote  they know, and they decide: a switched-off calendar that holds events is asked about once,
                      a text naming it and then a poll, and their tap is applied in code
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
            "you see: they may belong to a group, a club or other people. A switched-off one that holds events is "
            "asked about once by code, with a poll; do not ask again yourself.\n"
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


# ── they know, and they decide ────────────────────────────────────────────────
# Founder 2026-12-13, on leaving user 133's two fraternity calendars out without a word: "i feel like this requires
# his knowledge and then he can decide whether he wants to keep them or not", and "yes we should ask with a poll".
# So a calendar they keep switched off that holds events is left out AND asked about, once: one text naming it,
# then a poll. Their tap is applied in code; anything said in words reaches the coach, which has set_calendar_use.

ASK_TOPIC = "which calendars"
ASK_TYPE = "calendar_ask"


def pending(user_id: int, session) -> list[dict]:
    """Calendars that are not being read, hold events, and nobody has decided about or asked about yet."""
    out = []
    for integ in _rows(user_id, session):
        m = integ.meta or {}
        decided = set((m.get("gcal_use") or {}).keys())
        asked = set((m.get("gcal_ask") or {}).get("cals") or [])
        for cid, c in (m.get("gcal_calendars") or {}).items():
            if (isinstance(c, dict) and not c.get("use") and not c.get("primary") and (c.get("events") or 0) > 0
                    and cid not in decided and cid not in asked):
                out.append({"id": cid, "name": c.get("name") or cid, "events": c.get("events"), "row": integ.id})
    return out


def _names(cals: list[dict]) -> str:
    ns = [c["name"] for c in cals]
    return ns[0] if len(ns) == 1 else ", ".join(ns[:-1]) + " and " + ns[-1]


def ask_text(cals: list[dict]) -> str:
    """The founder's wording for the first one sent (user 133), kept to what code knows: they are switched off."""
    n = len(cals)
    many = n > 1
    count = {1: "one", 2: "two", 3: "three", 4: "four"}.get(n, str(n))
    return (f"Hey btw, one thing about your calendar. Your Google account also has {count} other calendar{'s' if many else ''} "
            f"on it: {_names(cals)}. You keep {'them' if many else 'it'} switched off in Google Calendar, so I'm assuming I "
            f"should leave {'them' if many else 'it'} out of your schedule for now. Just confirm for me real quick:")


def poll(cals: list[dict]) -> tuple[str, list[str]]:
    n = len(cals)
    if n == 1:
        return "Want me to plan around that calendar?", ["No, leave it out", "Yes, use it"]
    which = "those two calendars" if n == 2 else "those calendars"
    return (f"Want me to plan around {which}?",
            ["No, leave them out", "Yes, use both" if n == 2 else "Yes, use them all",
             "Just one of them" if n == 2 else "Just some of them"])


def send_ask(user_id: int, *, text: str | None = None, message_type: str = ASK_TYPE) -> bool:
    """One text naming the calendars, then the poll. Recorded so it is asked once. `text`: the exact words to
    send in place of ask_text (the first one went out in the founder's own wording)."""
    if not enabled():
        return False
    from models import get_session, Integration, User
    from sqlalchemy.orm.attributes import flag_modified
    from datetime import datetime, timezone
    session = get_session()
    try:
        user = session.get(User, user_id)
        cals = pending(user_id, session)
        if not user or not cals:
            return False
        phone = user.phone
        body = text or ask_text(cals)
        title, options = poll(cals)
        stamp = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()
        for rid in {c["row"] for c in cals}:                      # asked first: a failed send is not a second ask
            integ = session.get(Integration, rid)
            m = dict(integ.meta or {})
            prev = dict(m.get("gcal_ask") or {})
            m["gcal_ask"] = {"at": stamp, "cals": sorted(set(prev.get("cals") or []) | {c["id"] for c in cals if c["row"] == rid})}
            integ.meta = m
            flag_modified(integ, "meta")
        session.commit()
    finally:
        session.close()
    from sms import send_sms
    import polls
    send_sms(phone, body, user_id=user_id, message_type=message_type)
    out = polls.send_poll_to_user(user_id, title, options, topic=ASK_TOPIC, source="calendar_use")
    logger.info("CALENDAR_ASK_SENT user=%s calendars=%r poll=%s", user_id, [c["name"] for c in cals], str(out)[:60])
    return True


def ask_if_due(user_id: int) -> bool:
    """Right after a connect's first pull (integrations/gcal.py): they just tapped the link, so they are there."""
    if not enabled():
        return False
    from models import get_session
    session = get_session()
    try:
        due = bool(pending(user_id, session))
    finally:
        session.close()
    return send_ask(user_id) if due else False


def on_vote(session, user, vote: dict) -> str | None:
    """A tap on OUR poll is their decision, applied by code. Returns what was done, or None when the vote is not
    on this poll. "Just one of them" changes nothing here: the pick reaches the coach, which asks which."""
    if not enabled() or not isinstance(vote, dict) or vote.get("selected") is False:
        return None
    try:
        import polls
        from models import Integration, Message
        from sqlalchemy.orm.attributes import flag_modified
        poll_id = str(vote.get("poll_id") or "")
        if not poll_id:
            return None
        row = (session.query(Message)
               .filter(Message.user_id == user.id, Message.direction == "out", Message.message_type == "poll",
                       Message.provider_sid == poll_id).order_by(Message.id.desc()).first())
        if row is None or polls.poll_topic(row.body) != polls.normalize_topic(ASK_TOPIC):
            return None
        option = " ".join(str(vote.get("option") or "").lower().split())
        use = False if option.startswith("no") else True if option.startswith("yes") else None
        if use is None:
            logger.info("CALENDAR_POLL_ANSWER user=%s option=%r applied=nothing (the coach asks which)", user.id, option[:40])
            return "ask_which"
        for integ in _rows(user.id, session):
            m = dict(integ.meta or {})
            asked = [c for c in ((m.get("gcal_ask") or {}).get("cals") or [])]
            if not asked:
                continue
            m["gcal_use"] = {**(m.get("gcal_use") or {}), **{cid: use for cid in asked}}
            known = dict(m.get("gcal_calendars") or {})
            for cid in asked:
                if cid in known:
                    known[cid] = {**known[cid], "use": use}
            m["gcal_calendars"] = known
            integ.meta = m
            flag_modified(integ, "meta")
        session.commit()
        logger.info("CALENDAR_POLL_ANSWER user=%s option=%r use=%s", user.id, option[:40], use)
        if use:
            uid = user.id

            def _sync():
                try:
                    from integrations import gcal_sync
                    gcal_sync.sync_user(uid)
                except Exception as e:  # noqa: BLE001
                    logger.warning("CALENDAR_USE_SYNC_FAILED user=%s err=%s", uid, e)
            threading.Thread(target=_sync, daemon=True).start()
        return "use" if use else "leave_out"
    except Exception as e:  # noqa: BLE001 — the vote still reaches the coach as text
        logger.warning("CALENDAR_POLL_ANSWER_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
