"""A target change carries its real reason, and a program is offered, not imposed (live 2026-12-15, user 115)."""
from __future__ import annotations

import config
from tests.factories import make_user


def test_a_change_nothing_they_said_caused_says_so(db, monkeypatch):
    import macro_calculator as mc
    monkeypatch.setattr(config, "TRAINING_DAY_FACTORS_LOWER_ENABLED", True)
    u = make_user(db, workout_days="mon,tue,wed,thu,fri,sat", calorie_target=3500, protein_target=143,
                  targets_source="computed", goal="muscle_building", weight_lbs=143, height_ft=5, height_in=7, age=23,
                  gender="male", experience="intermediate")
    out = mc.apply_profile_fact(u.id, training_days=6)
    assert "already on file" in out and "moved from 3500" in out
    assert "nothing they told you changed" in out and "Do not give a reason about them" in out


def test_a_change_from_what_they_said_says_that(db, monkeypatch):
    import macro_calculator as mc
    u = make_user(db, workout_days="3", calorie_target=2400, protein_target=140, targets_source="computed",
                  goal="muscle_building", weight_lbs=150, height_ft=5, height_in=9, age=21, gender="male")
    out = mc.apply_profile_fact(u.id, training_days=6)
    assert "moved from" in out and "because of what they just told you" in out


def test_a_program_is_put_to_them_as_a_suggestion(db, monkeypatch):
    from agent_tools import handle_adjust_program
    monkeypatch.setattr(config, "PROGRAM_BUILDER_ENABLED", True, raising=False)
    u = make_user(db, workout_days="6", goal="muscle_building", experience="intermediate", equipment="full_gym")
    out = handle_adjust_program(u.id, {"days": ["mon", "tue", "wed", "thu", "fri", "sat"], "split": "ppl"})
    assert out.startswith("ok:") and "put it to them as what you'd suggest and ask if it works" in out
