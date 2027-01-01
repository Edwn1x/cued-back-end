"""Adding a lift to the card they are using (production 2026-12-09, user 110).

At the gym, card open, sets being tapped: "can please add 25lbs hip thrust 12 rep 3 set". The coach had no way to add
a lift, so it called start_workout_session; the early-send gate parked that as a card for her usual 1 pm; the reply
("Hip thrust is in: 25 lb, 3 sets of 12") was dropped because the card did not say 25. She got nothing and added it
on the card herself.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _at_the_gym(db, **kw):
    from models import SetLog, WorkoutSession
    u = make_user(db, **dict(dict(onboarding_step=3, equipment="full_gym", workout_time="13:00"), **kw))
    ws = WorkoutSession(user_id=u.id, status="active", template_key="lower", started_at=_now() - timedelta(minutes=5))
    db.add(ws)
    db.commit()
    for i in range(4):
        db.add(SetLog(session_id=ws.id, exercise="squat", exercise_label="Squat", set_index=i, planned_weight=35,
                      planned_reps=5, done=i == 0, actual_weight=20 if i == 0 else None, actual_reps=15 if i == 0 else None,
                      done_at=_now() - timedelta(minutes=2) if i == 0 else None, source="card" if i == 0 else None))
    db.commit()
    return u, ws


@pytest.fixture
def quiet_card(monkeypatch):
    from workouts import card
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)


def test_the_coach_adds_the_lift_she_asked_for_with_her_numbers(db, quiet_card):
    from agent_tools import dispatch_tool
    from models import SetLog
    u, ws = _at_the_gym(db)
    out = dispatch_tool("add_card_exercise", {"name": "hip thrust", "weight": 25, "reps": 12, "sets": 3}, u.id)
    assert out.startswith("ok: added Hip thrust to their open card (3×12 @ 25 lb)") or out.startswith("ok: added hip thrust"), out
    db.expire_all()
    rows = db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise.like("%hip_thrust%")).all()
    assert len(rows) == 3 and {(r.planned_weight, r.planned_reps) for r in rows} == {(25, 12)}
    assert db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(True)).count() == 1      # her done set stays


def test_a_lift_already_on_the_card_or_no_card_is_said_plainly(db, quiet_card):
    from agent_tools import dispatch_tool
    u, ws = _at_the_gym(db)
    assert "it is on the card" in dispatch_tool("add_card_exercise", {"name": "squat"}, u.id)
    v = make_user(db, onboarding_step=3)
    assert "no open card" in dispatch_tool("add_card_exercise", {"name": "hip thrust", "weight": 25, "reps": 12}, v.id)


def test_a_session_under_way_is_never_parked_for_later(db, monkeypatch):
    """Her usual time was 1 pm and it was 10:29 am: the gate read her add request as 'telling you the plan'. A session
    under way means she is training, whatever a call says about later."""
    from agent_tools import dispatch_tool
    from workouts import park
    monkeypatch.setattr(config, "CARD_EARLY_SEND_GATE_ENABLED", True)
    monkeypatch.setattr(config, "START_WORKOUT_TOOL_ENABLED", True)
    u, ws = _at_the_gym(db)
    from models import Message
    m = Message(user_id=u.id, direction="in", body="can please add 25lbs hip thrust 12 rep 3 set", message_type="freeform")
    db.add(m)
    db.commit()
    out = dispatch_tool("start_workout_session", {"exercises": [{"name": "hip thrust", "sets": 3, "reps": 12, "weight": 25}],
                                                  "for_later": True},
                        u.id, message_id=m.id)
    assert not out.startswith("NOT sent") and park.peek(u.id) is None


def test_the_coach_is_offered_the_tool_and_told_not_to_restart_the_card():
    from agent_tools import ADD_CARD_EXERCISE_TOOL
    d = ADD_CARD_EXERCISE_TOOL["description"]
    assert "Never call start_workout_session to add to a card that is already open" in d
    import capability_index as ci
    assert ci.tool_info("add_card_exercise") is not None


# ── every other edit, and never a silent drop ────────────────────────────────

def test_the_coach_changes_the_plan_drops_sets_and_removes_a_lift(db, quiet_card):
    """Her RDL was planned at 115; she changed it to 70 on the card herself."""
    from agent_tools import dispatch_tool
    from models import SetLog
    u, ws = _at_the_gym(db)
    for i in range(3):
        db.add(SetLog(session_id=ws.id, exercise="romanian_deadlift", exercise_label="Romanian deadlift", set_index=i,
                      planned_weight=115, planned_reps=8, done=False))
    for i in range(3):
        db.add(SetLog(session_id=ws.id, exercise="calf_raise", exercise_label="Calf raise", set_index=i,
                      planned_weight=0, planned_reps=15, done=False))
    db.commit()
    out = dispatch_tool("edit_card_exercise", {"exercise": "romanian deadlift", "weight": 70}, u.id)
    assert out.startswith("ok: Romanian deadlift on their card is now 70 lb"), out
    out = dispatch_tool("edit_card_exercise", {"exercise": "squat", "sets": 2}, u.id)       # 1 done + 3 planned → 2 total
    assert "2 sets" in out
    out = dispatch_tool("edit_card_exercise", {"exercise": "calf raise", "remove": True}, u.id)
    assert out.startswith("ok: took Calf raise off their card")
    db.expire_all()
    rdl = db.query(SetLog).filter_by(session_id=ws.id, exercise="romanian_deadlift").all()
    assert {r.planned_weight for r in rdl} == {70}
    squats = db.query(SetLog).filter_by(session_id=ws.id, exercise="squat").all()
    assert len(squats) == 2 and sum(r.done for r in squats) == 1                              # the done set stays
    assert db.query(SetLog).filter_by(session_id=ws.id, exercise="calf_raise").count() == 0
    assert "isn't on the card" in dispatch_tool("edit_card_exercise", {"exercise": "bench", "weight": 45}, u.id)
    assert "nothing to change" in dispatch_tool("edit_card_exercise", {"exercise": "squat"}, u.id)


def test_the_guard_only_speaks_for_a_card_that_went_out(db):
    """A parked start is not the card speaking: her reply was dropped as if a card had gone out."""
    import agent_tools
    from agent_loop import _card_number_guard
    u, ws = _at_the_gym(db)
    agent_tools._TURN_STATE[u.id] = {"reacted": False, "reply_to": None, "called": {"start_workout_session"}}
    text = "Hip thrust is in: 25 lb, 3 sets of 12, after the leg press."
    assert _card_number_guard(u, text) == text
    agent_tools._TURN_STATE[u.id]["card_sent"] = True
    assert _card_number_guard(u, text) != text


def test_the_coach_is_told_it_controls_the_whole_card():
    from agent_tools import EDIT_CARD_EXERCISE_TOOL
    d = EDIT_CARD_EXERCISE_TOOL["description"]
    assert "you can change anything on an open card" in d and "never just tell them to tap the card themselves" in d
