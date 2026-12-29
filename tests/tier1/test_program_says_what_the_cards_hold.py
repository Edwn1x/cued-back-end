"""The coach's words, the program, the first card and the page say the same workout.

Production 2026-12-29 (a simulated sign-up on the live path, a made-up person, Maya): the form said a full gym; she then
texted that she mostly uses machines with a friend. The coach planned her leg press, leg curl, chest press and seated
row in words, while her program, her first card and the next workout on her page were barbell squat, bench, row,
overhead press and RDL, because they all read users.equipment and the coach had no way to set it. And the week text
said "How it moves: 3x10-12" (a number by level that no card ever used) while the card was 3x5 squats.

  - set_what_they_train takes `equipment` (full_gym, machines, bodyweight); it writes the column and, when they have a
    program, builds it again on the same days, so the cards, the program and the page follow it
  - the program's sets and reps are read from the rows its cards are made from
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user

MAYA = dict(onboarding_step=3, name="Maya", age=20, gender="female", height_ft=5, height_in=5, weight_lbs=130,
            goal="muscle_building", experience="none", equipment="full_gym", occupation="student",
            workout_days="mon,wed,fri", workout_time="17:00", preferred_channel="imessage",
            user_timezone="America/Los_Angeles")
WORDS = "mostly using machines with a friend at the campus rec"


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "WHAT_THEY_TRAIN_ENABLED", True)
    monkeypatch.setattr(config, "PROGRAM_BUILDER_ENABLED", True)


def _row(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


def test_the_coach_sets_machines_and_the_program_cards_follow(db):
    import what_they_train as wtt
    from workouts.program import apply_program
    from workouts.templates import day_template
    u = make_user(db, **MAYA)
    prog = apply_program(u.id)
    assert prog["exercises"]["full_body"][:2] == ["squat", "bench press"]
    out = wtt.handle_set_what_they_train(u.id, {"their_words": WORDS, "what": "lifting, mostly machines",
                                                "where": "campus rec", "lifting_program": True,
                                                "equipment": "machines"})
    assert out.startswith("ok: saved") and "Equipment is machines now (was full_gym)" in out, out
    assert "leg press" in out and "chest press machine" in out, out
    row = _row(db, u.id)
    assert row.equipment == "machines"
    assert row.program["equipment"] == "machines"
    assert row.program["exercises"]["full_body"][:2] == ["leg press", "chest press machine"]
    assert list(row.program["days"]) == list(prog["days"])                  # same days, built again
    assert [t.label for t in day_template(row, "full_body")][:2] == ["leg press", "chest press machine"]
    assert row.program["scheme"]["sets"] == 3 and row.program["scheme"]["reps"] == "10-12"


def test_equipment_alone_is_saved_and_the_same_value_changes_nothing(db):
    import what_they_train as wtt
    u = make_user(db, **MAYA)
    assert wtt.handle_set_what_they_train(u.id, {"their_words": "i just do push ups in my room",
                                                 "equipment": "bodyweight"}).startswith("ok: saved (equipment)")
    assert _row(db, u.id).equipment == "bodyweight"
    assert wtt.handle_set_what_they_train(u.id, {"their_words": "yeah no gym",
                                                 "equipment": "bodyweight"}).startswith("ok: nothing changed")
    assert wtt.handle_set_what_they_train(u.id, {"their_words": "a home rack", "equipment": "home_rack"}).startswith("error:")
    assert _row(db, u.id).equipment == "bodyweight"


def test_no_program_yet_means_nothing_is_built(db):
    import what_they_train as wtt
    u = make_user(db, **MAYA)
    r = wtt.save(u.id, their_words=WORDS, equipment="machines")
    assert r["ok"] and r["program"] is None and _row(db, u.id).program in (None, {})


@pytest.mark.parametrize("equipment", ["full_gym", "machines", "bodyweight"])
def test_how_it_moves_says_the_sets_and_reps_on_the_cards(equipment):
    from types import SimpleNamespace as NS
    from workouts.program import build_program, program_brief, scheme_words
    from workouts.templates import day_template
    u = NS(name="Maya", experience="none", goal="muscle_building", equipment=equipment, workout_days="mon,wed,fri",
           workout_time="17:00", workout_times=None, confirmed_training_days=None, current_split="none",
           split_days=None, custom_templates=None, user_timezone="America/Los_Angeles", injuries=None,
           user_profile_memory=None)
    p = build_program(u)
    rows = [t for k in p["cycle"] for t in day_template(u, k) if not t.label.endswith("(sec)")]
    sets, reps = {t.sets for t in rows}, {t.reps for t in rows}
    lo_hi = lambda v: str(min(v)) if len(v) == 1 else f"{min(v)} to {max(v)}"   # noqa: E731
    assert scheme_words(p["scheme"]) == f"{lo_hi(sets)} sets of {lo_hi(reps)}"
    assert program_brief(u, p)[2].startswith(f"How it moves: {lo_hi(sets)} sets of {lo_hi(reps)}.")


def test_the_tool_offers_equipment():
    import what_they_train as wtt
    props = wtt.SET_WHAT_THEY_TRAIN_TOOL["input_schema"]["properties"]
    assert props["equipment"]["enum"] == ["full_gym", "machines", "bodyweight"]
    assert "equipment" not in wtt.SET_WHAT_THEY_TRAIN_TOOL["input_schema"]["required"]
