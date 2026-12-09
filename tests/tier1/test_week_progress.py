"""The week against its target, from rows that exist (build plan step 2.4).

The goal on file has a week target with optional numbers (sessions, days with food logged).
This counts what actually happened in that week so the coach, and later the recap card, can
say where the week stands. Two rules:

  - missing data is "unknown", never zero. A day with nothing logged is a day Cued knows
    nothing about, not a day they ate nothing ("don't make people account for what the
    coach can't see").
  - a pasted routine is not a session. Live 2026-12-03 (user 104): a pasted list of baseline
    weights was recorded as "said they were at the gym".
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TZ = ZoneInfo("America/Los_Angeles")
MON = date(2026, 12, 7)          # the goal's week: mon dec 7 → sun dec 13


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)


def _at(day: date, hour=12) -> datetime:
    """Naive UTC for a local time on `day`."""
    return datetime(day.year, day.month, day.day, hour, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


def _user(db, sessions=3, food_days=4, **over):
    kw = dict(onboarding_step=3, name="Jordan", user_timezone="America/Los_Angeles", calorie_target=2400, protein_target=140)
    kw.update(over)
    u = make_user(db, **kw)
    u.goal_record = {"destination": "bench 225", "by": "2027-05-14", "by_label": "end of spring semester",
                     "month": {"text": "3 a week", "by": "2027-01-03"},
                     "week": {"text": "3 sessions, log dinner 4 days", "by": "2026-12-13", "sessions": sessions, "food_days": food_days},
                     "status": "active", "focus": ["training"], "history": []}
    db.commit()
    return u


def _meal(db, user, day, hour=19, what="dinner"):
    from models import Meal
    db.add(Meal(user_id=user.id, eaten_at=_at(day, hour), logged_at=_at(day, hour), description=what, calories=600, protein_g=30))
    db.commit()


def _logged(db, user, day, kind="push", notes=None, exercises=None, **kw):
    from models import Workout
    db.add(Workout(user_id=user.id, date=_at(day, 9), workout_type=kind, completed=True, user_notes=notes,
                   exercises=[{"name": "bench", "sets": 3}] if exercises is None else exercises, **kw))
    db.commit()


def _card(db, user, day, status="done"):
    from models import WorkoutSession
    db.add(WorkoutSession(user_id=user.id, date=_at(day, 9), template_key="pull", status=status,
                          started_at=_at(day, 9), finished_at=_at(day, 10) if status == "done" else None))
    db.commit()


def _p(db, user, today):
    import week_progress as wp
    from models import User
    db.expire_all()
    return wp.progress(db.get(User, user.id), db, now=_at(today, 20))


def test_sessions_and_food_days_are_counted_against_the_target(db):
    u = _user(db)
    _card(db, u, MON)                                   # a finished card
    _logged(db, u, MON + timedelta(days=2))             # a session logged by text
    _meal(db, u, MON); _meal(db, u, MON, 13, "lunch"); _meal(db, u, MON + timedelta(days=1))
    p = _p(db, u, MON + timedelta(days=2))              # wednesday evening
    assert (p["from"], p["to"]) == ("2026-12-07", "2026-12-13") and p["days_left"] == 4
    assert p["sessions"] == {"done": 2, "target": 3, "days": ["mon", "wed"], "said": 0}
    assert p["food"]["days_logged"] == 2 and p["food"]["target"] == 4 and p["food"]["days"] == ["mon", "tue"]


def test_a_day_with_nothing_logged_is_unknown_not_zero(db):
    import week_progress as wp
    u = _user(db)
    _meal(db, u, MON)
    p = _p(db, u, MON + timedelta(days=2))
    assert p["food"]["unknown_days"] == ["tue", "wed"]  # elapsed days with nothing logged, today included
    line = wp.line(p)
    assert "food logged 1 of 4 days" in line and "nothing logged tue, wed (unknown, not zero)" in line
    assert "0 cal" not in line and "ate nothing" not in line


def test_days_that_have_not_happened_yet_are_not_missing(db):
    u = _user(db)
    p = _p(db, u, MON)                                  # monday evening
    assert p["food"]["unknown_days"] == ["mon"] and p["days_left"] == 6


def test_a_pasted_routine_is_not_a_session_but_i_am_at_the_gym_is(db):
    u = _user(db)
    pasted = "said they were at the gym ('3 sets of 10 reps\\n\\nLeg press narrow: 70\\nLeg press wide: 90'), no sets given"
    _logged(db, u, MON, kind="legs", notes=pasted, exercises=[])
    _logged(db, u, MON + timedelta(days=1), kind="logged", notes="said they were at the gym ('at the gym rn'), no sets given", exercises=[])
    p = _p(db, u, MON + timedelta(days=2))
    assert p["sessions"]["done"] == 1 and p["sessions"]["days"] == ["tue"] and p["sessions"]["said"] == 1


def test_what_does_not_count_as_a_session(db):
    from models import Workout
    u = _user(db)
    _logged(db, u, MON, kind="cardio")                              # a run is movement, not a lifting session
    _card(db, u, MON + timedelta(days=1), status="abandoned")       # a card they never did
    _logged(db, u, MON + timedelta(days=2), deleted_at=datetime(2026, 12, 9))   # a row they removed
    _logged(db, u, MON - timedelta(days=1))                         # last week
    assert _p(db, u, MON + timedelta(days=3))["sessions"]["done"] == 0


def test_two_sessions_in_one_day_are_one_day(db):
    u = _user(db)
    _card(db, u, MON); _logged(db, u, MON)
    assert _p(db, u, MON)["sessions"] == {"done": 1, "target": 3, "days": ["mon"], "said": 0}


def test_no_numbers_on_the_target_means_no_fraction(db):
    import week_progress as wp
    u = _user(db, sessions=None, food_days=None)
    _card(db, u, MON)
    line = wp.line(_p(db, u, MON))
    assert "1 session" in line and " of " not in line.split("food")[0]


def test_without_a_goal_the_week_is_monday_to_sunday(db):
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    p = _p(db, u, date(2026, 12, 10))                   # a thursday
    assert (p["from"], p["to"]) == ("2026-12-07", "2026-12-13") and p["sessions"]["target"] is None


def test_after_the_target_week_has_ended_it_reports_the_current_week(db):
    u = _user(db)
    p = _p(db, u, date(2026, 12, 16))                   # the wednesday after
    assert (p["from"], p["to"]) == ("2026-12-14", "2026-12-20")
    assert p["sessions"]["target"] is None              # last week's numbers are not this week's target


def test_the_goal_block_carries_the_weeks_progress(db):
    import goals
    from models import User
    u = _user(db)
    _card(db, u, MON); _meal(db, u, MON)
    db.expire_all()
    block = goals.context_block(db.get(User, u.id), today=MON + timedelta(days=1), session=db, now=_at(MON + timedelta(days=1), 20))
    assert "- so far this week: 1 of 3 sessions (mon); food logged 1 of 4 days (mon); nothing logged tue (unknown, not zero)" in block


def test_someone_not_starting_with_training_is_not_shown_zero_sessions(db):
    """Their week is "swap the drinks": "0 sessions" in front of the coach reads as being behind."""
    import week_progress as wp
    from models import User
    u = _user(db, sessions=None, food_days=None)
    row = db.get(User, u.id)
    row.goal_record = {**row.goal_record, "focus": ["food"]}
    db.commit()
    _meal(db, u, MON)
    line = wp.line(_p(db, u, MON))
    assert "session" not in line and line.startswith("food logged 1 day (mon)")
    _card(db, u, MON)                                   # they lifted anyway: now it is worth saying
    assert "1 session (mon)" in wp.line(_p(db, u, MON))


# ── what counts as a session ─────────────────────────────────────────────────

def _walker(db, **week_extra):
    """Production 2026-12-08 (user 112): no training background, the week is "3 brisk 20-minute walks"."""
    u = _user(db)
    u.goal_record = {**u.goal_record, "destination": "run 3 miles without getting tired", "focus": ["movement"],
                     "week": {"text": "3 brisk 20-minute walks", "by": "2026-12-13", "sessions": 3, "food_days": None, **week_extra}}
    db.commit()
    return u


def test_a_walk_counts_toward_a_week_of_walks(db):
    """She walked, the coach said "That's 1 of 3 walks this week", and that night's card said "0 of 3 sessions"."""
    u = _walker(db)
    _logged(db, u, MON + timedelta(days=1), kind="cardio", exercises=[{"name": "Brisk walk", "duration_min": 20}])
    p = _p(db, u, MON + timedelta(days=1))
    assert p["sessions"]["done"] == 1 and p["sessions"]["days"] == ["tue"] and p["sessions"]["target"] == 3


