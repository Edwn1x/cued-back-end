"""Facts, not orders, batch 1 (PLAIN_FACTS_ENABLED): five places say the fact and no longer carry an order."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(params=[False, True], ids=["orders", "facts"])
def facts(request, monkeypatch):
    monkeypatch.setattr(config, "PLAIN_FACTS_ENABLED", request.param, raising=False)
    return request.param


def test_a_past_event(db, facts):
    from agent_loop import build_loop_context
    from models import Event
    import time_machine
    from zoneinfo import ZoneInfo
    # A fixed afternoon: "three hours ago" has to be today (written at 12:29am, when it was yesterday).
    with time_machine.travel(datetime(2026, 12, 16, 15, 0, tzinfo=ZoneInfo("America/Los_Angeles")), tick=True):
        u = make_user(db)
        db.add(Event(user_id=u.id, source="gcal", event_type="scheduled", title="Psych exam", raw_text="Psych exam",
                     occurred_at=_now() - timedelta(hours=3), ends_at=_now() - timedelta(hours=1), external_id="primary:p"))
        db.commit()
        ctx = build_loop_context(u, db)
    assert ("already over" in ctx) is facts
    assert ("never treat as upcoming" in ctx) is (not facts)


def test_the_watch_connection(db, facts, monkeypatch):
    import connect_offers
    monkeypatch.setattr(config, "GOOGLE_HEALTH_ENABLED", True)
    monkeypatch.setattr(config, "GOOGLE_HEALTH_OFFER_ENABLED", False)
    block = connect_offers.integrations_block(make_user(db), None, None)
    assert "not live yet" in block.lower()
    assert ("no date is known" in block) is facts
    assert ("Never offer or send the fitbit" in block) is (not facts)


def test_the_profile_page(db, facts, monkeypatch):
    from agent_loop import build_loop_context
    monkeypatch.setattr(config, "PROFILE_CARD_ENABLED", True, raising=False)
    ctx = build_loop_context(make_user(db), db)
    assert "send_profile_link" in ctx
    assert ("opens right inside this thread" in ctx) is facts
    assert ("never paste a link yourself" in ctx) is (not facts)


def test_a_default_card(facts):
    from agent_tools import _defaults_instruction
    line = _defaults_instruction("pull")
    assert ("the app's default exercises, not theirs" in line) is facts
    assert ("Send ONE short line" in line) is (not facts)
    assert "NEVER ask what they run" in _defaults_instruction("pull", beginner=True)      # the beginner line is unchanged


def test_the_wearable_block_source_keeps_both_wordings():
    src = open(__import__("integrations.google_health_sync", fromlist=["x"]).__file__).read()
    assert "estimates, not a medical reading" in src and "Context to act on, never a readout" in src
