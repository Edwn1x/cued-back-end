"""Someone trying to lose weight is not told to step UP from what they say they eat.

Build simulations, 2026-12-04 (three runs): a person whose goal is to lose 15 lbs guessed they
eat "1.5-2k". The coach had just said their day looked closer to 2,500. The close then said
"You're at about 1750 cal now, so 2100 cal and 116g protein a day to start — your stats say more
like 2150 and 145g eventually, we step up to it as the scale moves."

The step-up from reported intake (2026-10-27, user 77) exists for people GAINING: a target far
above what they eat is the one they cannot afford or stomach. Founder, 2026-12-05: no step-up
at all on a weight-loss goal. On a cut the first target is the computed deficit, at full protein.
This reverses #274's "ramp applies on a cut too".
"""
from __future__ import annotations

from types import SimpleNamespace as NS

import config
from macro_calculator import calculate_targets

CUT = dict(height_ft=5, height_in=7, weight_lbs=145, age=20, gender="male", goal="fat_loss",
           workout_days="3", avg_steps=5000, experience="none")


def _u(**kw):
    return NS(**{**CUT, **kw})


def test_a_cut_is_not_stepped_up_from_a_low_guess():
    full = calculate_targets(_u(reported_intake=None))
    t = calculate_targets(_u(reported_intake=1750))
    assert t["goal_pct"] < 0                              # it is a cut
    assert t["ramp"] is None
    assert (t["calories"], t["protein"]) == (full["calories"], full["protein"])


def test_not_even_when_they_report_eating_very_little():
    """#274's case (230 lb, says 1200): the cut target stands. The coach talks about the gap."""
    full = calculate_targets(_u(weight_lbs=230, reported_intake=None))
    t = calculate_targets(_u(weight_lbs=230, reported_intake=1200))
    assert t["ramp"] is None and t["calories"] == full["calories"]


def test_someone_gaining_is_still_stepped_up():
    t = calculate_targets(_u(goal="muscle_building,strength", height_ft=6, height_in=2, weight_lbs=165, age=22,
                             workout_days="6", avg_steps=7000, reported_intake=2000))
    assert t["goal_pct"] > 0 and t["ramp"] and t["ramp"]["from_intake"] == 2000 and t["calories"] == 2400


def test_switched_off_a_cut_is_stepped_up_as_before(monkeypatch):
    monkeypatch.setattr(config, "TARGET_RAMP_GAIN_ONLY_ENABLED", False)
    assert calculate_targets(_u(weight_lbs=230, reported_intake=1200))["ramp"] is not None
