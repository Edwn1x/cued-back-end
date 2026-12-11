"""What they eat is read off their log, not asked (intake_from_logs.py, INTAKE_FROM_LOGS_ENABLED).

Founder, 2026-12-10: "do we really need to keep asking the 'do you know how many cals you normally eat?' i feel like
no one has known and we can find a better approach for this that isnt blocking the complete set up thing".
In the week to 12-10 the question went out five times: two "No idea", three never answered, and it was the last
thing between each of them and a finished setup.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _day(db, user, days_ago, meals):
    """meals: [(hour offset into the day, calories, protein)]."""
    from models import Meal
    from timefmt import local_day_bounds
    start, _ = local_day_bounds(user)
    for hour, cal, pro in meals:
        at = start - timedelta(days=days_ago) + timedelta(hours=hour)
        db.add(Meal(user_id=user.id, description="meal", calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="text"))
    db.commit()


FULL = [(8, 400, 25), (13, 600, 35), (19, 700, 40)]          # 1,700 cal, 100g protein


def test_setup_no_longer_waits_on_the_question_only_with_the_switch(db, monkeypatch):
    import onboarding_agent as oa
    u = make_user(db, onboarding_step=2, reported_intake=None)
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", False)
    assert "current_intake" in [f[0] for f in oa._get_missing_fields(u)]
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    assert "current_intake" not in [f[0] for f in oa._get_missing_fields(u)]


def test_three_full_days_give_their_real_average_and_today_is_left_out(db, monkeypatch):
    import intake_from_logs as il
    from models import get_session, User
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    u = make_user(db, onboarding_step=3, calorie_target=2450, protein_target=125, reported_intake=None,
                  user_timezone="America/Los_Angeles")
    for d in (1, 2, 3):
        _day(db, u, d, FULL)
    _day(db, u, 0, [(1, 3000, 10)])                                # today is not over: never part of the average
    s = get_session()
    try:
        user = s.get(User, u.id)
        assert il.observed(user, s) == {"days": 3, "calories": 1700, "protein": 100}
        line = il.fact_line(user, s)
    finally:
        s.close()
    assert "3 full days" in line and "averaging 1,700 cal and 100g protein" in line and "they were never asked" in line
    assert "Their target is 2,450, 750 above that" in line and "set_targets (current_intake)" in line


def test_a_day_with_one_snack_is_not_what_they_eat(db, monkeypatch):
    """Otherwise someone who logs only dinner reads as eating 600 a day."""
    import intake_from_logs as il
    from models import get_session, User
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    u = make_user(db, onboarding_step=3, calorie_target=2200, reported_intake=None, user_timezone="America/Los_Angeles")
    _day(db, u, 1, FULL)
    _day(db, u, 2, FULL)
    _day(db, u, 3, [(19, 600, 30)])                                # one meal
    _day(db, u, 4, [(12, 300, 10), (12.5, 200, 5), (13, 100, 2)])  # three items, one sitting
    s = get_session()
    try:
        user = s.get(User, u.id)
        assert il.observed(user, s) is None                        # only two full days
        line = il.fact_line(user, s)
    finally:
        s.close()
    assert "nobody has asked them how much they eat" in line and "a starting number" in line


def test_a_close_target_is_said_to_be_close_and_a_stated_number_wins(db, monkeypatch):
    import intake_from_logs as il
    from models import get_session, User
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    u = make_user(db, onboarding_step=3, calorie_target=1800, reported_intake=None, user_timezone="America/Los_Angeles")
    told = make_user(db, onboarding_step=3, calorie_target=2400, reported_intake=2000, user_timezone="America/Los_Angeles")
    for d in (1, 2, 3):
        _day(db, u, d, FULL)
        _day(db, told, d, FULL)
    s = get_session()
    try:
        assert "Their target of 1,800 is close to it" in il.fact_line(s.get(User, u.id), s)
        assert il.fact_line(s.get(User, told.id), s) is None       # they said what they eat: that line is already shown
    finally:
        s.close()


def test_switch_off_nothing_is_added_and_the_line_reaches_the_coach_when_on(db, monkeypatch):
    import intake_from_logs as il
    from agent_loop import build_loop_context
    from models import get_session, User
    u = make_user(db, onboarding_step=3, calorie_target=2450, reported_intake=None, user_timezone="America/Los_Angeles")
    for d in (1, 2, 3):
        _day(db, u, d, FULL)
    s = get_session()
    try:
        monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", False)
        assert il.fact_line(s.get(User, u.id), s) is None
        assert "from their own log" not in build_loop_context(s.get(User, u.id), s)
        monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
        assert "from their own log: 3 full days" in build_loop_context(s.get(User, u.id), s)
    finally:
        s.close()
