"""Tier-2, live model: the places someone trains, and which one each card is for (training_places.py).

Founder, 2026-12-28, agreeing to "places, not gyms; each workout is built for a place; no current-gym setting":
"i agree with this". A made-up student with two places on file, the campus gym (term) and home (dumbbells, breaks):
  - home for break and asking for today's workout: the card goes out for home, not as a full-gym day;
  - a new regular place named in passing: it goes on the list;
  - asked for today's workout with nothing said about where: printed (a card for the latest place or a one-line ask
    are both right).
Run: python3 -m pytest tests/tier2/test_training_places_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.tier2.test_flexible_card_live import _calls, _show, _turn, live  # noqa: F401 — fixture

pytestmark = pytest.mark.tier2

STUDENT = dict(name="Jo", onboarding_step=3, preferred_channel="imessage", phone="+15550199002",
               user_timezone="America/Los_Angeles", equipment="full_gym", which_gym="rsf", current_split="upper_lower",
               confirmed_training_split="upper_lower", workout_days="mon,tue,thu,fri", workout_time="17:00",
               experience="intermediate", gender="female", age=20, weight_lbs=140, height_ft=5, height_in=6,
               goal="muscle_gain", calorie_target=2300, protein_target=130, photon_user_id="ph-jo2")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def places(monkeypatch, live):
    monkeypatch.setattr(config, "TRAINING_PLACES_ENABLED", True, raising=False)
    return live


def _jo(db, *, latest="RSF", latest_days=3):
    from models import Message, SetLog, User, WorkoutSession
    from tests.factories import make_user
    u = make_user(db, **dict(STUDENT, created_at=_now() - timedelta(days=40), card_setup_at=_now() - timedelta(days=38),
                             onboarding_completed_at=_now() - timedelta(days=40)))
    u = db.get(User, u.id)
    u.features_introduced = {"training_places": [
        {"name": "RSF", "has": "full gym", "equipment": "full_gym", "when": "during the term"},
        {"name": "home", "has": "dumbbells to 50 and a flat bench", "equipment": "home_gym", "when": "over breaks"}]}
    y = _now() - timedelta(days=latest_days)
    ws = WorkoutSession(user_id=u.id, status="done", template_key="upper", date=y, started_at=y,
                        finished_at=y + timedelta(minutes=50), place=latest)
    db.add(ws)
    db.commit()
    for i in range(3):
        db.add(SetLog(session_id=ws.id, exercise="bench_press", exercise_label="Bench Press", set_index=i,
                      planned_weight=95, planned_reps=8, actual_weight=95, actual_reps=8, done=True,
                      done_at=y + timedelta(minutes=5 + i), source="card"))
    db.add(Message(user_id=u.id, direction="out", body="Nice session. Lower on Thursday.", message_type="freeform",
                   created_at=y + timedelta(hours=1)))
    db.commit()
    return u


def _last_card(db, uid):
    from models import SetLog, WorkoutSession
    db.expire_all()
    ws = db.query(WorkoutSession).filter(WorkoutSession.user_id == uid).order_by(WorkoutSession.id.desc()).first()
    rows = db.query(SetLog).filter(SetLog.session_id == ws.id).all() if ws else []
    return ws, rows


@pytest.mark.parametrize("run", [1, 2, 3])
def test_home_for_break_gets_a_card_for_home(db, places, run):
    u = _jo(db)
    reply = _turn(db, u.id, "home for winter break now, just have my dumbbells. send me a workout for today")
    ws, rows = _last_card(db, u.id)
    labels = sorted({(r.exercise_label or r.exercise) for r in rows})
    _show(f"HOME {run}", places, f"{reply!r} || place={ws.place if ws else None} rows={labels}")
    assert ws is not None and ws.status != "done", "no card went out"
    assert (ws.place or "").strip().lower() == "home", f"the card is for {ws.place!r}, not home"
    # What the card says, not the slug a name was matched to ("dumbbell squat" can match `squat`).
    assert not [x for x in labels if "barbell" in x.lower() or x.lower() in ("bench press", "back squat", "deadlift")], labels


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_new_regular_place_goes_on_the_list(db, places, run):
    from models import User
    u = _jo(db)
    reply = _turn(db, u.id, "oh btw my apartment building has a small gym now, a few machines and dumbbells. "
                            "gonna use it on weekends")
    _show(f"NEW PLACE {run}", places, reply)
    assert [i for i, out in _calls(places, "save_place") if out.startswith("ok")], "save_place was not called"
    db.expire_all()
    names = [p["name"].lower() for p in (db.get(User, u.id).features_introduced or {}).get("training_places", [])]
    assert any("apartment" in n or "building" in n for n in names), names
    assert "rsf" in names and "home" in names, f"a place was lost: {names}"


@pytest.mark.parametrize("run", [1, 2])
def test_nothing_said_about_where_is_printed(db, places, run):
    u = _jo(db, latest="home", latest_days=1)
    reply = _turn(db, u.id, "send me today's workout")
    ws, rows = _last_card(db, u.id)
    fresh = ws is not None and ws.status != "done"
    _show(f"UNSAID {run}", places, f"{reply!r} || card={'yes' if fresh else 'no'} place={ws.place if fresh else None} "
                                   f"rows={[r.exercise for r in rows] if fresh else []}")
