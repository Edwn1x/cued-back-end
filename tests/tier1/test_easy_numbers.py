"""Easy numbers to remember (EASY_NUMBERS_ENABLED). Founder 2026-12-15: "we should give people easy numbers to
remember", and of protein "just so its an easy number to remember and it gives him some wiggle room too"."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import config
import macro_calculator as mc


@pytest.mark.parametrize("raw,easy", [(2424, 2400), (2450, 2500), (2550, 2600), (3049, 3000), (1320, 1400)])
def test_calories_to_the_nearest_100_never_under_the_floor(raw, easy):
    assert mc.easy_calories(raw) == easy


@pytest.mark.parametrize("raw,easy", [(143, 150), (140, 140), (114, 120), (101, 110)])
def test_protein_up_to_the_next_10(raw, easy):
    assert mc.easy_protein(raw) == easy


def _u(**kw):
    base = dict(id=1, weight_lbs=143, height_ft=5, height_in=7, age=23, gender="male", workout_days="6",
                goal="muscle_building", experience="intermediate", avg_steps=None, body_fat_pct=None,
                reported_intake=None, reported_maintenance=None, features_introduced={})
    base.update(kw)
    return SimpleNamespace(**base)


def test_computed_targets_are_easy_numbers_with_the_switch(monkeypatch):
    monkeypatch.setattr(config, "EASY_NUMBERS_ENABLED", True)
    t = mc.calculate_targets(_u())
    assert t["calories"] % 100 == 0 and t["protein"] % 10 == 0
    t = mc.calculate_targets(_u(reported_intake=2020))
    assert t["calories"] == 2400 and t["protein"] % 10 == 0 and t["ramp"]["full_calories"] % 100 == 0


def test_switch_off_is_unchanged(monkeypatch):
    monkeypatch.setattr(config, "EASY_NUMBERS_ENABLED", False)
    t = mc.calculate_targets(_u(reported_intake=2020))
    assert t["calories"] == 2400 or t["calories"] % 50 == 0
    assert mc.ramp_cap(2020) == 2400
