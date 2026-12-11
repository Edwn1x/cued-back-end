"""The coach is told what the gym ping is, so it does not promise a workout at a time.

Live 2026-12-10 (user 128): "At 2 I'll send today's upper workout." At 2:00 the ping went ("Gym time.") and no card
did. By design a card goes when they say they are going. Founder, same day: "we dont want to be sending a bunch of
cards if theyre not actually going to be working out, thats just annoying".
"""
from __future__ import annotations

import config
from tests.factories import make_user


def _block(db, user):
    import reminders
    from models import get_session, User
    s = get_session()
    try:
        return reminders.context_block(s.get(User, user.id), s) or ""
    finally:
        s.close()


def test_someone_with_a_program_gym_ping_gets_the_fact(db, monkeypatch):
    import reminders
    monkeypatch.setattr(config, "REMINDERS_ENABLED", True)
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    r = reminders.create_reminder(u.id, "gym", "14:00", days="mon,tue,wed,thu,fri", source="program")
    assert "error" not in r, r
    block = _block(db, u)
    assert "what the 'gym' one is: a short text at that time, nothing more" in block
    assert "The workout card does NOT go out with it" in block and "text me when you're heading in and I'll send it" in block
    monkeypatch.setattr(config, "GYM_PING_FACT_ENABLED", False)
    assert "what the 'gym' one is" not in _block(db, u)


def test_their_own_reminders_alone_do_not_carry_it(db, monkeypatch):
    import reminders
    monkeypatch.setattr(config, "REMINDERS_ENABLED", True)
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    reminders.create_reminder(u.id, "Lunch time", "12:00", days="mon,tue,wed,thu,fri,sat,sun")
    block = _block(db, u)
    assert "Lunch time" in block and "what the 'gym' one is" not in block
