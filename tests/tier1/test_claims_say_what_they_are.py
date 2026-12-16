"""Facts say what they are, check-ins get a second look, and the coach decides the quiet-gym nudge.

Live 2026-12-15: "It's been 8 days since legs" (user 108, lifts without logging); "You got under 2 hours, so a 60 to
90 minute nap" (user 51, from the night before, while he was still asleep); "a gap until English at 3:30" (user 128,
never mentioned); "Gym's quiet right now. Quick legs?" (user 120, pull day, "im just here to track my workouts").
Founder: "there seems to be a lot of problems with wording and claims that the coach makes", and of the gym ping,
"he shouldnt have gotten that either way".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_heartbeat_wearable_aware import _baseline_week, _connect, _d, _day, _utc, _cfg  # noqa: F401


def test_a_night_that_ended_yesterday_is_not_last_night(db):
    from heartbeat import _recovery_signal
    from models import User
    user = make_user(db)
    _connect(db, user.id)
    _baseline_week(db, user.id)
    # Only the night before has synced: 1h48m that ended yesterday morning.
    from models import WearableDay
    y = db.query(WearableDay).filter(WearableDay.user_id == user.id, WearableDay.day == _d(-1)).one()
    y.sleep_minutes, y.sleep_start, y.sleep_end = 108, _utc(f"{_d(-1)}T05:42:00"), _utc(f"{_d(-1)}T07:51:00")
    db.commit()
    db.expire_all()
    assert _recovery_signal(db.get(User, user.id), db) is None


def test_the_training_gap_is_what_was_logged(db):
    from heartbeat import _training_gap_signal
    from models import User, Workout
    user = make_user(db, workout_days="4", activated_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=30))
    db.add(Workout(user_id=user.id, date=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=9),
                   workout_type="legs", completed=True))
    db.commit()
    sig = _training_gap_signal(db.get(User, user.id), db)
    assert "the last workout LOGGED with you (legs) was 9 days ago" in sig
    assert "never as a fact about their training" in sig and "nothing logged since" in sig


def test_check_ins_and_reminders_go_through_the_second_look(db, monkeypatch):
    import heartbeat
    import second_look
    seen = []
    monkeypatch.setattr(second_look, "check", lambda uid, text, kind="text": seen.append(kind) or text.replace("8 days since legs", "nothing logged since Dec 6"))
    assert heartbeat._second_look(1, "It's been 8 days since legs.") == "It's been nothing logged since Dec 6."
    assert seen == ["check-in"]


def test_second_look_reads_what_the_coach_saved_about_them(db, monkeypatch):
    import second_look
    from models import User
    monkeypatch.setattr(config, "SECOND_LOOK_ENABLED", True)
    u = make_user(db, user_profile_memory={"training_preferences": [
        {"id": "a1", "text": "When busy: 30 min stairmaster, 15 min lifting, 10 min abs; doesn't log those", "ts": "2026-12-13T22:00:00+00:00"}]})
    block = second_look.facts(db.get(User, u.id), db)
    assert "WHAT YOU HAVE SAVED ABOUT THEM" in block and "stairmaster" in block


def test_a_look_that_runs_bubbles_together_is_refused():
    import second_look
    assert not second_look._same_shape("Morning. 53°.\n---\nGym tonight?", "Morning. 53°. Gym tonight?")
    assert second_look._same_shape("Morning. 53°.\n---\nGym tonight?", "Morning. 53°.\n---\nGym later?")


def test_the_gym_ping_names_todays_program_day(db):
    import gym_beats
    from zoneinfo import ZoneInfo
    u = make_user(db, program={"days": {"mon": "push", "tue": "pull", "wed": "legs"}, "times": {"tue": "14:00"}},
                  split_pointer_day="pull", current_split="ppl")
    tue = datetime(2026, 12, 15, 8, 13, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert gym_beats._template_for(u, tue) == "pull"
    assert "pull today at 14:00" in gym_beats._plan_today(u, tue)


@pytest.mark.parametrize("decided,sent", [("SKIP", False), ("skip", False), ("Gym's empty, good time for pull.", True), ("", False)])
def test_the_coach_decides_the_quiet_gym_nudge(db, monkeypatch, decided, sent):
    import gym_beats
    import workouts.review as review
    monkeypatch.setattr(review, "_call", lambda *a, **k: decided)
    u = make_user(db)
    out = gym_beats.coach_decides(u, db, gym_beats.Beat("dead", "gym's quiet right now. quick legs?", "gym_dead"))
    assert bool(out) is sent


def test_a_failed_decision_sends_nothing(db, monkeypatch):
    import gym_beats
    import workouts.review as review

    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(review, "_call", boom)
    assert gym_beats.coach_decides(make_user(db), db, gym_beats.Beat("dead", "x", "gym_dead")) is None
