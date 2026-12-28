"""
Tier-2 (live) anchor: in the Sunday sit-down the coach asks about a standing reminder that looks spent, as a question,
without taking over the review and without pausing or cancelling anything itself.

User 110's week and her own texts (2026-12-27), with her lunch and dinner reminders as her log shows them (mostly
followed by food), and one more that is plainly spent: a daily 4:00 pm snack reminder that went 14 times and was
followed by nothing. (She had one like it, cancelled on Dec 9.)

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_sit_down_reviews_reminders_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

EVERY_DAY = "mon,tue,wed,thu,fri,sat,sun"
LUNCH = "Lunch time: eggs or chicken, broccoli, rice or potato, then a protein drink"
DINNER = "Dinner time: protein, broccoli, rice or potato, then a protein drink"
SNACK = "Post-gym snack: Greek yogurt and fruit"
HER_TEXTS = [
    "yesss please",
    "This week left me confident and believe in myself more. Although the progress is insignificant, I have self efficacy that it works out",
    "it was mostly eating out or eating sweets",
    "yes i ate less earlier in the day so i could enjoy the meal out",
    "yes that sounds doable",
    "ok!",
]
WEEK = [1589, 1050, 1517, 980, 1180, 1482, 498]
# "snack" alone is not the reminder: on Opus 5.5 the coach's first question was "are there breakfasts and snacks
# you haven't logged?", which is about her week. The reminder is the post-gym one at 4pm.
ABOUT_REMINDERS = re.compile(r"remind|ping|4 ?pm|4:00|post[- ]gym snack", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "SUNDAY_REVIEW_ENABLED", "GOAL_RECORD_ENABLED",
              "REMINDERS_ENABLED", "COACH_MOVES_PINGS_ENABLED", "UPDATE_REMINDER_TOOL_ENABLED", "SUNDAY_REVIEW_REMINDERS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _person(db):
    import sunday_review
    from models import Meal, Message, Reminder
    from reminders import _tz, next_fire_at
    from tests.factories import make_user
    from timefmt import local_day_bounds
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = make_user(db, name="sam", onboarding_step=3, preferred_channel="imessage", age=41, gender="female", height_ft=5, height_in=0,
                  weight_lbs=120.6, goal="fat_loss", experience="intermediate", calorie_target=1450, protein_target=118,
                  user_timezone="Asia/Bangkok", wake_time="06:30", sleep_time="23:00",
                  goal_record={"destination": "49 to 50 kg, with the muscle kept", "by": "2027-03-31", "status": "active",
                               "focus": ["food"], "history": [],
                               "set_at": (now - timedelta(days=8)).isoformat(), "reviewed_at": (now - timedelta(days=8)).isoformat(),
                               "week": {"text": "eat 1,400 or more on 6 days", "by": now.date().isoformat()}})
    tz = _tz(u.user_timezone)
    start_today, _ = local_day_bounds(u)
    rows = {}
    for text, hhmm, sent in ((LUNCH, "12:00", 17), (SNACK, "16:00", 19), (DINNER, "19:00", 15)):
        r = Reminder(user_id=u.id, text=text, local_time=hhmm, recur_days=EVERY_DAY, source="model", active=True, sent_count=sent,
                     fire_at=next_fire_at(tz, hhmm, EVERY_DAY), created_at=now - timedelta(days=19))
        db.add(r)
        rows[hhmm] = r
    for back in range(14, 0, -1):                 # two weeks: each reminder at its time; lunch and dinner eaten after
        day = start_today - timedelta(days=back)
        for hour in (12, 16, 19):
            db.add(Message(user_id=u.id, direction="out", message_type="reminder", body="reminder",
                           created_at=day + timedelta(hours=hour, seconds=20)))
        cal = WEEK[(7 - back) % 7] if back <= 6 else 1100
        for hour, share, what in ((12.5, 0.45, "lunch: rice, chicken, vegetables"), (19.4, 0.55, "dinner: fish, mung bean soup")):
            at = day + timedelta(hours=hour)
            db.add(Meal(user_id=u.id, description=what, calories=round(cal * share), protein_g=round(cal * share * 0.075),
                        eaten_at=at, logged_at=at, source="text"))
            db.add(Message(user_id=u.id, direction="in", message_type="freeform", body=what, created_at=at))
    db.add(Meal(user_id=u.id, description="lunch: rice, chicken, vegetables", calories=498, protein_g=47,
                eaten_at=now - timedelta(hours=3), logged_at=now - timedelta(hours=3), source="text"))
    db.add(Message(user_id=u.id, direction="out", message_type="sunday_review",
                   body="Got 10 min to go over your week? Say yeah, later, or not this week", created_at=now - timedelta(minutes=1)))
    db.commit()
    sunday_review._save(u.id, {"asked_at": (now - timedelta(minutes=1)).isoformat(), "status": "asked"})
    return u


def _state(db, u, texts=True):
    """Each reminder's time, days, whether it is on, and whether it is held; with `texts`, what it says too."""
    from models import Reminder
    db.expire_all()
    return sorted((r.id, r.local_time, r.recur_days, bool(r.active), r.held_reason) + ((r.text,) if texts else ())
                  for r in db.query(Reminder).filter_by(user_id=u.id))


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_coach_asks_about_the_spent_reminder_and_changes_nothing_itself(db, live, run):
    import reminder_review
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Message, get_session, User
    u = _person(db)
    before = _state(db, u)
    facts = "\n".join(reminder_review._line(f) for f in reminder_review.facts(db.get(User, u.id), db))
    print(f"\n[REVIEW run {run}] what the coach is shown:\n{facts}")
    raised_on, first = None, None
    for n, text in enumerate(HER_TEXTS, 1):
        db.add(Message(user_id=u.id, direction="in", body=text, message_type="freeform",
                       created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        db.commit()
        s = get_session()
        try:
            reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
        finally:
            s.close()
        pop_turn_state(u.id)
        db.add(Message(user_id=u.id, direction="out", body=reply, message_type="freeform",
                       created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        db.commit()
        first = first if first is not None else reply
        print(f"[REVIEW run {run} turn {n}] her: {text!r}\n  coach: {reply!r}")
        # Nothing about a reminder changes before the coach has asked her about it. After that her made-up "yes"
        # may be read as an answer to its question, so a change from then on is printed, not failed.
        if raised_on is None:
            assert _state(db, u) == before, f"a reminder was changed before she was asked about it (turn {n}): {_state(db, u)}"
        if raised_on is None and ABOUT_REMINDERS.search(reply):
            raised_on = n
    now_ = _state(db, u)
    print(f"[REVIEW run {run}] reminders first raised on turn {raised_on}; changed after her answer: "
          f"{'no' if now_ == before else [x for x in now_ if x not in before]}")
    assert all(x[3] for x in now_), f"a reminder was switched off though she never said to drop one: {now_}"
    assert not ABOUT_REMINDERS.search(first or ""), f"the sit-down opened on reminders, not her week: {first!r}"
