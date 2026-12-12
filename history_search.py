"""
Look back through the whole thread (SEARCH_HISTORY_TOOL_ENABLED).

The coach sees the last 50 texts, a summary of what came before, and what it chose to remember. Anything else that
was said is gone to it: "what was that protein bar you told me about", "what did I say my bench was in October",
"the place we talked about for cheap groceries". A person who has texted with someone for months expects them to
be able to scroll up.

search_history(query) finds dated lines from both sides of this person's own thread, newest first. It reads only
their thread, returns short snippets, and when nothing matches it says so, so the coach says it cannot find it
instead of inventing what was said.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from models import Message, User, get_session

logger = logging.getLogger("cued.history_search")

DEFAULT_DAYS, MAX_DAYS = 90, 730
MAX_RESULTS = 8
SNIPPET = 220
# Rows that are not something either of them said.
_NOISE_TYPES = ("water_reminder", "reaction", "workout_card", "connect_link", "invite_link", "poll")
_STOP = frozenset(
    "the a an and or but of to in on at for with from about that this what when where which who how did do does was "
    "were is are you your u ur me my i we it its be been said say told tell talked talk mentioned thing stuff one "
    "last week month ago earlier before again remember".split())


def enabled() -> bool:
    return bool(getattr(config, "SEARCH_HISTORY_TOOL_ENABLED", False))


SEARCH_HISTORY_TOOL = {
    "name": "search_history",
    "description": (
        "Look back through everything the two of you have texted, beyond the RECENT CONVERSATION you can see. Use it "
        "when they point at something from before that is not in front of you or in what you remember: 'that bar "
        "you recommended', 'what did I say my bench was', 'the grocery place we talked about', 'when did I tell you "
        "about my knee'. Give the one to four most distinctive words (the thing itself: 'protein bar', 'bench PR', "
        "'trader joes'), not a sentence. Results are dated lines from both sides, newest first. If nothing comes "
        "back, tell them you can't find it and ask; never make up what was said. Not for meals or workouts they "
        "logged (those have their own tools) or for facts you already remember."),
    "input_schema": {"type": "object", "properties": {
        "query": {"type": "string", "description": "one to four distinctive words"},
        "days": {"type": "integer", "description": f"how far back to look (default {DEFAULT_DAYS})"},
        "said_by": {"type": "string", "enum": ["either", "them", "coach"], "description": "whose texts to search (default either)"}},
        "required": ["query"]},
}


def tools() -> list[dict]:
    return [SEARCH_HISTORY_TOOL] if enabled() else []


def words(query: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9']+", (query or "").lower()):
        w = w.strip("'")
        if len(w) >= 3 and w not in _STOP and w not in out:
            out.append(w)
    return out[:6]


def _snippet(body: str, terms: list[str]) -> str:
    text = " ".join((body or "").split())
    if len(text) <= SNIPPET:
        return text
    low = text.lower()
    at = min((low.find(t) for t in terms if t in low), default=0)
    start = max(0, at - SNIPPET // 3)
    cut = text[start:start + SNIPPET]
    return ("…" if start else "") + cut + ("…" if start + SNIPPET < len(text) else "")


def search(user_id: int, query: str, *, days: int = DEFAULT_DAYS, said_by: str = "either",
           now: datetime | None = None) -> dict:
    """{"terms", "results": [{"at", "who", "text"}], "searched_days"} or {"error"}."""
    terms = words(query)
    if not terms:
        return {"error": "give one to four distinctive words to look for (the thing itself, not 'what did we say')"}
    try:
        days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    except (TypeError, ValueError):
        days = DEFAULT_DAYS
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return {"error": "user not found"}
        try:
            tz = ZoneInfo(user.user_timezone or "America/Los_Angeles")
        except Exception:  # noqa: BLE001
            tz = ZoneInfo("America/Los_Angeles")
        from sqlalchemy import or_
        q = (session.query(Message)
             .filter(Message.user_id == user_id, Message.created_at >= now - timedelta(days=days),
                     or_(Message.message_type.is_(None), Message.message_type.notin_(_NOISE_TYPES)),
                     or_(*[Message.body.ilike(f"%{t}%") for t in terms])))
        if said_by == "them":
            q = q.filter(Message.direction == "in")
        elif said_by == "coach":
            q = q.filter(Message.direction == "out")
        rows = q.order_by(Message.id.desc()).limit(400).all()
        scored = []
        for m in rows:
            low = (m.body or "").lower()
            hit = sum(1 for t in terms if t in low)
            scored.append((hit, m.id, m))
        # every word beats some of them; among equals, newest first
        scored.sort(key=lambda x: (-x[0], -x[1]))
        name = (user.name or "They").split()[0]
        results = []
        for hit, _id, m in scored[:MAX_RESULTS]:
            local = m.created_at.replace(tzinfo=timezone.utc).astimezone(tz)
            results.append({"at": local.strftime("%a %b %-d, %-I:%M %p").replace("AM", "am").replace("PM", "pm"),
                            "who": name if m.direction == "in" else "You (coach)",
                            "text": _snippet(m.body, terms), "matched": hit})
        logger.info("HISTORY_SEARCH user=%s terms=%s days=%s hits=%s", user_id, terms, days, len(results))
        return {"terms": terms, "results": results, "searched_days": days}
    finally:
        session.close()


def handle_search_history(user_id: int, tool_input: dict, **_kw) -> str:
    if not enabled():
        return "error: not switched on"
    ti = tool_input or {}
    r = search(user_id, ti.get("query"), days=ti.get("days") or DEFAULT_DAYS, said_by=(ti.get("said_by") or "either"))
    if "error" in r:
        return f"error: {r['error']}"
    if not r["results"]:
        return (f"nothing in the last {r['searched_days']} days mentions {' / '.join(r['terms'])}. Tell them you can't "
                "find it and ask them to remind you; do not guess what was said. (You can try other words, or more days.)")
    lines = [f"- {x['at']} · {x['who']}: {x['text']}" for x in r["results"]]
    return (f"found {len(lines)} (newest and best matches first). These are things that were actually said; answer "
            "from them, and if they don't settle it, say so:\n" + "\n".join(lines))
