"""The setup poll is the coach's to send (SETUP_MENU_COACH_TIMED_ENABLED).

Production 2026-12-26, 8:20 pm (user 134). She had just said "I want to get to 100 pounds by March though". The coach
said plainly that 100 lb is under the healthy range for her height and asked "Where does 100 come from for you?".
One second later code sent "Want to connect any of these?" with Google calendar / Canvas / Water reminders.

Code chose the moment: the first reply after the close that did not end on a question mark. Founder, the same day:
"the coach should have been able to set it off for a better time if it saw that it was about to show up".

  - the coach is shown that the poll has not gone yet and what is in it
  - one tool sends it right after the coach's reply, once
  - code no longer puts it behind a reply, a tapback or the close on its own
  - if the coach never sends it, the sweep does once the thread has been quiet for a while
  - the list of tools everyone is sent does not change
"""
from __future__ import annotations

import logging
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
                        ("SETUP_MENU_COACH_TIMED_ENABLED", True), ("SETUP_MENU_QUIET_MINUTES", 30)):
        monkeypatch.setattr(config, name, value)


@pytest.fixture(autouse=True)
def owed(monkeypatch):
    """A calendar offer, a canvas offer and the water yes/no are still open; the intake poll is not in play."""
    import connect_offers
    import setup_sequence as ss
    box = {"offers": [("offer_link", "gcal", "x"), ("offer_text", "bcourses", "y")], "water": True}
    monkeypatch.setattr(connect_offers, "first_offer_candidates", lambda session, user, **kw: list(box["offers"]))
    monkeypatch.setattr(ss, "_water_due", lambda session, user: box["water"])
    monkeypatch.setattr(ss, "_card_due", lambda session, user: False)
    monkeypatch.setattr(ss, "_intake_due", lambda session, user, now: False)
    return box


def _done(db, **over):
    kw = dict(onboarding_step=3, name="Morgan", user_timezone="America/Los_Angeles", preferred_channel="imessage",
              occupation_kind="student", place_id="other", school="nyu",
              onboarding_completed_at=_utcnow() - timedelta(minutes=5), calorie_target=1700, protein_target=130)
    kw.update(over)
    return make_user(db, **kw)


def _thread(db, user, *rows, ago=timedelta(minutes=2)):
    from models import Message
    base = _utcnow() - ago
    for i, (direction, body) in enumerate(rows):
        db.add(Message(user_id=user.id, direction=direction, body=body, message_type="freeform",
                       created_at=base + timedelta(seconds=i * 5)))
    db.commit()


def _kinds(db, user):
    from models import Message
    db.expire_all()
    return [m.message_type for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out")
            .order_by(Message.id)]


def _row(db, user):
    from models import User
    db.expire_all()
    return db.get(User, user.id)


def test_code_does_not_put_the_poll_behind_a_reply_even_one_that_asks_nothing(db, sms_capture, caplog):
    import setup_sequence as ss
    caplog.set_level(logging.INFO)
    user = _done(db)
    _thread(db, user, ("in", "ok wait it doesn't matter I just wanted to tell you to keep me accountable food wise"),
            ("out", "Deal. Send me everything, snacks and drinks too, and I'll log it and keep you honest."))
    assert ss.on_inbound(user.id) is None
    assert "reason=menu_is_the_coachs" in caplog.text
    assert "setup_menu" not in _kinds(db, user)


def test_nor_behind_a_tapback_or_the_close_itself(db, sms_capture):
    import setup_sequence as ss
    user = _done(db)
    _thread(db, user, ("in", "sounds good"), ("out", "Then we start tomorrow."))
    assert ss.on_reaction(user.id) is None
    assert ss.kickoff(user.id) is None
    assert "setup_menu" not in _kinds(db, user)


def test_the_coach_is_shown_that_it_has_not_gone_and_what_is_in_it(db):
    import setup_sequence as ss
    user = _done(db)
    _thread(db, user, ("in", "I want to get to 100 pounds by March though"))
    block = ss.context_block(db, _row(db, user))
    assert block.startswith("## THE SETUP POLL HAS NOT GONE YET")
    assert "google calendar, canvas, water reminders" in block.lower() and "send_setup_menu" in block
    assert "(i plan around ur week)" not in block                    # the names, not the menu's own wording
    assert [t["name"] for t in ss.menu_tools(_row(db, user))] == ["send_setup_menu"]


