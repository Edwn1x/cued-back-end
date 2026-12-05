"""When the coach has told someone it will wait for them, it waits.

Production, user 51, 2026-12-04 5:05 pm: "Fuck off" → "my bad, way too many texts today / cutting it way down.
text me whenever". Nothing in code makes that true. The 45-minute check-in can still decide, hours later, that
something "matters" and text them.

With WAIT_FOR_THEM_ENABLED, after the coach's own reply hands the next move to them ("text me whenever", "I'll
back off", "I'll leave you alone", "I'll stay quiet unless you text me"), the check-in and the follow-up sweep
stay silent until they text again, for up to three days. Reminders they asked for are not affected.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    import heartbeat
    monkeypatch.setattr(config, "WAIT_FOR_THEM_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(heartbeat, "_in_standing_quiet_hours", lambda user, *, now=None, session=None: False)


def _msg(db, u, direction, body, hours_ago, message_type="freeform"):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type=message_type,
                   created_at=_utcnow() - timedelta(hours=hours_ago)))
    db.commit()


def _reason(db, u):
    import heartbeat
    from models import User
    db.expire_all()
    return heartbeat.guardrail_reason(db.get(User, u.id), db)


@pytest.mark.parametrize("reply", [
    "cutting it way down. text me whenever",
    "Fair, that was too many texts at once. I'll back off. Text me when you want something.",
    "Fair. I'll leave you alone tonight. Text me whenever.",
    "Other than that, I'll stay quiet unless you text me.",
])
def test_after_handing_the_next_move_to_them_the_check_in_stays_silent(db, reply):
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "Fuck off", 3)
    _msg(db, u, "out", reply, 2.99)
    assert _reason(db, u) == "waiting_for_them"


def test_it_lifts_the_moment_they_text_again(db):
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "Fuck off", 30)
    _msg(db, u, "out", "I'll back off. Text me whenever.", 29.99)
    _msg(db, u, "in", "ok im back, what should i eat", 5)
    _msg(db, u, "out", "Eggs and toast.", 4.99)
    assert _reason(db, u) != "waiting_for_them"


def test_it_does_not_last_forever(db):
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "Fuck off", 80)
    _msg(db, u, "out", "I'll back off. Text me whenever.", 79.99)
    assert _reason(db, u) != "waiting_for_them"                     # three days on, one careful check-in is allowed again


@pytest.mark.parametrize("reply", [
    "Text me when you're starting and I'll send the card.",
    "No rush. Text me whenever you eat and I'll log it.",
    "I'll back off the weight on your next card.",
    "Logged it. You're at 1200 cal.",
])
def test_ordinary_replies_do_not_silence_anything(db, reply):
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "ok", 3)
    _msg(db, u, "out", reply, 2.99)
    assert _reason(db, u) != "waiting_for_them"


def test_a_text_the_coach_started_is_not_a_hand_off(db):
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "ok", 30)
    _msg(db, u, "out", "Morning. Text me whenever.", 3, message_type="heartbeat")
    assert _reason(db, u) != "waiting_for_them"


def test_switched_off_nothing_changes(db, monkeypatch):
    monkeypatch.setattr(config, "WAIT_FOR_THEM_ENABLED", False)
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "Fuck off", 3)
    _msg(db, u, "out", "I'll back off. Text me whenever.", 2.99)
    assert _reason(db, u) != "waiting_for_them"
