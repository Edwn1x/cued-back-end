"""The plan, together (FIRST_PLAN_ENABLED; founder 2026-12-15).

"we can give them a number from the start, but we also tell them to take it with a grain of salt for now since that
number is based off a formula and not actually tailored to them and once we see how they eat and live for a while we can
set a plan in motion for real change." Close wording approved as written ("this is good").
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.tier1.test_day_one_observe import _flags, card, sequence, _row  # noqa: F401
from tests.tier1.test_week_one_close import _ready, _close, _bodies
from tests.factories import make_user


@pytest.fixture
def plan(monkeypatch):
    monkeypatch.setattr(config, "FIRST_PLAN_ENABLED", True)
    monkeypatch.setattr(config, "EASY_NUMBERS_ENABLED", True)


@pytest.fixture
def as_before(monkeypatch):
    """The step as it was before the plan from facts (PLAN_FROM_FACTS_ENABLED, on for everyone since the 2026-12-29
    batch): a number averaged from the logged days, proposed by code. Still the code path with that switch off; the
    step as it is now is tests/tier1/test_plan_from_facts.py."""
    monkeypatch.setattr(config, "PLAN_FROM_FACTS_ENABLED", False)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _days(db, user, cals, pro=100):
    """One logged day per entry, ending yesterday."""
    from models import Meal
    from timefmt import local_day_bounds
    start_today, _ = local_day_bounds(user)
    for i, c in enumerate(reversed(cals)):
        at = start_today - timedelta(days=i) - timedelta(hours=6)
        db.add(Meal(user_id=user.id, description="a day's food", calories=c, protein_g=pro, eaten_at=at, logged_at=at, source="text"))
    db.commit()


def _provisional(db, days_ago=8, **over):
    import day_one
    kw = dict(onboarding_step=3, user_timezone="America/Los_Angeles")
    kw.update(over)
    u = make_user(db, **kw)
    day_one.start(u.id, now=_now() - timedelta(days=days_ago))
    return _row(db, u.id)


def test_the_close_gives_the_number_with_a_grain_of_salt(db, sms_capture, card, sequence, plan):
    import day_one
    u = _ready(db, reported_intake=None)
    _close(u)
    first = _bodies(sms_capture)[0]
    assert first.startswith("Here's a starting point: ") and "cal and " in first and "g protein a day." in first
    assert "Take it with a grain of salt for now, it's from a formula, not tailored to you yet." in first
    assert "we'll set a plan that's actually yours." in first
    st = (_row(db, u.id).features_introduced or {}).get("day_one")
    assert st["mode"] == "provisional" and not st["told_at"]
    assert not day_one.settle(_row(db, u.id), db)                     # the close carries both numbers; still watching


def test_watching_until_enough_is_seen(db, plan, as_before):
    import day_one
    u = _provisional(db, days_ago=3, calorie_target=3000, protein_target=150, goal="muscle_building")
    _days(db, u, [2000, 2100])
    block = day_one.context_block(_row(db, u.id), db)
    assert "THEIR NUMBERS ARE A STARTING POINT, NOT THE PLAN YET" in block and "2 full days logged" in block
    assert "No \"short\", no \"over\"" in block


@pytest.mark.parametrize("goal,given,eats,want", [
    ("muscle_building", 3000, [2000, 2050, 2000, 2050, 2000], 2400),     # gaining: +20% of what they eat
    ("fat_loss", 1900, [2500, 2450, 2550, 2500, 2500], 2200),            # cutting, eats above: 300 under what they eat
    ("fat_loss", 1900, [1500, 1600, 1550, 1500, 1600], 1900),            # cutting, eats below: the number stands
])
def test_ready_after_five_full_days_with_a_plan_from_them(db, plan, as_before, goal, given, eats, want):
    import day_one
    u = _provisional(db, days_ago=6, calorie_target=given, protein_target=150, goal=goal)
    _days(db, u, eats)
    block = day_one.context_block(_row(db, u.id), db)
    assert "TIME TO SET THEIR PLAN TOGETHER" in block
    assert f"The plan you'd propose: {want:,} cal" in block
    assert "ask if they work. When they agree, call set_plan" in block


def test_a_week_in_with_three_days_is_enough(db, plan):
    import day_one
    u = _provisional(db, days_ago=8, calorie_target=3000, protein_target=150, goal="muscle_building")
    _days(db, u, [2000, 2100, 2050])
    assert "TIME TO SET THEIR PLAN TOGETHER" in day_one.context_block(_row(db, u.id), db)


def test_set_plan_sets_it_together_and_the_formula_leaves_it(db, plan, as_before):
    import day_one
    import macro_calculator as mc
    u = _provisional(db, days_ago=6, calorie_target=3000, protein_target=150, calorie_target_computed=3000,
                     protein_target_computed=150, goal="muscle_building", weight_lbs=143, height_ft=5, height_in=7,
                     age=23, gender="male", workout_days="6", targets_source="computed")
    _days(db, u, [2000, 2050, 2000, 2050, 2000])
    out = day_one.handle_set_plan(u.id, {})
    assert out.startswith("ok: their plan is 2,400 cal and 150g protein")
    row = _row(db, u.id)
    assert (row.calorie_target, row.protein_target, row.targets_source) == (2400, 150, "plan")
    assert not day_one.is_open(row) and row.reported_intake == 2020
    mc.recompute_targets(u.id)
    assert _row(db, u.id).calorie_target == 2400                      # a plan they agreed to is not overwritten
    assert day_one.handle_set_plan(u.id, {}).startswith("error")      # once


def test_their_own_number_within_reason(db, plan):
    import day_one
    u = _provisional(db, days_ago=6, calorie_target=3000, protein_target=150, goal="muscle_building")
    _days(db, u, [2000, 2050, 2000, 2050, 2000])
    assert day_one.handle_set_plan(u.id, {"calories": 4000}).startswith("error")
    assert day_one.handle_set_plan(u.id, {"calories": 2500}).startswith("ok: their plan is 2,500 cal")


def test_switch_off_keeps_day_one_as_it_was(db, monkeypatch):
    import day_one
    monkeypatch.setattr(config, "FIRST_PLAN_ENABLED", False)
    u = make_user(db, calorie_target=2300, protein_target=150)
    assert day_one.close_line(u, targets={"calories": 2300, "protein": 150}) in (day_one.LINE, day_one.LINE_TOMORROW)
    assert day_one.tools() == []
