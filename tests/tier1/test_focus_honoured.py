"""What someone is working on (the focus on their goal) is honoured by everything code writes about food, and the
coach can close setup itself (goals.food_now, setup_close.py).

Production 2026-12-12 (user 120), mid-setup: "im just here to track my workouts". The coach put training alone in
his focus and replied "Got it, I'll stop asking about food". The next bubble, written by code: "2950 cal and 80g
protein a day to start, we adjust in a few weeks. Text me what you eat or send a pic and I log it from there".
Then a "Want to connect any of these?" poll. The founder: "the coach shouldve ran with that, told him to download
the extension for the card, and finished the rest of the set up for now. the coach should be able to do this".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_week_one_close import _ready, _close, _bodies       # the same person the close tests use


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name, value in (("WEEK_ONE_CLOSE_ENABLED", True), ("INTAKE_IN_LOOP_ENABLED", True),
                        ("INTAKE_IN_LOOP_USER_IDS", frozenset()), ("INTAKE_IN_LOOP_SINCE", None),
                        ("ONBOARDING_RUNDOWN_ENABLED", False), ("WATER_OFFER_ENABLED", False),
                        ("PHOTON_PROVISIONING_ENABLED", False), ("CARD_SETUP_ENABLED", True),
                        ("EPISODIC_ENABLED", False), ("GOAL_RECORD_ENABLED", True), ("GOAL_FIRST_ENABLED", True),
                        ("FOCUS_HONOURED_ENABLED", True)):
        monkeypatch.setattr(config, name, value, raising=False)


@pytest.fixture
def card(monkeypatch):
    import workouts.start as start
    import workouts.card_setup as cs
    calls = []
    monkeypatch.setattr(start, "start_workout_session", lambda uid, *a, **kw: calls.append((uid, kw)) or {"surface": "card"})
    monkeypatch.setattr(cs, "run_onboarding_setup", lambda uid, **kw: calls.append(("setup card", uid)) or "sent")
    return calls


@pytest.fixture
def sequence(monkeypatch):
    import setup_sequence as ss
    calls = []
    monkeypatch.setattr(ss, "kickoff", lambda uid: calls.append(uid) or None)
    return calls


def _goal(db, user, focus):
    from sqlalchemy.orm.attributes import flag_modified
    from models import User
    row = db.get(User, user.id)
    row.goal_record = {"destination": "Bench 225", "by": "2027-05-14", "by_label": "end of spring semester", "status": "active",
                       "week": {"text": "Log every session this week", "by": "2026-12-20", "sessions": 4}, "focus": focus}
    flag_modified(row, "goal_record")
    db.commit()
    db.expire_all()
    return db.get(User, user.id)


# ── the close ─────────────────────────────────────────────────────────────────

def test_training_only_the_close_has_no_numbers_and_no_text_me_what_you_eat(db, sms_capture, card, sequence):
    u = _goal(db, _ready(db), ["training"])
    _close(u)
    out = _bodies(sms_capture)
    assert len(out) == 1 and out[0].startswith("week one:"), out
    assert not any("cal" in b and "protein" in b for b in out)
    assert not any("what you eat" in b.lower() or "what u eat" in b.lower() for b in out)


def test_training_only_their_reaction_still_goes_and_it_is_all_the_first_bubble_says(db, sms_capture, card, sequence):
    u = _goal(db, _ready(db), ["training"])
    _close(u, reaction="Got it, I'll stop asking about food")
    out = _bodies(sms_capture)
    assert out[0] == "Got it, I'll stop asking about food" and out[1].startswith("week one:") and len(out) == 2


@pytest.mark.parametrize("focus", [["food", "training"], None])
def test_with_food_in_the_focus_or_none_chosen_the_numbers_go_as_before(db, sms_capture, card, sequence, focus):
    u = _ready(db)
    if focus:
        u = _goal(db, u, focus)
    _close(u)
    out = _bodies(sms_capture)
    assert "cal and" in out[0] and "protein a day" in out[0] and "log it from there" in out[0].lower()


def test_switched_off_the_close_is_what_it_was(db, sms_capture, card, sequence, monkeypatch):
    monkeypatch.setattr(config, "FOCUS_HONOURED_ENABLED", False)
    u = _goal(db, _ready(db), ["training"])
    _close(u)
    assert "protein a day" in _bodies(sms_capture)[0]


# ── everything else code writes about food ────────────────────────────────────

def test_food_now_is_the_mirror_of_trains_now(db, monkeypatch):
    import goals
    u = _ready(db, onboarding_step=3)
    assert goals.food_now(u) and goals.trains_now(u)                       # nothing chosen: as before
    assert not goals.food_now(_goal(db, u, ["training"]))
    assert goals.food_now(_goal(db, u, ["food"])) and not goals.trains_now(_goal(db, u, ["food"]))
    monkeypatch.setattr(config, "FOCUS_HONOURED_ENABLED", False)
    assert goals.food_now(_goal(db, u, ["training"]))


def test_nothing_code_sends_or_prompts_pushes_food_on_someone_here_for_their_workouts(db, monkeypatch):
    import day_recap
    import goals
    import heartbeat
    import intake_from_logs
    from agent_loop import build_loop_context
    from models import Meal, User
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_MEAL_GAP_ENABLED", True)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = _goal(db, _ready(db, onboarding_step=3, onboarding_completed_at=now - timedelta(days=2), calorie_target=2950,
                         protein_target=170, reported_intake=None), ["training"])
    db.add(Meal(user_id=u.id, description="chicken bowl", calories=620, protein_g=38, eaten_at=now, logged_at=now, source="text"))
    db.commit()
    u = db.get(User, u.id)
    monkeypatch.setattr(intake_from_logs, "_poll_can_land", lambda s, x: True)
    assert intake_from_logs.ask_due(db, u) is False                         # no "how much do you eat" poll
    assert heartbeat._meal_gap_signal(u, db) is None                        # no "you haven't eaten" prompt
    assert heartbeat._daily_briefing_parts(u, db)["nutrition"] is None      # no totals line in the briefing
    totals = day_recap.facts(db, u)["totals"]
    assert "620 cal" in totals and "2950" not in totals and "not what they are working on" in totals
    ctx = build_loop_context(u, db)
    assert "calories: 620" in ctx and "remaining vs target" not in ctx
    assert "food is NOT part of what they are working on" in ctx and "run with it" in ctx
    monkeypatch.setattr(config, "OFF_PLAN_FLOORS_ENABLED", True)
    import off_plan
    for d in (1, 2, 3):
        db.add(Meal(user_id=u.id, description="one small meal", calories=900, protein_g=40, source="text",
                    eaten_at=now - timedelta(days=d), logged_at=now - timedelta(days=d)))
    db.commit()
    assert off_plan.context_block(u, db) is None                            # targets are not held against them
    # and the same person with food in their focus gets all of it back
    u = _goal(db, u, ["food", "training"])
    assert "2950" in day_recap.facts(db, u)["totals"] and "remaining vs target" in build_loop_context(u, db)
    assert goals.food_now(u) and off_plan.context_block(u, db) is not None


def test_the_setup_card_line_does_not_ask_for_food_when_they_are_here_for_workouts(db, sms_capture, monkeypatch):
    import workouts.card_setup as cs
    u = _goal(db, _ready(db, onboarding_step=3), ["training"])
    cs.send_breakdown_if_due(u.id, u.phone, setup=True)
    out = _bodies(sms_capture)
    assert out[-1].endswith("this card's ready") and "eat" not in " ".join(out)
    v = _ready(db, onboarding_step=3, phone="+15550007002")
    cs.send_breakdown_if_due(v.id, v.phone, setup=True)
    assert _bodies(sms_capture)[-1].endswith("til then, text me what u eat")


# ── the coach closes setup ────────────────────────────────────────────────────

def test_finish_setup_needs_a_goal_and_the_basics_and_says_which(db):
    import setup_close
    u = _ready(db, workout_days=None, equipment=None, injuries=None)
    out = setup_close.handle_finish_setup(u.id, {"their_words": "im just here to track my workouts"})
    assert out.startswith("error: their goal is not on file yet") and "set_goal" in out
    u = _goal(db, _ready(db, phone="+15550007003", weight_lbs=None, height_ft=None, workout_days=None), ["training"])
    out = setup_close.handle_finish_setup(u.id, {"their_words": "can we do the rest later"})
    assert out.startswith("error: one thing is still needed before setup can close")
    done = _ready(db, phone="+15550007004", onboarding_step=3)
    assert setup_close.handle_finish_setup(done.id, {"their_words": "ok"}).startswith("error: setup is already closed")
    assert setup_close.handle_finish_setup(u.id, {"their_words": ""}).startswith("error: their_words")


def test_finish_setup_closes_with_what_is_on_file_and_keeps_what_was_not_asked(db):
    import onboarding_agent as oa
    import setup_close
    from models import User
    u = _goal(db, _ready(db, workout_time=None, injuries=None, equipment=None), ["training"])
    assert {f[0] for f in oa._get_missing_fields(u)} >= {"equipment", "injuries"}
    out = setup_close.handle_finish_setup(u.id, {"their_words": "im just here to track my workouts"})
    assert out.startswith("ok: setup closes right after your reply. Code sends their week.") and "their numbers" not in out
    assert "Left for later, not to ask now:" in out and "equipment" in out
    db.expire_all()
    row = db.get(User, u.id)
    assert oa._get_missing_fields(row) == []                                # the loop's own re-read now closes setup
    st = setup_close.state(row)
    assert st["why"] == "im just here to track my workouts" and "equipment" in st["left"]
    assert setup_close.context_block(row) is None                           # nothing to show until setup has closed
    row.onboarding_step = 3
    db.commit()
    block = setup_close.context_block(db.get(User, u.id))
    assert "SETUP WAS CLOSED EARLY" in block and "equipment" in block and "Do not run through these" in block


def test_the_right_tool_is_offered_at_the_right_time(db, monkeypatch):
    import setup_close
    import sms
    monkeypatch.setattr(config, "START_WORKOUT_TOOL_ENABLED", True)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    mid = _ready(db)
    assert [t["name"] for t in setup_close.tools(mid)] == ["finish_setup"]
    done = _ready(db, phone="+15550007005", onboarding_step=3)
    assert [t["name"] for t in setup_close.tools(done)] == ["send_card_setup"]
    had = _ready(db, phone="+15550007006", onboarding_step=3, card_setup_at=datetime.now(timezone.utc).replace(tzinfo=None))
    assert setup_close.tools(had) == []
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "sms")
    assert setup_close.tools(done) == []
    assert "on SMS" in setup_close.handle_send_card_setup(done.id, {})
    monkeypatch.setattr(config, "FOCUS_HONOURED_ENABLED", False)
    assert setup_close.tools(mid) == [] and setup_close.tools(done) == []


def test_send_card_setup_goes_out_after_the_reply(db, monkeypatch):
    import setup_close
    import sms
    import workouts.card_setup as cs
    from agent_tools import begin_turn, pop_turn_state
    monkeypatch.setattr(config, "START_WORKOUT_TOOL_ENABLED", True)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    ran = []
    monkeypatch.setattr(cs, "run_onboarding_setup", lambda uid: ran.append(uid) or "sent")
    u = _ready(db, onboarding_step=3)
    begin_turn(u.id)
    assert setup_close.handle_send_card_setup(u.id, {}).startswith("ok: the card setup step goes out right after your reply")
    assert ran == []                                                        # not during the turn
    turn = pop_turn_state(u.id)
    assert setup_close.flush_card_setup(u.id, turn) == "sent" and ran == [u.id]
    assert setup_close.flush_card_setup(u.id, turn) is None and ran == [u.id]


def test_someone_here_for_workouts_gets_the_card_step_before_the_connect_menu(db, monkeypatch):
    import setup_sequence as ss
    import sms
    from models import User
    monkeypatch.setattr(config, "START_WORKOUT_TOOL_ENABLED", True)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    monkeypatch.setattr(ss, "_previous_step_settled", lambda s, u, now: True)
    monkeypatch.setattr(ss, "menu_items", lambda s, u: ["Google calendar", "Water reminders"])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = _goal(db, _ready(db, onboarding_step=3, onboarding_completed_at=now, preferred_channel="imessage"), ["training"])
    assert ss.coach_led(u)
    assert ss.next_step(db, u) == "card"
    u.card_setup_at = now
    db.commit()
    assert ss.next_step(db, db.get(User, u.id)) == "menu"
    both = _goal(db, _ready(db, phone="+15550007007", onboarding_step=3, onboarding_completed_at=now,
                            preferred_channel="imessage"), ["food", "training"])
    assert ss.next_step(db, both) == "menu"
