"""One full recap a day (day_recap.py).

Production 2026-12-08 (user 110): "I ate it! Let's recap today" → the day's calories and protein, "you did upper and
the 30-minute incline walk", and a tip for tomorrow. The barre class and the ten minutes of abs were left out, there
was no card, and the automatic nightly recap was still due half an hour later.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return EVENING.replace(tzinfo=None)


EVENING = datetime(2026, 12, 8, 21, 50, tzinfo=timezone.utc)       # 9:50 pm for someone on UTC


@pytest.fixture(autouse=True)
def _evening(monkeypatch):
    """The clock day_recap reads, pinned to the evening (no time_machine: CI does not install it)."""
    import day_recap
    monkeypatch.setattr(day_recap, "_utcnow", lambda: EVENING.replace(tzinfo=None))


@pytest.fixture
def on(monkeypatch):
    for f in ("DAY_RECAP_ENABLED", "NIGHTLY_RECAP_ENABLED", "COMMITMENTS_ENABLED", "STAT_CARD_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)


def _her_day(db):
    from models import Commitment, Event, Meal, WeightLog, Workout
    u = make_user(db, onboarding_step=3, user_timezone="UTC", calorie_target=1700, protein_target=118)
    t = _now()
    day0 = t.replace(hour=0, minute=0, second=0, microsecond=0)
    at = lambda h, m=0: day0 + timedelta(hours=h, minutes=m)
    for desc, cal, pro, h in (("Equate plant protein, 2.5 scoops", 188, 26, 11), ("Soy milk, 1 cup", 100, 7, 11),
                              ("Veggie fajitas", 150, 4, 17), ("Tiramisu, 1 slice", 400, 6, 21)):
        db.add(Meal(user_id=u.id, eaten_at=at(h), logged_at=at(h), description=desc, calories=cal, protein_g=pro))
    db.add(Workout(user_id=u.id, workout_type="upper", completed=True, date=at(13), exercises=[
        {"name": "lat pulldown", "sets": 3, "reps": 12, "weight": 20}, {"name": "Seated cable row", "sets": 3, "reps": 12, "weight": 70},
        {"name": "Abs (10 min, this morning)", "duration_min": 10}]))
    db.add(Workout(user_id=u.id, workout_type="cardio", completed=True, date=at(14), exercises=[{"name": "Incline walk", "duration_min": 30}]))
    db.add(Event(user_id=u.id, event_type="scheduled", occurred_at=at(18, 30), ends_at=at(19, 30), source="model", raw_text="Barre class"))
    db.add(Commitment(user_id=u.id, who="user", what="barre class 6:30-7:30pm", status="open", due_at=at(19, 45), next_check_at=at(19, 45)))
    db.add(WeightLog(user_id=u.id, weight_lbs=117.5, weighed_at=at(8)))
    db.commit()
    return u


def test_the_facts_hold_the_whole_day(db, on):
    import day_recap
    u = _her_day(db)
    text = day_recap.render(day_recap.facts(db, u))
    assert "Tiramisu, 1 slice (400 cal, 6g protein)" in text and "Veggie fajitas" in text
    assert "TOTALS: 838 cal and 43g protein eaten; their targets are 1700 cal and 118g protein (+862 cal, +75g protein to target)" in text
    assert "upper: lat pulldown 3x12 at 20 lb, Seated cable row 3x12 at 70 lb, Abs (10 min, this morning) 10 min" in text
    assert "cardio: Incline walk 30 min" in text
    assert "ALSO ON THEIR DAY:" in text and "Barre class" in text
    assert "barre class 6:30-7:30pm (they said they would; you have not heard how it went)" in text
    assert "WEIGH-IN: weighed 117.5 lb (first weigh-in on file)" in text


def test_the_tool_hands_the_coach_the_day_and_counts_as_todays_recap(db, on):
    import day_recap
    from agent_tools import dispatch_tool
    from models import User
    u = _her_day(db)
    assert day_recap.given_today(db.get(User, u.id)) is False
    out = dispatch_tool("recap_day", {}, u.id)
    assert out.startswith("ok: their day, from the log.") and "Barre class" in out and "Incline walk 30 min" in out
    assert "every thing they did, however small" in out and "do not leave it out" in out
    assert "call send_stat_card with kind 'macros'" in out
    db.expire_all()
    assert day_recap.given_today(db.get(User, u.id)) is True


def test_the_automatic_recap_stays_home_after_one_was_given(db, on, monkeypatch):
    import goals
    import nightly_recap as nr
    from agent_tools import dispatch_tool
    from models import User
    u = _her_day(db)
    monkeypatch.setattr(goals, "get", lambda user: {"destination": "lean out"})
    monkeypatch.setattr(goals, "enabled", lambda: True)
    monkeypatch.setattr(nr, "in_window", lambda user, now: True)
    monkeypatch.setattr(nr, "is_off", lambda user: False)
    row = db.get(User, u.id)
    ok, why = nr.due(db, row, _now())
    assert ok is True and "TRAINING AND MOVEMENT" in why and "Incline walk 30 min" in why      # the nightly line reads the same facts
    dispatch_tool("recap_day", {}, u.id)
    db.expire_all()
    assert nr.due(db, db.get(User, u.id), _now()) == (False, "sent_today")


def test_a_day_with_nothing_on_file_says_unknown_not_zero(db, on):
    import day_recap
    u = make_user(db, onboarding_step=3)
    text = day_recap.render(day_recap.facts(db, u))
    assert "nothing logged today (unknown, not zero)" in text and "- nothing on file" in text
    assert day_recap.today_note(db, u, _now() - timedelta(hours=12), _now() + timedelta(hours=12)) is None


def test_the_tool_has_a_place_in_the_index_and_is_only_offered_when_on(db, on, monkeypatch):
    import capability_index as ci
    import day_recap
    assert {r["id"]: r for r in ci.ROWS}["day_recap"]["tools"] == ("recap_day",)
    assert [t["name"] for t in day_recap.tools()] == ["recap_day"]
    monkeypatch.setattr(config, "DAY_RECAP_ENABLED", False)
    assert day_recap.tools() == []


def test_switch_off_the_nightly_note_is_the_short_one(db, monkeypatch):
    import goals
    import nightly_recap as nr
    from models import User
    for f in ("NIGHTLY_RECAP_ENABLED",):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "DAY_RECAP_ENABLED", False)
    u = _her_day(db)
    monkeypatch.setattr(goals, "get", lambda user: {"destination": "lean out"})
    monkeypatch.setattr(goals, "enabled", lambda: True)
    monkeypatch.setattr(nr, "in_window", lambda user, now: True)
    monkeypatch.setattr(nr, "is_off", lambda user: False)
    ok, why = nr.due(db, db.get(User, u.id), _now())
    assert ok and why.startswith("food logged (") and "TRAINING AND MOVEMENT" not in why


def test_a_recap_asked_for_after_midnight_is_about_the_day_that_just_ended(db, on):
    import day_recap
    from models import User
    u = _her_day(db)
    after_midnight = datetime(2026, 12, 9, 0, 40)
    text = day_recap.render(day_recap.facts(db, db.get(User, u.id), after_midnight))
    assert "Tiramisu, 1 slice" in text and "Incline walk 30 min" in text
    day_recap.mark_given(u.id, after_midnight)
    db.expire_all()
    assert day_recap.given_today(db.get(User, u.id), after_midnight) is True                 # last night's recap is done
    db.expire_all()
    assert day_recap.given_today(db.get(User, u.id), datetime(2026, 12, 9, 21, 30)) is False  # tonight's is still to come


def test_a_weigh_in_carries_its_change_since_the_last_one(db, on):
    """Founder 12-09: "the weighed in has more detais like '(-1.5lb)'"."""
    import day_recap
    from models import WeightLog
    u = _her_day(db)
    db.add(WeightLog(user_id=u.id, weight_lbs=119.0, weighed_at=_now() - timedelta(days=2)))
    db.commit()
    text = day_recap.render(day_recap.facts(db, u))
    assert "WEIGH-IN: weighed 117.5 lb (−1.5 lb since" in text


def test_a_plan_whose_time_has_not_come_is_not_asked_about(db, on):
    """Production 2026-12-10 and 12-11 (user 103): the recap asked "How did push day go?" two hours after "going
    tonight", and "How did the run go?" 33 minutes after "planning on going for a 3-4 mile run tonight" (due 10 pm)."""
    import day_recap
    from models import Commitment
    u = _her_day(db)
    day0 = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    db.add(Commitment(user_id=u.id, who="user", what="3-4 mile run tonight", status="open",
                      due_at=day0 + timedelta(hours=23), next_check_at=day0 + timedelta(hours=23)))
    db.commit()
    f = day_recap.facts(db, u)                                   # 9:50 pm: barre was due 7:45 pm, the run is due 11 pm
    assert any("barre class" in x for x in f["not_heard"]) and not any("run" in x for x in f["not_heard"])
    assert f["still_ahead"] == ["3-4 mile run tonight (planned for 11:00 pm; that time has not come)"]
    text = day_recap.render(f)
    assert "STILL AHEAD TODAY (a plan, not a result: do not ask how it went" in text
    assert text.index("STILL AHEAD TODAY") < text.index("SAID THEY WOULD, NO OUTCOME ON FILE")
    assert "whose time has passed" in day_recap.how_text() and "A plan that is still ahead is not asked about" in day_recap.how_text()
