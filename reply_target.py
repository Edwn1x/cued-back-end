"""Which text they were answering, when they long-pressed one and replied to it.

iMessage lets someone answer one bubble out of several. The sidecar used to drop which one, so "this one" on the third
of five bubbles reached the coach as "this one". Now the id of that text comes along (messages.reply_to_sid) and the
coach's view of the conversation says what they were answering:

    Sam [m812] (replying to your "Chicken bowl or the salmon?"): the first

It is written next to who said it, never into what they said: their words stay exactly their words, so nothing that
reads those (STOP, a poll pick, a set report) can be set off by a text of ours they happened to quote."""
from __future__ import annotations

import logging

logger = logging.getLogger("cued.reply_target")

QUOTE_CHARS = 160


def notes(session, user_id: int, msgs: list) -> dict[int, str]:
    """{message id: ' (replying to your "…")'} for the texts among `msgs` that answered a particular one. A reply to
    the text right before it says nothing new and gets no note. Never raises."""
    from models import Message
    want = {m.id: m.reply_to_sid for m in msgs if m.direction == "in" and getattr(m, "reply_to_sid", None)}
    if not want:
        return {}
    try:
        rows = (session.query(Message.provider_sid, Message.id, Message.direction, Message.body)
                .filter(Message.user_id == user_id, Message.provider_sid.in_(set(want.values()))).all())
    except Exception as e:  # noqa: BLE001 — a missing note never costs the turn
        logger.warning("REPLY_TARGET_FAILED user=%s err=%s", user_id, e)
        return {}
    target = {sid: (mid, direction, body) for sid, mid, direction, body in rows}
    before = {m.id: (msgs[i - 1].id if i else None) for i, m in enumerate(msgs)}
    out = {}
    for mid, sid in want.items():
        hit = target.get(sid)
        if hit is None or hit[0] == before.get(mid):
            continue
        quote = " ".join((hit[2] or "").split())
        if len(quote) > QUOTE_CHARS:
            quote = quote[:QUOTE_CHARS].rstrip() + "…"
        out[mid] = f' (replying to {"your" if hit[1] == "out" else "their own"} "{quote}")'
    return out
