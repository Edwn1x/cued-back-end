"""The coach writes each reminder with their day in front of it (REMINDER_SEES_THE_DAY_ENABLED).

Production 2026-12-09 (user 110): she told the coach the food she had packed for the day (pulled pork, kidney beans,
squash, a banana). At noon her standing reminder said "Lunch time: eggs or chicken, broccoli, rice or potato, then a
protein drink." The line was written by a small call that saw the reminder's text and the time, nothing else.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "REMINDER_SEES_THE_DAY_ENABLED", True)
    monkeypatch.setattr(config, "REMINDERS_ENABLED", True)


def _midday_zone() -> str:
    """A zone where it is about noon right now, so "two hours ago" and "thirty minutes ago" are on their current day
    whatever hour this runs at. With New York fixed, the test failed every evening from 9pm to 11pm Pacific (just
    after midnight there, the meal and the texts were yesterday's). No clock is pinned: CI has no time_machine."""
    n = datetime.now(timezone.utc).hour - 12          # Etc/GMT+N is UTC minus N hours
    return f"Etc/GMT{n:+d}" if n else "Etc/GMT"


def _sue(db):
    from models import Meal, Message
    u = make_user(db, onboarding_step=3, user_timezone=_midday_zone(), name="Sue")
    t = _now() - timedelta(hours=2)
    db.add(Message(user_id=u.id, direction="in", created_at=t, message_type="freeform",
                   body="I packed 300g pulled pork, 100g kidney beans, 150g squash and a banana. I will have it for the day"))
    db.add(Message(user_id=u.id, direction="out", created_at=t + timedelta(seconds=20), message_type="freeform",
                   body="Good packing. All of it comes to about 900 cal and 87g protein."))
    db.add(Meal(user_id=u.id, eaten_at=_now() - timedelta(minutes=30), logged_at=_now() - timedelta(minutes=30),
                description="Pulled pork, 300g", calories=600, protein_g=70))
    db.commit()
    return u


def _daily(db, u, text="Lunch time: eggs or chicken, broccoli, rice or potato, then a protein drink", recur=True):
    from models import Reminder
    r = Reminder(user_id=u.id, text=text, local_time="12:00", recur_days="mon,tue,wed,thu,fri,sat,sun" if recur else None,
                 source="model", fire_at=_now() - timedelta(seconds=30), active=True)
    db.add(r)
    db.commit()
    return r


def test_the_reminder_writer_is_shown_their_day(db, on, anthropic_stub):
    import reminders
    u = _sue(db)
    r = _daily(db, u)
    anthropic_stub.push("Lunch time: the pork and beans you packed.")
    out = reminders._compose(u, r)
    call = anthropic_stub.calls[-1]
    system = " ".join(b["text"] for b in call["system"])
    assert "## THEIR DAY SO FAR" in system and "I packed 300g pulled pork" in system and "Pulled pork, 300g" in system
    ask = call["messages"][0]["content"]
    assert "name THAT food" in ask and "reply with exactly `SKIP:" in ask and "Its purpose" in ask
    assert out == "Lunch time: the pork and beans you packed."


def test_a_moot_occurrence_of_a_repeating_reminder_is_skipped_and_rearmed(db, on, anthropic_stub, sms_capture, caplog):
    import logging
    import reminders
    from models import Reminder
    u = _sue(db)
    r = _daily(db, u)
    anthropic_stub.push("SKIP: she ate the packed pork 30 min ago")
    with caplog.at_level(logging.INFO):
        assert reminders._fire_one(r.id, _now()) is False
    assert sms_capture == [] and "REMINDER_SKIPPED_BY_COACH" in caplog.text
    db.expire_all()
    row = db.get(Reminder, r.id)
    assert row.active and row.fire_at > _now()


def test_a_one_off_always_goes(db, on, anthropic_stub, sms_capture):
    import reminders
    u = _sue(db)
    r = _daily(db, u, text="call mom", recur=False)
    anthropic_stub.push("SKIP: no reason")
    assert reminders._fire_one(r.id, _now()) is True
    assert [b for _, b in sms_capture] == ["reminder: call mom"]
    ask = anthropic_stub.calls[-1]["messages"][0]["content"]
    assert "SKIP" not in ask                                   # a one-off is never offered the skip


def test_switched_off_the_writer_sees_nothing_new(db, monkeypatch, anthropic_stub):
    import reminders
    monkeypatch.setattr(config, "REMINDER_SEES_THE_DAY_ENABLED", False)
    u = _sue(db)
    r = _daily(db, u)
    anthropic_stub.push("Lunch time.")
    reminders._compose(u, r)
    call = anthropic_stub.calls[-1]
    assert "THEIR DAY SO FAR" not in " ".join(b["text"] for b in call["system"])
    assert "SKIP" not in call["messages"][0]["content"]
