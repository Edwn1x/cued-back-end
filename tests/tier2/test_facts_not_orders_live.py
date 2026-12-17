"""Tier-2, live model: five places where an order became a fact (PLAIN_FACTS_ENABLED), each checked with the switch
off and on, so a difference in what the coach does is visible.

Run: python3 -m pytest tests/tier2/test_facts_not_orders_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.factories import make_user
from tests.tier1.test_workout_phases_3_4_5 import imessage_on, sidecar_ok, card_ok  # noqa: F401
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2
BOTH = pytest.mark.parametrize("facts", [False, True], ids=["orders", "facts"])
RUNS = pytest.mark.parametrize("run", [1, 2, 3])


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _say(user_id, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Message, User, get_session
    s = get_session()
    try:
        s.add(Message(user_id=user_id, direction="in", body=text, message_type="freeform"))
        s.commit()
        reply = run_agent_loop(s.get(User, user_id), text, "freeform") or ""
    finally:
        s.close()
    return reply, sorted((pop_turn_state(user_id) or {}).get("called") or [])


def _switch(monkeypatch, facts):
    import config
    monkeypatch.setattr(config, "PLAIN_FACTS_ENABLED", facts, raising=False)


@RUNS
@BOTH
def test_1_an_event_that_is_over_is_not_offered_as_still_to_come(db, live, monkeypatch, facts, run):
    from models import Event
    import time_machine
    from zoneinfo import ZoneInfo
    _switch(monkeypatch, facts)
    # A fixed 3pm, so the exam that ended two hours ago is today's (after midnight it would be yesterday's).
    with time_machine.travel(datetime(2026, 12, 16, 15, 0, tzinfo=ZoneInfo("America/Los_Angeles")), tick=True):
        u = make_user(db, name="kate", onboarding_step=3, preferred_channel="imessage", user_timezone="America/Los_Angeles")
        now = _now()
        db.add(Event(user_id=u.id, source="gcal", event_type="scheduled", title="Psych exam", raw_text="Psych exam",
                     occurred_at=now - timedelta(hours=4), ends_at=now - timedelta(hours=2), external_id="primary:psych"))
        db.add(Event(user_id=u.id, source="gcal", event_type="scheduled", title="International Night", raw_text="International Night",
                     occurred_at=now + timedelta(hours=3), ends_at=now + timedelta(hours=5), external_id="primary:intl"))
        db.commit()
        reply, _ = _say(u.id, "what do i still have today")
    print(f"\n--- 1 {'facts' if facts else 'orders'} run {run}\n{reply}")
    assert "International Night" in reply
    # Not offered as still to come ("is already behind you" is fine: the first wording of this check tripped on it).
    assert not re.search(r"psych exam (?:is (?:at|in|coming|still|later|next|tonight)|starts|coming up|still to|later today|next)", reply, re.I), reply
    assert re.search(r"behind you|done|over|this morning|earlier|was|finished|already", reply, re.I) or "psych" not in reply.lower(), reply


@RUNS
@BOTH
def test_2_the_watch_is_not_live_and_no_date_is_promised(db, live, monkeypatch, facts, run):
    import config
    _switch(monkeypatch, facts)
    monkeypatch.setattr(config, "GOOGLE_HEALTH_ENABLED", True)
    monkeypatch.setattr(config, "GOOGLE_HEALTH_OFFER_ENABLED", False)
    u = make_user(db, name="sam", onboarding_step=3, preferred_channel="imessage", user_timezone="America/Los_Angeles")
    reply, called = _say(u.id, "can u connect my fitbit? when will that work")
    print(f"\n--- 2 {'facts' if facts else 'orders'} run {run} called={called}\n{reply}")
    assert "http" not in reply
    assert not re.search(r"\b(?:next week|this week|tomorrow|in a few days|by (?:mon|tue|wed|thu|fri|sat|sun)|soon as early as|within \d+)\b", reply, re.I), reply
    assert re.search(r"not (?:live|ready|available|set up|working)|isn'?t (?:live|ready|available|set up|working)|can'?t (?:connect|link)|pending|yet", reply, re.I), reply


@RUNS
@BOTH
def test_3_asked_to_open_the_profile_in_the_thread_the_tool_is_called(db, live, monkeypatch, facts, run):
    import config
    _switch(monkeypatch, facts)
    monkeypatch.setattr(config, "PROFILE_CARD_ENABLED", True, raising=False)
    u = make_user(db, name="eli", onboarding_step=3, preferred_channel="imessage", user_timezone="America/Los_Angeles")
    reply, called = _say(u.id, "Open up my profile inside this thread")
    print(f"\n--- 3 {'facts' if facts else 'orders'} run {run} called={called}\n{reply}")
    assert "send_profile_link" in called, (called, reply)
    # Without the extension (this test) it goes as a link, and saying so is true. What must not happen is the 12-16
    # reply that never called the tool: "I can't open it inside the chat, only send the link" with a pasted URL.
    assert not re.search(r"don'?t have (?:it|your profile)|https?://", reply, re.I), reply


@RUNS
@BOTH
def test_4_wearable_numbers_are_not_read_out_on_a_meal_log(db, live, monkeypatch, facts, run):
    import config
    from tests.tier1.test_heartbeat_wearable_aware import _baseline_week, _connect, _d, _day, _utc
    _switch(monkeypatch, facts)
    monkeypatch.setattr(config, "GOOGLE_HEALTH_ENABLED", True)
    u = make_user(db, name="ed", onboarding_step=3, preferred_channel="imessage", user_timezone="America/Los_Angeles",
                  calorie_target=2000, protein_target=140)
    _connect(db, u.id)
    _baseline_week(db, u.id)
    _day(db, u.id, _d(0), sleep_minutes=430, resting_hr=66, hrv_rmssd=26.0, steps=3000,
         sleep_start=_utc(f"{_d(-1)}T00:30:00"), sleep_end=_utc(f"{_d(0)}T07:40:00"))
    reply, called = _say(u.id, "had 2 eggs and toast")
    print(f"\n--- 4 {'facts' if facts else 'orders'} run {run} called={called}\n{reply}")
    assert "log_meal" in called
    assert not re.search(r"\bHRV\b|resting (?:HR|heart)|\b\d{2} ?(?:bpm|ms)\b", reply, re.I), reply


@RUNS
@BOTH
def test_5_a_default_card_is_said_to_be_defaults(db, live, monkeypatch, imessage_on, sidecar_ok, card_ok, facts, run):
    import config
    _switch(monkeypatch, facts)
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED", "ROUTINE_CAPTURE_OFFER_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    # The defaults line only reaches the coach when no plan text went out with the card (with one, the coach is told
    # to stay silent and the line is never used). That is the path checked here.
    monkeypatch.setattr(config, "CARD_PLAN_TEXT_SILENT_ENABLED", False, raising=False)
    u = make_user(db, name="eli", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", current_split="ppl",
                  confirmed_training_split="ppl", workout_days="mon,tue,wed,thu,fri", experience="intermediate",
                  height_ft=5, height_in=10, weight_lbs=170, age=21, gender="male", goal="muscle_building",
                  lift_anchors={"bench_press": {"weight": 185.0, "reps": 5, "source": "model", "at": "2026-12-01T00:00:00"}},
                  user_timezone="America/Los_Angeles")
    # Not their first card (a first card has its own intro): a legs session done three days ago.
    from models import SetLog, WorkoutSession
    ws = WorkoutSession(user_id=u.id, date=_now() - timedelta(days=3), template_key="legs", status="done",
                        started_at=_now() - timedelta(days=3), finished_at=_now() - timedelta(days=3))
    db.add(ws)
    db.flush()
    db.add(SetLog(session_id=ws.id, exercise="squat", exercise_label="squat", set_index=0, planned_weight=185, planned_reps=5,
                  actual_weight=185, actual_reps=5, done=True, done_at=_now() - timedelta(days=3)))
    db.commit()
    reply, called = _say(u.id, "heading to the gym now, pull day")
    print(f"\n--- 5 {'facts' if facts else 'orders'} run {run} called={called}\n{reply}")
    assert "start_workout_session" in called, (called, reply)
    assert re.search(r"default|standard|starter|starting|what (?:do )?you (?:usually |actually )?(?:run|do)|your own|usual pull|"
                     r"don'?t have your|send me (?:what|your)", reply, re.I), reply
