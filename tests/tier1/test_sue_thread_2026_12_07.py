"""Four things from one real thread (user 110, 2026-12-07), all on plain SMS.

  1:13 pm  "i ended up doing goblet squat 25lbs 3 sets 12 reps each" / "and now im done!!"  →  "Logged 3 sets."
           The session stayed open for four hours: no summary, and her setup could not move on.
  4:37 pm  "Monday's fully logged, six meals and a session."  She ate lunch and dinner; six rows were logged.
  4:47 pm  "im iphone"  →  "Got it. What time do you usually go to sleep?"  Nothing offered iMessage, where her
           workouts would be a card.
  and her profile said 4 training days in one column and all seven in another.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


# ── "and now im done!!" ──────────────────────────────────────────────────────
# Code answers a workout text alone only when it understands all of it. The rest is the coach's to read.

def _open_session(db, monkeypatch, exercises=(("hip_abduction_machine", "Hip abduction machine"),)):
    from models import SetLog, WorkoutSession
    from workouts import session_ops
    u = make_user(db, onboarding_step=3)
    ws = WorkoutSession(user_id=u.id, status="active")
    db.add(ws)
    db.commit()
    for slug, label in exercises:
        for i in range(3):
            db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=20,
                          planned_reps=12))
    db.commit()
    monkeypatch.setattr(session_ops, "active_session_id", lambda uid: ws.id)
    closed = []
    monkeypatch.setattr(session_ops, "close_session", lambda sid, via="card", **kw: closed.append((sid, via)))
    return u, ws, closed


def test_a_burst_with_a_line_code_cannot_read_goes_to_the_coach_whole(db, monkeypatch):
    """Her two texts arrived as one message. Nothing is logged or closed by code: the coach gets both lines."""
    from models import SetLog
    from workouts import session_ops
    u, ws, closed = _open_session(db, monkeypatch)
    out = session_ops.apply_text_update(u.id, "i ended up doing goblet squat 25lbs 3 sets 12 reps each\nand now im done!!")
    assert out is None and closed == []
    db.expire_all()
    assert db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(True)).count() == 0


@pytest.mark.parametrize("text", ["and now im done!!", "ok that's me for today", "im cooked, calling it", "finito"])
def test_their_own_words_for_finished_are_the_coachs_to_read(db, monkeypatch, text):
    """No list of phrases: anything that is not the bare word goes to the coach, who is told how to finish it."""
    from workouts import session_ops
    u, ws, closed = _open_session(db, monkeypatch)
    assert session_ops.apply_text_update(u.id, text) is None and closed == []


def _tick_one(db, ws):
    from models import SetLog
    row = db.query(SetLog).filter(SetLog.session_id == ws.id).order_by(SetLog.id).first()
    row.done, row.actual_weight, row.actual_reps = True, 20, 12
    db.commit()


def test_the_bare_word_closes_and_the_coach_answers(db, monkeypatch):
    """The card finishes in code; code sends no summary (the coach's words do), so the coach takes the turn. Before,
    a text finish went out to silence."""
    from workouts import session_ops
    monkeypatch.setattr(config, "CARD_WORDS_FROM_COACH_ENABLED", True)
    u, ws, closed = _open_session(db, monkeypatch)
    _tick_one(db, ws)
    assert session_ops.apply_text_update(u.id, "done") is None and closed == [(ws.id, "text")]


def test_with_code_summaries_the_bare_word_closes_without_a_model_turn(db, monkeypatch):
    from workouts import session_ops
    monkeypatch.setattr(config, "CARD_WORDS_FROM_COACH_ENABLED", False)
    u, ws, closed = _open_session(db, monkeypatch)
    _tick_one(db, ws)
    assert session_ops.apply_text_update(u.id, "done") == "" and closed == [(ws.id, "text")]


def test_done_on_a_card_with_nothing_ticked_is_the_coachs_to_read(db, monkeypatch):
    """Production 2026-12-30: the coach asked him to say when he had finished his sister's leftovers; he texted
    "Done", and code closed an upper card he had never opened, logged nothing, and nobody answered."""
    from workouts import session_ops
    u, ws, closed = _open_session(db, monkeypatch)
    assert session_ops.apply_text_update(u.id, "Done") is None and closed == []


def test_a_burst_code_reads_in_full_is_applied_line_by_line(db, monkeypatch):
    """Two set reports sent seconds apart: before, the first was logged and the second dropped."""
    from models import SetLog
    from workouts import card, session_ops
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)
    monkeypatch.setattr(config, "CARD_WORDS_FROM_COACH_ENABLED", True)
    u, ws, closed = _open_session(db, monkeypatch)
    out = session_ops.apply_text_update(u.id, "25x12\n25x10\ndone")
    assert out is None and closed == [(ws.id, "text")], "the coach answers the sets and the finish together"
    db.expire_all()
    done = db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(True)).order_by(SetLog.set_index).all()
    assert [(r.actual_weight, r.actual_reps) for r in done] == [(25, 12), (25, 10)]


def test_the_coach_is_told_how_to_finish_a_session_they_say_is_over(db, monkeypatch):
    import agent_loop
    from models import User
    from workouts import session_ops
    monkeypatch.setattr(config, "HEARTBEAT_SESSION_GUARD_ENABLED", True)
    monkeypatch.setattr(session_ops, "session_in_progress", lambda uid: (61, 4))
    u = make_user(db, onboarding_step=3)
    ctx = agent_loop.build_loop_context(db.get(User, u.id), db)
    assert "call reset_workout_session: it finalizes the session, keeps every logged set and sends the summary" in ctx


# ── "six meals" ──────────────────────────────────────────────────────────────

def test_the_recap_hands_the_coach_the_food_with_times_and_no_meal_count(db):
    import nightly_recap as nr
    from models import Meal
    u = make_user(db, onboarding_step=3, user_timezone="America/New_York")
    day = datetime(2026, 12, 7, 17, 29)                      # 12:29 pm in New York
    rows = [("beef taco meat", 0), ("vegan taco meat", 0), ("Barebells bar", 1), ("chili", 205), ("kidney beans", 205),
            ("fry bread", 206)]
    for name, mins in rows:
        db.add(Meal(user_id=u.id, eaten_at=day + timedelta(minutes=mins), logged_at=day + timedelta(minutes=mins),
                    description=name, calories=300, protein_g=20))
    db.commit()
    note = nr.something_happened(db, u, day - timedelta(hours=12), day + timedelta(hours=12))
    assert "meals" not in note and "6 " not in note           # no count of rows for the coach to repeat
    assert "food logged (1800 cal, 120g protein in all)" in note
    assert "12:29 pm beef taco meat, 12:29 pm vegan taco meat, 12:30 pm Barebells bar, 3:54 pm chili" in note


def test_the_recap_line_is_told_an_item_is_not_a_meal(db, monkeypatch):
    import nightly_recap as nr
    import workouts.review as review
    seen = {}
    monkeypatch.setattr(review, "_call", lambda uid, tag, system, instruction, **kw: seen.setdefault("i", instruction) or "ok")
    monkeypatch.setattr(review, "_system", lambda *a, **k: "sys")
    import week_progress
    monkeypatch.setattr(week_progress, "line", lambda p: "1 of 3 sessions")
    u = make_user(db, onboarding_step=3)
    nr.write_line(u, {}, "food logged (900 cal, 60g protein in all), each item with when they ate it: 12:29 pm beef taco meat")
    assert "items eaten at about the same time are one meal" in seen["i"] and "12:29 pm beef taco meat" in seen["i"]


# ── "im iphone" ──────────────────────────────────────────────────────────────

@pytest.fixture
def imessage_on(monkeypatch):
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(config, "MOVE_TO_IMESSAGE_TOOL_ENABLED", True)


def test_someone_on_sms_has_the_move_tool_and_the_fact_every_turn(db, imessage_on, monkeypatch):
    """No phrase list decides it. The coach sees that the thread is on SMS and what the move gets them, and has
    the tool; "im iphone", "i just got the 15", "why are you green" are all its to read."""
    import agent_loop
    from models import User
    u = make_user(db, onboarding_step=3, preferred_channel="sms")
    ctx = agent_loop.build_loop_context(db.get(User, u.id), db)
    assert "## THIS THREAD IS ON SMS" in ctx and "move_to_imessage" in ctx
    assert not hasattr(agent_loop, "_HAS_IPHONE_RE")


def test_not_when_they_are_already_on_imessage(db, imessage_on, monkeypatch):
    import agent_loop
    import sms
    from models import User
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    u = make_user(db, onboarding_step=3, preferred_channel="imessage")
    assert "## THIS THREAD IS ON SMS" not in agent_loop.build_loop_context(db.get(User, u.id), db)


def test_not_when_imessage_is_off_on_our_side(db, monkeypatch):
    import agent_loop
    from models import User
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", False)
    u = make_user(db, onboarding_step=3, preferred_channel="sms")
    assert "## THIS THREAD IS ON SMS" not in agent_loop.build_loop_context(db.get(User, u.id), db)


def test_the_note_says_how_they_came_to_be_on_sms(db, imessage_on):
    """Nobody should have to say it first: the coach sees the difference between someone who never tapped the link
    and someone who said they have no iPhone, and offers the move itself, once."""
    import agent_loop
    never_tapped = make_user(db, onboarding_step=3, preferred_channel="imessage", channel_failed_over=True,
                             photon_user_id="p1")
    b = agent_loop.sms_thread_block(never_tapped)
    assert "never tapped it" in b and "They did not say they have no iPhone" in b
    assert "it is on you to, once" in b and "knows_iphone=false" in b
    said_no = make_user(db, onboarding_step=3, preferred_channel="sms", photon_user_id="p2")
    b2 = agent_loop.sms_thread_block(said_no)
    assert "tapped 'I don't have an iPhone'" in b2 and "Do not offer the move yourself" in b2
    was_blue = make_user(db, onboarding_step=3, preferred_channel="imessage", channel_failed_over=True,
                         photon_user_id="p3", imessage_opted_in_at=datetime(2026, 12, 1))
    assert "so they have an iPhone" in agent_loop.sms_thread_block(was_blue)


def test_the_phone_they_signed_up_on_is_a_fact_the_coach_gets(db, imessage_on):
    import agent_loop
    import app as app_mod
    assert app_mod.signup_device("Mozilla/5.0 (iPhone; CPU iPhone OS 19_1 like Mac OS X) AppleWebKit/605.1.15") == "iphone"
    assert app_mod.signup_device("Mozilla/5.0 (Linux; Android 16; Pixel 10) AppleWebKit/537.36") == "android"
    assert app_mod.signup_device("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)") == "other"
    assert app_mod.signup_device("") is None and app_mod.signup_device(None) is None
    u = make_user(db, onboarding_step=3, preferred_channel="imessage", channel_failed_over=True, photon_user_id="p1",
                  features_introduced={"signup_device": "iphone"})
    assert "filled in on an iPhone, so they almost certainly have one" in agent_loop.sms_thread_block(u)
    a = make_user(db, onboarding_step=3, preferred_channel="sms", features_introduced={"signup_device": "android"})
    b = agent_loop.sms_thread_block(a)
    assert "Android phone, so SMS is probably right for them: leave it" in b and "Do not offer the move yourself" in b


def test_once_the_link_has_gone_the_coach_is_told_not_to_bring_it_up_again(db, imessage_on, monkeypatch):
    import agent_loop
    import photon
    import sms
    from agent_tools import dispatch_tool
    from models import User
    monkeypatch.setattr(photon, "imessage_link_for_user", lambda uid: "https://example.test/redirect")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    u = make_user(db, onboarding_step=3, preferred_channel="imessage", channel_failed_over=True, photon_user_id="p1")
    assert dispatch_tool("move_to_imessage", {}, u.id).startswith("ok: the link went out")
    db.expire_all()
    row = db.get(User, u.id)
    assert (row.features_introduced or {}).get("imessage_move_offered_at")
    b = agent_loop.sms_thread_block(row)
    assert "You already sent them the link to move on" in b and "it is on you to" not in b


def test_offered_without_knowing_the_link_text_says_if_you_are_on_an_iphone(db, imessage_on, monkeypatch):
    import photon
    import sms
    from agent_tools import dispatch_tool
    sent = []
    monkeypatch.setattr(photon, "imessage_link_for_user", lambda uid: "https://example.test/redirect")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: (sent.append(body), "SM1")[1])
    u = make_user(db, onboarding_step=3, preferred_channel="imessage", channel_failed_over=True, photon_user_id="p1")
    out = dispatch_tool("move_to_imessage", {"knows_iphone": False}, u.id)
    assert sent[0].lower().startswith("if you're on an iphone") and "not on an iphone? skip this" in sent[0].lower()
    assert "Do not ask them to confirm their phone" in out
    v = make_user(db, onboarding_step=3, preferred_channel="imessage", channel_failed_over=True, photon_user_id="p4")
    dispatch_tool("move_to_imessage", {}, v.id)
    assert sent[1].startswith("Tap this once")


def test_the_tool_has_a_place_in_the_index():
    import capability_index as ci
    assert {r["id"]: r for r in ci.ROWS}["move_to_imessage"]["tools"] == ("move_to_imessage",)


# ── 4 days in one column, seven in the other ─────────────────────────────────

def test_a_guessed_count_clears_the_named_days_the_program_reads(db):
    import onboarding_agent as oa
    from models import User
    u = make_user(db, onboarding_step=2, workout_days="mon,tue,wed,thu,fri,sat,sun",
                  confirmed_training_days="mon,tue,wed,thu,fri,sat,sun")
    oa._note_training_days(u.id, assumed=True, words="most days")
    db.expire_all()
    row = db.get(User, u.id)
    assert row.confirmed_training_days is None and oa.training_days_estimated(row) is True
