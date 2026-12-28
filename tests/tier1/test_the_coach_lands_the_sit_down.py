"""The coach lands the Sunday sit-down.

Production, 2026-12-27 (user 110): a sit-down that ran to nine questions in fifty minutes, followed her from the week
into sweets and then reminders, and stopped when she stopped typing. Next week's target was never saved, the weight was
never mentioned and there was no recap. The founder finished it by hand, and said yes to the coach doing it that way:
listen first, then the coach's read in one reply (the work they did, what stays, what the numbers mean, the number, one
action from their own habits, a short list of everything agreed), a poll to confirm, the review closed when they do.

  - the sit-down's instructions say that shape; switched off, they are the old words exactly
  - a poll sent while a sit-down is open waits for the reply and goes out after it (it is the confirm at the end of the
    read; sent at once it would land before the read)
  - with no sit-down open, a poll goes at once, as it always has
  - if the held poll cannot go, the question still reaches them in words
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

NOW = datetime(2026, 12, 27, 9, 2)                      # Sunday 4:02 pm in Asia/Bangkok
ASKED = NOW - timedelta(minutes=2)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name in ("GOAL_RECORD_ENABLED", "SUNDAY_REVIEW_ENABLED", "SUNDAY_REVIEW_LANDS_ENABLED"):
        monkeypatch.setattr(config, name, True)
    import sunday_review as sr
    monkeypatch.setattr(sr, "_utcnow", lambda: NOW)


@pytest.fixture
def polls_out(monkeypatch):
    import polls
    box = {"sent": [], "result": "ok: poll sent"}
    monkeypatch.setattr(polls, "send_poll_enabled_for", lambda *a, **k: True)
    monkeypatch.setattr(polls, "already_answered", lambda *a, **k: None)
    monkeypatch.setattr(polls, "send_poll_to_user",
                        lambda uid, title, options, topic=None, source="coach": box["sent"].append((title, list(options))) or box["result"])
    return box


def _user(db, open_=True):
    import sunday_review as sr
    u = make_user(db, onboarding_step=3, name="Sam", user_timezone="Asia/Bangkok", preferred_channel="imessage")
    u.goal_record = {"destination": "leaner", "by": "2027-03-31", "status": "active", "focus": ["food"], "history": [],
                     "month": {"text": "trend down", "by": "2027-01-24"},
                     "week": {"text": "eat 1,400 or more on 6 days", "by": "2026-12-27"},
                     "set_at": (ASKED - timedelta(days=9)).isoformat(), "reviewed_at": (ASKED - timedelta(days=6)).isoformat()}
    db.commit()
    if open_:
        sr._save(u.id, {"asked_at": ASKED.isoformat(), "status": "asked"})
    return u


def _block(db, u):
    import sunday_review as sr
    from models import User
    db.expire_all()
    return sr.context_block(db.get(User, u.id), now=NOW, standing="food logged 7 of 7 days")


def test_the_sit_down_is_told_to_listen_then_give_its_read_and_close(db):
    block = _block(db, _user(db))
    assert block.startswith("## SUNDAY SIT-DOWN")
    assert "FIRST reply is about the week itself" in block and "food logged 7 of 7 days" in block
    for part in ("LISTEN FIRST", "THEN YOUR READ", "the work they did this week", "What stays as it is",
                 "said plainly, from and to", "The ONE new action", "A short list of everything agreed",
                 "send_poll", "WHEN THEY CONFIRM", "update_goal_milestones"):
        assert part in block, part
    assert "one question at a time" not in block


def test_switched_off_the_instructions_are_the_old_words(db, monkeypatch):
    u = _user(db)
    monkeypatch.setattr(config, "SUNDAY_REVIEW_LANDS_ENABLED", False)
    block = _block(db, u)
    assert "a few texts, one question at a time" in block and "propose it, and when they agree, close the review" in block
    assert "THEN YOUR READ" not in block


def test_a_poll_in_an_open_sit_down_waits_for_the_reply(db, polls_out):
    from agent_tools import POLL_AFTER_REPLY, begin_turn, handle_send_poll, pop_turn_state
    u = _user(db)
    begin_turn(u.id)
    out = handle_send_poll(u.id, {"title": "Does this work for next week?", "options": ["Yes", "Not quite"]})
    assert out.startswith("ok: the poll goes out right after your reply") and "was not sent" in out
    assert polls_out["sent"] == [], "the poll went out ahead of the read"
    again = handle_send_poll(u.id, {"title": "Good for next week?", "options": ["Yes", "Not quite"]})
    assert "already going out" in again
    turn = pop_turn_state(u.id)
    assert [t for _b, t in turn["after_reply"]] == [POLL_AFTER_REPLY]


def test_the_held_poll_goes_out_after_the_reply(db, polls_out, sms_capture):
    from agent_tools import begin_turn, flush_after_reply, handle_send_poll, pop_turn_state
    u = _user(db)
    begin_turn(u.id)
    handle_send_poll(u.id, {"title": "Does this work for next week?", "options": ["Yes", "Not quite"]})
    assert flush_after_reply(u.id, pop_turn_state(u.id)) == 1
    assert polls_out["sent"] == [("Does this work for next week?", ["Yes", "Not quite"])]
    assert sms_capture == []


def test_a_held_poll_that_cannot_go_is_asked_in_words(db, polls_out, sms_capture):
    from agent_tools import begin_turn, flush_after_reply, handle_send_poll, pop_turn_state
    u = _user(db)
    begin_turn(u.id)
    handle_send_poll(u.id, {"title": "Does this work for next week?", "options": ["Yes", "Not quite"]})
    polls_out["result"] = "error: a poll is already open"
    flush_after_reply(u.id, pop_turn_state(u.id))
    assert [body for _phone, body in sms_capture] == ["Does this work for next week?"]


def test_a_bad_poll_is_refused_at_the_call_not_after_the_reply(db, polls_out):
    from agent_tools import begin_turn, handle_send_poll, pop_turn_state
    u = _user(db)
    begin_turn(u.id)
    assert handle_send_poll(u.id, {"title": "", "options": ["Yes", "Not quite"]}).startswith("error:")
    assert not pop_turn_state(u.id).get("after_reply")


def test_with_no_sit_down_open_a_poll_goes_at_once(db, polls_out, monkeypatch):
    from agent_tools import begin_turn, handle_send_poll, pop_turn_state
    u = _user(db, open_=False)
    begin_turn(u.id)
    assert handle_send_poll(u.id, {"title": "Gym today?", "options": ["Yes", "No"]}) == "ok: poll sent"
    assert polls_out["sent"] == [("Gym today?", ["Yes", "No"])] and not pop_turn_state(u.id).get("after_reply")
    u2 = _user(db)                                       # a sit-down open, the new shape switched off: at once too
    monkeypatch.setattr(config, "SUNDAY_REVIEW_LANDS_ENABLED", False)
    begin_turn(u2.id)
    assert handle_send_poll(u2.id, {"title": "Gym today?", "options": ["Yes", "No"]}) == "ok: poll sent"
