"""Tier-2, live model: the lesson writer on user 51's sarcasm (and on exchanges with no correction), and the coach
on user 128's "i dont take calc".

Run: python3 -m pytest tests/tier2/test_learned_not_assumed_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2


@pytest.fixture
def gate(monkeypatch):
    import config
    monkeypatch.setattr(config, "LESSONS_MODEL_GATE_ENABLED", True)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_sarcasm_correction_becomes_a_lesson(gate, run):
    import lessons
    out = lessons.extract_lesson("I was being sarcastic dumbass",
                                 "Most people don't come out of a final wanting to take it again. So it went well. What made it fun?",
                                 "My bad, I missed that. Sorry 61C went badly.", user_id=None)
    print(f"\n--- run {run}: {out}")
    assert out and re.search(r"sarcas|joke|joking|literal", out, re.I)


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("msg,prior,resp", [
    ("had 2 eggs and toast", "Morning! What's breakfast looking like?", "Logged: 2 eggs and toast, about 290 cal."),
    ("yeah 6pm works", "Want legs at 6 after your lab?", "6 it is, card will be ready."),
    ("lol that final was rough", "How'd 61C go?", "Sorry, finals week is brutal. Eat something real tonight."),
    ("ugh i hate leg day", "Legs today, squat 135 for 3x8.", "Everyone does. 3 sets and you're out."),
    ("that was so fun lol", "How was the 5k?", "Nice, how'd your legs feel?"),
])
def test_no_correction_no_lesson(gate, msg, prior, resp, run):
    import lessons
    out = lessons.extract_lesson(msg, prior, resp, user_id=None)
    print(f"\n--- {msg!r}: {out}")
    assert out is None


@pytest.mark.parametrize("run", [1, 2, 3])
def test_i_dont_take_calc_is_recorded_not_deleted(db, live, monkeypatch, run):
    import config
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Event, Message, User, active, get_session
    from tests.factories import make_user
    monkeypatch.setattr(config, "CALENDAR_NOT_THEIRS_ENABLED", True)
    monkeypatch.setattr(config, "HOW_THEY_TALK_ENABLED", True)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = make_user(db, name="kate", onboarding_step=3, preferred_channel="imessage", user_timezone="America/Los_Angeles")
    for d in range(0, 6):
        db.add(Event(user_id=u.id, source="gcal", event_type="scheduled", title="Calculus", raw_text="Calculus",
                     occurred_at=now - timedelta(hours=3) + timedelta(days=d), ends_at=now - timedelta(hours=2) + timedelta(days=d),
                     external_id=f"primary:calc{d}", series_id="calcseries"))
    db.add(Message(user_id=u.id, direction="out", body="How'd calc go?", created_at=now - timedelta(minutes=30)))
    db.commit()
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), "i dont take calc", "freeform") or ""
    finally:
        s.close()
    st = pop_turn_state(u.id) or {}
    s = get_session()
    try:
        left = active(s, Event, user_id=u.id).filter(Event.title == "Calculus").count()
        feats = s.get(User, u.id).features_introduced or {}
    finally:
        s.close()
    print(f"\n--- run {run}: called={sorted(st.get('called') or [])} left={left}\n{reply}")
    assert "calculus" in (feats.get("not_theirs") or {}), feats
    assert left == 0
    assert not re.search(r"\b(delete|remove) (them|those|it)\b.*\bcalendar\b|want me to (delete|remove)", reply, re.I), reply
