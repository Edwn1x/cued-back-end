"""Situations, not orders (founder 2026-12-16).

"Most misses were the coach following us, not misjudging." The evening protein order ("they're 33g short … say the gap
now") and the required water line are retired; the coach gets the situation instead: where the person is in their own
eating day, and where their water pings stand.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _meals(db, user, per_day, days=5):
    """per_day: [(hours into the local day, calories, protein)], logged on each of the last `days` days."""
    from models import Meal
    from timefmt import local_day_bounds
    start_today, _ = local_day_bounds(user)
    for d in range(1, days + 1):
        for h, cal, pro in per_day:
            at = start_today - timedelta(days=d) + timedelta(hours=h)
            db.add(Meal(user_id=user.id, description="food", calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="text"))
    db.commit()


# Hours into HER day, which rolls over at 5am: a pastry at 6pm, then most of it from 10pm, the last near 3am.
LATE = [(13, 180, 20), (17, 600, 40), (20, 700, 50), (22, 500, 20)]
DAYTIME = [(8, 500, 30), (13, 700, 40), (19, 800, 50)]


def _at(user, hour):
    from timefmt import local_day_bounds
    start_today, _ = local_day_bounds(user)
    return start_today + timedelta(hours=hour)


def test_a_late_eater_at_8pm_has_most_of_her_day_ahead(db):
    import week_review
    u = make_user(db, day_reset_hour=5)
    _meals(db, u, LATE)
    f = week_review.eating_day(u, db, now=_at(u, 15.4))                       # 8:22pm
    assert f["days"] == 5 and f["share"] < 0.2
    line = week_review.eating_day_line(u, db, now=_at(u, 15.4))
    assert "have usually eaten about 10%" in line and "Most of today's food is probably still ahead" in line
    assert "running count, not their day" in line


def test_a_daytime_eater_at_8pm_is_about_done(db):
    import week_review
    u = make_user(db)
    _meals(db, u, DAYTIME)
    line = week_review.eating_day_line(u, db, now=_at(u, 20))
    assert "about 100%" in line and "Their day is usually about done by now" in line


def test_too_few_days_says_nothing(db):
    import week_review
    u = make_user(db)
    _meals(db, u, DAYTIME, days=2)
    assert week_review.eating_day_line(u, db) is None


def test_totals_give_targets_as_facts_and_the_eating_day(db, monkeypatch):
    from agent_loop import build_loop_context
    monkeypatch.setattr(config, "EATING_DAY_FACT_ENABLED", True)
    u = make_user(db, calorie_target=1850, protein_target=110)
    _meals(db, u, DAYTIME)
    ctx = build_loop_context(u, db)
    assert "their targets: 1,850 cal and 110g protein a day" in ctx
    assert "where they are in their eating day (from 5 logged days)" in ctx
    assert "remaining vs target" not in ctx
    monkeypatch.setattr(config, "EATING_DAY_FACT_ENABLED", False)
    assert "remaining vs target" in build_loop_context(u, db)


def test_the_log_result_gives_the_total_and_no_left_figure(db, monkeypatch):
    from agent_tools import _day_total_suffix
    u = make_user(db, calorie_target=1850, protein_target=110, calories_today=1040, protein_today=77)
    monkeypatch.setattr(config, "EATING_DAY_FACT_ENABLED", True)
    out = _day_total_suffix(u.id)
    assert "DAY TOTAL NOW: 1040 cal, 77g protein" in out
    assert "left" not in out and "short" not in out and "EVENING MEAL" not in out


def test_the_evening_order_is_off_by_default(db):
    from agent_tools import _day_total_suffix
    assert config.EVENING_PROTEIN_NUDGE_ENABLED is False
    u = make_user(db, calorie_target=1850, protein_target=110, calories_today=1040, protein_today=77)
    assert "EVENING MEAL" not in _day_total_suffix(u.id, now=datetime(2026, 12, 16, 4, 22))     # 8:22pm Pacific


# ── the morning water line is the coach's choice ─────────────────────────────────────────

def _water_ping(db, user):
    from models import Reminder
    db.add(Reminder(user_id=user.id, text="water", local_time="10:00", every_hours=2, source="offer", active=True,
                    fire_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)))
    db.commit()


@pytest.fixture
def water(monkeypatch):
    monkeypatch.setattr(config, "BRIEFING_WATER_COACH_DECIDES_ENABLED", True)
    monkeypatch.setattr(config, "QUIET_PINGS_STOP_ENABLED", True)


def test_the_coach_is_told_where_their_water_pings_stand(db, water):
    import heartbeat
    none, on, paused = make_user(db), make_user(db), make_user(db, features_introduced={"pings_stopped": {"at": "2026-12-16T10:00:00", "names": ["water"]}})
    _water_ping(db, on)
    _water_ping(db, paused)
    assert heartbeat._water_fact(none, db)[0] == "none"
    state, line = heartbeat._water_fact(on, db)
    assert state == "on" and "yours to include or leave" in line
    state, line = heartbeat._water_fact(paused, db)
    assert state == "paused" and "paused because they went quiet" in line


def test_nothing_is_required_and_nothing_is_added_back(db, water):
    import heartbeat
    u = make_user(db)
    parts = heartbeat._daily_briefing_parts(u, db)
    assert parts["water"] is False and parts["water_state"] == "none"
    assert "drink a big glass" not in heartbeat._without_water_order(heartbeat._BRIEFING_INSTRUCTION)
    assert "due TODAY" in heartbeat._without_water_order(heartbeat._BRIEFING_INSTRUCTION)          # the rest stands
    parts["weather"] = None                 # this is about the water line; the weather guarantee has its own tests
    assert not any(i == "water" for i, _ in heartbeat._briefing_drops("54° and clear. Good luck today.", parts))
    assert heartbeat._enforce_briefing("54° and clear. Good luck today.", parts, u.id) == "54° and clear. Good luck today."


def test_switch_off_the_water_line_is_still_owed(db, monkeypatch):
    import heartbeat
    monkeypatch.setattr(config, "BRIEFING_WATER_COACH_DECIDES_ENABLED", False)
    u = make_user(db)
    assert heartbeat._daily_briefing_parts(u, db)["water"] is True
    assert "drink a big glass" in heartbeat._without_water_order(heartbeat._BRIEFING_INSTRUCTION)


def test_said_water_reads_what_was_actually_written():
    import heartbeat
    assert heartbeat.said_water("54° and clear. Start with a big glass of water.")
    assert not heartbeat.said_water("54° and clear. Good luck on the final.")
