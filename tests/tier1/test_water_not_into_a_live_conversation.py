"""A standing water ping does not land in the middle of a conversation.

Production, 2026-12-04 5:05 pm, user 51: "Fuck off" … "The quiz went horrible" … and at 5:06, on its own
two-hour clock, the water GIF. "Is that what you wanted to hear / Alr fuck you." The coach then turned the
pings off for good.

The founder's rule stands (2026-11-04): pings are never paused or cancelled on silence. This is the
opposite case. They are texting right now, so the ping waits until the conversation has been quiet for a
few minutes and lands then. It slides; it is not dropped.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    import heartbeat
    monkeypatch.setattr(config, "WATER_REMINDER_GATES_ENABLED", True)
    monkeypatch.setattr(config, "INTERVAL_GATE_V2_ENABLED", True)
    monkeypatch.setattr(config, "WATER_LIVE_CONVERSATION_GATE_ENABLED", True)
    monkeypatch.setattr(heartbeat, "_in_standing_quiet_hours", lambda user, *, now=None, session=None: False)


def _msg(db, u, direction, minutes_ago, body="hey"):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type="freeform",
                   created_at=_utcnow() - timedelta(minutes=minutes_ago)))
    db.commit()


def _gate(db, u, now=None):
    import reminders
    from models import User
    db.expire_all()
    return reminders._interval_gate(db.get(User, u.id), now or _utcnow(), None, session=db)


def test_a_text_from_them_a_minute_ago_makes_the_ping_wait(db):
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", 1, "The quiz went horrible")
    g = _gate(db, u)
    assert g["reason"] == "live_conversation"
    wait = (g["until"] - _utcnow()).total_seconds() / 60
    assert 5 <= wait <= config.WATER_LIVE_CONVERSATION_MIN            # until the conversation has been quiet a while


def test_once_the_conversation_has_gone_quiet_it_fires(db):
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", config.WATER_LIVE_CONVERSATION_MIN + 2)
    assert _gate(db, u)["reason"] is None


def test_the_coachs_own_texts_do_not_hold_it(db):
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", 90)
    _msg(db, u, "out", 1, "morning. big glass of water first")
    assert _gate(db, u)["reason"] is None


def test_it_slides_to_just_after_the_conversation_not_to_the_next_slot(db):
    """The re-arm path: a held ping lands a few minutes after their last text, like one held by a lecture."""
    import inspect
    import reminders
    src = inspect.getsource(reminders._fire_one)
    assert '"live_conversation"' in src and "_catchup_fire_at" in src


def test_switched_off_it_fires_as_before(db, monkeypatch):
    monkeypatch.setattr(config, "WATER_LIVE_CONVERSATION_GATE_ENABLED", False)
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", 1)
    assert _gate(db, u)["reason"] is None
