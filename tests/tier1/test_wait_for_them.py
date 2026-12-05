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
    import agent_tools
    monkeypatch.setattr(agent_tools, "_TURN_STATE", {})       # a turn left open by an earlier test is not theirs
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
    "my bad, way too many texts today. cutting it way down. text me whenever",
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
    # from the independent review, 2026-12-05: polite closers and training talk the first pattern matched
    "Here's your week. Text me if you want to swap anything.",
    "Push day is set. Text me if you need a sub for anything.",
    "Text me when you want the card.",
    "I'll wait for your weigh-in tomorrow before changing anything.",
    "I'll wait until you're out of class and send the card then.",
    "I won't log it unless you text me the weight.",
    "I'll back off a bit on squats.",
    "Got it, I'll check in at 9. Text me if you need anything before then.",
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


def test_two_bubbles_are_read_as_the_one_reply_they_were(db):
    """Production, user 51: the reply went out as "my bad, way too many texts today" and then "cutting it way down.
    text me whenever". Neither bubble says it alone."""
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "Fuck off", 3)
    _msg(db, u, "out", "my bad, way too many texts today", 2.995)
    _msg(db, u, "out", "cutting it way down. text me whenever", 2.99)
    assert _reason(db, u) == "waiting_for_them"


def test_a_check_in_the_coach_promised_still_goes_while_it_waits(db, monkeypatch, sms_capture):
    """Independent review, 2026-12-05: "I'll text you a lot less. I'll still check in tomorrow night like you asked"
    would have had its own check-in held for three days."""
    import commitments
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", True)
    monkeypatch.setattr(commitments, "write_followup", lambda user, items, *, light: "Checking in like you asked: what was dinner?")
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "too many texts, but check in tomorrow night", 3)
    _msg(db, u, "out", "Fair. I'll text you a lot less. I'll still check in tomorrow night.", 2.99)
    assert _reason(db, u) == "waiting_for_them"
    commitments.open_(u.id, "coach", "check in about dinner like they asked", due_at=_utcnow() - timedelta(minutes=1))
    commitments.open_(u.id, "user", "meal prep for the week", due_at=_utcnow() - timedelta(minutes=1))
    from models import User
    assert commitments._blocked(db.get(User, u.id), db, _utcnow(), promised=True) is None
    assert commitments.fire_due() == 1
    from models import Commitment
    db.expire_all()
    rows = db.query(Commitment).filter(Commitment.user_id == u.id).order_by(Commitment.id).all()
    assert rows[0].status == "done" and rows[1].status == "open" and rows[1].follow_ups == 0


def test_night_still_holds_a_promised_check_in(db, monkeypatch, sms_capture):
    """Skipping the waiting rule must not skip the rules after it."""
    import commitments
    import heartbeat
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", True)
    monkeypatch.setattr(commitments, "write_followup", lambda user, items, *, light: "Checking in like you asked.")
    u = make_user(db, onboarding_step=3)
    _msg(db, u, "in", "too many texts, but check in tomorrow night", 3)
    _msg(db, u, "out", "Fair. I'll text you a lot less. I'll still check in tomorrow night.", 2.99)
    commitments.open_(u.id, "coach", "check in about dinner like they asked", due_at=_utcnow() - timedelta(minutes=1))
    monkeypatch.setattr(heartbeat, "_in_standing_quiet_hours", lambda user, *, now=None, session=None: True)
    assert commitments.fire_due() == 0 and sms_capture == []
    from models import Commitment
    db.expire_all()
    row = db.query(Commitment).filter(Commitment.user_id == u.id).one()
    assert row.status == "open" and row.next_check_at is not None