def test_for_someone_whose_week_is_about_lifting_a_run_still_is_not_a_session(db):
    u = _user(db)                                        # focus: training, as before
    _logged(db, u, MON, kind="cardio", exercises=[{"name": "Run", "duration_min": 30}])
    _logged(db, u, MON + timedelta(days=1))
    p = _p(db, u, MON + timedelta(days=1))
    assert p["sessions"]["done"] == 1 and p["sessions"]["days"] == ["tue"]


def test_the_coach_can_say_what_counts_when_it_sets_the_week(db):
    import goals
    u = _walker(db, counts="cardio")
    _card(db, u, MON)                                    # a strength card is not one of the three walks
    _logged(db, u, MON + timedelta(days=1), kind="cardio", exercises=[{"name": "Brisk walk", "duration_min": 20}])
    assert _p(db, u, MON + timedelta(days=1))["sessions"]["days"] == ["tue"]
    r = goals.update_milestones(u.id, week_target="2 lifts and 2 runs", week_sessions=4, week_counts="any", today=MON)
    assert r["ok"] and r["goal"]["week"]["counts"] == "any"
    assert _p(db, u, MON + timedelta(days=1))["sessions"]["days"] == ["mon", "tue"]
    bad = goals.update_milestones(u.id, week_target="x y z", week_sessions=2, week_counts="steps", today=MON)
    assert not bad["ok"] and "week_counts must be one of" in bad["error"]


def test_the_tools_let_the_coach_say_it():
    import goals
    for tool in (goals.SET_GOAL_TOOL, goals.UPDATE_GOAL_MILESTONES_TOOL):
        prop = tool["input_schema"]["properties"]["week_counts"]
        assert prop["enum"] == ["lifting", "cardio", "any"] and "walks, runs or classes" in prop["description"]


def test_with_no_goal_on_file_nothing_changes(db):
    import goals
    u = make_user(db, onboarding_step=3)
    assert goals.session_kind(u) == "lifting"
