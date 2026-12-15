"""Lower activity factors for training days listed on the form (TRAINING_DAY_FACTORS_LOWER_ENABLED).

Live 2026-12-12 to 12-14: four new sign-ups who listed 4+ training days got first targets the founder
called "too high for everyone" (Aadish, 5'4"/125, 4 days: 2,850; the coach told him he was "700 under").
"""
from types import SimpleNamespace

import pytest

import config
import macro_calculator as mc


def _user(**kw):
    base = dict(id=1, weight_lbs=170, height_ft=5, height_in=10, age=20, gender="male", workout_days="4",
                goal="strength", experience="intermediate", avg_steps=None, body_fat_pct=None,
                reported_intake=None, reported_maintenance=None, features_introduced={})
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("days,factor", [(0, 1.3), (1, 1.3), (2, 1.35), (3, 1.4), (4, 1.4), (5, 1.45), (6, 1.5), (7, 1.5)])
def test_table(days, factor):
    assert mc.training_day_factor(days) == factor


def test_switch_off_keeps_the_old_table(monkeypatch):
    monkeypatch.setattr(config, "TRAINING_DAY_FACTORS_LOWER_ENABLED", False, raising=False)
    t = mc.calculate_targets(_user())
    assert round(t["tdee"] / t["bmr"], 2) == 1.55


def test_switch_on_lowers_maintenance_for_listed_days(monkeypatch):
    monkeypatch.setattr(config, "TRAINING_DAY_FACTORS_LOWER_ENABLED", False, raising=False)
    old = mc.calculate_targets(_user())
    monkeypatch.setattr(config, "TRAINING_DAY_FACTORS_LOWER_ENABLED", True, raising=False)
    new = mc.calculate_targets(_user())
    assert round(new["tdee"] / new["bmr"], 2) == 1.4
    assert new["calories"] < old["calories"]
    assert new["bmr"] == old["bmr"]


def test_steps_still_decide(monkeypatch):
    monkeypatch.setattr(config, "TRAINING_DAY_FACTORS_LOWER_ENABLED", True, raising=False)
    t = mc.calculate_targets(_user(avg_steps=11000))
    assert round(t["tdee"] / t["bmr"], 2) == 1.55          # steps bucket, not the training-day table


def test_floor_still_holds(monkeypatch):
    monkeypatch.setattr(config, "TRAINING_DAY_FACTORS_LOWER_ENABLED", True, raising=False)
    t = mc.calculate_targets(_user(weight_lbs=100, height_ft=5, height_in=0, gender="female", goal="fat_loss",
                                   workout_days="0", age=30))
    assert t["calories"] >= mc.CALORIE_FLOOR