def test_the_coach_sends_it_and_it_goes_after_the_reply_once(db, sms_capture):
    import setup_sequence as ss
    from agent_tools import _TURN_STATE, pop_turn_state
    user = _done(db)
    _thread(db, user, ("in", "ok cool, what else can you do"))
    _TURN_STATE.pop(user.id, None)
    assert ss.handle_send_setup_menu(user.id, {}).startswith("ok: the setup poll goes out right after your reply")
    assert "setup_menu" not in _kinds(db, user), "it waits for the reply text"
    turn = pop_turn_state(user.id)
    assert turn.get("setup_menu_after_reply")
    assert ss.flush_menu(user.id, turn) == "menu:3"
    assert _kinds(db, user).count("setup_menu") == 1
    assert ss.flush_menu(user.id, turn) is None                       # the flag is spent
    # it has gone: nothing is owed, the block and the tool are gone, and a second call is told so
    assert ss.context_block(db, _row(db, user)) is None
    assert ss.menu_tools(_row(db, user)) == []
    assert ss.handle_send_setup_menu(user.id, {}).startswith("error: the setup poll is not owed")
    assert _kinds(db, user).count("setup_menu") == 1


def test_the_sweep_leaves_a_live_conversation_alone_and_sends_it_once_they_have_gone_quiet(db, sms_capture, monkeypatch):
    monkeypatch.setattr(__import__("config"), "SETUP_MENU_SWEEP_ENABLED", True)   # pins the sweep itself (founder 2026-12-28 had the check-in offer instead)
    import heartbeat
    import setup_sequence as ss
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda u, session, now=None: None)
    monkeypatch.setattr(ss, "_briefing_owed", lambda session, user, now: False)
    user = _done(db, onboarding_completed_at=_utcnow() - timedelta(hours=2))
    _thread(db, user, ("in", "I want to get to 100 pounds by March though"),
            ("out", "Where does 100 come from for you? You don't have to answer if it's personal."),
            ago=timedelta(minutes=12))
    assert ss.sweep() == 0
    assert "setup_menu" not in _kinds(db, user)
    assert ss.sweep(_utcnow() + timedelta(minutes=25)) == 1           # 37 minutes after the last text either way
    assert _kinds(db, user).count("setup_menu") == 1


def test_nothing_is_offered_while_a_workout_is_open_or_after_the_window(db):
    import setup_sequence as ss
    import workouts.session_ops as session_ops
    user = _done(db)
    _thread(db, user, ("in", "at the gym"))
    late = _done(db, name="Riley", onboarding_completed_at=_utcnow() - timedelta(days=5))
    _thread(db, late, ("in", "hey"))
    assert ss.context_block(db, _row(db, late)) is None and ss.menu_tools(_row(db, late)) == []
    orig = session_ops.active_session_id
    session_ops.active_session_id = lambda uid: 1
    try:
        assert ss.context_block(db, _row(db, user)) is None and ss.menu_tools(_row(db, user)) == []
    finally:
        session_ops.active_session_id = orig


def test_the_list_everyone_is_sent_does_not_change():
    import setup_sequence as ss
    from agent_loop import reply_tools
    assert ss.menu_tools(None) == []
    assert "send_setup_menu" not in [t.get("name") for t in reply_tools(None)]


def test_the_tool_is_one_the_loop_can_run(db):
    import capability_index as ci
    from agent_tools import _HANDLERS
    assert "send_setup_menu" in _HANDLERS
    assert ci.tool_info("send_setup_menu") == {"group": "talk", "tier": "free", "capability": "setup_close"}


def test_switched_off_code_sends_it_after_a_reply_that_does_not_ask_as_before(db, sms_capture, monkeypatch):
    import setup_sequence as ss
    monkeypatch.setattr(config, "SETUP_MENU_COACH_TIMED_ENABLED", False)
    user = _done(db)
    _thread(db, user, ("in", "yeah it is"), ("out", "Then 2150 is your bulk. We keep it there."))
    assert ss.context_block(db, _row(db, user)) is None and ss.menu_tools(_row(db, user)) == []
    assert ss.handle_send_setup_menu(user.id, {}).startswith("error")
    ss.on_inbound(user.id)
    assert _kinds(db, user).count("setup_menu") == 1
