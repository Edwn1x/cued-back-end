"""Setup steps slow down (build plan step 3.3), for the people the week-one close is on for.

Build simulation, 2026-12-04, someone who asked for a workout from the gym: the card went at
9:35 pm, then "first thing: bcourses…" at 9:36 and "one more thing: want me to ping u to drink
water" at 9:37, each glued under a reply while they were mid-workout. The sequence sends its
next step whenever the previous one was "answered", and any text counts as an answer.

For this group:
  - one setup step a day (their local day): the calendar offer, the water yes/no and the first
    card each count
  - none while a workout session is open
  - the card goes first when their first session is today or tomorrow
  - the setup sequence stays the only sender for the whole setup window, also after the card
    went, so the other two sweeps cannot slip one in
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name, value in (("WEEK_ONE_CLOSE_ENABLED", True), ("INTAKE_IN_LOOP_ENABLED", True),
                        ("INTAKE_IN_LOOP_USER_IDS", frozenset()), ("INTAKE_IN_LOOP_SINCE", None),
                        ("SETUP_SEQUENCE_ENABLED", True), ("CARD_SETUP_ENABLED", True)):
        monkeypatch.setattr(config, name, value)


@pytest.fixture
def owed(monkeypatch):
    """Everything is still owed: an offer, the water yes/no and the card."""
    import connect_offers
    import setup_sequence as ss
    monkeypatch.setattr(connect_offers, "first_offer_candidates", lambda session, user: ["gcal"])
    monkeypatch.setattr(ss, "_water_due", lambda session, user: True)
    monkeypatch.setattr(ss, "_card_due", lambda session, user: True)
    monkeypatch.setattr(ss, "_previous_step_settled", lambda session, user, now: True)


def _done(db, **over):
    kw = dict(onboarding_step=3, name="Morgan", user_timezone="America/Los_Angeles", preferred_channel="imessage",
              onboarding_completed_at=_utcnow() - timedelta(minutes=5), calorie_target=2400, protein_target=140)
    kw.update(over)
    return make_user(db, **kw)


def _sent(db, user, mtype, *, ago=timedelta(seconds=1)):
    from models import Message
    db.add(Message(user_id=user.id, direction="out", body="x", message_type=mtype, created_at=_utcnow() - ago))
    db.commit()


def _step(db, user):
    import setup_sequence as ss
    db.expire_all()
    from models import User
    return ss.next_step(db, db.get(User, user.id))


@pytest.mark.parametrize("already", ["connect_offer", "water_offer", "card_setup", "workout_card",
                                     "workout_intro", "workout_exercise"])      # the last two: a workout sent as texts on SMS
def test_one_step_a_day(db, owed, already):
    user = _done(db)
    assert _step(db, user) in ("connect", "card")
    _sent(db, user, already)
    assert _step(db, user) is None


def test_the_next_day_the_next_step_goes(db, owed):
    user = _done(db, onboarding_completed_at=_utcnow() - timedelta(hours=30))
    _sent(db, user, "connect_offer", ago=timedelta(hours=26))          # yesterday, their time
    assert _step(db, user) is not None


def test_the_week_and_a_link_are_not_the_days_step(db, owed):
    """The week-one bubble and a link they asked for are not setup steps of their own."""
    user = _done(db)
    _sent(db, user, "program_brief")
    _sent(db, user, "connect_link")
    assert _step(db, user) is not None


def test_nothing_while_a_workout_is_open(db, owed, monkeypatch):
    import workouts.session_ops as ops
    user = _done(db)
    monkeypatch.setattr(ops, "active_session_id", lambda uid: 77)
    assert _step(db, user) is None


def _program(days):
    return {"days": {d: "upper" for d in days}, "times": {d: "18:00" for d in days}}


def test_the_card_goes_first_when_the_first_session_is_today_or_tomorrow(db, owed):
    import week_one
    user = _done(db)
    local = week_one._local_now(user)
    tomorrow = week_one.WEEKDAYS[(local.weekday() + 1) % 7]
    in_three = week_one.WEEKDAYS[(local.weekday() + 3) % 7]
    user.program = _program([tomorrow])
    db.commit()
    assert _step(db, user) == "card"
    user.program = _program([in_three])
    db.commit()
    assert _step(db, user) == "connect"


def test_people_outside_the_group_keep_todays_pace(db, owed, monkeypatch):
    monkeypatch.setattr(config, "WEEK_ONE_CLOSE_ENABLED", False)
    user = _done(db)
    _sent(db, user, "connect_offer")
    assert _step(db, user) == "connect"


def test_the_sequence_stays_the_only_sender_after_the_card_went(db, monkeypatch):
    import setup_sequence as ss
    user = _done(db, card_setup_at=_utcnow())
    assert ss.owns(user) is True                         # so connect_offers.sweep and water_offer.sweep stay out
    day3 = _done(db, card_setup_at=_utcnow(), onboarding_completed_at=_utcnow() - timedelta(hours=60))
    assert ss.owns(day3) is True                         # one step a day needs more than 48 hours: five days for this group
    old = _done(db, card_setup_at=_utcnow(), onboarding_completed_at=_utcnow() - timedelta(hours=130))
    assert ss.owns(old) is False                         # past the window: the usual sweeps take over
    monkeypatch.setattr(config, "WEEK_ONE_CLOSE_ENABLED", False)
    assert ss.owns(user) is False                        # today's rule


def test_the_sweep_still_reaches_them_after_the_card_went(db, owed, monkeypatch):
    import heartbeat
    import setup_sequence as ss
    ran = []
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda u, session, now=None: None)
    monkeypatch.setattr(ss, "_briefing_owed", lambda session, u, now: False)
    monkeypatch.setattr(ss, "run_step", lambda uid, step, now=None, trigger="": ran.append((uid, step)) or "ok")
    user = _done(db, card_setup_at=_utcnow() - timedelta(hours=26), onboarding_completed_at=_utcnow() - timedelta(hours=26))
    assert ss.sweep() == 1 and ran and ran[0][0] == user.id


def test_the_longer_window_is_only_for_this_group(db, owed, monkeypatch):
    user = _done(db, onboarding_completed_at=_utcnow() - timedelta(hours=60))
    assert _step(db, user) is not None                   # day three: a step is still owed and still goes
    monkeypatch.setattr(config, "WEEK_ONE_CLOSE_ENABLED", False)
    assert _step(db, user) is None                       # today's rule: 48 hours
