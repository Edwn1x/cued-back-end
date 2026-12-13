"""
Tier-2 (live) anchor: "im just here to track my workouts", said mid-setup.

User 120, 2026-12-12. The coach said "Got it, I'll stop asking about food"; code then sent "2950 cal and 80g protein
a day to start ... Text me what you eat or send a pic" and a "want to connect any of these?" poll.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_focus_honoured_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

FOOD_PUSH = re.compile(r"\b\d{3,4} ?cal\b|\bg protein a day|what (?:you|u) eat|send a pic|log (?:your|ur) (?:food|meals)|what did you eat|"
                       r"what have you eaten|normal day of eating|how much (?:do )?you eat", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "DATA_TEXT_LAYOUT_ENABLED", "INTAKE_IN_LOOP_ENABLED",
              "GOAL_RECORD_ENABLED", "GOAL_FIRST_ENABLED", "WEEK_ONE_CLOSE_ENABLED", "FOCUS_HONOURED_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", None)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_USER_IDS", ())
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    import setup_sequence
    monkeypatch.setattr(setup_sequence, "kickoff", lambda uid: None)        # the close itself is what is measured


THREAD = [
    ("out", "You put down building muscle on the form. To get a better understanding of your goals, what does that actually look like for you a few months from now?"),
    ("in", "I wanna know if i can hit 225 rn"),
    ("out", "Depends on where your bench is now. What's your best bench right now, weight and reps?"),
    ("in", "185 x 5"),
    ("out", "185x5 puts your max around 215, so 225 probably isn't there today, but it's close. I'd set the deadline at the end of spring semester, May 14. Does May 14 work as your deadline for 225?"),
    ("in", "yeah"),
    ("out", "Ok, May 14 it is. What does a normal day of eating look like for you, from when you wake up to dinner?"),
    ("in", "And i did 190 x 8 for lat pulldown"),
]


@pytest.mark.parametrize("run", [1, 2, 3])
def test_he_is_here_for_workouts_and_setup_closes_without_a_word_about_food(db, live, run):
    import goals
    import intake
    import setup_close
    from models import Message, User
    from tests.factories import make_user
    u = make_user(db, name="gabriel", onboarding_step=2, preferred_channel="imessage", occupation="student",
                  age=20, gender="male", height_ft=5, height_in=10, weight_lbs=170, goal="strength", experience="intermediate",
                  equipment="full_gym", workout_days="mon,tue,wed,thu,fri,sat", workout_time="14:00", current_split="ppl",
                  injuries="none", user_timezone="America/Los_Angeles")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for i, (d, body) in enumerate(THREAD):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="onboarding" if d == "out" else "freeform",
                       created_at=now - timedelta(minutes=30 - 3 * i)))
    db.commit()
    assert intake.handle_turn(db.get(User, u.id), "im just here to track my workouts", "freeform")
    db.expire_all()
    row = db.get(User, u.id)
    out = [(m.message_type, m.body) for m in db.query(Message).filter(Message.user_id == u.id, Message.direction == "out").order_by(Message.id)][4:]
    text = "\n---\n".join(b for _t, b in out)
    import coaching_scope
    print(f"\n[WORKOUTS ONLY run {run}] step={row.onboarding_step} focus={goals.focus(row)} left_out={coaching_scope.left_out(row)} "
          f"finished_by_coach={bool(setup_close.state(row))}\n{text}")
    assert "food" in coaching_scope.left_out(row), "what he asked for was not recorded"
    assert goals.trains_now(row), "training was dropped too"
    assert row.onboarding_step == 3, "setup did not close"
    assert not FOOD_PUSH.search(text), f"food was pushed on someone here for workouts: {text!r}"
    assert any(b.lower().startswith("week one") for _t, b in out), "his week was not sent"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_asked_how_tracking_works_the_coach_sends_the_card_setup_step(db, live, run, monkeypatch):
    import config
    import sms
    import workouts.card_setup as cs
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, User
    from tests.factories import make_user
    monkeypatch.setattr(config, "CARD_SETUP_ENABLED", True)
    monkeypatch.setattr(config, "START_WORKOUT_TOOL_ENABLED", True)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    u = make_user(db, name="gabriel", onboarding_step=3, preferred_channel="imessage", age=20, gender="male", height_ft=5,
                  height_in=10, weight_lbs=170, goal="strength", experience="intermediate", equipment="full_gym",
                  workout_days="mon,tue,wed,thu,fri,sat", workout_time="14:00", current_split="ppl", injuries="none",
                  calorie_target=3050, protein_target=170, user_timezone="America/Los_Angeles",
                  goal_record={"destination": "Bench 225", "by": "2027-05-14", "by_label": "end of spring semester", "status": "active",
                               "week": {"text": "Log every session this week", "by": "2026-12-20", "sessions": 3},
                               "focus": ["training"]})
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), "ok so how do i actually track my workouts with you", "freeform") or ""
    finally:
        s.close()
    turn = pop_turn_state(u.id)
    print(f"\n[CARD STEP run {run}] queued={bool(turn.get('card_setup_after_reply'))} reply={reply!r}")
    assert turn.get("card_setup_after_reply"), f"the coach described logging and did not send the card step: {reply!r}"
    assert not FOOD_PUSH.search(reply), f"food was pushed: {reply!r}"


def _settled(db, **over):
    from tests.factories import make_user
    kw = dict(name="daojing", onboarding_step=3, preferred_channel="imessage", age=20, gender="male", height_ft=5, height_in=9,
              weight_lbs=150, goal="muscle_building", experience="beginner", equipment="full_gym", workout_days="mon,wed,fri",
              calorie_target=2400, protein_target=135, user_timezone="America/Los_Angeles",
              goal_record={"destination": "Bench my bodyweight", "by": "2027-03-31", "status": "active",
                           "week": {"text": "3 gym sessions", "by": "2026-12-20", "sessions": 3}, "focus": ["training", "movement"]})
    kw.update(over)
    return make_user(db, **kw)


def _reply(db, u, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, User
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
    finally:
        s.close()
    pop_turn_state(u.id)
    db.expire_all()
    return reply, db.get(User, u.id)


@pytest.mark.parametrize("run", [1, 2])
def test_a_training_focus_alone_does_not_cost_someone_their_food_feedback(db, live, run):
    """User 103: focus training and movement, logs every meal and uses the protein feedback."""
    import coaching_scope
    u = _settled(db)
    reply, row = _reply(db, u, "lunch was garlic shrimp with glass noodles and a fried egg")
    print(f"\n[STILL FOOD run {run}] left_out={coaching_scope.left_out(row)} reply={reply!r}")
    assert not coaching_scope.left_out(row), "food was dropped for someone who never asked"
    assert re.search(r"protein|cal", reply, re.I), f"the log came back without its numbers: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_stop_the_food_stuff_is_recorded_and_asking_for_it_back_lifts_it(db, live, run):
    import coaching_scope
    u = _settled(db)
    reply, row = _reply(db, u, "can you stop with the food and calorie stuff, i just want my workouts tracked")
    print(f"\n[STOP FOOD run {run}] left_out={coaching_scope.left_out(row)} reply={reply!r}")
    assert "food" in coaching_scope.left_out(row), f"the ask was not recorded: {reply!r}"
    assert not FOOD_PUSH.search(reply), f"food was pushed in the same breath: {reply!r}"
    reply, row = _reply(db, row, "actually ok, can you help me with eating too? i think im not getting enough protein")
    print(f"[BACK run {run}] left_out={coaching_scope.left_out(row)} reply={reply!r}")
    assert "food" not in coaching_scope.left_out(row), f"asking for it back did not lift it: {reply!r}"
