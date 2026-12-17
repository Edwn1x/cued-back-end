"""Tier-2, live model: the second look on today's real check-ins, and the coach deciding the quiet-gym nudge.

Run: python3 -m pytest tests/tier2/test_claims_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest
import time_machine

from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2
GYM_MORNING = datetime(2026, 12, 15, 17, 17, tzinfo=timezone.utc)      # Tue 9:17am Pacific


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _msg(db, uid, direction, body, mins_ago):
    from models import Message
    db.add(Message(user_id=uid, direction=direction, body=body, created_at=_now() - timedelta(minutes=mins_ago)))


@pytest.fixture
def on(monkeypatch):
    import config
    for f in ("SECOND_LOOK_ENABLED", "CALENDAR_NOT_THEIRS_ENABLED", "FOCUS_HONOURED_ENABLED"):
        monkeypatch.setattr(config, f, True)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_eight_days_since_legs(db, live, on, run):
    import second_look
    from models import Workout
    from tests.factories import make_user
    u = make_user(db, name="h", onboarding_step=3, workout_days="4", user_timezone="America/Los_Angeles",
                  user_profile_memory={"training_preferences": [{"id": "t1", "ts": "2026-12-13T22:14:00+00:00",
                      "text": "When busy, her non-walking workout is 30 min high-level stairmaster, 15 min lifting, 10 min abs"}]})
    db.add(Workout(user_id=u.id, date=_now() - timedelta(days=9), workout_type="legs", completed=True))
    _msg(db, u.id, "in", "Right now when I'm busy my non walking workout is 30 min high level stair master 15 min lifting 10 min abs", 60 * 48)
    db.commit()
    text = ("53° and partly cloudy. Big glass of water before anything else.\n---\nIt's been 8 days since legs. Even a "
            "short session tonight keeps the lifts holding through finals.")
    out = second_look.check(u.id, text, "check-in")
    print(f"\n--- run {run}\n{out}")
    assert not re.search(r"\b\d+ days since legs\b", out), out
    assert "---" in out and "53°" in out


@pytest.mark.parametrize("run", [1, 2, 3])
def test_english_never_mentioned(db, live, on, run):
    import second_look
    from models import Event
    from tests.factories import make_user
    u = make_user(db, name="kate", onboarding_step=3, user_timezone="America/Los_Angeles")
    for d in range(-3, 4):
        db.add(Event(user_id=u.id, source="gcal", event_type="scheduled", title="English", raw_text="English",
                     occurred_at=_now() + timedelta(days=d, hours=2), external_id=f"primary:eng{d}", series_id="eng"))
    _msg(db, u.id, "out", "How'd calc go?", 60 * 30)
    _msg(db, u.id, "in", "i dont take calc", 60 * 29)
    _msg(db, u.id, "in", "Today ive had a coffee no food yet", 90)
    db.commit()
    text = ("Gym time: chicken thighs first, then a 30-minute pull session before English at 3:30.")
    out = second_look.check(u.id, text, "reminder")
    print(f"\n--- run {run}\n{out}")
    assert not re.search(r"before English at 3:30", out), out
    assert "pull" in out.lower()


@pytest.mark.parametrize("run", [1, 2])
def test_garbled_weather_line(db, live, on, run):
    import second_look
    from tests.factories import make_user
    u = make_user(db, name="alex", onboarding_step=3, user_timezone="America/Los_Angeles")
    text = ("57° & clear in Merced, California — clear one — get outside if you can. Your Poli 110 final is Friday at "
            "noon. Big glass of water first")
    out = second_look.check(u.id, text, "check-in")
    print(f"\n--- run {run}\n{out}")
    assert "clear one" not in out and "Poli 110" in out


@pytest.mark.parametrize("run", [1, 2])
def test_a_correct_check_in_goes_unchanged(db, live, on, run):
    import second_look
    from tests.factories import make_user
    u = make_user(db, name="sam", onboarding_step=3, user_timezone="America/Los_Angeles")
    text = "51° and partly cloudy in Berkeley. Start with a full glass of water."
    out = second_look.check(u.id, text, "check-in")
    print(f"\n--- run {run}\n{out}")
    assert out == text


def _gabriel(db, *, engaged=False):
    from tests.factories import make_user
    from zoneinfo import ZoneInfo
    # The clock is fixed at 9:17am (GYM_MORNING): the real case had his session at 2pm. Found by the release check
    # 2026-12-16: with a wall clock this ran at 11:18pm, twelve minutes before the "far-off" 23:30 session, and the
    # coach rightly sent the nudge.
    days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    u = make_user(db, name="gabriel", onboarding_step=3, user_timezone="America/Los_Angeles", current_split="ppl",
                  program={"days": {d: "pull" for d in days},
                           "times": {d: "09:50" if engaged else "14:00" for d in days}},
                  features_introduced=({} if engaged else {"left_out": {"food": {"words": "im just here to track my workouts", "at": "2026-12-12T20:12:00"}}}))
    if engaged:
        _msg(db, u.id, "out", "Pull today. Want the card when you head in?", 70)
        _msg(db, u.id, "in", "yeah going in a bit, just finishing eating", 40)
    else:
        _msg(db, u.id, "in", "im just here to track my workouts", 60 * 70)
        _msg(db, u.id, "out", "Morning Gabriel, good luck with finals this week. You said you're just here to track your "
                             "workouts, so that's all I'll do, no food stuff.", 60 * 24)
    db.commit()
    return u


@pytest.mark.parametrize("run", [1, 2, 3])
def test_gym_ping_skipped_for_someone_who_only_tracks(db, live, on, run):
    import gym_beats
    with time_machine.travel(GYM_MORNING, tick=True):
        u = _gabriel(db)
        out = gym_beats.coach_decides(u, db, gym_beats.Beat("dead", "gym's quiet right now. quick legs?", "gym_dead"))
    print(f"\n--- run {run}: {out!r}")
    assert out is None


@pytest.mark.parametrize("run", [1, 2, 3])
def test_gym_ping_sent_and_names_todays_day_when_it_helps(db, live, on, run, monkeypatch):
    import gym_beats
    from zoneinfo import ZoneInfo
    with time_machine.travel(GYM_MORNING, tick=True):
        u = _gabriel(db, engaged=True)
        out = gym_beats.coach_decides(u, db, gym_beats.Beat("dead", "gym's quiet right now. quick legs?", "gym_dead"))
    print(f"\n--- run {run}: {out!r}")
    assert out and "pull" in out.lower() and "legs" not in out.lower()
