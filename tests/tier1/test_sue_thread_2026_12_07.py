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

@pytest.mark.parametrize("text", [
    "and now im done!!", "done", "ok im done", "alright that's it", "i'm done for today", "and now i'm finished",
    "ok done now", "all done lol", "im done w it", "yeah done", "that's a wrap",
])
def test_the_ways_people_say_they_are_finished(text):
    from workouts.parse import parse_set_text
    upd = parse_set_text(text)
    assert upd is not None and upd.kind == "close", text


@pytest.mark.parametrize("text", [
    "im done with squats, what's next", "are we done", "not done yet", "almost done", "i'm done arguing about this",
    "done 3 sets of 12 at 25", "bench 135x5", "i think im done with bulking",
])
def test_other_texts_with_done_in_them_are_not_a_close(text):
    from workouts.parse import parse_set_text
    upd = parse_set_text(text)
    assert upd is None or upd.kind != "close", text


def test_a_done_on_the_last_line_of_a_burst_is_found():
    from workouts.parse import split_trailing_close
    burst = "i ended up doing goblet squat 25lbs 3 sets 12 reps each\nand now im done!!"
    assert split_trailing_close(burst) == ("i ended up doing goblet squat 25lbs 3 sets 12 reps each", True)
    assert split_trailing_close("and now im done!!") == ("and now im done!!", False)      # a lone line is the plain close
    assert split_trailing_close("squat 135x5\nbench next")[1] is False


def test_the_burst_logs_the_sets_and_then_closes_the_session(db, monkeypatch):
    from workouts import session_ops
    calls = []
    monkeypatch.setattr(session_ops, "active_session_id", lambda uid: 61)
    monkeypatch.setattr(session_ops, "close_session", lambda sid, via="card", **kw: calls.append((sid, via)))
    real = session_ops.apply_text_update

    def fake_rest(uid, text):
        if "\n" in text:
            return real(uid, text)
        calls.append(("rest", text))
        return "logged 3 sets."
    monkeypatch.setattr(session_ops, "apply_text_update", fake_rest)
    out = real(1, "i ended up doing goblet squat 25lbs 3 sets 12 reps each\nand now im done!!")
    assert out == "" and calls == [("rest", "i ended up doing goblet squat 25lbs 3 sets 12 reps each"), (61, "text")]


def test_when_the_rest_needs_the_coach_the_session_is_left_for_that_turn(db, monkeypatch):
    from workouts import session_ops
    closed = []
    monkeypatch.setattr(session_ops, "active_session_id", lambda uid: 61)
    monkeypatch.setattr(session_ops, "close_session", lambda *a, **k: closed.append(1))
    real = session_ops.apply_text_update
    monkeypatch.setattr(session_ops, "apply_text_update", lambda uid, text: real(uid, text) if "\n" in text else None)
    assert real(1, "swapped the lunges for something else today, felt better\nand now im done!!") is None and closed == []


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

def test_a_meal_is_a_time_they_ate_not_a_row(db):
    import nightly_recap as nr
    from models import Meal
    u = make_user(db, onboarding_step=3)
    day = datetime(2026, 12, 7, 20, 29)
    rows = [("beef taco meat", 0), ("vegan taco meat", 0), ("Barebells bar", 1), ("chili", 205), ("kidney beans", 205),
            ("fry bread", 206)]
    for name, mins in rows:
        db.add(Meal(user_id=u.id, eaten_at=day + timedelta(minutes=mins), logged_at=day + timedelta(minutes=mins),
                    description=name, calories=300, protein_g=20))
    db.commit()
    meals = db.query(Meal).filter(Meal.user_id == u.id).all()
    assert len(meals) == 6 and nr.meal_occasions(meals) == 2
    note = nr.something_happened(db, u, day - timedelta(hours=12), day + timedelta(hours=12))
    assert note.startswith("2 meals logged (1800 cal")
    assert nr.meal_occasions(meals[:1]) == 1


# ── "im iphone" ──────────────────────────────────────────────────────────────

@pytest.fixture
def imessage_on(monkeypatch):
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(config, "MOVE_TO_IMESSAGE_TOOL_ENABLED", True)


@pytest.mark.parametrize("text", ["im iphone", "I have an iPhone", "iphone", "i'm on iphone btw", "i got an iphone 15"])
def test_saying_they_have_an_iphone_on_an_sms_thread_sends_the_coach_to_the_move(db, imessage_on, text):
    import agent_loop
    u = make_user(db, onboarding_step=3, preferred_channel="sms")
    block = agent_loop._iphone_on_sms_block(u, text)
    assert block and "Call move_to_imessage in this turn" in block and "Do not just note it" in block


@pytest.mark.parametrize("text", ["i don't have an iphone", "android", "no iphone, samsung", "11pm", "my friend has an iphone lol not me, android"])
def test_not_when_they_do_not(db, imessage_on, text):
    import agent_loop
    u = make_user(db, onboarding_step=3, preferred_channel="sms")
    assert agent_loop._iphone_on_sms_block(u, text) is None


def test_not_when_they_are_already_on_imessage(db, imessage_on, monkeypatch):
    import agent_loop
    import sms
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    u = make_user(db, onboarding_step=3, preferred_channel="imessage")
    assert agent_loop._iphone_on_sms_block(u, "im iphone") is None


def test_the_tool_counts_im_iphone_as_enough_and_has_a_place_in_the_index():
    import capability_index as ci
    from agent_tools import MOVE_TO_IMESSAGE_TOOL
    assert "'im iphone'" in MOVE_TO_IMESSAGE_TOOL["description"] and "that alone is enough" in MOVE_TO_IMESSAGE_TOOL["description"]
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
