"""The last 7 days side by side, and how much the coach actually knows (week_review.py).

Production 2026-12-05 to 12-13 (user 108): the coach answered each night on its own and never put the days side by
side, told her "your weight has held at 110 on about 2,100 a day" on one weigh-in and an intake she had only said,
and put "lose 15 pounds" on file in a minute with no why and no history.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

H = dict(name="h", onboarding_step=3, age=19, gender="female", height_ft=5, height_in=0, weight_lbs=110, goal="fat_loss",
         experience="advanced", calorie_target=1850, protein_target=110, reported_intake=2150, user_timezone="America/Los_Angeles")
NIGHT = (("popcorn bowl with cotija", 380, 14), ("3 cups nonfat greek yogurt", 400, 70), ("popcorn bowl with cotija", 380, 14),
         ("12 carrots", 300, 7), ("Nick's ice cream pint", 360, 11))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "WEEK_REVIEW_FACTS_ENABLED", True)


def _week(db, u, nights=(1, 2, 3, 4, 5, 6), weighins=(0,)):
    from models import Meal, WeightLog
    from timefmt import local_day_bounds
    start_today, _ = local_day_bounds(u)
    for d in nights:
        for i, (desc, cal, pro) in enumerate(NIGHT):
            at = start_today - timedelta(days=d) + timedelta(hours=21, minutes=40 * i)
            db.add(Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="text"))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for d in weighins:
        db.add(WeightLog(user_id=u.id, weight_lbs=110, weighed_at=now - timedelta(days=d)))
    db.commit()


def test_the_days_side_by_side_with_when_they_ate_and_what_repeats(db, on):
    import week_review
    u = make_user(db, **H)
    _week(db, u)
    block = week_review.context_block(u, db)
    assert block.startswith("## THE LAST 7 DAYS, AND HOW MUCH YOU ACTUALLY KNOW")
    days = block.split("- Days: ")[1].split("\n")[0]
    assert days.count("1,820 cal / 116g, 5 items, 9pm–11:40pm") == 6 and days.count("nothing logged") == 1
    assert "popcorn (6 days, about 2 a day)" in block and "nonfat greek yogurt (6 days)" in block and "carrots (6 days)" in block
    assert "Training LOGGED with you this week: nothing. That is what is logged, not necessarily what they did" in block


def test_it_knows_one_weigh_in_is_not_a_trend_and_a_said_intake_is_not_a_seen_one(db, on):
    import week_review
    u = make_user(db, **H)
    _week(db, u, weighins=(0,))
    block = week_review.context_block(u, db)
    assert "1 weigh-in on file" in block and "not enough for a weight trend: the app needs 3 over 10+ days" in block
    assert "The 2,150 cal a day on file is what they SAID they eat" in block
    assert "one weigh-in isn't a trend yet" in block
    v = make_user(db, **dict(H, phone="+15550008001", reported_intake=None))
    _week(db, v, weighins=(0, 6, 13))
    block = week_review.context_block(v, db)
    assert "3 weigh-ins on file over 13 days, enough for a weight trend" in block and "SAID" not in block


def test_what_is_not_known_about_their_goal_is_listed(db, on, monkeypatch):
    import goals
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)
    monkey_now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = make_user(db, **dict(H, goal_record={"destination": "Lose 15 pounds", "by": "2027-05-14", "status": "active",
                                             "set_at": monkey_now.isoformat(), "reviewed_at": monkey_now.isoformat(),
                                             "month": {"text": "", "by": "2027-01-10"}, "week": {"text": "log nightly", "by": "2026-12-20"}}))
    block = goals.context_block(u, session=db)
    assert "- not known yet: why it matters to them; what they have tried before and how it went" in block
    assert "know where that number comes from" in block


def test_nothing_without_a_log_before_setup_or_with_the_switch_off(db, monkeypatch):
    import goals
    import week_review
    monkeypatch.setattr(config, "WEEK_REVIEW_FACTS_ENABLED", True)
    u = make_user(db, **H)
    assert week_review.context_block(u, db) is None                         # nothing logged this week
    _week(db, u)
    assert week_review.context_block(make_user(db, **dict(H, phone="+15550008002", onboarding_step=2)), db) is None
    monkeypatch.setattr(config, "WEEK_REVIEW_FACTS_ENABLED", False)
    assert week_review.context_block(u, db) is None


def test_food_names_group_the_same_food_across_days():
    from week_review import food_name
    assert food_name("3 cups nonfat greek yogurt") == food_name("Nonfat Greek yogurt, 4 cups") == "nonfat greek yogurt"
    assert food_name("popcorn bowl with cotija") == food_name("2nd popcorn bowl (your usual 8 cups + 1 oz cotija)") == "popcorn"
    assert food_name("3rd bowl of popcorn") == "popcorn"
