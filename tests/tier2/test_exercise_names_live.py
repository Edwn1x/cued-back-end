"""
Tier-2 (live): exercise names stay theirs (workouts/exercise_names.py, 2026-12-30).
1. Mid-session, with a lower card open (squat, romanian deadlift, leg press): "add goblet squats, 3x10 at 35" goes on
   the card as its own row in their words at 35, not onto the card's squat (the old matcher filed it as the squat).
2. "my barbell row is 115 for 8 now": the stated weight is saved for the barbell row (the tool's text now asks for a
   lift's full name, not a bare "row").
Each text goes the way production takes it: code's terse-set reader first, then the coach.
Run: python -m pytest tests/tier2/test_exercise_names_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.tier1.test_workout_phases_3_4_5 import imessage_on, sidecar_ok, card_ok  # noqa: F401 — fixtures

pytestmark = pytest.mark.tier2

PERSON = dict(name="sam", onboarding_step=3, preferred_channel="imessage", equipment="full_gym",
              current_split="upper_lower", confirmed_training_split="upper_lower", workout_days="4", workout_time="13:00",
              wake_time="07:30", sleep_time="23:00", height_ft=5, height_in=4, weight_lbs=130, age=24, gender="female",
              goal="fat_loss", calorie_target=1700, protein_target=118, user_timezone="America/New_York")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _turn(user_id, text):
    from workouts.session_ops import apply_text_update
    done = apply_text_update(user_id, text)
    if done is not None:
        return f"[code: {done}]"
    from agent_loop import run_agent_loop
    from models import get_session, User
    s = get_session()
    try:
        return run_agent_loop(s.get(User, user_id), text, "freeform")
    finally:
        s.close()


def _on(monkeypatch):
    import config
    from workouts import card
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "SWAP_CARD_EXERCISE_TOOL_ENABLED",
              "LOG_WORKOUT_TOOL_ENABLED", "CARD_EARLY_SEND_GATE_ENABLED", "HEARTBEAT_SESSION_GUARD_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)


@pytest.mark.parametrize("run", [1, 2])
def test_an_added_variant_is_its_own_row_in_their_words(db, monkeypatch, imessage_on, sidecar_ok, card_ok, run):
    from models import SetLog, WorkoutSession, Message
    from tests.factories import make_user
    _on(monkeypatch)
    u = make_user(db, **PERSON)
    ws = WorkoutSession(user_id=u.id, status="active", template_key="lower", started_at=_now() - timedelta(minutes=5))
    db.add(ws); db.commit()
    for slug, label, w, r in (("squat", "squat", 65, 8), ("romanian_deadlift", "romanian deadlift", 65, 10),
                              ("leg_press", "leg press", 90, 10)):
        for i in range(3):
            done = slug == "squat" and i == 0
            db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w,
                          planned_reps=r, done=done, actual_weight=w if done else None, actual_reps=r if done else None,
                          done_at=_now() - timedelta(minutes=1) if done else None, source="card" if done else None))
    db.add(Message(user_id=u.id, direction="in", body="starting lower now", message_type="freeform",
                   created_at=_now() - timedelta(minutes=6)))
    db.commit()
    reply = _turn(u.id, "can you add goblet squats, 3x10 at 35")
    db.expire_all()
    rows = db.query(SetLog).filter(SetLog.session_id == ws.id).order_by(SetLog.id).all()
    goblet = [x for x in rows if "goblet" in (x.exercise_label or "")]
    squat = [x for x in rows if x.exercise == "squat"]
    print(f"\n[run {run}] reply={reply!r}\n rows={[(x.exercise, x.exercise_label, x.planned_weight, x.planned_reps) for x in rows]}")
    assert goblet, "goblet squats are not on the card"
    assert {x.exercise for x in goblet} == {"goblet_squat"} and {x.planned_weight for x in goblet} == {35}
    assert len(squat) == 3, "something landed on the card's squat"
    assert reply and "[silent]" not in reply


@pytest.mark.parametrize("run", [1, 2])
def test_a_stated_barbell_row_is_saved_as_the_barbell_row(db, monkeypatch, imessage_on, sidecar_ok, card_ok, run):
    from models import get_session, User
    from tests.factories import make_user
    _on(monkeypatch)
    u = make_user(db, **PERSON)
    reply = _turn(u.id, "btw my barbell row is 115 for 8 now")
    s = get_session()
    try:
        anchors = dict(s.get(User, u.id).lift_anchors or {})
    finally:
        s.close()
    print(f"\n[run {run}] reply={reply!r} anchors={anchors}")
    assert anchors.get("barbell_row", {}).get("weight") == 115, anchors
