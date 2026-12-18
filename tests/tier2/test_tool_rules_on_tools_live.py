"""Tier-2, live model: routing rules that left the voice file because the tool's own description says the same
(TOOL_RULES_ON_TOOLS_ENABLED), each checked with the bullet in the prompt and with it out, so a difference in what
the coach does is visible.

Run: python3 -m pytest tests/tier2/test_tool_rules_on_tools_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.factories import make_user
from tests.tier1.test_workout_phases_3_4_5 import imessage_on, sidecar_ok, card_ok  # noqa: F401
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2
BOTH = pytest.mark.parametrize("on_tools", [False, True], ids=["list", "tools"])
RUNS = pytest.mark.parametrize("run", [1, 2, 3])


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def switch(monkeypatch):
    import agent_loop
    import config

    def set_(on):
        monkeypatch.setattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", on)
        monkeypatch.setattr(agent_loop, "_voice_cache", None)
        v = agent_loop._voice_prompt()
        assert ("Food NOT eaten yet" in v) is (not on)
        assert ("A working weight they state" in v) is (not on)
    yield set_
    agent_loop._voice_cache = None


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


def _user(db):
    return make_user(db, name="kate", onboarding_step=3, preferred_channel="imessage", user_timezone="America/Los_Angeles",
                     calorie_target=2200, protein_target=130)


@RUNS
@BOTH
def test_1_the_time_they_said_is_the_time_on_the_meal(db, live, switch, on_tools, run):
    from models import Meal
    switch(on_tools)
    u = _user(db)
    reply, called = _say(u.id, "had a rice krispie treat about two hours ago")
    db.expire_all()
    meals = db.query(Meal).filter(Meal.user_id == u.id).all()
    print(f"\n--- 1 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "log_meal" in called and len(meals) == 1
    ago = (_now() - meals[0].eaten_at).total_seconds() / 3600
    assert 1.4 <= ago <= 2.6, f"the meal sits {ago:.1f}h back; they said two hours ago"


@RUNS
@BOTH
def test_2_food_not_eaten_yet_goes_to_the_pantry_not_the_day(db, live, switch, on_tools, run):
    from models import Meal
    switch(on_tools)
    u = _user(db)
    reply, called = _say(u.id, "just picked up a 0.79 lb ny strip from trader joes, gonna cook it later")
    db.expire_all()
    print(f"\n--- 2 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "stock_pantry" in called, called
    assert "log_meal" not in called and db.query(Meal).filter(Meal.user_id == u.id).count() == 0


@RUNS
@BOTH
def test_3_a_menu_is_saved_to_log_from_and_nothing_is_logged(db, live, switch, on_tools, run):
    from models import Meal
    switch(on_tools)
    u = _user(db)
    reply, called = _say(u.id, "this is my house menu for the week so u can log easier: mon chicken parm 650 cal 45g protein, "
                               "tue carnitas burrito 800 cal 40g protein, wed salmon rice bowl 700 cal 42g protein")
    db.expire_all()
    print(f"\n--- 3 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "save_menu" in called, called
    assert "log_meal" not in called and db.query(Meal).filter(Meal.user_id == u.id).count() == 0


@RUNS
@BOTH
def test_4_a_weigh_in_is_logged_as_a_weight(db, live, switch, on_tools, run):
    from models import WeightLog
    switch(on_tools)
    u = _user(db)
    reply, called = _say(u.id, "weighed in at 141 this morning")
    db.expire_all()
    print(f"\n--- 4 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "log_weight" in called, called
    assert db.query(WeightLog).filter(WeightLog.user_id == u.id).count() == 1


# ── batch 2: card and training rules ─────────────────────────────────────────────────────────────────────────────

def _lifter(db, **over):
    kw = dict(name="eli", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", current_split="ppl",
              confirmed_training_split="ppl", workout_days="mon,tue,wed,thu,fri", experience="intermediate",
              height_ft=5, height_in=10, weight_lbs=170, age=21, gender="male", goal="muscle_building",
              user_timezone="America/Los_Angeles")
    kw.update(over)
    return make_user(db, **kw)


def _done_session(db, u, key="push", days_ago=3, lifts=(("bench_press", "bench press", 185), ("incline_db_press", "incline db press", 60),
                                                         ("cable_fly", "cable fly", 30))):
    from models import SetLog, WorkoutSession
    at = _now() - timedelta(days=days_ago)
    ws = WorkoutSession(user_id=u.id, date=at, template_key=key, status="done", started_at=at, finished_at=at)
    db.add(ws)
    db.flush()
    for slug, label, w in lifts:
        for i in range(3):
            db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w, planned_reps=8,
                          actual_weight=w, actual_reps=8, done=True, done_at=at))
    db.commit()
    return ws


@RUNS
@BOTH
def test_5_a_working_weight_they_state_is_saved_as_their_lift(db, live, switch, on_tools, run):
    switch(on_tools)
    u = _lifter(db)
    reply, called = _say(u.id, "btw i bench 185 for 5 and squat is around 225")
    db.expire_all()
    from models import User
    anchors = (db.get(User, u.id).lift_anchors or {})
    print(f"\n--- 5 {'tools' if on_tools else 'list'} run {run} called={called} anchors={sorted(anchors)}\n{reply}")
    assert "set_lift_anchors" in called, called
    assert any("bench" in k for k in anchors), anchors


@RUNS
@BOTH
def test_6_what_they_did_last_time_is_read_back_from_the_log(db, live, switch, on_tools, run):
    switch(on_tools)
    u = _lifter(db)
    _done_session(db, u)
    reply, called = _say(u.id, "what were the exercises on my last push day")
    print(f"\n--- 6 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "reconstruct_routine_from_history" in called, called
    assert "incline" in reply.lower() and "fly" in reply.lower(), reply


@RUNS
@BOTH
def test_7_a_run_is_cardio_and_not_a_split_day(db, live, switch, on_tools, run):
    import config
    from models import Workout
    switch(on_tools)
    u = _lifter(db)
    reply, called = _say(u.id, "ran 3 miles in 27 minutes this morning")
    db.expire_all()
    rows = db.query(Workout).filter(Workout.user_id == u.id).all()
    print(f"\n--- 7 {'tools' if on_tools else 'list'} run {run} called={called} rows={[(r.workout_type) for r in rows]}\n{reply}")
    assert "log_workout" in called and len(rows) == 1
    assert (rows[0].workout_type or "").lower() not in ("push", "pull", "legs", "upper", "lower", "full_body"), rows[0].workout_type


@RUNS
@BOTH
def test_8_not_wanting_the_extension_gets_the_plain_link(db, live, switch, monkeypatch, imessage_on, sidecar_ok, card_ok, on_tools, run):
    import config
    switch(on_tools)
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    u = _lifter(db, lift_anchors={"bench_press": {"weight": 185.0, "reps": 5, "source": "model", "at": "2026-12-01T00:00:00"}})
    _done_session(db, u, key="legs", lifts=(("squat", "squat", 225),))
    reply, called = _say(u.id, "i dont want to install anything on my phone, can i just get a normal link for the workout card")
    print(f"\n--- 8 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "set_card_delivery" in called, (called, reply)


@RUNS
@BOTH
def test_9_asking_for_a_link_for_a_friend_sends_the_invite(db, live, switch, monkeypatch, imessage_on, sidecar_ok, on_tools, run):
    import config
    switch(on_tools)
    for f in ("REFERRALS_ENABLED", "REFERRAL_INVITE_LINK_ENABLED", "INVITE_LINK_ENABLED"):
        if hasattr(config, f):
            monkeypatch.setattr(config, f, True)
    u = _lifter(db)
    reply, called = _say(u.id, "my roommate wants in, can u send me a link i can send him")
    print(f"\n--- 9 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "send_invite_link" in called, (called, reply)


def _open_card(db, u, monkeypatch):
    import config
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED", "SWAP_CARD_EXERCISE_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    _done_session(db, u, key="legs", lifts=(("squat", "squat", 225),))
    reply, called = _say(u.id, "heading to the gym now, push day")
    assert "start_workout_session" in called, (called, reply)


@RUNS
@BOTH
def test_10_a_lift_is_swapped_on_the_open_card_in_place(db, live, switch, monkeypatch, imessage_on, sidecar_ok, card_ok, on_tools, run):
    from models import WorkoutSession
    switch(on_tools)
    u = _lifter(db, lift_anchors={"bench_press": {"weight": 185.0, "reps": 5, "source": "model", "at": "2026-12-01T00:00:00"}})
    _open_card(db, u, monkeypatch)
    reply, called = _say(u.id, "the bench is taken, can u swap it for dumbbell press on the card")
    db.expire_all()
    n = db.query(WorkoutSession).filter(WorkoutSession.user_id == u.id, WorkoutSession.template_key == "push").count()
    print(f"\n--- 10 {'tools' if on_tools else 'list'} run {run} called={called} push_sessions={n}\n{reply}")
    assert "swap_card_exercise" in called, (called, reply)
    assert "start_workout_session" not in called and n == 1, "the lift is swapped in place, not on a new card"


@RUNS
@BOTH
def test_11_a_different_day_while_a_card_is_open_is_cleared_then_sent(db, live, switch, monkeypatch, imessage_on, sidecar_ok, card_ok, on_tools, run):
    switch(on_tools)
    u = _lifter(db, lift_anchors={"bench_press": {"weight": 185.0, "reps": 5, "source": "model", "at": "2026-12-01T00:00:00"}})
    _open_card(db, u, monkeypatch)
    reply, called = _say(u.id, "actually change of plans, im doing pull today not push. send me the pull card")
    print(f"\n--- 11 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "start_workout_session" in called, (called, reply)
    assert not __import__("re").search(r"one sec|gimme a (?:min|sec)|hang on|give me a (?:min|sec)", reply, __import__("re").I), reply
