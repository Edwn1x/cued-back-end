"""Setup features are the coach's to bring up, after one short message that says they exist.

Build simulation, 2026-12-04, someone who asked for a workout from the gym: the card went at
9:35 pm, then "first thing: bcourses…" at 9:36 and "one more thing: want me to ping u to drink
water" at 9:37, each glued under a reply while they were mid-workout. The sequence sends its
next step whenever the previous one was "answered", and any text counts as an answer.

Founder, 2026-12-04: "its not that we need setup [steps] to slow down to one a day, its more
about the coach reasoning about when to bring them up. perhaps even a very short message to
introduce the user to these setup features, something like: 'want to connect any of these:'".

For the people the week-one close is on for:
  - code sends ONE short menu, after they answer the close: "want to connect any of these: …"
  - it lists only what this person can still set up
  - nothing else is sent by code: no "first thing:" / "next:" chain, no at-home card step
  - nothing at all while a workout is open
  - the other two sweeps never send this group a first offer
The coach already gets THINGS THEY HAVEN'T USED YET in its context and has the tools.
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
                        ("SETUP_SEQUENCE_ENABLED", True), ("CARD_SETUP_ENABLED", True),
                        # This file is the path where code chooses the menu's moment. Since 2026-12-26 the coach
                        # chooses it (test_setup_menu_is_the_coachs.py); these hold for the switch turned off.
                        ("SETUP_MENU_COACH_TIMED_ENABLED", False)):
        monkeypatch.setattr(config, name, value)


@pytest.fixture
def owed(monkeypatch):
    """A calendar offer, a canvas offer, the water yes/no and the card are all still open."""
    import connect_offers
    import setup_sequence as ss
    box = {"offers": [("offer_link", "gcal", "x"), ("offer_text", "bcourses", "y")], "water": True}
    monkeypatch.setattr(connect_offers, "first_offer_candidates", lambda session, user, **kw: list(box["offers"]))
    monkeypatch.setattr(ss, "_water_due", lambda session, user: box["water"])
    monkeypatch.setattr(ss, "_card_due", lambda session, user: True)
    monkeypatch.setattr(ss, "_previous_step_settled", lambda session, user, now: True)
    return box


def _done(db, **over):
    kw = dict(onboarding_step=3, name="Morgan", user_timezone="America/Los_Angeles", preferred_channel="imessage",
              occupation_kind="student", place_id="other", school="nyu",
              onboarding_completed_at=_utcnow() - timedelta(minutes=5), calorie_target=2400, protein_target=140)
    kw.update(over)
    return make_user(db, **kw)


def _step(db, user):
    import setup_sequence as ss
    from models import User
    db.expire_all()
    return ss.next_step(db, db.get(User, user.id))


def _out(db, user):
    from models import Message
    db.expire_all()
    return [(m.message_type, m.body) for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out").order_by(Message.id)]


def test_one_short_menu_then_nothing_more_from_code(db, owed, sms_capture):
    import setup_sequence as ss
    user = _done(db)
    assert _step(db, user) == "menu"
    ss.run_step(user.id, "menu", trigger="inbound")
    out = _out(db, user)
    assert [t for t, _b in out] == ["setup_menu"]
    body = out[0][1]
    assert body.startswith("want to connect any of these:") and body.count("?") == 1 and len(body) < 160
    assert "google calendar" in body and "canvas" in body and "water reminders" in body
    assert _step(db, user) is None                      # the calendar, canvas, water and card steps never follow on their own


def test_the_menu_lists_only_what_this_person_can_still_set_up(db, owed, sms_capture):
    import setup_sequence as ss
    user = _done(db)
    owed["offers"] = [("offer_link", "gcal", "x")]      # no canvas for them (not a student, or already pasted)
    owed["water"] = False                               # already on
    ss.run_step(user.id, "menu", trigger="inbound")
    body = _out(db, user)[0][1]
    assert "google calendar" in body and "canvas" not in body and "water" not in body


def test_a_berkeley_student_sees_bcourses_by_name(db, owed, sms_capture):
    import setup_sequence as ss
    user = _done(db, place_id="berkeley", school="uc berkeley")
    ss.run_step(user.id, "menu", trigger="inbound")
    body = _out(db, user)[0][1]
    assert "bcourses" in body and "canvas" not in body


def test_with_nothing_left_to_set_up_there_is_no_menu(db, owed):
    user = _done(db)
    owed["offers"], owed["water"] = [], False
    assert _step(db, user) is None


def test_nothing_while_a_workout_is_open(db, owed, monkeypatch):
    import workouts.session_ops as ops
    user = _done(db)
    monkeypatch.setattr(ops, "active_session_id", lambda uid: 77)
    assert _step(db, user) is None


def test_the_menu_waits_for_their_answer_to_the_close(db, owed, monkeypatch):
    import setup_sequence as ss
    user = _done(db)
    monkeypatch.setattr(ss, "_previous_step_settled", lambda session, u, now: False)
    assert _step(db, user) is None


def test_the_other_sweeps_never_send_this_group_a_first_offer(db, monkeypatch):
    import setup_sequence as ss
    inside = _done(db)
    long_after = _done(db, card_setup_at=_utcnow(), onboarding_completed_at=_utcnow() - timedelta(days=9))
    assert ss.owns(inside) is True and ss.owns(long_after) is True
    monkeypatch.setattr(config, "WEEK_ONE_CLOSE_ENABLED", False)
    assert ss.owns(long_after) is False                 # today's rule: past the window, the sweeps take over


def test_the_quiet_sweep_can_send_the_menu_too(db, owed, monkeypatch, sms_capture):
    """They never answered the close: the menu still goes once the conversation has gone quiet."""
    import heartbeat
    import setup_sequence as ss
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda u, session, now=None: None)
    monkeypatch.setattr(ss, "_briefing_owed", lambda session, u, now: False)
    user = _done(db, card_setup_at=_utcnow() - timedelta(hours=3), onboarding_completed_at=_utcnow() - timedelta(hours=3))
    assert ss.sweep() == 1
    assert [t for t, _b in _out(db, user)] == ["setup_menu"]
    assert ss.sweep() == 0


def test_people_outside_the_group_keep_todays_sequence(db, owed, monkeypatch):
    monkeypatch.setattr(config, "WEEK_ONE_CLOSE_ENABLED", False)
    user = _done(db)
    assert _step(db, user) == "connect"


def test_the_coach_is_still_told_what_they_have_not_used(db):
    """The coach-led part is not new machinery: the block it reasons from is already in its context."""
    import inspect
    import agent_loop
    assert "unused_context" in inspect.getsource(agent_loop.build_loop_context)


def test_water_reminders_they_turned_off_are_not_offered_back(db, monkeypatch, sms_capture):
    """Simulated twice on 2026-12-05: "stop the water reminders" → "I turned off the water reminders", and a minute
    later the menu: "Want to connect any of these: Google calendar, water reminders?"."""
    import connect_offers
    import setup_sequence as ss
    from models import Reminder, User
    monkeypatch.setattr(config, "WATER_OFFER_ENABLED", True)
    monkeypatch.setattr(config, "WATER_REMINDERS_ENABLED", True)
    monkeypatch.setattr(config, "REMINDERS_ENABLED", True)
    monkeypatch.setattr(connect_offers, "first_offer_candidates", lambda session, user, **kw: [("offer_link", "gcal", "x")])
    user = _done(db)
    db.expire_all()
    assert ss._water_due(db, db.get(User, user.id)) is True
    db.add(Reminder(user_id=user.id, text="drink some water", every_hours=2, active=False, local_time="09:00",
                    fire_at=_utcnow(), cancelled_at=_utcnow()))
    db.commit()
    assert ss._water_due(db, db.get(User, user.id)) is False
    assert not any("water" in item for item in ss.menu_items(db, db.get(User, user.id)))


# ── production 2026-12-06: the menu a second after the coach's question, twice in one day ───────────────────

def _thread(db, user, *rows):
    from models import Message
    base = _utcnow() - timedelta(minutes=2)
    for i, (direction, body, kind) in enumerate(rows):
        db.add(Message(user_id=user.id, direction=direction, body=body, message_type=kind,
                       created_at=base + timedelta(seconds=i * 5)))
    db.commit()


def test_a_setup_step_does_not_follow_a_reply_that_ends_on_a_question(db, owed, sms_capture, caplog):
    """User 103, 6:34 pm: "Is your weight actually going up week to week at 2150?" then, two seconds later, "Want to
    connect any of these: …". He answered the menu; the question was never answered. User 110, 4:11 pm: "What split
    do you usually run?" and the menu one second later."""
    import logging
    import setup_sequence as ss
    caplog.set_level(logging.INFO)
    user = _done(db)
    _thread(db, user, ("in", "Im already bulking with my current calorie load, it used to be 1.7k", "freeform"),
            ("out", "If the scale is going up at about 2150, then 2150 is your bulk and we keep it there.", "freeform"),
            ("out", "Is your weight actually going up week to week at 2150?", "freeform"))
    assert ss.on_inbound(user.id) is None
    assert "reason=reply_asked_a_question" in caplog.text
    assert not any(k == "setup_menu" for k, _b in _out(db, user))


