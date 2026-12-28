"""
The coach's computer runs on Sonnet 5.6 (config.COMPUTER_MODEL), and a job's cost is filed under the model it ran on.

What happened: founder, 2026-12-26: "test the computer on 5.6 and if it quality is almost as good then we'll switch
everyone to 5.6 for comuputer". Three made-up jobs were run on both models that day (a printable schedule, a
restaurant's nutrition calculator, gyms with day-pass prices): Sonnet's results were as good or better, for $0.57
against $1.46.

The worker is stored on Anthropic's side and moves only when `scripts/computer_setup.py --update` is run, so
between a merge and that push a job still runs on the old worker. Its cost line must say so, not take the new
default's name and price.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace as NS

import config
from tests.factories import make_user


def _session(model=None):
    usage = NS(input_tokens=1_000_000, output_tokens=0, cache_read_input_tokens=0, cache_creation=None, list_cost=None)
    agent = NS(model=NS(id=model, speed=None), version=1) if model else None
    return NS(beta=NS(sessions=NS(retrieve=lambda session_id: NS(id=session_id, status="idle", usage=usage, agent=agent))))


def _cost_row(db, monkeypatch, client):
    import computer
    from models import TokenUsage
    monkeypatch.setattr(computer, "_client", lambda: client)
    user = make_user(db, name="Sam")
    state = {}
    computer._record_cost(user.id, "sesn_1", state)
    db.expire_all()
    rows = db.query(TokenUsage).filter(TokenUsage.user_id == user.id, TokenUsage.site == "computer.session").all()
    assert len(rows) == 1
    return rows[0], state


def test_the_worker_is_made_with_sonnet_5_6():
    import computer
    assert config.COMPUTER_MODEL == "claude-sonnet-5-6"
    assert computer.agent_spec()["model"] == "claude-sonnet-5-6"


def test_a_job_on_the_new_worker_is_priced_as_sonnet(db, monkeypatch):
    row, state = _cost_row(db, monkeypatch, _session("claude-sonnet-5-6"))
    assert row.model == "sonnet55"
    assert abs(row.cost_usd - config.MODEL_PRICING["sonnet55"]["input"]) < 1e-9 and state["cost_usd"] == round(row.cost_usd, 2)


def test_a_job_that_ran_on_the_old_worker_is_filed_under_it_and_says_the_push_is_owed(db, monkeypatch, caplog):
    """Merged, worker not yet pushed: the job ran on Opus 5.5 and is priced as Opus 5.5, twice Sonnet's price."""
    with caplog.at_level(logging.WARNING, logger="cued.computer"):
        row, _ = _cost_row(db, monkeypatch, _session("claude-opus-5-5"))
    assert row.model == "opus55"
    assert abs(row.cost_usd - config.MODEL_PRICING["opus55"]["input"]) < 1e-9
    assert row.cost_usd > config.MODEL_PRICING["sonnet55"]["input"]
    assert any("COMPUTER_WORKER_BEHIND" in r.getMessage() and "claude-opus-5-5" in r.getMessage() for r in caplog.records)


def test_a_session_that_does_not_name_its_model_falls_back_to_the_setting(db, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="cued.computer"):
        row, _ = _cost_row(db, monkeypatch, _session(None))
    assert row.model == "sonnet55"
    assert not any("COMPUTER_WORKER_BEHIND" in r.getMessage() for r in caplog.records)
