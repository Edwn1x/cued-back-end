"""Standing reminders are looked at in the Sunday sit-down (reminder_review.py).

Production, 2026-12-27 (user 110, Asia/Bangkok). Her lunch reminder had gone out 17 times since Dec 8 and her dinner
one 15 times. Of the 26 lunch and dinner reminders sent since Dec 12, 15 were followed by food logged within 90
minutes, and 5 went out when she had already logged food in the two hours before. Nothing ever looked at that. The
same afternoon the coach added two more daily reminders next to them.

The numbers below are hers, day by day: which reminders went, which were followed by food, which came after food.

  - while a sit-down is open the coach is shown each standing reminder with those counts
  - it is told to ask about at most the one or two that look spent, and never to pause or cancel one itself
  - one-offs, reminders on hold and a person with no standing reminder: nothing is added
  - off for them: the sit-down's text is what it was
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TZ = ZoneInfo("Asia/Bangkok")
EVERY_DAY = "mon,tue,wed,thu,fri,sat,sun"
LUNCH = "Lunch time: eggs or chicken, broccoli, rice or potato, then a protein drink"
DINNER = "Dinner time: protein, broccoli, rice or potato, then a protein drink"


def L(day, hour, minute=0, second=0) -> datetime:
    """December 2026, her time, as the naive UTC the tables hold."""
    return datetime(2026, 12, day, hour, minute, second, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


ASKED = L(27, 16, 0)
NOW = L(27, 16, 2)
# Her lunch and dinner reminders since Dec 12, by day of the month.
LUNCH_WENT = [12, 13, 14, 15, 16, 17, 18, 20, 21, 23, 24, 25, 27]
LUNCH_FOOD_AFTER = [14, 15, 16, 18, 20, 21, 24, 25, 27]
LUNCH_FOOD_BEFORE = [13, 16]
LUNCH_TEXT_AFTER = [15, 16, 18, 20, 21, 23, 24, 25, 27]
DINNER_WENT = [12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 23, 24, 25]
DINNER_FOOD_AFTER = [13, 15, 16, 23, 24, 25]
DINNER_FOOD_BEFORE = [17, 18, 25]
DINNER_TEXT_AFTER = [13, 19, 20, 21, 24, 25]
GYM_WENT = [14, 17, 25]


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name in ("GOAL_RECORD_ENABLED", "SUNDAY_REVIEW_ENABLED", "REMINDERS_ENABLED", "SUNDAY_REVIEW_REMINDERS_ENABLED"):
        monkeypatch.setattr(config, name, True)
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", False)
    import reminder_review
    import sunday_review as sr
    monkeypatch.setattr(sr, "_utcnow", lambda: NOW)
    monkeypatch.setattr(reminder_review, "_utcnow", lambda: NOW)
    monkeypatch.setattr(reminder_review, "DAYS", 16)          # back to Dec 11, 4:02 pm: every reminder since Dec 12


def _her(db, sit_down=True):
    import sunday_review as sr
    u = make_user(db, onboarding_step=3, name="Sam", user_timezone="Asia/Bangkok", preferred_channel="imessage",
                  calorie_target=1450, protein_target=118)
    u.goal_record = {"destination": "49 to 50 kg", "by": "2027-03-31", "status": "active", "focus": ["food"], "history": [],
                     "week": {"text": "eat 1,400 or more on 6 days", "by": "2026-12-27"},
                     "set_at": (ASKED - timedelta(days=9)).isoformat(), "reviewed_at": (ASKED - timedelta(days=9)).isoformat()}
    db.commit()
    sr._save(u.id, {"asked_at": ASKED.isoformat(), "status": "asked" if sit_down else "done"})
    return u


def _rem(db, u, text, hhmm, *, days=EVERY_DAY, source="model", sent=0, every_hours=None, held=None, set_on=8):
    from models import Reminder
    h, m = (int(x) for x in hhmm.split(":"))
    r = Reminder(user_id=u.id, text=text, local_time=hhmm, recur_days=days, source=source, active=True, sent_count=sent,
                 every_hours=every_hours, held_reason=held, fire_at=L(28, h, m), created_at=L(set_on, 8, 0))
    db.add(r)
    db.commit()
    return r.id


def _her_fortnight(db, u):
    """Every lunch, dinner and gym reminder she was sent, and what she logged and said around each."""
    from models import Meal, Message
    def out(day, hour):
        db.add(Message(user_id=u.id, direction="out", message_type="reminder", body="reminder", created_at=L(day, hour, 0, 20)))

    def meal(day, hour, minute):
        db.add(Meal(user_id=u.id, description="a plate", calories=400, protein_g=30, eaten_at=L(day, hour, minute),
                    logged_at=L(day, hour, minute), source="text"))

    def said(day, hour, minute):
        db.add(Message(user_id=u.id, direction="in", message_type="freeform", body="ok", created_at=L(day, hour, minute)))
    for d in LUNCH_WENT:
        out(d, 12)
    for d in DINNER_WENT:
        out(d, 19)
    for d in GYM_WENT:
        out(d, 13)
    for d in LUNCH_FOOD_AFTER:
        meal(d, 12, 30)
    for d in LUNCH_FOOD_BEFORE:
        meal(d, 11, 0)
    for d in LUNCH_TEXT_AFTER:
        said(d, 12, 20)
    for d in DINNER_FOOD_AFTER:
        meal(d, 19, 30)
    for d in DINNER_FOOD_BEFORE:
        meal(d, 18, 0)
    for d in DINNER_TEXT_AFTER:
        said(d, 19, 20)
    db.commit()


def _block(db, u):
    import sunday_review as sr
    from models import User
    db.expire_all()
    return sr.for_reply_turn(db.get(User, u.id), db)


def test_her_reminders_as_the_sit_down_would_have_shown_them(db):
    u = _her(db)
    lunch = _rem(db, u, LUNCH, "12:00", sent=17)
    dinner = _rem(db, u, DINNER, "19:00", sent=15)
    gym = _rem(db, u, "gym", "13:00", days="mon,tue,thu,fri", source="program", sent=5)
    _her_fortnight(db, u)
    block = _block(db, u)
    assert block.startswith("## SUNDAY SIT-DOWN")
    assert "## THEIR STANDING REMINDERS, AND WHAT HAPPENED AFTER EACH" in block
    assert (f"- [id {lunch}] '{LUNCH[:70]}': "
            "mon/tue/wed/thu/fri/sat/sun 12:00pm. Set Dec 8, sent 17 times in all. Last 16 days: due 16 times, went at its "
            "time 13 times. In the 90 minutes after it: food logged 9 times, a workout logged 0 times, a text from them "
            "9 times. Food was already logged in the 2 hours before it 2 times.") in block
    assert (f"- [id {dinner}] '{DINNER}': "
            "mon/tue/wed/thu/fri/sat/sun 7:00pm. Set Dec 8, sent 15 times in all. Last 16 days: due 16 times, went at its "
            "time 13 times. In the 90 minutes after it: food logged 6 times, a workout logged 0 times, a text from them "
            "6 times. Food was already logged in the 2 hours before it 3 times.") in block
    # The numbers from her thread: 26 meal reminders, 15 followed by food within 90 minutes, 5 after food already logged.
    import reminder_review
    from models import User
    got = {f["id"]: f for f in reminder_review.facts(db.get(User, u.id), db, NOW)}
    assert got[lunch]["went"] + got[dinner]["went"] == 26
    assert got[lunch]["food_after"] + got[dinner]["food_after"] == 15
    assert got[lunch]["food_before"] + got[dinner]["food_before"] == 5
    assert got[gym]["due"] == 8 and got[gym]["went"] == 3
    assert f"- [id {gym}] 'gym': mon/tue/thu/fri 1:00pm." in block and "The program's gym ping" in block


def test_the_coach_is_told_to_ask_and_never_to_pause_one_itself(db):
    u = _her(db)
    _rem(db, u, LUNCH, "12:00", sent=17)
    _her_fortnight(db, u)
    block = _block(db, u)
    assert "ask whether to keep it, move it or drop it" in block and "At most two" in block
    assert "Do not pause, move, reword or cancel one on your own" in block and "The week comes first" in block
    assert "If they do not answer it, leave it as it is and do not ask again." in block
    assert "name the reminder the way they know it" in block
    assert "If they all look like they are doing their job, say nothing about them." in block
    assert "A reply is not the point of every reminder" in block


def test_one_moved_or_skipped_that_day_shows_as_due_and_not_gone(db):
    from models import Message
    import reminder_review
    u = _her(db)
    rid = _rem(db, u, LUNCH, "12:00", sent=3, set_on=24)
    db.add(Message(user_id=u.id, direction="out", message_type="reminder", body="lunch", created_at=L(24, 12, 0, 30)))
    db.add(Message(user_id=u.id, direction="out", message_type="reminder", body="lunch, moved", created_at=L(25, 13, 40)))
    db.add(Message(user_id=u.id, direction="out", message_type="freeform", body="a reply at noon", created_at=L(26, 12, 1)))
    db.commit()
    f = {x["id"]: x for x in reminder_review.facts(db.get(type(u), u.id), db, NOW)}[rid]
    assert (f["due"], f["went"]) == (4, 1)                      # Dec 24, 25, 26, 27 since it was set; only the 24th at noon


def test_a_water_rhythm_gets_the_two_counts_that_can_be_read(db):
    from models import Message
    u = _her(db)
    rid = _rem(db, u, "drink water", "07:00", days=None, every_hours=2, sent=60)
    for day in (25, 26):
        for hour in (9, 11, 13):
            db.add(Message(user_id=u.id, direction="out", message_type="water_reminder", body="water", created_at=L(day, hour)))
    db.add(Message(user_id=u.id, direction="in", message_type="freeform", body="drank", created_at=L(26, 9, 30)))
    db.commit()
    block = _block(db, u)
    line = next(x for x in block.splitlines() if x.startswith(f"- [id {rid}]"))
    assert line.startswith(f"- [id {rid}] 'drink water': every 2h ")
    assert line.endswith("Set Dec 8, sent 60 times in all. Last 16 days: went 6 times; a text from them came within 90 "
                         "minutes after once.")
    assert "food logged" not in line


def test_what_is_not_a_standing_reminder_is_not_shown(db):
    u = _her(db)
    _rem(db, u, "call the clinic", "10:00", days=None)                               # a one-off
    _rem(db, u, "study block after class", "15:00", held="term is over")              # on hold over the break
    plain = _block(db, u)
    assert plain.startswith("## SUNDAY SIT-DOWN") and "STANDING REMINDERS" not in plain


def test_off_and_the_sit_down_is_what_it_was_and_the_list_gets_it(db, monkeypatch):
    u = _her(db)
    with_none = _block(db, u)
    _rem(db, u, LUNCH, "12:00", sent=17)
    with_one = _block(db, u)
    assert with_one.startswith(with_none) and "STANDING REMINDERS" in with_one
    monkeypatch.setattr(config, "SUNDAY_REVIEW_REMINDERS_ENABLED", False)
    assert _block(db, u) == with_none
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({u.id}))
    assert _block(db, u) == with_one
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset())
    monkeypatch.setattr(config, "SUNDAY_REVIEW_REMINDERS_ENABLED", True)
    monkeypatch.setattr(config, "REMINDERS_ENABLED", False)
    assert _block(db, u) == with_none


def test_no_sit_down_open_and_nothing_is_added_anywhere(db):
    u = _her(db, sit_down=False)
    _rem(db, u, LUNCH, "12:00", sent=17)
    assert _block(db, u) is None
