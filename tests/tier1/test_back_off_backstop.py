"""When the coach says it will back off, something in code backs off.

Replayed from production (user 51, 2026-12-04) on today's build, twice: "Fuck off" → "Fair, that was too many
texts at once. I'll back off." The check-in level did not change: the coach said it and called no tool, so the
next morning's texts would have gone out as usual. A promise with nothing behind it.

The backstop reads the coach's own reply. If it promises to back off and set_checkin_level was not called this
turn, code does it: fewer check-ins ("less") for an open-ended promise, a quiet stretch for "tonight".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "BACK_OFF_BACKSTOP_ENABLED", True)


def _row(db, u):
    from models import User
    db.expire_all()
    return db.get(User, u.id)


def _turn(u, reply, called=()):
    import agent_loop
    import agent_tools
    agent_tools.begin_turn(u.id)
    for name in called:
        agent_tools._TURN_STATE[u.id].setdefault("called", set()).add(name)
    try:
        agent_loop._back_off_backstop(u, reply)
    finally:
        agent_tools.pop_turn_state(u.id)


@pytest.mark.parametrize("reply", [
    "Fair, that was too many texts at once. I'll back off. Text me when you want something.",
    "my bad, way too many texts today --- cutting it way down. text me whenever",
    "Got it. I'll text you a lot less from now on.",
    "Fair. I'll stay quiet unless you text me.",
])
def test_an_open_ended_promise_turns_check_ins_down(db, reply):
    u = make_user(db, onboarding_step=3)
    _turn(u, reply)
    assert _row(db, u).checkin_level == "less"


def test_tonight_is_a_quiet_stretch_that_an_ok_from_them_does_not_cancel(db, monkeypatch):
    import heartbeat
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    u = make_user(db, onboarding_step=3)
    _turn(u, "Fair. I'll leave you alone tonight. Text me whenever.")
    row = _row(db, u)
    assert row.checkin_level in (None, "", "normal")
    until = datetime.fromisoformat(row.features_introduced["backed_off_until"])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    assert timedelta(hours=8) < until - now < timedelta(hours=16)
    assert heartbeat.guardrail_reason(row, db) == "backed_off"           # not stored in quiet_until, which their next text clears
    assert row.quiet_until is None


def test_a_standing_ping_question_is_still_owed_when_code_did_the_backing_off(db):
    from models import Reminder
    u = make_user(db, onboarding_step=3)
    db.add(Reminder(user_id=u.id, text="drink water", every_hours=2, active=True, local_time="09:00",
                    fire_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)))
    db.commit()
    _turn(u, "Fair, that was too many texts at once. I'll back off.")
    row = _row(db, u)
    assert row.checkin_level == "less" and row.features_introduced.get("pings_ask_owed") is True


def test_when_the_coach_already_did_it_nothing_is_added(db):
    u = make_user(db, onboarding_step=3, checkin_level="normal")
    _turn(u, "Got it, I've turned it down. I'll text you a lot less.", called=("set_checkin_level",))
    assert _row(db, u).checkin_level == "normal"                 # whatever the tool set stands


@pytest.mark.parametrize("reply", [
    "I'll back off the weight on your next card, 135 was too much.",
    "Back off the volume this week and sleep more.",
    "Logged it. You're at 1200 cal today.",
    "Want me to text you less?",                                  # an offer is not a promise
    # from the independent review, 2026-12-05: ordinary coaching talk the first pattern matched
    "Knee's cranky, so I'll ease up on leg volume this week.",
    "I'll dial it down to 2,100 calories.",
    "We're cutting it down to 2,100 a day.",
    "I'm backing off the squat weight until the knee settles.",
    "I'll back off on the weight next week.",
    "I'll tell you when to back off.",
    "Tell me if it's too much and I'll back off.",
    "I will not stop texting you about protein lol.",
    "I'll dial it back to 3 sets today.",
    "That set was too much, I'll back off. Text me how the next one feels.",
])
def test_other_replies_change_nothing(db, reply):
    u = make_user(db, onboarding_step=3)
    _turn(u, reply)
    row = _row(db, u)
    assert row.checkin_level in (None, "") and row.quiet_until is None


def test_switched_off_nothing_happens(db, monkeypatch):
    monkeypatch.setattr(config, "BACK_OFF_BACKSTOP_ENABLED", False)
    u = make_user(db, onboarding_step=3)
    _turn(u, "I'll back off. Text me when you want something.")
    assert _row(db, u).checkin_level in (None, "")