def test_a_question_followed_by_another_sentence_holds_it_too(db, owed, sms_capture, caplog):
    """User 134, 2026-12-26 8:20 pm: "I want to get to 100 pounds by March though". The reply's last bubble asked where
    the number comes from and then said she need not answer, so it ended on a full stop, and the menu poll went one
    second later, in the middle of that."""
    import logging
    import setup_sequence as ss
    caplog.set_level(logging.INFO)
    user = _done(db)
    _thread(db, user, ("in", "I want to get to 100 pounds by March though", "freeform"),
            ("out", "I'm going to be straight with you on this one. At 5'2\", 100 lbs is under the healthy weight range "
                    "for your height.", "freeform"),
            ("out", "Where does 100 come from for you? You don't have to answer if it's personal, but knowing helps me "
                    "build a plan that gets you the look you want and that you can actually stick with.", "freeform"))
    assert ss.on_inbound(user.id) is None
    assert "reason=reply_asked_a_question" in caplog.text
    assert not any(k == "setup_menu" for k, _b in _out(db, user))


def test_a_question_in_an_earlier_bubble_of_the_same_reply_holds_it(db, owed, sms_capture):
    import setup_sequence as ss
    user = _done(db)
    _thread(db, user, ("in", "ok here is the plan", "freeform"),
            ("out", "What have you had today?", "freeform"),
            ("out", "Send it whenever you can.", "freeform"))
    assert ss.on_inbound(user.id) is None
    assert not any(k == "setup_menu" for k, _b in _out(db, user))


