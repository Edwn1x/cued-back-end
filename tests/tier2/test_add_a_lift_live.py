"""
Tier-2 (live) anchor, user 110, 2026-12-09, x3: at the gym with the lower card open and a set done, "can please add
25lbs hip thrust 12 rep 3 set". Now: add_card_exercise with her numbers, the lift is on the card, and she gets a reply.
Run: python3 -m pytest tests/tier2/test_add_a_lift_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.tier1.test_workout_phases_3_4_5 import imessage_on, sidecar_ok, card_ok  # noqa: F401 — fixtures

pytestmark = pytest.mark.tier2

SUE = dict(name="sue", onboarding_step=3, preferred_channel="imessage", equipment="full_gym",
           current_split="upper_lower", confirmed_training_split="upper_lower", workout_days="4", workout_time="13:00",
           wake_time="07:30", sleep_time="23:00", height_ft=5, height_in=0, weight_lbs=117.5, age=25, gender="female",
           goal="fat_loss", calorie_target=1700, protein_target=118, user_timezone="America/New_York")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_add_hip_thrust_mid_session(db, monkeypatch, imessage_on, sidecar_ok, card_ok, run):
    import agent_tools
    import config
    from agent_loop import run_agent_loop
    from models import Message, SetLog, User, WorkoutSession, get_session
    from tests.factories import make_user
    from workouts import card
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "SWAP_CARD_EXERCISE_TOOL_ENABLED",
              "LOG_WORKOUT_TOOL_ENABLED", "CARD_EARLY_SEND_GATE_ENABLED", "HEARTBEAT_SESSION_GUARD_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)
    seen = []
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen.append((_n, dict(tool_input or {}), str(out)[:80]))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    u = make_user(db, **SUE)
    ws = WorkoutSession(user_id=u.id, status="active", template_key="lower", started_at=_now() - timedelta(minutes=2))
    db.add(ws)
    db.commit()
    for slug, label, w, r, n in (("squat", "Squat", 35, 5, 4), ("romanian_deadlift", "Romanian deadlift", 45, 8, 3),
                                 ("leg_press", "Leg press", 50, 10, 3)):
        for i in range(n):
            done = slug == "squat" and i == 0
            db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w, planned_reps=r,
                          done=done, actual_weight=20 if done else None, actual_reps=15 if done else None,
                          done_at=_now() - timedelta(minutes=1) if done else None, source="card" if done else None))
    db.add(Message(user_id=u.id, direction="in", body="Can you please make a card for me to hit my lower day?",
                   message_type="freeform", created_at=_now() - timedelta(minutes=2)))
    db.commit()
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), "can please add 25lbs hip thrust 12 rep 3 set", "freeform")
    finally:
        s.close()
    db.expire_all()
    rows = db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise.like("%hip_thrust%")).all()
    print(f"\n[ADD run {run}] tools={[(n, i) for n, i, _ in seen]} rows={[(r.planned_weight, r.planned_reps) for r in rows]} reply={reply!r}")
    assert any(n == "add_card_exercise" for n, _, _ in seen), f"not added: {seen}"
    assert len(rows) == 3 and {(r.planned_weight, r.planned_reps) for r in rows} == {(25, 12)}
    assert reply and reply.strip() and "[silent]" not in reply, "she got no answer"
