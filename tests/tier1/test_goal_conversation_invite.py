"""People already signed up get the goal conversation too, and anyone can put it off (step 3.5).

Founder, 2026-12-04: "for users that are already signed up it should bring up the convo at some
point or if they dont want to have that convo at the beginning it can be pushed back to another
time or something. convenience is also key".

  - someone with no goal on file is invited once, at the start of a conversation, never while a
    workout is open and never by a background check-in
  - "later" is honoured: the invite comes back at the time they picked, not before
  - shown twice with no answer, it rests for two weeks; a "no" twice stops it for good
  - once a goal is on file it never comes up again
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)
    monkeypatch.setattr(config, "GOAL_INVITE_ENABLED", True)


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Riley", user_timezone="America/Los_Angeles", calorie_target=2300, protein_target=140,
              created_at=_now() - timedelta(days=40))
    kw.update(over)
    return make_user(db, **kw)


def _said(db, user, text="had a burrito bowl", ago=timedelta(seconds=5)):
    from models import Message
    db.add(Message(user_id=user.id, direction="in", body=text, message_type="freeform", created_at=_now() - ago))
    db.commit()


def _row(db, user):
    from models import User
    db.expire_all()
    return db.get(User, user.id)


def _due(db, user, now=None):
    import goal_invite as gi
    return gi.due(db, _row(db, user), now or _now())


def test_someone_with_no_goal_is_invited_at_the_start_of_a_conversation(db):
    import goal_invite as gi
    u = _user(db)
    _said(db, u)                                          # their first text in hours
    assert _due(db, u) is True
    block = gi.context_block(_row(db, u), db)
    assert block.startswith("## THEIR GOAL, MADE SPECIFIC") and "now or later" in block
    assert "goal_dates" in block and "set_goal" in block and "goal_invite_answer" in block


def test_the_invite_starts_from_what_they_put_on_the_form(db):
    """Founder, 2026-12-05: "its not that it doesnt know what their goal is, because they did put one
    down on the form, but its more about understanding what that looks like for them and setting up
    a plan around it"."""
    import goal_invite as gi
    u = _user(db, goal="muscle_building,strength")
    _said(db, u)
    block = gi.context_block(_row(db, u), db)
    assert "They put down building muscle and getting stronger on the sign-up form" in block
    assert "you put down building muscle and getting stronger when you signed up" in block
    assert "what that looks like for you and build the plan around it" in block
    assert "Never say or imply you don't know their goal or never asked" in block
    assert "never asked what" not in block.replace("or never asked", "") and "hit u later" not in block
    assert "ask about a normal day only for what you don't know" in block


def test_with_nothing_on_the_form_it_does_not_pretend_there_was(db):
    import goal_invite as gi
    u = _user(db, goal=None)
    _said(db, u)
    block = gi.context_block(_row(db, u), db)
    assert "The sign-up form has no goal for them" in block and "you put down" not in block


def test_not_in_the_middle_of_a_conversation(db):
    u = _user(db)
    _said(db, u, "what should i eat before i lift", ago=timedelta(minutes=12))
    _said(db, u, "ok and after")
    assert _due(db, u) is False


def test_not_while_a_workout_is_open(db, monkeypatch):
    import workouts.session_ops as ops
    u = _user(db)
    _said(db, u)
    monkeypatch.setattr(ops, "active_session_id", lambda uid: 9)
    assert _due(db, u) is False


def test_shown_twice_with_no_answer_it_rests_for_two_weeks(db):
    import goal_invite as gi
    u = _user(db)
    _said(db, u)
    gi.mark_shown(u.id, _now() - timedelta(days=3))
    assert _due(db, u) is True
    gi.mark_shown(u.id, _now() - timedelta(days=1))
    assert _due(db, u) is False
    assert _due(db, u, _now() + timedelta(days=12)) is False                        # 13 days after the last showing
    _said(db, u, "lunch was a sandwich", ago=timedelta(days=-15, seconds=5))        # a text two weeks on
    assert _due(db, u, _now() + timedelta(days=15)) is True


