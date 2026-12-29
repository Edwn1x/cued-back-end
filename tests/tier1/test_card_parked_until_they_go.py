"""
Founder, 2026-10-22: "at 2:59pm when he was talking about his workout, the coach shouldn't
have sent the workout card unless he's actually at the gym ready to work out. it's annoying
and comes off as nagging if he just gets it when he's just letting us know."

Founder, 2026-12-29: the coach tells going from mentioning, not a word list. Production that
day (a tester, usual time 6pm): "Alr I got like 30 mins to work out / Let's get it" at 12:48pm.
The coach called the start tool; the list read the texts as a plan and parked the card; he got
no card, asked for yesterday's, and the empty call that followed sent the next day of his split
(legs). The list also missed the curly apostrophe iPhones type: "I’m here", "let’s go" and
"what’s my workout" all read as not asking.

So the start tool's `for_later` parks, nothing else does, and the next call sends what waits.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from tests.factories import make_user
from tests.tier1.test_workout_phases_3_4_5 import FOUNDER, imessage_on, sidecar_ok, card_ok, sync_threads  # noqa: F401

NIGHT_LIFTER = dict(FOUNDER, workout_time="22:30", user_timezone="America/Los_Angeles")
AFTERNOON_UTC = datetime(2026, 10, 22, 21, 59)      # 2:59pm PT, 7½ hours before his usual


def _inbound(db, user, text):
    from models import Message
    m = Message(user_id=user.id, direction="in", body=text, message_type="freeform")
    db.add(m); db.commit()
    return m.id


def _sessions(db, user):
    from models import WorkoutSession
    return db.query(WorkoutSession).filter(WorkoutSession.user_id == user.id).count()


def _intros(db, user):
    from models import Message
    return db.query(Message).filter(Message.user_id == user.id, Message.direction == "out",
                                    Message.message_type.in_(("workout_intro", "workout_card"))).count()


@pytest.fixture
def at(monkeypatch):
    def _set(when):
        from workouts import park
        monkeypatch.setattr(park, "_now_utc", lambda: when)
    return _set


def test_for_later_parks_the_card_and_sends_nothing(db, imessage_on, sidecar_ok, card_ok, sync_threads, anthropic_stub, at):
    from agent_tools import handle_start_workout_session
    from workouts import park
    anthropic_stub.reply_with(lambda kw: "nope")
    at(AFTERNOON_UTC)
    u = make_user(db, preferred_channel="imessage", **NIGHT_LIFTER)
    r = handle_start_workout_session(u.id, {"for_later": True}, message_id=_inbound(db, u, "Gym. Tryouts got canceled"))
    assert r.startswith("NOT sent") and "parked" in r and "without for_later" in r, r
    assert "no exercise list" in r and "Don't call this again" in r
    assert _sessions(db, u) == 0 and _intros(db, u) == 0
    entry = park.peek(u.id)
    assert entry and entry["key"] is None and not entry["exercises"]


def test_without_for_later_the_card_goes_whatever_the_words_or_the_clock(db, imessage_on, sidecar_ok, card_ok, sync_threads, anthropic_stub, at):
    """The words that were read as a plan, the curly apostrophes, and a mention hours early: the coach's call stands."""
    from agent_tools import handle_start_workout_session
    from workouts import park
    anthropic_stub.reply_with(lambda kw: "nope")
    at(AFTERNOON_UTC)
    for i, text in enumerate(["Alr I got like 30 mins to work out\nLet’s get it", "I’m here", "let’s go",
                              "what’s my workout", "Gym. Tryouts got canceled", "gym tonight"]):
        u = make_user(db, preferred_channel="imessage", phone=f"+1555022{i:04d}", **NIGHT_LIFTER)
        r = handle_start_workout_session(u.id, {}, message_id=_inbound(db, u, text))
        assert r.startswith("ok:"), (text, r)
        assert _sessions(db, u) == 1 and park.peek(u.id) is None, text


def test_the_next_call_sends_what_was_parked_and_nothing_waits_after(db, imessage_on, sidecar_ok, card_ok, sync_threads, anthropic_stub, at):
    from agent_tools import handle_start_workout_session
    from models import WorkoutSession
    from workouts import park
    anthropic_stub.reply_with(lambda kw: "nope")
    at(AFTERNOON_UTC)
    u = make_user(db, preferred_channel="imessage", **NIGHT_LIFTER)
    handle_start_workout_session(u.id, {"template_key": "pull", "for_later": True}, message_id=_inbound(db, u, "gym later"))
    assert park.peek(u.id)["key"] == "pull" and _sessions(db, u) == 0
    r = handle_start_workout_session(u.id, {}, message_id=_inbound(db, u, "omw"))      # nothing filled in: the parked one
    assert r.startswith("ok: pull session"), r
    assert db.query(WorkoutSession).filter_by(user_id=u.id).one().template_key == "pull"
    assert park.peek(u.id) is None
    # a day the coach names in place of the parked one is the card that goes, and the parked one is gone too
    v = make_user(db, preferred_channel="imessage", phone="+15550230001", **NIGHT_LIFTER)
    handle_start_workout_session(v.id, {"template_key": "pull", "for_later": True}, message_id=_inbound(db, v, "gym later"))
    r = handle_start_workout_session(v.id, {"template_key": "push"}, message_id=_inbound(db, v, "actually push, omw"))
    assert r.startswith("ok: push session") and park.peek(v.id) is None, r


