"""RECENT WORKOUTS shows what is in each row it lists (agent_loop._workout_contents).

Production 2026-12-28: the coach logged a "kettlebell routine" with the note "exercises not given yet", then hours
later asked whether the kettlebell routine was still coming and said it would log it once it knew what was in it.
The block printed only "[id N] <date> (logged)": id, date and type. It could not see the row it had written. Meals
have always shown their description; a workout now shows its exercises, their numbers and its note, kept short.
"""
from __future__ import annotations

import types

from tests.factories import make_user


def _w(**kw):
    base = {"workout_type": "logged", "exercises": None, "user_notes": None}
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_a_row_with_no_exercises_shows_its_note():
    from agent_loop import _workout_contents
    out = _workout_contents(_w(exercises=[{"name": "kettlebell routine"}],
                               user_notes="done after the incline walk, exercises not given yet"))
    assert out == "logged: kettlebell routine (note: done after the incline walk, exercises not given yet)"


def test_exercises_carry_their_numbers_and_the_list_is_capped():
    from agent_loop import WORKOUT_ROW_EXERCISES, _workout_contents
    rows = [{"name": f"lift {i}", "sets": 3, "reps": 8, "weight": 100 + i} for i in range(WORKOUT_ROW_EXERCISES + 2)]
    out = _workout_contents(_w(workout_type="full_body", exercises=rows))
    assert out.startswith("full body: lift 0 3x8 at 100 lb, lift 1 3x8 at 101 lb")
    assert f"lift {WORKOUT_ROW_EXERCISES - 1} " in out and f"lift {WORKOUT_ROW_EXERCISES} " not in out
    assert out.endswith("+2 more")
    out = _workout_contents(_w(workout_type="cardio", exercises=[{"name": "incline walk", "duration_min": 30}]))
    assert out == "cardio: incline walk 30 min"
    held = _workout_contents(_w(workout_type="pull", exercises=[{"name": "max hang", "sets": 4, "kind": "hold",
                                                                 "text": "7 s ×4"}], user_notes="card session #12"))
    assert held == "pull: max hang 7 s ×4 (note: from the workout card)"


def test_nothing_written_and_a_long_note_stay_short():
    from agent_loop import WORKOUT_ROW_NOTE_CHARS, _workout_contents
    assert _workout_contents(_w(workout_type="push")) == "push: no exercises written"
    out = _workout_contents(_w(exercises=[{"name": "run"}], user_notes="word " * 60))
    note = out.split("(note: ", 1)[1]
    assert note.endswith("…)") and len(note) <= WORKOUT_ROW_NOTE_CHARS + 3
    assert _workout_contents(_w(exercises=["not a dict", {"sets": 3}, {"name": "row"}])) == "logged: row"


def test_the_block_in_the_context_shows_the_row_contents(db):
    from agent_loop import build_loop_context
    from models import User, Workout, get_session
    user = make_user(db, onboarding_step=3)
    db.add(Workout(user_id=user.id, workout_type="logged", exercises=[{"name": "kettlebell routine"}],
                   user_notes="exercises not given yet", completed=True))
    db.add(Workout(user_id=user.id, workout_type="push", completed=True,
                   exercises=[{"name": "bench press", "sets": 3, "reps": 5, "weight": 135}]))
    db.commit()
    s = get_session()
    try:
        ctx = build_loop_context(s.get(User, user.id), s)
    finally:
        s.close()
    block = ctx.split("## RECENT WORKOUTS", 1)[1].split("\n## ", 1)[0]
    assert "logged: kettlebell routine (note: exercises not given yet)" in block
    assert "push: bench press 3x5 at 135 lb" in block
    assert "(logged)" not in block and "(push)" not in block
