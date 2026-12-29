"""Code holds a text for sleep and for what the person said; a class is a fact the coach weighs.

Founder, 2026-12-28: "its time to get rid of blockers such as classes and whatnot, except for like the sleep ones and
stuff", and of the principle (code only holds a text for sleep and for what the person said, everything else is a fact
the coach weighs): "i agree". With SCHEDULE_IS_A_FACT on:
  - a check-in is no longer held because they are in class or one starts soon (guardrail in_class / calendar_block);
    the check-in is shown it instead ("## ON THEIR CALENDAR NOW");
  - a water ping they asked for keeps its rhythm through a class or an exam (quiet hours still hold it);
  - every other rule stays: sleep, a live conversation, gone quiet, their own holds.
The same day, setup's own card step was taken out ("i agree we should take it out and get rid of it"), and a deleted
card session's next-time numbers go with it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_briefing_guarantee import _fresh, _local, _mk_timed, _naive, _utc, fix_a  # noqa: F401
from tests.tier1.test_water_gate_long_blocks import PT, _alexey, _flags, _row, _seed  # noqa: F401


@pytest.fixture
def fact_on(monkeypatch):
    monkeypatch.setattr(config, "SCHEDULE_IS_A_FACT_ENABLED", True)


def _briefed(db, user):
    """A text went out this morning, so the morning briefing's own pass of the calendar gate is not in play."""
    from models import Message
    db.add(Message(user_id=user.id, direction="out", body="morning", message_type=None,
                   created_at=_naive(_local(8))))
    db.commit()


# ─── check-ins ───────────────────────────────────────────────────────────────

def test_default_is_on():
    assert config.SCHEDULE_IS_A_FACT_ENABLED is True


def test_a_class_starting_soon_no_longer_holds_a_check_in_and_is_shown_instead(db, fix_a, fact_on):
    from heartbeat import guardrail_reason, _calendar_now_signal
    user = make_user(db, wake_time="07:00", sleep_time="23:00")
    _briefed(db, user)
    _mk_timed(user.id, "Chem 1A", _local(12, 14), _local(13, 30))
    s, u = _fresh(db, user)
    try:
        now = _utc(12, 4)
        assert guardrail_reason(u, s, now=now) is None
        block = _calendar_now_signal(u, s, now=now)
        assert block.startswith("## ON THEIR CALENDAR NOW")
        assert "Chem 1A starts at" in block and "12:14pm" in block and "(in 10 min)" in block
        assert "nothing holds your text" in block
    finally:
        s.close()


def test_in_a_class_right_now_is_shown_with_when_it_ends(db, fix_a, fact_on):
    from heartbeat import guardrail_reason, _calendar_now_signal
    user = make_user(db, wake_time="07:00", sleep_time="23:00")
    _briefed(db, user)
    _mk_timed(user.id, "Math 54", _local(12), _local(13, 30))
    s, u = _fresh(db, user)
    try:
        now = _utc(12, 30)
        assert guardrail_reason(u, s, now=now) is None
        assert "In Math 54 now, until" in _calendar_now_signal(u, s, now=now) and "1:30pm" in _calendar_now_signal(u, s, now=now)
    finally:
        s.close()


def test_in_class_they_told_us_about_is_shown_not_held(db, fact_on, monkeypatch):
    import heartbeat
    from events import record_event
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(heartbeat, "_in_standing_quiet_hours", lambda *a, **k: False)
    user = make_user(db, wake_time="07:00", sleep_time="23:00")
    ends = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)
    record_event(user.id, "in_class", ends_at=ends, source="regex", raw_text="in class till 2")
    s, u = _fresh(db, user)
    try:
        assert heartbeat.guardrail_reason(u, s) is None
        assert "They said they are in class until" in heartbeat._calendar_now_signal(u, s)
    finally:
        s.close()


def test_off_puts_both_rules_back(db, fix_a, monkeypatch):
    from heartbeat import guardrail_reason, _calendar_now_signal
    monkeypatch.setattr(config, "SCHEDULE_IS_A_FACT_ENABLED", False)
    user = make_user(db, wake_time="07:00", sleep_time="23:00")
    _briefed(db, user)
    _mk_timed(user.id, "Chem 1A", _local(12, 14), _local(13, 30))
    s, u = _fresh(db, user)
    try:
        assert guardrail_reason(u, s, now=_utc(12, 4)) == "calendar_block"
        assert _calendar_now_signal(u, s, now=_utc(12, 4)) is None
    finally:
        s.close()