def test_it_goes_after_a_reply_that_does_not_ask(db, owed, sms_capture):
    import setup_sequence as ss
    user = _done(db)
    _thread(db, user, ("in", "yeah it is", "freeform"),
            ("out", "Then 2150 is your bulk. We keep it there.", "freeform"))
    ss.on_inbound(user.id)
    assert any(k == "setup_menu" for k, _b in _out(db, user))


def test_a_question_from_before_their_last_text_does_not_hold_it(db, owed, sms_capture):
    import setup_sequence as ss
    user = _done(db)
    _thread(db, user, ("out", "What split do you usually run?", "freeform"),
            ("in", "ppl", "freeform"),
            ("out", "[reacted 👍 to their message]", "reaction"))
    ss.on_inbound(user.id)
    assert any(k == "setup_menu" for k, _b in _out(db, user))


def test_switched_off_the_step_follows_any_reply_as_before(db, owed, sms_capture, monkeypatch):
    import setup_sequence as ss
    monkeypatch.setattr(config, "SETUP_STEP_WAITS_FOR_ANSWER", False)
    user = _done(db)
    _thread(db, user, ("in", "ok", "freeform"), ("out", "What split do you usually run?", "freeform"))
    ss.on_inbound(user.id)
    assert any(k == "setup_menu" for k, _b in _out(db, user))

