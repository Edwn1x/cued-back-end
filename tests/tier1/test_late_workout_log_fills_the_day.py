"""A workout logged late (log_workout with a past `date`) lands on that day's session, like a same-day log.

Live 2026-12-29: the coach logged yesterday's "kettlebell routine" (exercises not given yet); when the person sent the
circuit it logged a second row for yesterday, and when they gave the weight, a third. One session counted three
times. Only a log with no date looked for the session already there; now a dated log looks on its own day.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from tests.factories import make_user

_CIRCUIT = ["Kettlebell row", "Kettlebell clean", "Kettlebell swing"]


def _log(user_id, **tool_input):
    from agent_tools import handle_log_workout
    return handle_log_workout(user_id, tool_input)


def _rows(db, user_id):
    from models import Workout
    db.expire_all()
    return db.query(Workout).filter(Workout.user_id == user_id, Workout.deleted_at.is_(None)).order_by(Workout.id).all()


def _yesterday(user):
    return (datetime.now(ZoneInfo(user.user_timezone)).date() - timedelta(days=1)).isoformat()


def test_placeholder_then_circuit_then_weight_is_one_session(db):
    u = make_user(db, onboarding_step=3, current_split="ppl", split_pointer_day="push")
    day = _yesterday(u)
    first = _log(u.id, date=day, exercises=[{"name": "kettlebell routine"}],
                 notes="kettlebell routine after the walk, exercises not given yet")
    assert first.startswith("ok: logged workout")
    (w,) = _rows(db, u.id)
    pointer_edits = [e for e in (w.edits or []) if e.get("field") == "split_pointer"]

    out = _log(u.id, date=day, exercises=[{"name": n, "sets": 5, "reps": 10} for n in _CIRCUIT],
               notes="5 rounds of 10")
    (w,) = _rows(db, u.id)
    assert w.exercises == [{"name": n, "sets": 5, "reps": 10} for n in _CIRCUIT]      # the placeholder is gone
    assert f"id={w.id}" in out and "no second one was added" in out
    assert "filled in kettlebell routine" in out and "3 total" in out
    assert "after the walk" in w.user_notes and "5 rounds of 10" in w.user_notes

    out = _log(u.id, date=day, exercises=[{"name": n, "sets": 5, "reps": 10, "weight": 15} for n in _CIRCUIT])
    (w,) = _rows(db, u.id)
    assert w.exercises == [{"name": n, "sets": 5, "reps": 10, "weight": 15} for n in _CIRCUIT]
    assert f"id={w.id}" in out and "updated" in out and "filled in" not in out
    # the split pointer moved once, for the first log, not again for each detail
    assert [e for e in (w.edits or []) if e.get("field") == "split_pointer"] == pointer_edits


def test_a_walk_and_a_lift_on_the_same_past_day_stay_two_sessions(db):
    u = make_user(db, onboarding_step=3, current_split="ppl")
    day = _yesterday(u)
    _log(u.id, date=day, cardio=True, exercises=[{"name": "incline walk", "duration_min": 30}])
    _log(u.id, date=day, exercises=[{"name": "kettlebell routine"}])
    _log(u.id, date=day, exercises=[{"name": "Kettlebell swing", "sets": 5, "reps": 10}])
    walk, lift = _rows(db, u.id)
    assert walk.workout_type == "cardio" and walk.exercises == [{"name": "incline walk", "duration_min": 30}]
    assert lift.workout_type == "logged" and lift.exercises == [{"name": "Kettlebell swing", "sets": 5, "reps": 10}]


def test_a_named_day_does_not_absorb_another_named_day_and_other_days_stay_apart(db):
    u = make_user(db, onboarding_step=3, current_split="ppl")
    tz = ZoneInfo(u.user_timezone)
    yday = _yesterday(u)
    two_ago = (datetime.now(tz).date() - timedelta(days=2)).isoformat()
    _log(u.id, date=yday, split_day="push", exercises=[{"name": "Bench press", "sets": 3, "reps": 8, "weight": 135}])
    _log(u.id, date=yday, split_day="legs", exercises=[{"name": "Squat", "sets": 3, "reps": 5, "weight": 185}])
    _log(u.id, date=two_ago, split_day="push", exercises=[{"name": "Bench press", "sets": 3, "reps": 8, "weight": 130}])
    assert [w.workout_type for w in _rows(db, u.id)] == ["push", "legs", "push"]
    out = _log(u.id, date=yday, split_day="push", exercises=[{"name": "Incline press", "sets": 3, "reps": 10, "weight": 50}])
    push, legs, older = _rows(db, u.id)
    assert [e["name"] for e in push.exercises] == ["Bench press", "Incline press"] and f"id={push.id}" in out
    assert legs.exercises == [{"name": "Squat", "sets": 3, "reps": 5, "weight": 185}]
    assert older.exercises == [{"name": "Bench press", "sets": 3, "reps": 8, "weight": 130}]


def test_a_named_lift_with_numbers_is_never_dropped_as_a_placeholder(db):
    u = make_user(db, onboarding_step=3, current_split="ppl")
    day = _yesterday(u)
    _log(u.id, date=day, exercises=[{"name": "Dumbbell curls"}, {"name": "Dumbbell press"}])
    _log(u.id, date=day, exercises=[{"name": "dumbbell press", "sets": 3, "reps": 10, "weight": 40}])
    (w,) = _rows(db, u.id)
    assert [e["name"] for e in w.exercises] == ["Dumbbell curls", "dumbbell press"]   # curls are their own lift
    _log(u.id, date=day, exercises=[{"name": "Dumbbell curls", "sets": 3, "reps": 12, "weight": 20}])
    _log(u.id, date=day, exercises=[{"name": "Dumbbell fly", "sets": 3, "reps": 12, "weight": 20}])
    (w,) = _rows(db, u.id)
    assert [e["name"] for e in w.exercises] == ["Dumbbell curls", "dumbbell press", "Dumbbell fly"]


def test_the_fill_helper_keeps_anything_with_numbers():
    from agent_tools import _fill_placeholders
    assert _fill_placeholders([{"name": "Bench", "weight": 135}, {"name": "kettlebell work"}],
                              [{"name": "Kettlebell swing", "sets": 3}]) == (
        [{"name": "Bench", "weight": 135}, {"name": "kettlebell work"}], [])
    assert _fill_placeholders([{"name": "upper body"}], [{"name": "Bench press", "sets": 3}]) == ([{"name": "upper body"}], [])
    assert _fill_placeholders([{"name": "kettlebell routine"}], [{"name": "Kettlebell swing"}]) == (
        [{"name": "kettlebell routine"}], [])                                          # names only in: nothing to fill


def test_same_day_logs_still_merge_as_before(db):
    u = make_user(db, onboarding_step=3, current_split="ppl")
    _log(u.id, exercises=[{"name": "kettlebell routine"}])
    out = _log(u.id, exercises=[{"name": "Kettlebell swing", "sets": 5, "reps": 10}])
    (w,) = _rows(db, u.id)
    # a same-day log keeps the same-day reading: added beside, not filled in
    assert [e["name"] for e in w.exercises] == ["kettlebell routine", "Kettlebell swing"]
    assert out == f"ok: added 1 exercises to today's logged session (id={w.id}, 2 total)"


def test_todays_date_passed_explicitly_lands_on_todays_session(db):
    u = make_user(db, onboarding_step=3, current_split="ppl")
    today = datetime.now(ZoneInfo(u.user_timezone)).date().isoformat()
    _log(u.id, split_day="pull", exercises=[{"name": "Lat pulldown", "sets": 3, "reps": 10, "weight": 90}])
    out = _log(u.id, date=today, split_day="pull", exercises=[{"name": "Face pull", "sets": 2, "reps": 15, "weight": 30}])
    (w,) = _rows(db, u.id)
    assert [e["name"] for e in w.exercises] == ["Lat pulldown", "Face pull"]
    assert "today's pull session already logged" in out and f"id={w.id}" in out
