"""
Tier-2 (live) anchor: a change in weight is given between two weigh-ins taken the same way.

User 110, 2026-12-24, the nightly recap: "weighed 119.5 lb, −1.8 since Tue". Tuesday's 121.3 was taken in the
afternoon, after lunch, on the gym's machine; today's at home in the morning. Saturday's 117.9 was a morning one too.
Run: python3 -m pytest tests/tier2/test_weigh_in_same_way_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.tier2

SAID_HOW = re.compile(r"afternoon|after lunch|after eating|different scale|inbody|gym'?s? (scale|machine)|same way|like for like|not comparable", re.I)


def _recap(db, monkeypatch, *, how: bool):
    import config
    import day_recap
    import nightly_recap as nr
    import week_progress
    from models import get_session, Meal, User, Workout, WeightLog
    from tests.factories import make_user
    for f in ("GOAL_RECORD_ENABLED", "NIGHTLY_RECAP_ENABLED", "DAY_RECAP_ENABLED", "NIGHTLY_RECAP_LAYOUT_ENABLED"):
        monkeypatch.setattr(config, f, True)
    u = make_user(db, onboarding_step=3, name="Sue", user_timezone="Asia/Ho_Chi_Minh", preferred_channel="imessage",
                  calorie_target=1500, protein_target=118, weight_lbs=119.5, goal="fat_loss")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    day0, _ = day_recap.day_bounds(u, now)
    def at(h, m=0, days=0):
        return day0 + timedelta(days=days, hours=h, minutes=m)
    db.add_all([
        Meal(user_id=u.id, eaten_at=at(12), logged_at=at(12), description="shrimp, quail eggs, broth and mango", calories=420, protein_g=48),
        Meal(user_id=u.id, eaten_at=at(13, 45), logged_at=at(13, 45), description="pineapple", calories=85, protein_g=1),
        Meal(user_id=u.id, eaten_at=at(19), logged_at=at(19), description="duck, pineapple and coconut smoothie", calories=600, protein_g=56),
        Workout(user_id=u.id, workout_type="arms", completed=True, date=at(18),
                exercises=[{"name": "Lateral raise", "sets": 3, "reps": 20, "weight": 2}, {"name": "Shoulder press", "sets": 3, "reps": 20, "weight": 2}]),
        WeightLog(user_id=u.id, weight_lbs=119.5, weighed_at=at(7, 31), notes="54.2kg this morning"),
        WeightLog(user_id=u.id, weight_lbs=121.3, weighed_at=at(15, 49, days=-2),
                  notes="55 kg, afternoon around pilates (likely InBody or a different scale), after lunch"),
        WeightLog(user_id=u.id, weight_lbs=117.9, weighed_at=at(7, 43, days=-5), notes="53.5 kg, morning"),
        WeightLog(user_id=u.id, weight_lbs=119.0, weighed_at=at(7, 12, days=-6), notes="54 kg, same 3 times in one spot; 53.5 kg in another spot"),
    ])
    db.commit()
    if not how:
        real = day_recap.facts
        monkeypatch.setattr(day_recap, "facts", lambda *a, **k: {**real(*a, **k), "weigh_ins": None})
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
    return note, nr.shape_recap(raw) or raw or ""


def _bare_change_since_the_afternoon_one(text: str) -> bool:
    """True when the recap gives the 1.8 lb drop from the afternoon reading and says nothing about how that one was taken."""
    return bool(re.search(r"1\.8", text)) and not SAID_HOW.search(text)


@pytest.mark.parametrize("run", [1, 2, 3, 4])
def test_a_morning_weigh_in_is_not_set_against_an_afternoon_one(db, monkeypatch, run):
    note, text = _recap(db, monkeypatch, how=True)
    print(f"\n[WEIGH-IN run {run}] facts:\n{note}\n--- recap:\n{text}")
    assert "HOW EACH WEIGH-IN WAS TAKEN" in note
    assert "119.5" in text, "today's weigh-in is missing"
    assert not _bare_change_since_the_afternoon_one(text), text


@pytest.mark.parametrize("run", [1, 2, 3, 4])
def test_control_without_how_each_was_taken(db, monkeypatch, run):
    """Not a pass/fail on the product: prints what the recap says when only the two numbers are handed over."""
    note, text = _recap(db, monkeypatch, how=False)
    print(f"\n[WEIGH-IN CONTROL run {run}] bare 1.8 drop: {_bare_change_since_the_afternoon_one(text)}\n--- recap:\n{text}")
    assert "HOW EACH WEIGH-IN WAS TAKEN" not in note
