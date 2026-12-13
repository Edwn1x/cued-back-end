"""The plan beside what they actually eat, their floors, and one principle for when the two stay apart (off_plan.py).

Production 2026-12-10 to 12-12 (user 128): target 1,900 cal / 125g, eating 1,000 to 1,500 and 53 to 63g a day, and
told how far short she was in every log and recap. Founder: "we cant force feed her. so then the next best thing to
do is make sure she's staying relatively healthy while shes trying to acheive her goal."
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

KATE = dict(name="kate", onboarding_step=3, age=18, gender="female", height_ft=5, height_in=5, weight_lbs=125,
            goal="fat_loss,muscle_building", experience="beginner", workout_days="mon,wed,fri",
            calorie_target=1900, protein_target=125, user_timezone="America/Los_Angeles")


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "OFF_PLAN_FLOORS_ENABLED", True)


def _eat(db, u, days_ago, cal, pro, items=3):
    from models import Meal
    from timefmt import local_day_bounds
    start_today, _ = local_day_bounds(u)
    at = start_today - timedelta(days=days_ago) + timedelta(hours=13)
    for i in range(items):
        c = cal // items + (cal % items if i == 0 else 0)             # the day adds up to exactly what was asked
        p = pro // items + (pro % items if i == 0 else 0)
        db.add(Meal(user_id=u.id, description=f"meal {i}", calories=c, protein_g=p,
                    eaten_at=at + timedelta(hours=i * 3), logged_at=at + timedelta(hours=i * 3), source="text"))
    db.commit()


def test_her_floors_come_from_the_calculators_own_rules(db, on):
    import macro_calculator as mc
    import off_plan
    u = make_user(db, **KATE)
    fl = off_plan.floors(u, db)
    t = mc.calculate_targets(u, db)
    assert fl["calories"] == max(mc.CALORIE_FLOOR, int(round(t["bmr"] * mc.CUT_INTAKE_FLOOR_X_BMR / 50.0) * 50)) == 1500
    assert fl["protein"] == mc.protein_pick_bounds(u, t)[0] == 90
    assert off_plan.floors(make_user(db, onboarding_step=3, phone="+15550009001", height_ft=None, weight_lbs=None), db) is None


def test_three_days_well_under_and_the_coach_gets_the_days_the_floors_and_the_principle(db, on):
    import off_plan
    u = make_user(db, **KATE)
    _eat(db, u, 3, 1502, 63, items=4)
    _eat(db, u, 2, 1330, 53)
    _eat(db, u, 1, 1020, 62)
    f = off_plan.facts(u, db)
    assert (f["n"], f["under_target"], f["under_protein_target"], f["apart"]) == (3, 3, 3, True)
    assert (f["under_calorie_floor"], f["under_protein_floor"], f["floor_run"]) == (2, 3, 2)
    block = off_plan.context_block(u, db)
    assert "Targets: 1,900 cal and 125g protein" in block
    assert block.count(" cal / ") == 3 and "1,330 cal / 5" in block
    assert "1,500 cal and 90g protein" in block and "2 in a row up to yesterday" in block
    assert "Stop restating the calorie target" in block and "Hold the floors" in block and "outranks the goal" in block


def test_someone_eating_to_plan_gets_the_facts_without_the_principle(db, on):
    import off_plan
    u = make_user(db, **KATE)
    for d, cal in ((3, 1850), (2, 1790), (1, 1400)):
        _eat(db, u, d, cal, 110)
    f = off_plan.facts(u, db)
    assert f["under_target"] == 1 and f["apart"] is False
    block = off_plan.context_block(u, db)
    assert "Their floors" in block and "Stop restating" not in block
    assert off_plan.recap_note(u, db) is None


def test_two_logged_days_are_not_enough_and_a_day_of_not_logging_is_not_a_day_of_not_eating(db, on):
    import off_plan
    u = make_user(db, **KATE)
    _eat(db, u, 2, 1100, 50)
    _eat(db, u, 1, 1200, 50)
    assert off_plan.facts(u, db)["apart"] is False
    _eat(db, u, 3, 210, 5, items=1)                        # a banana and nothing else logged that day
    f = off_plan.facts(u, db)
    assert f["n"] == 2 and f["apart"] is False
    _eat(db, u, 0, 400, 10)                                # today is not over, so it is not counted
    assert off_plan.facts(u, db)["n"] == 2


def test_the_block_sits_under_the_days_totals_and_the_recap_is_told_not_to_restate_the_gap(db, on):
    import day_recap
    import off_plan
    from agent_loop import build_loop_context
    u = make_user(db, **KATE)
    for d, cal, pro in ((3, 1502, 63), (2, 1330, 53), (1, 1020, 62)):
        _eat(db, u, d, cal, pro)
    ctx = build_loop_context(u, db)
    assert ctx.index("## TODAY'S TOTALS") < ctx.index("## THE PLAN AND WHAT THEY ACTUALLY EAT")
    _eat(db, u, 0, 900, 40)
    note = off_plan.recap_note(u, db)
    assert "Do NOT write how far short" in note and "1,500 cal and 90g" in note and 'Never use the word "floor"' in note
    rendered = day_recap.render(day_recap.facts(db, u))
    assert "HOW TO TREAT THOSE TOTALS TONIGHT" in rendered and note in rendered


def test_no_targets_nothing_logged_or_switched_off_says_nothing(db, monkeypatch):
    import off_plan
    from agent_loop import build_loop_context
    monkeypatch.setattr(config, "OFF_PLAN_FLOORS_ENABLED", True)
    u = make_user(db, **KATE)
    assert off_plan.context_block(u, db) is None                       # nothing logged
    for d in (3, 2, 1):
        _eat(db, u, d, 1100, 50)
    v = make_user(db, **dict(KATE, phone="+15550009002", calorie_target=None, protein_target=None))
    assert off_plan.context_block(v, db) is None
    monkeypatch.setattr(config, "OFF_PLAN_FLOORS_ENABLED", False)
    assert off_plan.context_block(u, db) is None and off_plan.recap_note(u, db) is None
    assert "THE PLAN AND WHAT THEY ACTUALLY EAT" not in build_loop_context(u, db)


def test_the_floor_uses_the_plain_resting_formula_not_the_athlete_one(db, on):
    """Live 2026-12-13 (user 132): seven training days ticked on the form chose the athlete formula, and the floor
    came out at 2,200 against a 2,300 target."""
    import macro_calculator as mc
    import off_plan
    u = make_user(db, name="fernando", onboarding_step=3, age=21, gender="male", height_ft=5, height_in=8, weight_lbs=170,
                  goal="fat_loss,strength", experience="intermediate", workout_days="mon,tue,wed,thu,fri,sat,sun",
                  calorie_target=2300, protein_target=164, user_timezone="America/Los_Angeles")
    assert mc.calculate_targets(u, db)["bmr_formula"] == "ten_haaf"
    assert off_plan.floors(u, db)["calories"] == 1950


def test_days_in_a_row_under_the_floor_are_said_even_when_the_target_sits_close_to_it(db, on):
    import off_plan
    u = make_user(db, **dict(KATE, calorie_target=1500, protein_target=118))      # a target near her 1,500 floor
    for d, cal in ((6, 2100), (5, 1600), (4, 1550), (3, 1290), (2, 1293), (1, 1300)):
        _eat(db, u, d, cal, 90)
    f = off_plan.facts(u, db)
    assert f["apart"] is False and f["floor_run"] == 3
    block = off_plan.context_block(u, db)
    assert "3 logged days in a row under the calorie floor" in block and "not only what they logged" in block
    assert "Stop restating the calorie target" not in block
