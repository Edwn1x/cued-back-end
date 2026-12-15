"""
Entries on someone's calendar that they say are not theirs (CALENDAR_NOT_THEIRS_ENABLED).

Production 2026-12-13/14 (user 128): her own Google Calendar has 18 "Calculus" events for a class she does not
take (most likely one she dropped). The coach asked "How'd calc go?" as fact, and when she said she doesn't take
it, it offered to delete them from her real calendar. Nothing recorded what she said, so the next briefing would
have raised calc again.

What they disown is kept in their words. From then on those entries are gone from everything the coach sees (the
rows are soft-deleted locally, which every reader already honours through models.active, and the calendar sync
skips them so they do not come back). Their real calendar is not touched: deleting from it is a bigger step than
they asked for, and stays a separate thing they can ask for.

The other half is the default for entries nobody has talked about yet (agent_loop's UPCOMING EVENTS header): an
entry they never mentioned is something on their calendar, not something you know they do; ask once, lightly,
before treating it as theirs.

  mark(user_id, theirs, their_words, event_id=None, title=None)   the tool's work
  filter_rows(user, rows)                                         the sync's: rows not to store
  context_block(user)                                             what the coach is told

State: users.features_introduced["not_theirs"] = {key: {"title", "series": [...], "words", "at"}}.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

KEY = "not_theirs"


def enabled() -> bool:
    return bool(getattr(config, "CALENDAR_NOT_THEIRS_ENABLED", False))


def norm(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(title or "").lower()))


def entries(user) -> dict:
    feats = getattr(user, "features_introduced", None)
    st = feats.get(KEY) if isinstance(feats, dict) else None
    return {k: v for k, v in st.items() if isinstance(v, dict)} if isinstance(st, dict) else {}


def _match(entry_key: str, entry: dict, title: str, series_id) -> bool:
    return bool(norm(title) and norm(title) == entry_key) or bool(series_id and series_id in (entry.get("series") or []))


def disowned(user, title: str, series_id=None) -> bool:
    if not enabled():
        return False
    return any(_match(k, v, title, series_id) for k, v in entries(user).items())


def filter_rows(user, rows: list[dict]) -> list[dict]:
    """The sync's rows without the ones they said are not theirs."""
    if not enabled() or not rows:
        return rows
    es = entries(user)
    if not es:
        return rows
    kept = [r for r in rows if not any(_match(k, v, r.get("title"), r.get("series_id")) for k, v in es.items())]
    if len(kept) != len(rows):
        logger.info("CALENDAR_NOT_THEIRS_SKIPPED user=%s rows=%d", getattr(user, "id", None), len(rows) - len(kept))
    return kept


def mark(user_id: int, theirs: bool, their_words: str, *, event_id=None, title=None) -> dict:
    from models import Event, User, active, get_session
    from sqlalchemy.orm.attributes import flag_modified
    words = " ".join(str(their_words or "").split())[:200]
    if len(words) < 2:
        return {"ok": False, "error": "their_words is what they said, verbatim and short"}
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return {"ok": False, "error": "user not found"}
        if event_id:
            ev = session.query(Event).filter(Event.id == int(event_id), Event.user_id == user_id).first()
            if ev is None:
                return {"ok": False, "error": f"no calendar entry with id {event_id}"}
            title = title or ev.title or ev.raw_text
        key = norm(title)
        if not key:
            return {"ok": False, "error": "give the entry's id (from UPCOMING EVENTS) or its title"}
        feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        st = dict(feats.get(KEY) or {})
        if theirs:
            was = st.pop(key, None)
            feats[KEY] = st
            user.features_introduced = feats
            flag_modified(user, "features_introduced")
            session.commit()
            logger.info("CALENDAR_NOT_THEIRS_LIFTED user=%s title=%r was=%s", user_id, key, bool(was))
            return {"ok": True, "theirs": True, "title": key, "hidden": 0}
        # Every active entry with that title, and every entry in the same repeating series.
        rows = [e for e in active(session, Event, user_id=user_id).all()
                if e.source in ("gcal", "bcourses", "canvas") and norm(e.title or e.raw_text) == key]
        series = sorted({e.series_id for e in rows if e.series_id})
        if series:
            rows += [e for e in active(session, Event, user_id=user_id).filter(Event.series_id.in_(series)).all()
                     if e not in rows]
        for e in rows:
            e.deleted_at = now
        st[key] = {"title": title, "series": series, "words": words, "at": now.isoformat()}
        feats[KEY] = st
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
        logger.info("CALENDAR_NOT_THEIRS user=%s title=%r hidden=%d series=%d words=%r", user_id, key, len(rows),
                    len(series), words[:80])
        return {"ok": True, "theirs": False, "title": title, "hidden": len(rows)}
    finally:
        session.close()


MARK_TOOL = {
    "name": "mark_calendar_entry",
    "description": (
        "Record that an entry on their calendar is NOT theirs, or is theirs after all, in their words. Use it the "
        "moment they say so: \"i don't take calc\", \"that's my roommate's\", \"i dropped that class\", \"that's an "
        "old one\" → theirs=false. From then on every entry with that title, and the rest of its repeating series, "
        "is gone from everything you see, and the sync keeps it out. Their real calendar is NOT changed: do not "
        "offer to delete it from their calendar unless they ask for that. \"no wait calc is mine\" → theirs=true."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "event_id": {"type": "integer", "description": "the [id N] of the entry, from UPCOMING EVENTS / TODAY'S EVENTS"},
            "title": {"type": "string", "description": "the entry's title, when there is no id"},
            "theirs": {"type": "boolean", "description": "false: not theirs. true: it is theirs after all."},
            "their_words": {"type": "string", "description": "what they said, verbatim and short"},
        },
        "required": ["theirs", "their_words"],
    },
}


def handle_mark(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not available"
    ti = tool_input or {}
    r = mark(user_id, ti.get("theirs") is True, ti.get("their_words"), event_id=ti.get("event_id"), title=ti.get("title"))
    if not r.get("ok"):
        return f"error: {r.get('error')}"
    if r["theirs"]:
        return f"ok: \"{r['title']}\" is theirs again; it comes back at the next calendar sync."
    return (f"ok: \"{r['title']}\" is not theirs: {r['hidden']} entr{'y' if r['hidden'] == 1 else 'ies'} hidden from "
            "everything you see, and the sync keeps it out. Their real calendar is unchanged; say that only if it "
            "matters to them.")


def tools() -> list[dict]:
    return [MARK_TOOL] if enabled() else []


def context_block(user) -> str | None:
    if not enabled():
        return None
    es = entries(user)
    if not es:
        return None
    lines = ["## ON THEIR CALENDAR BUT NOT THEIRS (their words; hidden from what you see, their calendar untouched)"]
    for v in es.values():
        lines.append(f"- {v.get('title')}: \"{v.get('words')}\"")
    lines.append("Never raise these. If they say one is theirs after all, mark_calendar_entry with theirs=true.")
    return "\n".join(lines)


ASK_FIRST = ("An entry they have never mentioned is what their calendar shows, not something you know they do. The "
             "first time you bring one up, say it that way (\"your calendar has calc at 10, still a thing?\"), not as "
             "a fact about them (\"how'd calc go?\"). If they say it isn't theirs, mark_calendar_entry.")
