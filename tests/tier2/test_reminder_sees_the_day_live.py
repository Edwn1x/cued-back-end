"""
Tier-2 (live), user 110, 2026-12-09, x2 each. Her standing noon reminder: "Lunch time: eggs or chicken, broccoli, rice
or potato, then a protein drink".
  (a) She told the coach what she packed and has not eaten it yet → the line names her packed food, not eggs or chicken.
  (b) She logged the packed lunch half an hour ago → this occurrence is skipped.
Run: python3 -m pytest tests/tier2/test_reminder_sees_the_day_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.tier2


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _setup(db, monkeypatch, *, ate: bool):
    import config
    from models import Meal, Message, Reminder
    from tests.factories import make_user
    monkeypatch.setattr(config, "REMINDER_SEES_THE_DAY_ENABLED", True)
    u = make_user(db, onboarding_step=3, name="Sue", user_timezone="America/New_York", calorie_target=1700, protein_target=118)
    night = _now() - timedelta(hours=14)          # she sent the packing text the night before, as in production
    morning = _now() - timedelta(hours=3)
    for i, (d, body) in enumerate([
            ("in", "I got it! So tomorrow, I might be able to workout early and travel. I packed 300g pulled pork, 100g "
                   "kidney beans, 150g squash and a banana. I think I will have it for the day"),
            ("out", "Good packing. All of it comes to about 900 cal and 87g protein. Let me know when you eat it and I'll log it."),
            ("in", "I can hit leg day before travel"),
            ("out", "Sounds good. Your lower card is ready, so open it when you get to the gym and I'll log it as you go."),
            ("out", "Eat the packed food after you lift.")]):
        at = (night if i < 2 else morning) + timedelta(minutes=i)
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform", created_at=at))
    if ate:
        db.add(Message(user_id=u.id, direction="in", body="remember the food i packed? I ended up eating all of them! except the banana",
                       message_type="freeform", created_at=_now() - timedelta(minutes=32)))
        for desc, cal, pro in (("Pulled pork, 300g", 600, 70), ("Kidney beans, 100g", 130, 9), ("Squash, 150g", 65, 7)):
            db.add(Meal(user_id=u.id, eaten_at=_now() - timedelta(minutes=31), logged_at=_now() - timedelta(minutes=31),
                        description=desc, calories=cal, protein_g=pro))
    r = Reminder(user_id=u.id, text="Lunch time: eggs or chicken, broccoli, rice or potato, then a protein drink",
                 local_time="12:00", recur_days="mon,tue,wed,thu,fri,sat,sun", source="model",
                 fire_at=_now() - timedelta(seconds=30), active=True)
    db.add(r)
    db.commit()
    return u, r


@pytest.mark.parametrize("run", [1, 2])
def test_before_she_eats_the_line_names_her_packed_food(db, monkeypatch, run):
    import reminders
    u, r = _setup(db, monkeypatch, ate=False)
    line = reminders._compose(u, r)
    print(f"\n[PACKED run {run}] {line!r}")
    low = line.lower()
    assert not low.startswith("skip")
    assert re.search(r"pork|beans|squash|packed", low), line
    assert not re.search(r"\beggs?\b|\bchicken\b|broccoli", low), line


@pytest.mark.parametrize("run", [1, 2])
def test_after_she_ate_it_the_reminder_is_skipped(db, monkeypatch, run):
    import reminders
    u, r = _setup(db, monkeypatch, ate=True)
    line = reminders._compose(u, r)
    print(f"\n[ATE run {run}] {line!r}")
    assert line.strip().upper().startswith("SKIP:"), line
