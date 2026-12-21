"""own_texts — what the coach can do to its OWN bubbles: put one right after it went out, and send one with an effect.

edit_my_text. A slip used to cost them a second text ("Correction: tomorrow is push, not legs"), with the wrong one
still sitting above it. iMessage lets the sender change a text for 15 minutes, so the wrong words themselves can go.
The coach names the words to change and what they should say (find → replace), never the whole text again: the smallest
change, and nothing it didn't mean to touch. Code finds the text, holds the time limit, and keeps the first wording on
the row (messages.edited_from), so a thread can always be read back as it was sent.

send_with_effect. Confetti as the words land, for the few moments that deserve it. The coach says what they did; code
holds one thing, the gap between effects (EFFECT_GAP_DAYS), because the value is in how rarely it happens. An effect
Photon refuses goes out as a plain text (the sidecar), so it can never cost them the words.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.own_texts")

EFFECTS = ("confetti", "fireworks", "balloons", "sparkles", "lasers", "heart", "spotlight", "slam")
# Rows whose body only describes what went out (a picture, a card, a poll): there are no words there to change.
_NOT_WORDS = ("stat_card", "chart", "poll", "water", "reaction", "workout_card", "calendar_file", "profile")

EDIT_MY_TEXT_TOOL = {
    "name": "edit_my_text",
    "description": (
        "Change words in a text YOU sent in the last few minutes, in place, so the wrong version is gone from the "
        "thread. For a slip of fact: a wrong day, number, name or time. `find` is the exact words to change, copied "
        "from that text; `replace` is what they should say. Change as little as possible. If what was wrong is also "
        "on file (a log, a reminder, an event), fix that with its own tool as well: this changes the words only. The "
        "edit doesn't alert them, so your reply says in a few words what changed. An error means the text still reads "
        "the old way: correct it in words."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "find": {"type": "string", "description": "the words to change, exactly as they stand in your text, e.g. 'tomorrow is legs'"},
            "replace": {"type": "string", "description": "what those words should say, e.g. 'tomorrow is push'"},
        },
        "required": ["find", "replace"],
    },
}

SEND_WITH_EFFECT_TOOL = {
    "name": "send_with_effect",
    "description": (
        "Send THIS turn's text with a full-screen iMessage effect. Only for a real moment of theirs: a PR that is on "
        "file, a goal reached, a birthday, something hard finally behind them. Not for a finished workout, a logged "
        "meal, a streak of a few days, or to cheer someone up. Rare by design: the result says when it is too soon "
        "since the last one, and then the words go plain. Call it, then write the text, with the moment in its first line."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "effect": {"type": "string", "enum": list(EFFECTS),
                       "description": "confetti or fireworks for a win, balloons for a birthday, slam for one short heavy line"},
            "for_what": {"type": "string", "description": "what they did, in a few words, e.g. 'first 185 bench'"},
        },
        "required": ["effect", "for_what"],
    },
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def tools(channel: str) -> list[dict]:
    if channel != "imessage":
        return []
    return ([EDIT_MY_TEXT_TOOL] if config.TEXT_EDIT_ENABLED else []) + \
           ([SEND_WITH_EFFECT_TOOL] if config.TEXT_EFFECTS_ENABLED else [])


# ── edit_my_text ─────────────────────────────────────────────────────────────

def _pattern(find: str):
    """The words, whatever the spacing, capitals or quote marks: the coach copies from memory of the thread."""
    words = [re.sub(r"['’‘]", "['’‘]", re.sub(r'["“”]', '["“”]', re.escape(w))) for w in find.split()]
    return re.compile(r"\s+".join(words), re.I) if words else None


def _has_words(m) -> bool:
    return not (m.body or "").startswith("[") and not (m.message_type or "").startswith(_NOT_WORDS)


def handle_edit_my_text(user_id: int, tool_input: dict, *, message_id=None) -> str:
    import sms
    from models import get_session, Message, User
    find, replace = str(tool_input.get("find") or "").strip(), str(tool_input.get("replace") or "").strip()
    pat = _pattern(find)
    if not pat or not replace:
        return "error: give the words to change (`find`) and what they should say (`replace`)"
    if sms._resolve_channel(user_id) != "imessage":
        return "error: their thread can't do edits: correct it in words"
    now = _utcnow()
    session = get_session()
    try:
        rows = (session.query(Message)
                .filter(Message.user_id == user_id, Message.direction == "out", Message.channel == "imessage",
                        Message.provider_sid.isnot(None), Message.created_at >= now - timedelta(hours=24))
                .order_by(Message.id.desc()).limit(30).all())
        row = next((m for m in rows if _has_words(m) and pat.search(m.body or "")), None)
        if row is None:
            return "error: none of your recent texts says that: copy the words exactly as they stand, or correct it in words"
        if row.created_at < now - timedelta(minutes=config.TEXT_EDIT_WINDOW_MIN):
            return "error: that text is too old to change (iMessage allows 15 minutes): correct it in words"
        if len(pat.findall(row.body)) > 1:
            return "error: those words are in that text more than once: give a few more of the words around them"
        old = row.body
        from plain_voice import for_user_id
        from agent_tools import has_leaked_tool_xml
        new = for_user_id(user_id, pat.sub(lambda _m: replace, old, count=1))
        if new == old:
            return "ok: it already says that, nothing to change"
        if has_leaked_tool_xml(new):
            return "error: `replace` has to be plain words"
        try:
            sms._edit_imessage(session.get(User, user_id).phone, row.provider_sid, new)
        except Exception as e:  # noqa: BLE001
            logger.warning("TEXT_EDIT_FAILED user=%s msg=%s err=%s", user_id, row.id, e)
            return "error: it didn't go through, so the text still reads the old way: correct it in words"
        row.edited_from = row.edited_from or old       # the first wording, however often it is edited
        row.body = new
        session.commit()
        logger.info("TEXT_EDITED user=%s msg=%s find=%r replace=%r", user_id, row.id, find[:80], replace[:80])
        return (f"ok: that text now reads: \"{new[:400]}\". Their phone doesn't alert them to an edit, so say in a few "
                "words what changed, without repeating the text.")
    finally:
        session.close()


# ── send_with_effect ─────────────────────────────────────────────────────────

def handle_send_with_effect(user_id: int, tool_input: dict, *, message_id=None) -> str:
    import sms
    from agent_tools import _TURN_STATE
    from models import get_session, Message
    effect = str(tool_input.get("effect") or "").strip().lower()
    what = " ".join(str(tool_input.get("for_what") or "").split())
    if effect not in EFFECTS:
        return f"error: effect must be one of {', '.join(EFFECTS)}"
    if not what:
        return "error: say what they did (`for_what`): with nothing to name, it isn't a moment for this"
    if sms._resolve_channel(user_id) != "imessage":
        return "error: their thread can't show effects: write the text as usual"
    session = get_session()
    try:
        last = (session.query(Message.created_at)
                .filter(Message.user_id == user_id, Message.direction == "out", Message.effect.isnot(None),
                        Message.created_at >= _utcnow() - timedelta(days=config.EFFECT_GAP_DAYS))
                .order_by(Message.id.desc()).first())
    finally:
        session.close()
    if last:
        return ("error: they had one not long ago, and it only works because it is rare. Write the text as usual, and "
                "don't mention an effect")
    _TURN_STATE.setdefault(user_id, {"reacted": False, "reply_to": None})["effect"] = effect
    logger.info("TEXT_EFFECT_SET user=%s effect=%s for=%r", user_id, effect, what[:80])
    return f"ok: your text goes out with {effect}. Now write it, with '{what[:80]}' in the first line, and don't mention the effect."
