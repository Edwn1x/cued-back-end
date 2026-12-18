"""What the coach saw on a turn is saved for replays (turn_context.py), and never costs the turn."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import config
from tests.factories import make_user


def _rows(db, uid):
    from models import TurnContext
    db.expire_all()
    return db.query(TurnContext).filter(TurnContext.user_id == uid).order_by(TurnContext.id).all()


def test_saved_compressed_and_read_back(db, monkeypatch):
    import turn_context
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    u = make_user(db)
    ctx = "## TODAY'S TOTALS\ncalories: 1,040 | protein: 77g\n" * 200
    assert turn_context.save(u.id, ctx, "1 pack gummies", message_id="SM123")
    row = _rows(db, u.id)[0]
    assert turn_context.text(row) == ctx and row.chars == len(ctx) and len(bytes(row.context)) < len(ctx) / 5
    assert row.incoming == "1 pack gummies" and row.message_id == "SM123" and row.kind == "reply"


def test_switched_off_nothing_is_saved(db, monkeypatch):
    import turn_context
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", False)
    u = make_user(db)
    assert turn_context.save(u.id, "context", "hi") is None and _rows(db, u.id) == []


def test_old_rows_are_pruned(db, monkeypatch):
    import turn_context
    from models import TurnContext
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    monkeypatch.setattr(config, "TURN_CONTEXT_KEEP_DAYS", 14)
    u = make_user(db)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for days in (20, 15, 13, 1):
        db.add(TurnContext(user_id=u.id, context=turn_context.pack("x"), created_at=now - timedelta(days=days)))
    db.commit()
    assert turn_context.prune(db) == 2 and len(_rows(db, u.id)) == 2


def test_a_failed_save_never_raises(monkeypatch):
    import models
    import turn_context
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)

    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(models, "get_session", boom)
    assert turn_context.save(1, "context", "hi") is None


def test_a_reply_turn_saves_what_the_coach_saw(db, anthropic_stub, monkeypatch):
    import turn_context
    from agent_loop import run_agent_loop
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    u = make_user(db)
    anthropic_stub.reply_with(lambda kw: "noted")
    run_agent_loop(u, "had 2 eggs", "freeform")
    rows = _rows(db, u.id)
    assert len(rows) == 1 and rows[0].incoming == "had 2 eggs"
    assert "## " in turn_context.text(rows[0])


# ── what the coach DID on the turn, beside what it saw (2026-12-17) ──────────

def test_what_the_coach_did_is_added_when_the_turn_is_over(db, monkeypatch):
    import turn_context
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    u = make_user(db)
    rid = turn_context.save(u.id, "context", "2 eggs and toast")
    assert turn_context.actions(_rows(db, u.id)[0]) is None, "nothing until the turn finishes"
    calls = [[{"name": "log_meal", "input": {"description": "2 eggs and toast", "calories": 320, "protein_g": 18}}], []]
    assert turn_context.finish(rid, calls, "logged, 320 cal", model="claude-opus-5-5", effort="medium") is True
    did = turn_context.actions(_rows(db, u.id)[0])
    assert did["calls"] == calls and did["reply"] == "logged, 320 cal" and did["effort"] == "medium"


def test_finishing_a_turn_that_was_never_saved_is_harmless(db, monkeypatch):
    import turn_context
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    assert turn_context.finish(None, [[]], "hi") is False
    assert turn_context.finish(987654, [[]], "hi") is False


def test_the_loop_keeps_each_calls_tool_names_and_inputs(db, monkeypatch, anthropic_stub):
    from agent_loop import run_agent_loop
    from agent_tools import peek_turn_state
    from tests._fake_anthropic import ToolUse
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    monkeypatch.setattr(config, "REFERRALS_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    n = {"i": 0}

    def reply(kw):
        if kw.get("max_tokens") == 0:
            return None
        n["i"] += 1
        return ToolUse("get_referral_code", {}, id="tu1") if n["i"] == 1 else "here it is"
    anthropic_stub.reply_with(reply)
    run_agent_loop(u, "whats my code", "freeform")
    st = peek_turn_state(u.id)
    assert st["trace"] == [[{"name": "get_referral_code", "input": {}}], []]
    assert st["turn_context_id"] == _rows(db, u.id)[0].id
