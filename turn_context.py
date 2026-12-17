"""What the coach saw on a turn, kept for a short while (TURN_CONTEXT_SAVE_ENABLED).

The release check replays real moments (scripts/freeze_moment.py, tests/tier2/test_release_moments.py). Rebuilding a
moment from today's rows is not what the coach saw then: the person's row has moved on (first replay, 2026-12-16: a
workout logged in that very turn was already "done today" in the rebuilt context). So each reply turn saves the
context block exactly as it went to the model, compressed, and the freeze tool reads it back.

  save(user_id, context, incoming, message_id=None)   one row per reply turn; never raises, never slows a reply much
  prune()                                             rows older than TURN_CONTEXT_KEEP_DAYS go (run from save)
  text(row)                                           the context of a saved row

It holds nothing the database does not already hold about the person, it is deleted with their account (cascade),
and it is not read by anything that talks to them.
"""
from __future__ import annotations

import logging
import zlib
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

PRUNE_EVERY = 50          # inserts between prunes


def enabled() -> bool:
    return bool(getattr(config, "TURN_CONTEXT_SAVE_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def pack(context: str) -> bytes:
    return zlib.compress((context or "").encode("utf-8"), 6)


def text(row) -> str:
    try:
        return zlib.decompress(bytes(row.context)).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


def prune(session, now: datetime | None = None) -> int:
    from models import TurnContext
    keep = int(getattr(config, "TURN_CONTEXT_KEEP_DAYS", 14))
    n = (session.query(TurnContext).filter(TurnContext.created_at < (now or _utcnow()) - timedelta(days=keep))
         .delete(synchronize_session=False))
    session.commit()
    return n


def save(user_id: int, context: str, incoming: str, *, message_id=None, kind: str = "reply") -> int | None:
    """The saved row's id, or None (switched off, nothing to save, or any failure)."""
    if not enabled() or not context:
        return None
    try:
        from models import TurnContext, get_session
        session = get_session()
        try:
            row = TurnContext(user_id=user_id, kind=kind, message_id=(str(message_id)[:120] if message_id else None),
                              incoming=(incoming or "")[:4000], chars=len(context), context=pack(context))
            session.add(row)
            session.commit()
            rid = row.id
            if rid % PRUNE_EVERY == 0:
                n = prune(session)
                if n:
                    logger.info("TURN_CONTEXT_PRUNED rows=%s", n)
            return rid
        finally:
            session.close()
    except Exception as e:  # noqa: BLE001 — a record of the turn must never cost the turn
        logger.warning("TURN_CONTEXT_SAVE_FAILED user=%s err=%s", user_id, e)
        return None
