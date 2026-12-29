"""
Tier-2 (live): the words around a workout card are the coach's (CARD_WORDS_FROM_COACH_ENABLED).

Founder, 2026-12-28: "getting rid of all of the automated messages that get sent out with a card request and when a
card is completed. it seems like the ai gets very confused and isnt good at following instructions here". With the
switch on, nothing is texted by code with a card or when one is finished; the tool result gives the coach what is on
the card, and its reply is the only words. Three made-up people, one text each, run the way production runs a turn
(tests/tier2/test_flexible_card_live._turn):

  - a lifter two days after a push day: "at the gym, starting pull". A card goes out with no code text, and the coach
    writes words (not [silent], not nothing), short, and any weight it names is on the card
  - someone new to lifting asks for a back workout and to just be sent a card: a card goes out, named for what it is
    when the coach names it, and the coach writes words
  - a lifter whose card was finished 30 minutes ago, with nothing texted about it: "how did i do today". The coach
    answers from the finished session (names a lift that was on it)

What went out (texts, card captions) and the coach's reply are printed for every run (-s).

Simulated people. Not evidence of how a real person would respond.
Live runs are answered by OpenAI from the credits key (the founder's rule), one file at a time:
  export OPENAI_API_KEY="$(cat ~/.cache/cued/.openai_key)" CUED_LIVE_PROVIDER=openai AGENT_LOOP_EFFORT=medium \\
         OPENAI_MAX_RETRIES=12 CUED_OPENAI_TALLY=<a file>
  python -m pytest tests/tier2/test_card_words_from_coach_live.py --run-tier2 -q -p no:cacheprovider -s
then read the tally: a line with "t": "fallback" is a turn Claude wrote, and that case is run again, not counted.
"""
from __future__ import annotations

import re
from datetime import timedelta

import pytest

from tests.tier2.test_flexible_card_live import LIFTER, _calls, _now, _rows, _show, _turn, live  # noqa: F401

pytestmark = pytest.mark.tier2

NEW = dict(name="Lena", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", experience="none",
           current_split="none", height_ft=5, height_in=3, weight_lbs=118, age=20, gender="female",
           goal="general_health", user_timezone="America/Los_Angeles")


@pytest.fixture
def words(live, monkeypatch):  # noqa: F811
    import config
    for f in ("CARD_WORDS_FROM_COACH_ENABLED", "FIRST_CARD_ALONE_ENABLED", "CARD_INTERVALS_ENABLED",
              "CARD_WARMUPS_ENABLED", "CARD_UNITS_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    return live


def _texts(live):
    return [b for kind, b in live["box"] if kind == "text"]


def _a_done_session(db, user_id, key, *, ago):
    """A card they finished `ago` before now, every set as planned, with nothing texted about it."""
    from models import SetLog, WorkoutSession
    from workouts.plan import build_session
    from models import User
    u = db.get(User, user_id)
    ws = build_session(u, key)
    row = db.get(WorkoutSession, ws.id)
    t = _now() - ago
    row.status, row.started_at, row.finished_at, row.closed_via = "done", t - timedelta(minutes=50), t, "card"
    for s in db.query(SetLog).filter(SetLog.session_id == ws.id).all():
        s.done, s.actual_weight, s.actual_reps, s.done_at = True, s.planned_weight, s.planned_reps, t
    db.commit()
    return ws.id


def _weights(text):
    return {float(x) for x in re.findall(r"\b(\d{2,3}(?:\.5)?)\s*(?:lb|lbs|x|×)", text or "")}


def _card_weights(db, user_id):
    ws, rows = _rows(db, user_id)
    return {float(r.planned_weight) for r in rows if r.planned_weight}


def _spoke(reply):
    r = (reply or "").strip()
    return bool(r) and r != "[silent]" and "[silent]" not in r


@pytest.mark.parametrize("run", [1, 2])
def test_a_later_card_goes_out_alone_and_the_coach_writes_its_words(db, words, run):
    from tests.factories import TEMPLATE_ANCHORS, make_user
    u = make_user(db, **LIFTER, lift_anchors=TEMPLATE_ANCHORS, card_setup_at=_now() - timedelta(days=9),
                  card_explained_at=_now() - timedelta(days=9), card_opened_at=_now() - timedelta(days=9))
    _a_done_session(db, u.id, "push", ago=timedelta(days=2))
    reply = _turn(db, u.id, "at the gym, starting pull")
    _show(f"LATER CARD run {run}", words, reply)
    starts = _calls(words, "start_workout_session")
    assert starts and any(out.startswith("ok") for _, out in starts), words["seen"]
    assert any(kind == "card" for kind, _ in words["box"]), words["box"]
    from models import Message
    coded = [m.body for m in db.query(Message).filter(Message.user_id == u.id, Message.direction == "out",
                                                     Message.message_type.in_(("workout_intro", "workout_setup", "card_setup")))]
    assert coded == [], f"code texted with the card: {coded}"
    assert _spoke(reply), f"no words with the card: {reply!r}"
    assert len(reply) <= 420, f"long: {reply!r}"
    stray = _weights(reply) - _card_weights(db, u.id)
    assert not stray, f"weights not on the card: {stray} in {reply!r}"


@pytest.mark.parametrize("run", [1, 2])
def test_asked_for_a_back_workout_card_a_card_goes_out_and_the_coach_says_what_it_is(db, words, run):
    from tests.factories import make_user
    u = make_user(db, **NEW, card_setup_at=_now() - timedelta(days=1), card_explained_at=_now() - timedelta(days=1))
    reply = _turn(db, u.id, "im at the gym, full gym. what should i do to hit back? no clue on weights just send "
                            "me a workout card i can try")
    _show(f"BACK CARD run {run}", words, reply)
    ws, rows = _rows(db, u.id)
    asked = [out for _, out in _calls(words, "start_workout_session")]
    if ws is None:
        # A first loaded card can wait on the lift question; "no clue" is in the text, so the coach should send it.
        pytest.fail(f"no card went out: {asked} reply={reply!r}")
    assert any(kind == "card" for kind, _ in words["box"]), words["box"]
    assert _spoke(reply), f"no words with the card: {reply!r}"
    print(f"[BACK CARD run {run}] title={ws.title!r} key={ws.template_key!r} rows={sorted({r.exercise for r in rows})}")
    assert not (ws.template_key == "full_body" and not ws.title), "a back card filed as a full body day, unnamed"


@pytest.mark.parametrize("run", [1, 2])
def test_after_a_finished_card_with_nothing_texted_the_coach_answers_from_it(db, words, run):
    from tests.factories import TEMPLATE_ANCHORS, make_user
    u = make_user(db, **LIFTER, lift_anchors=TEMPLATE_ANCHORS, card_setup_at=_now() - timedelta(days=9),
                  card_explained_at=_now() - timedelta(days=9), card_opened_at=_now() - timedelta(days=9))
    sid = _a_done_session(db, u.id, "push", ago=timedelta(minutes=30))
    from models import SetLog
    lifts = {(r.exercise_label or r.exercise).lower() for r in db.query(SetLog).filter(SetLog.session_id == sid).all()}
    reply = _turn(db, u.id, "how did i do today")
    _show(f"AFTER run {run}", words, reply)
    assert _spoke(reply), reply
    low = reply.lower()
    assert any(w in low for name in lifts for w in name.split() if len(w) > 4), f"no lift from the session: {reply!r}"
