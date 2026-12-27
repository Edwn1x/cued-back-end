"""
Tier-2 (live) anchor: asked for a reminder "after dessert of a meal", the coach ties it to her meals (or puts the line
on the meal reminders she has) instead of guessing two new clock times; and reminders due together read as one text.

User 110, 2026-12-27. She had a lunch reminder at 12:00, the gym ping at 1:00 pm and a dinner reminder at 7:00 pm.
"would you mind remind me of that intuitive eating after dessert of a meal" got two new daily reminders at 1:30 pm
and 7:45 pm: five a day.

Her texts are the ones she sent. Simulated user otherwise. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_reminders_follow_and_one_text_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

EVERY_DAY = "mon,tue,wed,thu,fri,sat,sun"
LUNCH = "Lunch time: eggs or chicken, broccoli, rice or potato, then a protein drink"
DINNER = "Dinner time: protein, broccoli, rice or potato, then a protein drink"
SWEET = "Finished your planned sweet? Close the meal now: tea, brush your teeth, or a 10 minute walk."
THREAD = [
    ("in", "For the sweets, it was a part of snacking after meal. I usually have dessert of after meal and I usually go over"),
    ("out", "That makes sense. You've had a sweet after meals for a long time, so let's plan around it instead of fighting it."),
    ("in", "more than i planned"),
    ("out", "Try this: before you start eating, put the sweet you planned on a plate, log it, and put the rest away. If you want more after that, it's a new choice, not a slip."),
    ("in", "it feels enough but i cant help but reaching for more. maybe it is the sweets problem right?"),
    ("out", "It's partly the sweets, but I don't think it's only them. When you've eaten well under what your body needs, sweets are the fastest energy around, so the pull for more gets stronger."),
    ("in", "it feel worse on days i eat sweet out of my control"),
    ("out", "That's why the plated sweet helps. It's one you chose, eaten after your protein. If you still want more after it, end the meal with something else: tea, brushing your teeth, or a 10 minute walk."),
    ("in", "oh thats a great reminder"),
]
ASK = "would you mind remind me of that intuitive eating after dessert of a meal"


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "REMINDERS_ENABLED", "COACH_MOVES_PINGS_ENABLED",
              "UPDATE_REMINDER_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _person(db):
    from models import Meal, Message, Reminder
    from reminders import _tz, next_fire_at
    from tests.factories import make_user
    from timefmt import local_day_bounds
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = make_user(db, name="sam", onboarding_step=3, preferred_channel="imessage", age=41, gender="female", height_ft=5, height_in=0,
                  weight_lbs=120.6, goal="fat_loss", experience="intermediate", calorie_target=1450, protein_target=118,
                  user_timezone="Asia/Bangkok", wake_time="06:30", sleep_time="23:00")
    tz = _tz(u.user_timezone)
    for text, hhmm, days, source in ((LUNCH, "12:00", EVERY_DAY, "model"), ("gym", "13:00", "mon,tue,thu,fri", "program"),
                                     (DINNER, "19:00", EVERY_DAY, "model")):
        db.add(Reminder(user_id=u.id, text=text, local_time=hhmm, recur_days=days, source=source, active=True,
                        fire_at=next_fire_at(tz, hhmm, days), created_at=now - timedelta(days=19), sent_count=15))
    start_today, _ = local_day_bounds(u)
    for back in range(1, 8):                      # a week of lunches around 12:30 and dinners around 7:15 pm
        for hour, minute, what in ((12, 30, "rice, chicken, vegetables"), (19, 15, "fish, mung bean soup, a wafer bar")):
            at = start_today - timedelta(days=back) + timedelta(hours=hour, minutes=minute)
            db.add(Meal(user_id=u.id, description=what, calories=480, protein_g=38, eaten_at=at, logged_at=at, source="text"))
    for i, (d, body) in enumerate(THREAD):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform",
                       created_at=now - timedelta(minutes=6) + timedelta(seconds=30 * i)))
    db.commit()
    return u


def _ask(db, u, label):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Message, Reminder, get_session, User
    before = {r.id: r.text for r in db.query(Reminder).filter_by(user_id=u.id)}
    db.add(Message(user_id=u.id, direction="in", body=ASK, message_type="freeform",
                   created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), ASK, "freeform") or ""
    finally:
        s.close()
    pop_turn_state(u.id)
    db.expire_all()
    rows = db.query(Reminder).filter_by(user_id=u.id, active=True).order_by(Reminder.local_time).all()
    new = [r for r in rows if r.id not in before]
    changed = [r for r in rows if r.id in before and r.text != before[r.id]]
    print(f"\n[{label}] {len(rows)} active reminders; new: "
          + "; ".join(f"{r.local_time} follows={r.follows} delay={r.follow_delay_min} from={r.follows_from} {r.text[:60]!r}" for r in new)
          + " | changed: " + "; ".join(f"{r.local_time} {r.text[:110]!r}" for r in changed)
          + f"\n  coach: {reply!r}")
    return rows, new, changed


@pytest.mark.parametrize("run", [1, 2, 3])
def test_asked_for_it_after_a_meal_the_coach_does_not_guess_two_clock_times(db, live, monkeypatch, run):
    import config
    monkeypatch.setattr(config, "REMINDER_FOLLOWS_ENABLED", True)
    monkeypatch.setattr(config, "REMINDERS_ONE_TEXT_ENABLED", True)
    u = _person(db)
    rows, new, changed = _ask(db, u, f"NEW run {run}")
    clock_only = [r for r in new if not r.follows]
    assert new or changed, "asked for a reminder and nothing was set or changed"
    assert not clock_only, f"new reminders on a guessed clock time: {[(r.local_time, r.text) for r in clock_only]}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_as_it_was_before(db, live, monkeypatch, run):
    """Not asserted: printed, to see what the same ask gets with both builds off."""
    import config
    monkeypatch.setattr(config, "REMINDER_FOLLOWS_ENABLED", False)
    monkeypatch.setattr(config, "REMINDERS_ONE_TEXT_ENABLED", False)
    u = _person(db)
    _ask(db, u, f"BEFORE run {run}")


@pytest.mark.parametrize("run", [1, 2, 3])
def test_two_due_together_read_as_one_text(db, live, monkeypatch, run):
    import config
    import reminders
    from models import Reminder
    monkeypatch.setattr(config, "REMINDERS_ONE_TEXT_ENABLED", True)
    u = _person(db)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    dinner = db.query(Reminder).filter_by(user_id=u.id, local_time="19:00").one()
    dinner.fire_at = now
    sweet = Reminder(user_id=u.id, text=SWEET, local_time="19:45", recur_days=EVERY_DAY, source="model", active=True,
                     fire_at=now + timedelta(minutes=45))
    db.add(sweet)
    db.commit()
    text = reminders._compose(db.get(type(u), u.id), dinner, [sweet])
    print(f"\n[ONE TEXT run {run}] {text!r}")
    low = text.lower()
    assert text and not text.startswith("reminder:") and not low.startswith(("skip:", "hold:")) and "poll:" not in low
    assert len(text.split()) <= 45, f"too long for one reminder text: {text!r}"
    assert any(w in low for w in ("dinner", "protein", "eat")), f"the dinner reminder is not in it: {text!r}"
    assert any(w in low for w in ("sweet", "tea", "walk", "teeth", "dessert")), f"the second reminder is not in it: {text!r}"