def test_sleep_and_a_live_conversation_still_hold(db, fix_a, fact_on):
    from heartbeat import guardrail_reason
    from models import Message
    user = make_user(db, wake_time="07:00", sleep_time="23:00")
    _mk_timed(user.id, "Chem 1A", _local(12, 14), _local(13, 30))
    s, u = _fresh(db, user)
    try:
        assert guardrail_reason(u, s, now=_utc(3)) == "quiet_hours_standing"
    finally:
        s.close()
    db.add(Message(user_id=user.id, direction="in", body="ok", created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()
    s, u = _fresh(db, user)
    try:
        assert guardrail_reason(u, s, now=_utc(12, 4)) == "active_conversation"
    finally:
        s.close()


def test_the_fact_reaches_the_check_in_context(db, fix_a, fact_on):
    import heartbeat
    from events import upsert_external_event
    user = make_user(db, wake_time="00:00", sleep_time="23:59")
    n = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    upsert_external_event(user.id, source="gcal", external_id="x", title="Chem 1A", occurred_at=n + timedelta(minutes=10),
                          ends_at=n + timedelta(minutes=80), all_day=False)
    s, u = _fresh(db, user)
    try:
        assert "## ON THEIR CALENDAR NOW" in heartbeat._proactive_context(u, s) and "Chem 1A starts at" in heartbeat._proactive_context(u, s)
    finally:
        s.close()


# ─── water pings ─────────────────────────────────────────────────────────────

def test_a_water_ping_goes_through_a_lecture_and_an_exam(db, fact_on):
    from reminders import _interval_gate
    u = _alexey(db); _seed(db, u, events=[("CS 70", PT(14), PT(15, 30)), ("PHYSICS 112 Midterm 2", PT(16), PT(17))])
    row = _row(db, u.id)
    assert _interval_gate(row, PT(14, 30))["reason"] is None
    assert _interval_gate(row, PT(16, 30))["reason"] is None
    assert _interval_gate(row, PT(23, 45))["reason"] == "quiet_hours"          # sleep still holds it


def test_water_off_puts_the_calendar_gate_back(db, monkeypatch):
    from reminders import _interval_gate
    monkeypatch.setattr(config, "SCHEDULE_IS_A_FACT_ENABLED", False)
    u = _alexey(db); _seed(db, u, events=[("PHYSICS 112 Midterm 2", PT(16), PT(17))]); row = _row(db, u.id)
    assert _interval_gate(row, PT(16, 30)) == {"reason": "exam", "until": PT(17)}


# ─── setup's card step ───────────────────────────────────────────────────────

def test_setup_no_longer_sends_the_card_on_its_own(db, monkeypatch):
    import setup_sequence as ss
    from models import User
    from tests.tier1.test_card_after_move import _mover
    for f in ("CARD_AFTER_MOVE_ENABLED", "CARD_SETUP_ENABLED", "START_WORKOUT_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr("sms._resolve_channel", lambda uid: "imessage")
    u = _mover(db)
    row = db.get(User, u.id)
    assert config.SETUP_SENDS_CARD_ENABLED is False
    assert ss.late_card_due(db, row) is True               # the card is still theirs to get...
    assert ss.next_step(db, row) != "card"                  # ...but code no longer sends it
    monkeypatch.setattr(config, "SETUP_SENDS_CARD_ENABLED", True)
    assert ss.next_step(db, row) == "card"


def test_the_coach_can_still_send_it(db, monkeypatch):
    import setup_close
    from models import User
    for f in ("CARD_SETUP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "FOCUS_HONOURED_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr("sms._resolve_channel", lambda uid: "imessage")
    u = make_user(db, onboarding_step=3, preferred_channel="imessage")
    row = db.get(User, u.id)
    assert setup_close.card_setup_possible(row) is None
    assert [t["name"] for t in setup_close.tools(row)] == ["send_card_setup"]


# ─── a deleted card session takes its next-time numbers with it ─────────────

def test_deleting_a_card_session_drops_its_waiting_numbers_only(db):
    from models import User, WorkoutSession
    from workouts.review import store_decisions, consume_decisions, drop_decisions_from
    u = make_user(db)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    demo = WorkoutSession(user_id=u.id, status="done", template_key="full_body", date=now, started_at=now, finished_at=now)
    real = WorkoutSession(user_id=u.id, status="done", template_key="full_body", date=now, started_at=now, finished_at=now)
    db.add_all([demo, real]); db.commit()
    store_decisions(u.id, {"squat": {"weight": 65.0, "reps": 8, "why": "hold"},
                           "barbell_row": {"weight": 45.0, "reps": 10, "why": "hold"},
                           "bench_press": {"weight": 60.0, "reps": 8, "why": "up"}}, session_id=demo.id)
    store_decisions(u.id, {"bench_press": {"weight": 70.0, "reps": 8, "why": "up"}}, session_id=real.id)
    consume_decisions(u.id, ["barbell_row"])
    assert drop_decisions_from(u.id, demo.id) == ["squat"]
    db.expire_all()
    d = db.get(User, u.id).training_decisions
    assert "squat" not in d                                          # the demo's, still waiting: gone
    assert d["barbell_row"]["consumed"] is True                      # already used on a card: history, kept
    assert d["bench_press"]["weight"] == 70.0                        # a later session's: kept


def test_manage_log_delete_of_a_card_workout_drops_them(db, monkeypatch):
    import agent_tools
    from models import User, Workout, WorkoutSession
    from workouts.review import store_decisions
    u = make_user(db)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    ws = WorkoutSession(user_id=u.id, status="done", template_key="full_body", date=now, started_at=now, finished_at=now)
    db.add(ws); db.commit()
    w = Workout(user_id=u.id, date=now, workout_type="full_body", completed=True)
    db.add(w); db.commit()
    store_decisions(u.id, {"squat": {"weight": 65.0, "reps": 8, "why": "hold"}}, session_id=ws.id)
    monkeypatch.setattr(agent_tools, "_card_session_of", lambda session, row: session.get(WorkoutSession, ws.id))
    out = agent_tools.handle_manage_log(u.id, {"action": "delete", "entity": "workout", "id": w.id})
    assert out.startswith("ok: deleted workout"), out
    db.expire_all()
    assert "squat" not in (db.get(User, u.id).training_decisions or {})
    assert db.get(WorkoutSession, ws.id).status == "deleted"