def test_later_comes_back_at_the_time_they_picked(db):
    import goal_invite as gi
    u = _user(db)
    _said(db, u)
    when = (_now() + timedelta(hours=20))
    r = gi.answer(u.id, "later", when_utc=when)
    assert r["ok"] and _due(db, u) is False
    assert gi.heartbeat_signal(_row(db, u), _now()) is None
    later = when + timedelta(minutes=10)
    assert "come back about their goal" in gi.heartbeat_signal(_row(db, u), later)
    _said(db, u, "ok im free", ago=timedelta(hours=-20, minutes=-11))
    assert _due(db, u, later + timedelta(minutes=2)) is True


def test_later_with_no_time_is_tomorrow_evening(db):
    import goal_invite as gi
    u = _user(db)
    r = gi.answer(u.id, "later")
    assert r["ok"]
    at = datetime.fromisoformat(gi.state(_row(db, u))["later_at"])
    assert timedelta(hours=10) < at - _now() < timedelta(hours=48)


def test_no_twice_stops_it_for_good(db):
    import goal_invite as gi
    u = _user(db)
    _said(db, u)
    gi.answer(u.id, "no")
    assert _due(db, u) is False and _due(db, u, _now() + timedelta(days=13)) is False
    _said(db, u, "dinner", ago=timedelta(days=-15, seconds=5))
    assert _due(db, u, _now() + timedelta(days=15)) is True          # once more, two weeks on
    gi.answer(u.id, "no")
    _said(db, u, "dinner again", ago=timedelta(days=-60, seconds=5))
    assert _due(db, u, _now() + timedelta(days=60)) is False


def test_once_a_goal_is_on_file_it_never_comes_up(db):
    import goal_invite as gi
    u = _user(db)
    _said(db, u)
    row = _row(db, u)
    row.goal_record = {"destination": "run a 10k", "by": "2027-04-01", "week": {"text": "2 runs", "by": "2026-12-13"}, "history": []}
    db.commit()
    assert _due(db, u) is False and gi.context_block(_row(db, u), db) is None


def test_people_still_in_setup_and_the_switch_off(db, monkeypatch):
    mid = _user(db, onboarding_step=2)
    _said(db, mid)
    assert _due(db, mid) is False
    u = _user(db)
    _said(db, u)
    monkeypatch.setattr(config, "GOAL_INVITE_ENABLED", False)
    assert _due(db, u) is False


def test_a_reply_turn_shows_it_and_counts_it_but_a_background_tick_does_not(db):
    """The invite is for the conversation they started, not for a check-in."""
    import goal_invite as gi
    from agent_loop import build_loop_context
    u = _user(db)
    _said(db, u)
    assert "THEIR GOAL, MADE SPECIFIC" not in build_loop_context(_row(db, u), db)     # what a heartbeat tick starts from
    assert gi.state(_row(db, u)).get("shown") in (None, [])
    block = gi.for_reply_turn(_row(db, u), db)
    assert block and len(gi.state(_row(db, u))["shown"]) == 1


def test_the_tool_records_the_answer(db):
    from agent_tools import dispatch_tool
    import goal_invite as gi
    u = _user(db)
    assert gi.tools() and gi.tools()[0]["name"] == "goal_invite_answer"
    out = dispatch_tool("goal_invite_answer", {"answer": "later", "when_local": (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 19:00")}, u.id)
    assert out.startswith("noted") and gi.state(_row(db, u))["status"] == "later"
    assert dispatch_tool("goal_invite_answer", {"answer": "maybe"}, u.id).startswith("error:")
    out = dispatch_tool("goal_invite_answer", {"answer": "no"}, u.id)
    assert out.startswith("noted") and gi.state(_row(db, u))["nos"] == 1
