"""
The words around a workout card are the coach's (config.CARD_WORDS_FROM_COACH_ENABLED), and the hold timer is on
unless the coach turns it off.

Founder, 2026-12-28, on a new person's thread: "getting rid of all of the automated messages that get sent out with a
card request and when a card is completed. it seems like the ai gets very confused and isnt good at following
instructions here". Production the same day: "starting" got a plan text and a video link from code, the card, then the
coach's own line on top; finishing the card 40 seconds later got the summary and three review bubbles. On the
founder's own thread, a hangboard card had no way to start a hold: the clock waited on the coach switching it on.

Pins: (1) any card the coach sends goes out with nothing texted around it, the first one or the tenth, and the tool
result gives the coach what is on the card and what moved, and no [silent]; (2) a send with no reply around it (the
setup sweep) keeps its words; (3) finishing a card texts nothing, the review still sets the next card's numbers, and
the coach's context shows the finished session for the rest of the day; (4) the switch off is the old behaviour;
(5) the hold timer is on by default and the coach can turn it off; (6) the five card switches are on for everyone.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_workout_phases_3_4_5 import FOUNDER, sidecar_ok, card_ok, sync_threads  # noqa: F401

SECRET = "s3cret-internal"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def words_on(monkeypatch):
    for f in ("CARD_SETUP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED", "IMESSAGE_CHANNEL_ENABLED",
              "FIRST_CARD_ALONE_ENABLED", "CARD_WORDS_FROM_COACH_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)


def _person(db, **kw):
    base = dict(preferred_channel="imessage", **FOUNDER)
    base.update(kw)
    return make_user(db, **base)


def _messages(uid, *types):
    from models import get_session, Message
    s = get_session()
    try:
        q = s.query(Message).filter(Message.user_id == uid, Message.direction == "out")
        if types:
            q = q.filter(Message.message_type.in_(types))
        return [(m.message_type, m.body) for m in q.order_by(Message.id).all()]
    finally:
        s.close()


def _done(session_id, weight=None):
    """Every set done as planned (or at `weight`), and the card finished the way POST /card/api/finish does."""
    from models import get_session, SetLog
    from workouts.session_ops import close_session
    s = get_session()
    try:
        for r in s.query(SetLog).filter(SetLog.session_id == session_id).all():
            r.done, r.actual_reps = True, r.planned_reps
            r.actual_weight = weight if (weight and r.exercise == "bench_press") else r.planned_weight
            r.done_at = _now()
        s.commit()
    finally:
        s.close()
    return close_session(session_id, via="card")


def _review_stub(anthropic_stub, bench=160):
    def handler(kw):
        if "SESSION FACTS" in str(kw["messages"][0]["content"]):
            return json.dumps({"bubbles": ["bench moved easy, more next time"],
                               "next": {"bench_press": {"weight": bench, "reps": 5, "why": "every rep easy at 150"}},
                               "note": ""})
        if "SESSION PLAN" in str(kw["messages"][0]["content"]):
            return json.dumps({"bubbles": ["a plan text from code"]})
        return "ok"
    anthropic_stub.reply_with(handler)


# ── 1. any card the coach sends goes out by itself ───────────────────────────────────────────────────────────────

def test_a_later_card_goes_out_with_no_plan_text_link_or_reminder(db, words_on, sidecar_ok, card_ok, sync_threads,
                                                                  anthropic_stub):
    from workouts.start import start_workout_session
    _review_stub(anthropic_stub)
    u = _person(db)
    first = start_workout_session(u.id, "push")
    _done(first["session_id"])
    sidecar_ok.clear()
    r = start_workout_session(u.id, "pull")
    assert r["surface"] == "card" and r["alone"] is True and r["first_card"] is False
    assert sidecar_ok == []                          # no plan text, no demo link, no add-on line, no tour offer
    assert len(card_ok) == 2
    assert r["plan_text"] is False
    assert not any(m[0] == "workout_intro" for m in _messages(u.id))


def test_the_coach_is_told_the_card_went_alone_and_what_is_on_it_and_not_to_stay_silent(db, words_on, sidecar_ok,
                                                                                         card_ok, sync_threads,
                                                                                         anthropic_stub):
    from agent_tools import handle_start_workout_session
    from workouts.start import start_workout_session
    _review_stub(anthropic_stub)
    u = _person(db)
    first = start_workout_session(u.id, "push")
    _done(first["session_id"], weight=150)
    out = handle_start_workout_session(u.id, {"template_key": "push"})
    assert out.startswith("ok:")
    assert "[silent]" not in out
    assert "your reply is the only words" in out
    assert "The card shows: bench press 160×5" in out
    assert "Moved since last time" in out and "bench press 160×5: every rep easy at 150" in out


def test_a_one_off_list_says_what_the_card_shows(db, words_on, sidecar_ok, card_ok, sync_threads, anthropic_stub):
    from agent_tools import handle_start_workout_session
    from workouts.start import start_workout_session
    _review_stub(anthropic_stub)
    u = _person(db)
    _done(start_workout_session(u.id, "push")["session_id"])
    out = handle_start_workout_session(u.id, {"template_key": "pull", "exercises": [
        {"name": "lat pulldown", "sets": 3, "reps": 10, "weight": 100},
        {"name": "seated cable row", "sets": 3, "reps": 10, "weight": 90}]})
    assert out.startswith("ok:") and "[silent]" not in out
    assert "The card shows: lat pulldown 100×10, seated cable row " in out


def test_a_blank_card_is_the_coachs_to_explain(db, words_on, sidecar_ok, card_ok, sync_threads, anthropic_stub):
    from agent_tools import handle_start_workout_session
    from workouts.start import start_workout_session
    _review_stub(anthropic_stub)
    u = _person(db)
    _done(start_workout_session(u.id, "push")["session_id"])
    sidecar_ok.clear()
    out = handle_start_workout_session(u.id, {"template_key": "pull", "exercises": []})
    assert out.startswith("ok: a BLANK") and "[silent]" not in out and "only words" in out
    assert sidecar_ok == []                          # no "Here's a blank card" from code


def test_a_send_with_no_reply_around_it_keeps_its_line(db, words_on, sidecar_ok, card_ok, sync_threads,
                                                       anthropic_stub):
    from workouts.start import start_workout_session
    _review_stub(anthropic_stub)
    u = _person(db)
    _done(start_workout_session(u.id, "push")["session_id"])
    sidecar_ok.clear()
    r = start_workout_session(u.id, "pull", by_code=True)
    assert r["alone"] is False and sidecar_ok      # the setup sweep's card is not left without words


# ── 3. a finished card texts nothing ─────────────────────────────────────────────────────────────────────────────

def test_finishing_a_card_texts_nothing_and_the_review_still_moves_the_next_card(db, words_on, sidecar_ok, card_ok,
                                                                               sync_threads, anthropic_stub):
    from models import User, get_session, SetLog
    from workouts.start import start_workout_session
    _review_stub(anthropic_stub)
    u = _person(db)
    sid = start_workout_session(u.id, "push")["session_id"]
    sidecar_ok.clear()
    _done(sid, weight=150)
    assert sidecar_ok == []                          # no summary, no review bubbles, no first-workout line
    assert _messages(u.id, "workout_summary", "workout_review", "workout_first") == []
    db.expire_all()
    assert db.get(User, u.id).training_decisions["bench_press"]["weight"] == 160.0
    nxt = start_workout_session(u.id, "push")["session_id"]
    s = get_session()
    try:
        pw = s.query(SetLog.planned_weight).filter(SetLog.session_id == nxt, SetLog.exercise == "bench_press").first()[0]
    finally:
        s.close()
    assert pw == 160.0


def test_the_finished_session_stays_in_the_coachs_context_for_the_day(db, words_on, sidecar_ok, card_ok,
                                                                     sync_threads, anthropic_stub):
    from models import User
    from workouts.session_ops import recent_close_brief
    from workouts.start import start_workout_session
    _review_stub(anthropic_stub)
    u = _person(db)
    sid = start_workout_session(u.id, "push")["session_id"]
    _done(sid, weight=150)
    db.expire_all()
    row = db.get(User, u.id)
    later = _now() + timedelta(hours=3)                 # past the 45 minutes the block used to last
    brief = recent_close_brief(row, now=later)
    assert brief and "(finished)" in brief and f"session #{sid}" in brief
    assert "bench press" in brief.lower()
    assert "Nothing was texted to them about it" in brief
    assert "bench press 160×5 (every rep easy at 150)" in brief
    assert recent_close_brief(row, now=_now() + timedelta(hours=9)) is None


def test_a_card_set_aside_keeps_the_short_window(db, words_on, sidecar_ok, card_ok, sync_threads, anthropic_stub):
    from models import get_session, WorkoutSession, User
    from workouts.session_ops import recent_close_brief
    from workouts.start import start_workout_session
    u = _person(db)
    sid = start_workout_session(u.id, "push")["session_id"]
    s = get_session()
    try:
        ws = s.get(WorkoutSession, sid)
        ws.status, ws.closed_via, ws.finished_at = "abandoned", "replaced", _now()
        s.commit()
    finally:
        s.close()
    row = db.get(User, u.id)
    assert recent_close_brief(row, now=_now() + timedelta(minutes=10))
    assert recent_close_brief(row, now=_now() + timedelta(hours=2)) is None


# ── 4. the switch off ────────────────────────────────────────────────────────────────────────────────────────────

def test_with_the_switch_off_the_texts_are_as_before(db, words_on, monkeypatch, sidecar_ok, card_ok, sync_threads,
                                                    anthropic_stub):
    from workouts.start import start_workout_session
    monkeypatch.setattr(config, "CARD_WORDS_FROM_COACH_ENABLED", False)
    _review_stub(anthropic_stub)
    u = _person(db)
    sid = start_workout_session(u.id, "push")["session_id"]       # the first card still goes alone (its own switch)
    _done(sid, weight=150)
    assert any("lb total" in b for b in sidecar_ok)               # the summary
    assert "bench moved easy, more next time" in sidecar_ok       # the review
    sidecar_ok.clear()
    r = start_workout_session(u.id, "pull")
    assert r["alone"] is False and "a plan text from code" in sidecar_ok


# ── 5. the hold timer is on unless turned off ────────────────────────────────────────────────────────────────────

def test_the_hold_timer_is_on_by_default_and_the_coach_can_turn_it_off(db, monkeypatch):
    import card_layout
    for f in ("CARD_ROW_KINDS_ENABLED", "CARD_COACH_LAYOUT_ENABLED", "CARD_INTERVALS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    u = make_user(db, onboarding_step=3)
    assert card_layout.timer(u) is True                           # nothing set: on
    assert card_layout.handle_set_card_layout(u.id, {"their_words": "no timer pls", "timer": False}).startswith("ok:")
    db.expire_all()
    assert card_layout.timer(db.get(type(u), u.id)) is False
    assert card_layout.handle_set_card_layout(u.id, {"their_words": "timer back", "timer": True}).startswith("ok:")
    db.expire_all()
    assert card_layout.timer(db.get(type(u), u.id)) is True
    monkeypatch.setattr(config, "CARD_INTERVALS_ENABLED", False)
    assert card_layout.timer(db.get(type(u), u.id)) is False      # no intervals build, no clock


# ── 6. the card builds are on for everyone ───────────────────────────────────────────────────────────────────────

def test_the_card_switches_and_the_coachs_words_default_on():
    import os
    import subprocess
    import sys
    names = ["CARD_ROW_KINDS_ENABLED", "CARD_COACH_LAYOUT_ENABLED", "CARD_INTERVALS_ENABLED", "CARD_WARMUPS_ENABLED",
             "CARD_UNITS_ENABLED", "CARD_WORDS_FROM_COACH_ENABLED"]
    env = {k: v for k, v in os.environ.items() if k not in names}
    code = "import json, config; print(json.dumps({n: getattr(config, n) for n in %r}))" % names
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60,
                         cwd=os.path.dirname(os.path.abspath(config.__file__)))
    assert out.returncode == 0, out.stderr[-400:]
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert all(got.values()), got


# ── a distance typed in miles reads in miles (founder, 2026-12-28: "i cant add 1 mile") ────────────────────────────

def test_a_distance_typed_in_miles_or_kilometres_reads_that_way():
    from workouts.kinds import distance, text
    assert distance(1609.344) == "1 mi" and distance(2092.1472) == "1.3 mi" and distance(4988.9664) == "3.1 mi"
    assert distance(400) == "400 m" and distance(2300) == "2300 m" and distance(5000) == "5 km"
    assert distance(2300, "kg") == "2.3 km" and distance(800, "kg") == "800 m"
    assert distance(2000.5) == "2000.5 m"                                  # not a mile, typed or otherwise
    assert text("dist", seconds=600, distance_m=2092.1472) == "1.3 mi in 10:00"
