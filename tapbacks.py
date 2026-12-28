"""Their tapbacks: a 👍 on one of our texts is something they said.

Until 2026-12-21 a tapback was logged and dropped unless it was on a workout set or a setup step. In the three days
before, four came in and the coach saw none of them, one of them a 👍 on a text about moving a meal. "Want me to
move it?" could be answered with one tap, and the tap went nowhere.

  record   every tapback is kept on the text it was put on (messages.tapback), so the coach's view of the thread shows
           it: "Coach [they reacted 👍]: …". It is not a message of theirs, so nothing that counts texts changes.
  answers  some tapbacks are an answer: one on the question still standing, or a ❓ / 👎 on anything (they did not
           follow, or it is wrong). Those become a turn, the way a poll pick does. The rest wait: a ❤️ on a fact
           needs no reply.
  picks    a ❤️ or 👍 on one of the story-card pictures makes that style theirs (workouts/share_send.py).

A tap on an older question than the last one asked is only recorded. Otherwise it could pass for a yes to the newer one,
and a yes is what some actions wait for (agent_tools.reads_as)."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import config

logger = logging.getLogger("cued.tapbacks")

QUOTE_CHARS = 160
NEEDS_A_REPLY = ("❓", "👎")
BODY_RE = re.compile(r'^\[reacted (?P<emoji>\S+) to your text "')

NOTE = ("[a tapback instead of words, so it is their whole reply. On a question, 👍 or ❤️ almost always means yes and 👎 "
        "no; ❓ means they didn't follow, 👎 on a statement that something in it is wrong. Do what it answers, then say so "
        "in a line. If it settles nothing and nothing needs saying, reply exactly [silent]]")


def _asks(body: str) -> bool:
    return "?" in re.sub(r"https?://\S+", "", body or "")


def _same(emoji: str) -> str:
    return (emoji or "").replace("\ufe0f", "")


def record(session, user_id: int, target_id: str, emoji: str) -> str | None:
    """Keep the tapback on the text it is on. Returns the inbound text to run a turn with when it answers something,
    else None. Never raises."""
    if not config.TAPBACKS_ENABLED or not target_id or not emoji:
        return None
    from models import Message
    try:
        row = (session.query(Message).filter(Message.user_id == user_id, Message.provider_sid == target_id,
                                             Message.direction == "out").order_by(Message.id).first())
        if row is None:
            logger.info("TAPBACK_TARGET_UNKNOWN user=%s", user_id)
            return None
        row.tapback, row.tapback_at = emoji[:16], datetime.now(timezone.utc).replace(tzinfo=None)
        session.commit()
        if row.message_type == "share_card":
            # A heart on one of the story-card pictures is their pick of style (workouts/share_send.py).
            from workouts.share_send import pick_from_tapback
            pick_from_tapback(user_id, row.body, row.message_type, emoji)
        later = session.query(Message.direction, Message.body).filter(
            Message.user_id == user_id, Message.id > row.id, Message.message_type != "reaction").all()
        body = row.body or ""
    except Exception as e:  # noqa: BLE001 — a tapback never breaks the webhook
        session.rollback()
        logger.warning("TAPBACK_RECORD_FAILED user=%s err=%s", user_id, e)
        return None
    if any(d == "in" for d, _b in later):
        return None                                                   # they have texted since: the thread moved on
    asked = _asks(body) and not any(d == "out" and _asks(b) for d, b in later)
    if not asked and _same(emoji) not in NEEDS_A_REPLY:
        return None
    quote = " ".join(body.replace('"', "'").split())
    if len(quote) > QUOTE_CHARS:
        quote = "…" + quote[-QUOTE_CHARS:].lstrip()                   # a question sits at the end of a text
    return f'[reacted {emoji} to your text "{quote}"]'


def emoji_in(text: str) -> str | None:
    """'👍' when this inbound text is a tapback (record), else None."""
    m = BODY_RE.match((text or "").strip())
    return m.group("emoji") if m else None


def note(text: str) -> str | None:
    """What a tapback means, for the turn that has one in it."""
    return NOTE if any(emoji_in(line) for line in (text or "").splitlines()) else None


def is_event_id(provider_sid: str | None) -> bool:
    """The id of a tap (a tapback or a poll vote), which is not a message anything can be replied to or read."""
    return any(k in (provider_sid or "") for k in (":reaction:", ":selected:"))
