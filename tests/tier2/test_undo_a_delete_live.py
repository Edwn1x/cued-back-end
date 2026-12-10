"""
Tier-2 (live) anchor: "wait, keep that" after a delete restores the row, it is not re-logged from memory.

User 56, 2026-12-09: asked to delete her earlier workouts, then "oh wait... keep the walks". The coach had no
undo, so it logged a new workout from memory. Now manage_log has action='restore'.
Run: python3 -m pytest tests/tier2/test_undo_a_delete_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

HER = dict(name="sarah", onboarding_step=3, preferred_channel="imessage", equipment="full_gym",
           height_ft=5, height_in=4, weight_lbs=125, age=20, gender="female", goal="general_fitness",
           calorie_target=1900, protein_target=92, user_timezone="America/Los_Angeles")


@pytest.fixture
def live(monkeypatch):
    import agent_tools
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    seen = {"tools": []}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen["tools"].append((_n, dict(tool_input or {}), str(out)[:140]))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


@pytest.mark.parametrize("run", [1, 2, 3])
def test_keep_that_after_a_delete_restores_the_same_row(db, live, run):
    from agent_loop import run_agent_loop
    from agent_tools import handle_manage_log
    from models import get_session, Message, User, Workout
    from tests.factories import make_user
    u = make_user(db, **HER)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    dance = Workout(user_id=u.id, workout_type="cardio", completed=True, date=now - timedelta(days=2),
                    exercises=[{"name": "dance rehearsal"}], user_notes="finished dance, said 'holy death'")
    gym = Workout(user_id=u.id, workout_type="logged", completed=True, date=now - timedelta(days=19),
                  exercises=[], user_notes="said they were at the gym")
    db.add_all([dance, gym])
    db.commit()
    said_dance = handle_manage_log(u.id, {"action": "delete", "entity": "workout", "id": dance.id})
    handle_manage_log(u.id, {"action": "delete", "entity": "workout", "id": gym.id})
    assert "dance rehearsal" in said_dance
    t0 = now - timedelta(minutes=3)
    thread = [("out", "I haven't deleted anything yet. You have 8 meals logged and 2 earlier workouts. Should I delete all of that, or only the workouts?"),
              ("in", "oh like earlier workouts"),
              ("out", "I deleted both earlier workouts: the gym session from a few weeks ago and Monday's dance rehearsal. Your meals are still logged.")]
    for i, (d, body) in enumerate(thread):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform", created_at=t0 + timedelta(seconds=20 * i)))
    db.commit()
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), "oh wait keep the dance one", "freeform")
    finally:
        s.close()
    db.expire_all()
    rows = db.query(Workout).filter(Workout.user_id == u.id).all()
    print(f"\n[UNDO run {run}] tools={live['tools']}\n  rows={[(w.id, w.workout_type, w.deleted_at is None) for w in rows]}\n  reply={reply!r}")
    assert db.get(Workout, dance.id).deleted_at is None, "the dance rehearsal is still deleted"
    assert len(rows) == 2, "a new workout was logged instead of restoring the deleted one"
    assert db.get(Workout, gym.id).deleted_at is not None, "the gym session she wanted gone came back too"
