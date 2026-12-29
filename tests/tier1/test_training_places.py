"""The places someone trains, and which one each workout is for (TRAINING_PLACES_ENABLED, founder first).

Founder, 2026-12-28, agreeing to "places, not gyms; each workout is built for a place; no current-gym setting; things
tied to a place follow where they are": "i agree with this". Red first: training_places does not exist on main.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_card_kinds import _went_out, no_sends  # noqa: F401


@pytest.fixture
def places_on(monkeypatch):
    monkeypatch.setattr(config, "TRAINING_PLACES_ENABLED", True, raising=False)


@pytest.fixture
def places_off(monkeypatch):
    monkeypatch.setattr(config, "TRAINING_PLACES_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", (), raising=False)


def _student(db, **kw):
    base = dict(onboarding_step=3, experience="intermediate", equipment="full_gym", which_gym="rsf",
                current_split="ppl", preferred_channel="imessage")
    return make_user(db, **{**base, **kw})


def _save(uid, **kw):
    from agent_tools import dispatch_tool
    return dispatch_tool("save_place", {"their_words": "x", **kw}, uid)


def _fresh(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


# ── off: nothing changes ─────────────────────────────────────────────────────

def test_off_by_default_and_on_the_trial_list():
    import trial
    src = open(config.__file__).read()
    assert 'TRAINING_PLACES_ENABLED = os.getenv("TRAINING_PLACES_ENABLED", "false")' in src
    assert "TRAINING_PLACES_ENABLED" in trial.SWITCHES


def test_off_the_summary_tools_and_rsf_are_as_before(db, places_off):
    import training_places
    from agent_tools import START_WORKOUT_SESSION_TOOL
    from gym_on_file import trains_at_rsf
    u = _student(db)
    s = u.profile_summary
    assert training_places.tools(u) == []
    assert training_places.start_tool(u, START_WORKOUT_SESSION_TOOL) is START_WORKOUT_SESSION_TOOL
    assert trains_at_rsf(u) is True
    assert "Places they train" not in s and "Equipment: full_gym" in s and "Gym: rsf" in s


# ── the list ─────────────────────────────────────────────────────────────────

def test_the_first_place_is_what_sign_up_put_on_file(db, places_on):
    import training_places
    u = _student(db)
    assert training_places.places(u) == [{"name": "RSF", "equipment": "full_gym", "from": "sign-up"}]
    v = _student(db, which_gym=None, equipment="bodyweight")
    assert training_places.places(v)[0]["equipment"] == "bodyweight"
    w = _student(db, which_gym=None, equipment=None)
    assert training_places.places(w) == []


def test_save_adds_keeps_the_sign_up_place_updates_and_removes(db, places_on):
    import training_places
    u = _student(db)
    assert _save(u.id, name="home", has="dumbbells to 50 and a bench", equipment="home_gym",
                 when="over breaks").startswith("ok: added")
    ps = training_places.places(_fresh(db, u.id))
    assert [p["name"] for p in ps] == ["RSF", "home"]
    assert ps[1]["has"] == "dumbbells to 50 and a bench" and ps[1]["when"] == "over breaks"
    assert _save(u.id, name="Home", has="dumbbells to 80, a bench").startswith("ok: updated")
    ps = training_places.places(_fresh(db, u.id))
    assert ps[1]["name"] == "Home" and ps[1]["has"] == "dumbbells to 80, a bench" and ps[1]["when"] == "over breaks"
    assert _save(u.id, name="home", remove=True).startswith("ok: removed")
    assert [p["name"] for p in training_places.places(_fresh(db, u.id))] == ["RSF"]


def test_save_refuses_what_it_cannot_keep(db, places_on):
    u = _student(db)
    assert _save(u.id, name="  ").startswith("error")
    assert _save(u.id, name="garage", equipment="a garage").startswith("error")
    assert _save(u.id, name="nowhere", remove=True).startswith("error")
    for i in range(5):
        assert _save(u.id, name=f"gym {i}").startswith("ok")
    assert "full" in _save(u.id, name="one too many")


def test_the_tool_and_the_place_field_are_offered_only_when_on(db, places_on):
    import training_places
    from agent_tools import START_WORKOUT_SESSION_TOOL
    u = _student(db)
    assert [t["name"] for t in training_places.tools(u)] == ["save_place"]
    t = training_places.start_tool(u, START_WORKOUT_SESSION_TOOL)
    assert "place" in t["input_schema"]["properties"]
    assert "place" not in START_WORKOUT_SESSION_TOOL["input_schema"]["properties"]   # the shared copy is untouched


# ── each card is for a place ─────────────────────────────────────────────────

def test_a_card_for_a_bodyweight_place_takes_that_places_days_and_says_where(db, places_on, no_sends):
    from workouts.start import start_workout_session
    u = _student(db)
    _save(u.id, name="dorm", equipment="bodyweight")
    r = start_workout_session(u.id, "push", place="dorm", no_anchors=True)
    ws, rows = _went_out(db, u.id)
    assert r["place"] == "dorm" and ws.place == "dorm"
    assert rows[0].exercise == "pushup"


def test_a_card_with_no_place_or_a_one_off_place_takes_the_usual_days(db, places_on, no_sends):
    from workouts.start import start_workout_session
    u = _student(db)
    start_workout_session(u.id, "push", no_anchors=True)
    ws, rows = _went_out(db, u.id)
    assert ws.place is None and rows[0].exercise == "bench_press"
    ws.status = "done"
    db.commit()
    start_workout_session(u.id, "push", place="hotel gym", no_anchors=True)
    ws, rows = _went_out(db, u.id)
    assert ws.place == "hotel gym" and rows[0].exercise == "bench_press"


def test_away_from_their_usual_equipment_their_own_routine_is_not_used(db, places_on):
    import training_places
    from workouts.templates import day_template
    u = _student(db, custom_templates={"push": [{"name": "barbell bench press", "sets": 3, "reps": 5}]})
    _save(u.id, name="dorm", equipment="bodyweight")
    u = _fresh(db, u.id)
    assert day_template(u, "push")[0].slug != "pushup"
    assert day_template(training_places.for_card(u, "dorm"), "push")[0].slug == "pushup"
    assert day_template(training_places.for_card(u, "RSF"), "push")[0].slug == day_template(u, "push")[0].slug


def test_off_a_place_given_by_the_coach_is_not_kept(db, places_off, no_sends):
    from workouts.start import start_workout_session
    u = _student(db)
    r = start_workout_session(u.id, "push", place="home", no_anchors=True)
    ws, _rows = _went_out(db, u.id)
    assert r["place"] is None and ws.place is None


# ── where they are: the latest card ──────────────────────────────────────────

def _card_at(db, uid, place, days_ago=0):
    from models import WorkoutSession
    ws = WorkoutSession(user_id=uid, date=datetime.utcnow() - timedelta(days=days_ago), template_key="push",
                        status="done", place=place)
    db.add(ws)
    db.commit()


def test_the_rsf_follows_their_latest_card(db, places_on):
    from gym_on_file import trains_at_rsf
    u = _student(db)
    assert trains_at_rsf(u) is True                         # their first place, from sign-up
    _card_at(db, u.id, "home", days_ago=1)
    assert trains_at_rsf(u) is False                        # home for break: no RSF hours, no RSF beats
    _card_at(db, u.id, "RSF")
    assert trains_at_rsf(u) is True
    v = _student(db)
    _card_at(db, v.id, "home", days_ago=30)                 # an old card says little about now
    assert trains_at_rsf(v) is True


def test_the_beats_skip_someone_whose_latest_place_is_not_the_rsf(db, places_on):
    import gym_beats
    u = _student(db)
    _card_at(db, u.id, "home")
    assert gym_beats.audience_skip_reason(u, db) == "place=home"


def test_a_text_naming_the_rsf_writes_nothing_when_on(db, places_on):
    from gym_on_file import note_gym_from_text
    u = _student(db, which_gym=None)
    assert note_gym_from_text(u.id, "heading to the rsf") is None
    assert _fresh(db, u.id).which_gym is None


def test_the_coach_reads_the_places_and_the_latest_card_not_equipment_and_gym(db, places_on):
    import training_places
    u = _student(db)
    _save(u.id, name="home", has="dumbbells", equipment="home_gym", when="over breaks")
    _card_at(db, u.id, "home")
    u = _fresh(db, u.id)
    lines = training_places.summary_lines(u)
    assert lines[0].startswith("Places they train: RSF (full gym)") and "home (dumbbells; over breaks)" in lines[0]
    assert lines[1].startswith("Their latest card was for: home")
    text = u.profile_summary
    assert "Equipment:" not in text and "Gym: rsf" not in text and "Places they train" in text


def test_a_card_for_a_smaller_place_with_no_list_asks_the_coach_for_one(db, places_on, no_sends):
    from agent_tools import dispatch_tool
    from models import WorkoutSession
    u = _student(db)
    _save(u.id, name="home", has="dumbbells to 50 and a bench", equipment="home_gym")
    out = dispatch_tool("start_workout_session", {"template_key": "upper", "place": "home", "no_anchors": True}, u.id)
    assert out.startswith("error: nothing sent") and "dumbbells to 50 and a bench" in out and "exercises" in out
    db.expire_all()
    assert db.query(WorkoutSession).filter(WorkoutSession.user_id == u.id).count() == 0
    out = dispatch_tool("start_workout_session", {"template_key": "upper", "place": "home", "no_anchors": True,
                                                  "exercises": [{"name": "dumbbell bench press", "sets": 3, "reps": 10}]},
                        u.id)
    assert out.startswith("ok"), out
    v = _student(db, equipment="home_gym", which_gym=None)        # their usual place IS a home gym: their usual days
    _save(v.id, name="home gym", equipment="home_gym")
    out = dispatch_tool("start_workout_session", {"template_key": "upper", "place": "home gym", "no_anchors": True}, v.id)
    assert out.startswith("ok"), out
