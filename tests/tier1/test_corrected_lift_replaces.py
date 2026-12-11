"""A corrected lift replaces the entry it corrects (log_workout).

Live 2026-12-10 (user 103): "I did plate and 10 on each side" → logged bench 155. "Sorry I meant plate and 5 and I did
3 reps for 3 sets" → the coach said "I changed it to 145 for 3 sets of 3" and the workout held BOTH a 155 bench and
a 145 bench. A later report of an exercise already in today's session now updates that entry.
"""
from __future__ import annotations

from tests.factories import make_user


def _log(user_id, **tool_input):
    from agent_tools import handle_log_workout
    return handle_log_workout(user_id, tool_input)


def _rows(db, user_id):
    from models import Workout
    db.expire_all()
    return db.query(Workout).filter(Workout.user_id == user_id, Workout.deleted_at.is_(None)).order_by(Workout.id).all()


def test_the_live_case_a_corrected_bench_is_one_entry(db):
    u = make_user(db, onboarding_step=3, current_split="ppl")
    _log(u.id, split_day="push")                                                  # "Finished gym"
    _log(u.id, exercises=[{"name": "Bench press", "weight": 155}])                # "plate and 10 on each side"
    out = _log(u.id, split_day="push", exercises=[{"name": "bench press", "weight": 145, "sets": 3, "reps": 3}])
    (w,) = _rows(db, u.id)
    assert w.exercises == [{"name": "bench press", "weight": 145, "sets": 3, "reps": 3}]
    assert "updated bench press" in out and "replaced, not kept beside it" in out and "1 total" in out


def test_more_detail_fills_in_the_same_entry_and_new_lifts_are_added(db):
    u = make_user(db, onboarding_step=3, current_split="ppl")
    _log(u.id, split_day="pull", exercises=[{"name": "Lat pulldown", "weight": 90}, {"name": "Barbell row", "sets": 3, "reps": 8, "weight": 95}])
    out = _log(u.id, exercises=[{"name": "lat pulldown", "sets": 3, "reps": 10}, {"name": "Face pull", "sets": 2, "reps": 15, "weight": 30}])
    (w,) = _rows(db, u.id)
    assert w.exercises == [{"weight": 90, "name": "lat pulldown", "sets": 3, "reps": 10},        # the reps arrived later; the weight stays
                           {"name": "Barbell row", "sets": 3, "reps": 8, "weight": 95},
                           {"name": "Face pull", "sets": 2, "reps": 15, "weight": 30}]
    assert "added 1 exercises and updated lat pulldown" in out and "3 total" in out


def test_a_new_weight_does_not_inherit_the_old_weights_reps(db):
    from agent_tools import _merge_exercises
    merged, replaced = _merge_exercises([{"name": "Squat", "weight": 135, "sets": 3, "reps": 8}], [{"name": "squat", "weight": 155}])
    assert merged == [{"name": "squat", "weight": 155}] and replaced == ["squat"]


def test_a_variant_is_its_own_exercise_and_a_plain_add_reads_as_before(db):
    from agent_tools import _merge_exercises
    merged, replaced = _merge_exercises([{"name": "Squat", "weight": 135}], [{"name": "Goblet squat", "weight": 40}])
    assert len(merged) == 2 and replaced == []
    u = make_user(db, onboarding_step=3, current_split="ppl")
    _log(u.id, split_day="legs", exercises=[{"name": "Squat", "weight": 135}])
    out = _log(u.id, exercises=[{"name": "Leg press", "weight": 180}])
    assert out.startswith("ok: added 1 exercises to today's legs session") and "updated" not in out


def test_the_same_lift_twice_in_one_report_keeps_the_last_and_strings_still_work():
    from agent_tools import _merge_exercises
    merged, replaced = _merge_exercises([], [{"name": "Bench", "weight": 135}, {"name": "bench", "weight": 145}])
    assert merged == [{"name": "bench", "weight": 145}] and replaced == ["bench"]
    merged, replaced = _merge_exercises(["pushups"], ["pullups"])
    assert merged == ["pushups", "pullups"] and replaced == []
