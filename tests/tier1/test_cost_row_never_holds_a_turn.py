"""A cost row never holds a turn.

Production, 2026-12-17 (user 110): "my scale is broken. I wonder if I should continue using it" went nine minutes
without a reply. `remember` had her row locked (SELECT … FOR UPDATE); the memory step under that lock asked a model
which fact the new one replaces; that call's cost row, written on a second connection, points at her row and waited
on the lock. One thread waiting on itself: Postgres cannot see it, and nothing ended it until the insert was cancelled
by hand. Since June that step had never once recorded a cost row.

Two things hold now:
  - cost_tracking.record_usage gives a cost row up after COST_ROW_LOCK_TIMEOUT, whoever holds the person's row
  - the memory writers lock the row FOR NO KEY UPDATE, so the cost row is written while they hold it
"""
from __future__ import annotations

import time


def _usage():
    from tests._fake_anthropic import _Usage
    return _Usage(input_tokens=178, output_tokens=4)


def _cost_rows(db, user_id, site):
    from models import TokenUsage
    db.expire_all()
    return db.query(TokenUsage).filter(TokenUsage.user_id == user_id, TokenUsage.site == site).count()


def test_a_cost_row_gives_up_when_the_person_row_is_locked(db, monkeypatch):
    """Any path that locks the person's row outright (there are thirty-odd) and then spends tokens: the cost row is
    given up after the timeout and the caller gets control back. Before, this call never returned."""
    import cost_tracking
    from models import User, get_session
    from tests.factories import make_user
    monkeypatch.setattr(cost_tracking, "COST_ROW_LOCK_TIMEOUT", "300ms")
    user = make_user(db)
    holder = get_session()
    try:
        holder.query(User).filter(User.id == user.id).with_for_update().one()
        t0 = time.monotonic()
        cost_tracking.record_usage(user.id, "test.locked", "claude-haiku-4-5-20251001", _usage())      # must not raise
        assert time.monotonic() - t0 < 5, "the cost row waited on the lock"
    finally:
        holder.rollback()
        holder.close()
    assert _cost_rows(db, user.id, "test.locked") == 0
    cost_tracking.record_usage(user.id, "test.locked", "claude-haiku-4-5-20251001", _usage())
    assert _cost_rows(db, user.id, "test.locked") == 1, "with the lock gone the row is written as before"


def test_remember_that_asks_the_model_finishes_and_its_cost_is_recorded(db, anthropic_stub):
    """The path that hung: an update whose words match no stored fact, so the model is asked which one it replaces
    while the person's row is locked."""
    import cost_tracking
    from agent_tools import handle_remember
    from tests.factories import make_user
    user = make_user(db)
    anthropic_stub.reply_with(lambda kw: "none")
    assert handle_remember(user.id, {"action": "add", "category": "identity",
                                     "text": "Weighs in on a bathroom scale every morning"}).startswith("ok")
    t0 = time.monotonic()
    out = handle_remember(user.id, {"action": "update", "category": "identity",
                                    "text": "Her scale is broken and the readings jump around",
                                    "replaces_text": "zzz qqq"})
    took = time.monotonic() - t0
    assert out.startswith("ok"), out
    assert took < float(cost_tracking.COST_ROW_LOCK_TIMEOUT.rstrip("s")) - 0.5, f"waited {took:.1f}s on its own lock"
    assert _cost_rows(db, user.id, "memory.semantic_update") == 1, "the model call under the lock has its cost row"


def test_two_memory_writers_still_take_turns(db):
    """FOR NO KEY UPDATE is still a lock between writers: a second one waits for the first."""
    from sqlalchemy import text
    from models import User, get_session
    from tests.factories import make_user
    user = make_user(db)
    first, second = get_session(), get_session()
    try:
        first.query(User).filter(User.id == user.id).with_for_update(key_share=True).one()
        second.execute(text("SET LOCAL lock_timeout = '300ms'"))
        try:
            second.query(User).filter(User.id == user.id).with_for_update(key_share=True).one()
            waited = False
        except Exception as e:  # noqa: BLE001
            waited = "lock" in str(e).lower()
        assert waited, "a second writer got the row while the first held it"
    finally:
        second.rollback(); second.close()
        first.rollback(); first.close()
