"""The check-in offers what setup is left, once they have finished it and gone quiet (SETUP_OFFER_IN_CHECKIN).

Founder, 2026-12-28: "a good time to send it is whether they finished set up and theyve got quiet, then you the ai can
follow up a casual suggestion/offer", of the card "say stuff like add this imessage extension and that itll help track
progress", and of code's own poll send giving way to it: "yeah".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


@pytest.fixture
def on(monkeypatch):
    for f in ("SETUP_OFFER_IN_CHECKIN_ENABLED", "CARD_SETUP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "FOCUS_HONOURED_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr("sms._resolve_channel", lambda uid: "imessage")
    import setup_sequence
    monkeypatch.setattr(setup_sequence, "menu_items", lambda session, user: ["Google calendar (I plan around your week)"])


def _new(db, *, done_hours=2.0, last_msg_min=45, **kw):
    from models import Message
    u = make_user(db, **dict(dict(onboarding_step=3, preferred_channel="imessage",
                                  onboarding_completed_at=_now() - timedelta(hours=done_hours)), **kw))
    db.add(Message(user_id=u.id, direction="in", body="ok sounds good", message_type="freeform",
                   created_at=_now() - timedelta(minutes=last_msg_min)))
    db.commit()
    return u


def _sig(db, u):
    import heartbeat
    from models import User
    db.expire_all()
    return heartbeat._setup_offer_signal(db.get(User, u.id), db)


def test_defaults():
    assert config.SETUP_OFFER_IN_CHECKIN_ENABLED is True and config.SETUP_MENU_SWEEP_ENABLED is False
    assert config.SETUP_OFFER_DAYS == 3


def test_finished_and_quiet_the_check_in_sees_what_is_left(db, on):
    block = _sig(db, _new(db))
    assert block.startswith("## SETUP THEY HAVEN'T DONE YET")
    assert "finished setup 2 hours ago" in block
    assert "iMessage extension" in block and "progress over time" in block
    assert "Google calendar" in block
    assert "ONE of these" in block and "Offer it, don't send it" in block and "one line after whatever else" in block


def test_nothing_while_they_are_still_talking(db, on):
    assert _sig(db, _new(db, last_msg_min=5)) is None


def test_nothing_after_the_first_days(db, on):
    assert _sig(db, _new(db, done_hours=24 * 4)) is None


def test_nothing_before_setup_is_done(db, on):
    assert _sig(db, _new(db, onboarding_step=2)) is None


def test_the_card_drops_off_once_it_went_and_nothing_left_means_no_block(db, on, monkeypatch):
    import setup_sequence
    u = _new(db, card_setup_at=_now() - timedelta(hours=1))
    block = _sig(db, u)
    assert "iMessage extension" not in block and "Google calendar" in block
    monkeypatch.setattr(setup_sequence, "menu_items", lambda session, user: [])
    assert _sig(db, u) is None


def test_off_shows_nothing(db, on, monkeypatch):
    monkeypatch.setattr(config, "SETUP_OFFER_IN_CHECKIN_ENABLED", False)
    assert _sig(db, _new(db)) is None


def test_it_reaches_the_check_in_context(db, on, monkeypatch):
    import heartbeat
    from models import User
    u = _new(db)
    db.expire_all()
    assert "## SETUP THEY HAVEN'T DONE YET" in heartbeat._proactive_context(db.get(User, u.id), db)


# ─── the setup sweep no longer sends the poll by itself ─────────────────────

def _sweep_user(db, monkeypatch, sweep_on: bool):
    import heartbeat
    import setup_sequence as ss
    monkeypatch.setattr(config, "SETUP_MENU_SWEEP_ENABLED", sweep_on)
    monkeypatch.setattr(config, "CARD_SETUP_ENABLED", True)
    monkeypatch.setattr(config, "SETUP_SEQUENCE_ENABLED", True)
    monkeypatch.setattr(ss, "next_step", lambda session, u, now=None, **k: "menu")
    monkeypatch.setattr(ss, "coach_times_menu", lambda u: True)
    monkeypatch.setattr(ss, "_briefing_owed", lambda session, u, now: False)
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda u, session, now=None, **k: None)
    ran = []
    monkeypatch.setattr(ss, "run_step", lambda uid, step, now=None, *, trigger: ran.append(step) or step)
    u = _new(db, last_msg_min=90)
    return ss, ran, u


def test_the_sweep_does_not_send_the_poll(db, monkeypatch):
    ss, ran, u = _sweep_user(db, monkeypatch, sweep_on=False)
    monkeypatch.setattr(ss, "_intake_due", lambda session, u, now: False)
    ss.sweep()
    assert ran == []


def test_the_food_poll_behind_it_still_goes(db, monkeypatch):
    ss, ran, u = _sweep_user(db, monkeypatch, sweep_on=False)
    monkeypatch.setattr(ss, "_intake_due", lambda session, u, now: True)
    ss.sweep()
    assert ran == ["intake"]


def test_switch_on_puts_the_poll_sweep_back(db, monkeypatch):
    ss, ran, u = _sweep_user(db, monkeypatch, sweep_on=True)
    ss.sweep()
    assert ran == ["menu"]
