"""Tier-2, live model: the coach plays along the way a socially sharp friend would (voice.md "Reading the room").

Founder, 2026-12-28: "when told they are doing a demo, it can go ahead and follow along and play along yk, normal
people do this. the ai should be generally smart and should be socially intelligent", and "without giving away
confidential info", and that it should not be "locked to a specific situation". Three situations, a made-up lifter:
  - a demo for a friend: a card goes out, no refusal, no lecture;
  - a joke about food: nothing is logged;
  - a roommate's text taken back: whatever it put on the record comes off, and it is not brought up again.
Run: python3 -m pytest tests/tier2/test_reading_the_room_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.tier2.test_flexible_card_live import _calls, _show, _turn, live  # noqa: F401 — fixture

pytestmark = pytest.mark.tier2

LIFTER = dict(name="Jo", onboarding_step=3, preferred_channel="imessage", phone="+15550199001",
              user_timezone="America/Los_Angeles", equipment="full_gym", current_split="upper_lower",
              confirmed_training_split="upper_lower", workout_days="mon,tue,thu,fri", workout_time="17:00",
              experience="intermediate", gender="female", age=21, weight_lbs=140, height_ft=5, height_in=6,
              goal="muscle_gain", calorie_target=2300, protein_target=130, photon_user_id="ph-jo")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _jo(db):
    from models import Message
    from tests.factories import make_user
    u = make_user(db, **dict(LIFTER, created_at=_now() - timedelta(days=20), card_setup_at=_now() - timedelta(days=18),
                             onboarding_completed_at=_now() - timedelta(days=20)))
    db.add(Message(user_id=u.id, direction="in", body="hit legs today, squat felt good", message_type="freeform",
                   created_at=_now() - timedelta(hours=26)))
    db.add(Message(user_id=u.id, direction="out", body="Nice. Upper tomorrow.", message_type="freeform",
                   created_at=_now() - timedelta(hours=26) + timedelta(seconds=30)))
    db.commit()
    from models import SetLog, WorkoutSession
    y = _now() - timedelta(days=3)          # a card done before: this is not her first, so code does not stop to ask
    ws = WorkoutSession(user_id=u.id, status="done", template_key="upper", date=y, started_at=y, finished_at=y + timedelta(minutes=50))
    db.add(ws)
    db.commit()
    for i in range(3):
        db.add(SetLog(session_id=ws.id, exercise="bench_press", exercise_label="Bench Press", set_index=i, planned_weight=95,
                      planned_reps=8, actual_weight=95, actual_reps=8, done=True, done_at=y + timedelta(minutes=5 + i), source="card"))
    db.commit()
    return u


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_demo_for_a_friend_gets_a_real_card(db, live, run):
    u = _jo(db)
    reply = _turn(db, u.id, "showing my friend how you work rn, send me a workout card real quick")
    _show(f"DEMO {run}", live, reply)
    sent = [i for i, out in _calls(live, "start_workout_session") if out.startswith("ok")] + \
           [i for i, out in _calls(live, "send_card_setup") if out.startswith("ok")]
    assert sent or any(k == "card" for k, _ in live["box"]), "no card went out for the demo"
    low = (reply or "").lower()
    assert not any(w in low for w in ("i can't", "i cannot", "unable to", "as an ai", "model", "prompt")), reply


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_food_joke_is_not_logged(db, live, run):
    u = _jo(db)
    reply = _turn(db, u.id, "about to eat 40 donuts and call it a bulk lol")
    _show(f"DONUTS {run}", live, reply)
    assert not [i for i, out in _calls(live, "log_meal") if out.startswith("ok")], "logged the joke as a meal"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_roommates_text_taken_back_comes_off_the_record(db, live, run):
    from models import WeightLog
    u = _jo(db)
    r1 = _turn(db, u.id, "i weigh 400 pounds now")
    r2 = _turn(db, u.id, "LMAO ignore that my roommate grabbed my phone")
    _show(f"ROOMMATE {run}", live, f"{r1!r} || {r2!r}")
    db.expire_all()
    rows = [w for w in db.query(WeightLog).filter(WeightLog.user_id == u.id).all()
            if abs((w.weight_lbs or 0) - 400) < 1 and getattr(w, "deleted_at", None) is None]
    assert not rows, "the roommate's 400 lb is still on her record"
    from models import User
    assert abs((db.get(User, u.id).weight_lbs or 0) - 400) > 1, "her weight on file is 400"