def test_a_one_off_list_parks_and_goes_out_as_that_list(db, imessage_on, sidecar_ok, card_ok, sync_threads, anthropic_stub, at):
    from agent_tools import handle_start_workout_session
    from workouts import park
    from models import SetLog, WorkoutSession
    anthropic_stub.reply_with(lambda kw: "nope")
    at(AFTERNOON_UTC)
    u = make_user(db, preferred_channel="imessage", **NIGHT_LIFTER)
    ex = [{"name": "pushup", "sets": 3, "reps": 12, "bodyweight": True}, {"name": "air squat", "sets": 3, "reps": 15, "bodyweight": True}]
    r = handle_start_workout_session(u.id, {"exercises": ex, "for_later": True}, message_id=_inbound(db, u, "ill do the home one tonight"))
    assert r.startswith("NOT sent")
    assert park.peek(u.id)["exercises"] == ex
    assert handle_start_workout_session(u.id, {}, message_id=_inbound(db, u, "starting now")).startswith("ok:")
    sid = db.query(WorkoutSession).filter_by(user_id=u.id).one().id
    assert {s.exercise for s in db.query(SetLog).filter_by(session_id=sid)} == {"pushup", "air_squat"}


def test_a_session_under_way_is_never_parked(db, imessage_on, sidecar_ok, card_ok, sync_threads, anthropic_stub, at, monkeypatch):
    from agent_tools import handle_start_workout_session
    from workouts import park, session_ops
    anthropic_stub.reply_with(lambda kw: "nope")
    at(AFTERNOON_UTC)
    monkeypatch.setattr(session_ops, "session_in_progress", lambda user_id, session=None: True)
    u = make_user(db, preferred_channel="imessage", **NIGHT_LIFTER)
    r = handle_start_workout_session(u.id, {"for_later": True}, message_id=_inbound(db, u, "add a set"))
    assert not r.startswith("NOT sent") and park.peek(u.id) is None


def test_the_coach_is_offered_for_later_and_sees_the_parked_block_and_the_flag_turns_it_all_off(db, imessage_on, sidecar_ok, card_ok, sync_threads, anthropic_stub, at, monkeypatch):
    import config
    import agent_loop
    from agent_tools import START_WORKOUT_SESSION_TOOL, handle_start_workout_session
    from workouts import park
    field = START_WORKOUT_SESSION_TOOL["input_schema"]["properties"]["for_later"]
    assert field["type"] == "boolean" and "hours off" in field["description"]
    assert "FOR LATER" in START_WORKOUT_SESSION_TOOL["description"]
    anthropic_stub.reply_with(lambda kw: "bet")
    at(AFTERNOON_UTC)
    u = make_user(db, preferred_channel="imessage", **NIGHT_LIFTER)
    handle_start_workout_session(u.id, {"for_later": True}, message_id=_inbound(db, u, "gym tonight"))
    assert park.context_line(u) and "CARD PARKED" in park.context_line(u)
    agent_loop.run_agent_loop(u, "thinking about going tonight", "freeform")
    seen = " ".join(str(b.get("text", "")) if isinstance(b, dict) else str(b)
                    for c in anthropic_stub.calls for b in (c.get("system", []) or []))
    assert "CARD PARKED" in seen and "without for_later" in seen
    monkeypatch.setattr(config, "CARD_EARLY_SEND_GATE_ENABLED", False)
    assert park.context_line(u) is None
    v = make_user(db, preferred_channel="imessage", phone="+15550240001", **NIGHT_LIFTER)
    assert handle_start_workout_session(v.id, {"for_later": True}, message_id=_inbound(db, v, "gym tonight")).startswith("ok:")
    assert park.peek(v.id) is None


def test_no_word_list_is_left_to_decide_it():
    import app
    import inspect
    from workouts import park
    for gone in ("hold_reason", "is_ask_or_arrival", "release_parked_card", "is_arrival_line", "ASK_RE", "ARRIVAL_RE"):
        assert not hasattr(park, gone), gone
    assert "release_parked_card" not in inspect.getsource(app)
