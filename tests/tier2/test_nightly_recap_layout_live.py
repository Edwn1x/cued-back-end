"""
Tier-2 (live) anchor: the nightly recap the model writes for a full day comes back as labelled lines.

Run: python3 -m pytest tests/tier2/test_nightly_recap_layout_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.tier2


@pytest.mark.parametrize("run", [1, 2])
def test_a_full_day_comes_back_as_a_short_labelled_recap(db, monkeypatch, run):
    import config
    import day_recap
    import nightly_recap as nr
    import week_progress
    from models import get_session, Meal, User, Workout, WeightLog
    from tests.factories import make_user
    from workouts.summary_card import bold
    for f in ("GOAL_RECORD_ENABLED", "NIGHTLY_RECAP_ENABLED", "DAY_RECAP_ENABLED", "NIGHTLY_RECAP_LAYOUT_ENABLED"):
        monkeypatch.setattr(config, f, True)
    u = make_user(db, onboarding_step=3, name="Sue", user_timezone="America/Los_Angeles", preferred_channel="imessage",
                  calorie_target=1700, protein_target=118, weight_lbs=117.5, goal="fat_loss")
    u.goal_record = {"destination": "lose 8 lb by spring", "by": "2027-03-31", "month": {"text": "log 5 days a week", "by": "2027-01-03"},
                     "week": {"text": "log everything 5 days, 3 sessions", "by": "2026-12-13", "sessions": 3, "food_days": 5},
                     "status": "active", "focus": ["food", "training"], "history": []}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    day0, _ = day_recap.day_bounds(u, now)
    def at(h, m=0):
        return day0 + timedelta(hours=h, minutes=m)
    db.add_all([
        Meal(user_id=u.id, eaten_at=at(9), logged_at=at(9), description="protein shake", calories=160, protein_g=30),
        Meal(user_id=u.id, eaten_at=at(13), logged_at=at(13), description="pork, beans and squash", calories=795, protein_g=86),
        Meal(user_id=u.id, eaten_at=at(19), logged_at=at(19), description="banana", calories=105, protein_g=1),
        Workout(user_id=u.id, workout_type="lower", completed=True, date=at(10),
                exercises=[{"name": "Squat", "sets": 3, "reps": 12, "weight": 35}, {"name": "Hip thrust", "sets": 3, "reps": 15, "weight": 25}]),
        Workout(user_id=u.id, workout_type="cardio", completed=True, date=at(12), exercises=[{"name": "incline walk 60 min"}]),
        WeightLog(user_id=u.id, weight_lbs=118.0, weighed_at=day0 - timedelta(days=3)),
        WeightLog(user_id=u.id, weight_lbs=117.5, weighed_at=at(8)),
    ])
    db.commit()
    s = get_session()
    try:
        user = s.get(User, u.id)
        d0, d1 = day_recap.day_bounds(user, now)
        note = day_recap.today_note(s, user, d0, d1)
        progress = week_progress.progress(user, s, now=now)
        s.expunge(user)
    finally:
        s.close()
    raw = nr.write_recap(user, progress, note)
    text = nr.shape_recap(raw)
    print(f"\n[NIGHTLY run {run}] facts:\n{note}\n--- raw:\n{raw}\n--- laid out ({len(text or '')} chars):\n{text}")
    assert text, f"not a labelled recap: {raw!r}"
    assert bold("FOOD") in text and bold("TRAINING") in text
    assert "1,060" in text or "1060" in text, "the day's calorie total is missing"
    assert len(text) <= nr.RECAP_MAX_CHARS_SMS, "too long for a green-bubble phone"
