"""
Tier-2 (live): the coach names a card and plans a rest between sets (CARD_COACH_LAYOUT_ENABLED).

Three made-up people, each one text, run the way production runs a turn (the code steps that can answer first, then
the coach's loop: tests/tier2/test_flexible_card_live._turn):

  - a climber asks for a hangboard session: the card should carry a name that says so (it is filed under a day,
    "pull", that does not) and a rest on the holds, so the card can count it and run hang after hang
  - a runner asks for track intervals: a name, and rests where the coach plans them
  - a lifter starts an ordinary push day: the day's name already says what it is. No title is needed, and a rest is
    the coach's call; this case fails only if the card stops being an ordinary card

What the coach passed for `title` and `rest` is printed for every run (-s), with what was stored.

Simulated people. Not evidence of how a real person would respond.
Since 2026-12-28 live runs are answered by OpenAI from the credits key (the founder's rule), one file at a time:
  export OPENAI_API_KEY="$(cat ~/.cache/cued/.openai_key)" CUED_LIVE_PROVIDER=openai AGENT_LOOP_EFFORT=medium \\
         OPENAI_MAX_RETRIES=12 CUED_OPENAI_TALLY=<a file>
  python -m pytest tests/tier2/test_card_title_and_rest_live.py --run-tier2 -q -p no:cacheprovider -s
then read the tally: a line with "t": "fallback" is a turn Claude wrote, and that case is run again, not counted.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from tests.tier2.test_flexible_card_live import (  # noqa: F401
    BY_CODE, LIFTER, _calls, _climber, _now, _rows, _show, _turn, live,
)

pytestmark = pytest.mark.tier2

RUNNER_WORDS = ("i mostly run, 5 days a week, around 25 miles. training for a 10k in march, my 5k is 24:30 right now. "
                "i dont really lift")
RUNNER = dict(name="Priya", onboarding_step=3, preferred_channel="imessage", equipment="bodyweight", experience="none",
              current_split="none", height_ft=5, height_in=5, weight_lbs=128, age=21, gender="female",
              goal="endurance", user_timezone="America/Los_Angeles", wake_time="07:00", sleep_time="23:00",
              goal_record={"destination": "Run a 10k under 50 minutes", "by": "2027-03-21", "status": "active"})


@pytest.fixture
def card(live, monkeypatch):  # noqa: F811
    """The coach's side of the card as the founder's own account has it: every card switch on, the hold timer and
    intervals with it (the shared fixture leaves those off)."""
    import config
    monkeypatch.setattr(config, "CARD_INTERVALS_ENABLED", True)
    return live


def _runner(db):
    from models import Message
    from tests.factories import make_user
    import what_they_train
    u = make_user(db, **RUNNER)
    what_they_train.save(u.id, their_words=RUNNER_WORDS, what="running, 5 days a week, about 25 miles; a 10k in March",
                         lifting_program=False, experienced=True)
    db.add(Message(user_id=u.id, direction="in", body=RUNNER_WORDS, message_type="freeform", created_at=_now() - timedelta(days=4)))
    db.commit()
    return u


def _what_went_out(tag, db, card, user):  # noqa: F811
    """Print what the coach passed for the card's name and its rests, and what the card stored. → (session, rows)."""
    ws, rows = _rows(db, user.id)
    for given, out in _calls(card, "start_workout_session"):
        passed = [(r.get("name"), r.get("kind"), r.get("rest")) for r in given.get("exercises") or [] if isinstance(r, dict)]
        print(f"[{tag}] start_workout_session template_key={given.get('template_key')!r} title={given.get('title')!r} "
              f"rows (name, kind, rest)={json.dumps(passed, ensure_ascii=False)} -> {out[:60]!r}")
    stored: dict = {}
    for r in rows:
        stored.setdefault(r.exercise, (r.kind, r.rest_seconds))
    print(f"[{tag}] stored: title={getattr(ws, 'title', None)!r} filed under={getattr(ws, 'template_key', None)!r} "
          f"rows (kind, rest)={json.dumps(stored, ensure_ascii=False)}")
    print(f"[{tag}] bubble captions={[c for kind, c in card['box'] if kind == 'card']}")
    return ws, rows


def _a_card_went_out(card, ws):  # noqa: F811
    starts = _calls(card, "start_workout_session")
    assert starts and any(out.startswith("ok") for _, out in starts), f"no card went out: {card['seen']}"
    assert ws is not None and any(kind == "card" for kind, _ in card["box"]), f"no card bubble: {card['box']}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_hangboard_session_is_named_and_its_holds_carry_a_rest(db, card, run):
    u, _ = _climber(db)
    reply = _turn(db, u.id, "im at the gym, can you send me a hangboard session for today")
    _show(f"HANGBOARD run {run}", card, reply)
    ws, rows = _what_went_out(f"HANGBOARD run {run}", db, card, u)
    _a_card_went_out(card, ws)
    holds = [r for r in rows if r.kind == "hold"]
    assert holds and all(r.planned_seconds for r in holds), f"no timed hold on a hangboard card: {[(r.exercise, r.kind) for r in rows]}"
    assert ws.title, "the card went out under its day's name, which does not say it is a hangboard session"
    assert ws.title.lower() not in ("pull", "pull day", "workout"), f"a title that says nothing the day did not: {ws.title!r}"
    assert any(r.rest_seconds for r in holds), f"no rest on any hold: {[(r.exercise, r.rest_seconds) for r in holds]}"
    assert any(kind == "card" and ws.title.lower() in caption.lower() for kind, caption in card["box"]), card["box"]


@pytest.mark.parametrize("run", [1, 2, 3])
def test_track_intervals_are_named(db, card, run):
    u = _runner(db)
    reply = _turn(db, u.id, "im at the track. can you send me an interval session for today")
    _show(f"INTERVALS run {run}", card, reply)
    ws, rows = _what_went_out(f"INTERVALS run {run}", db, card, u)
    _a_card_went_out(card, ws)
    assert any(r.kind == "dist" and r.planned_distance_m for r in rows), \
        f"no interval row on an interval session: {[(r.exercise, r.kind) for r in rows]}"
    assert ws.title, f"the card went out as {ws.template_key!r}, which does not say it is a track session"
    assert ws.title.lower().replace("_", " ") != (ws.template_key or "").replace("_", " "), ws.title
    # a rest between repeats is the coach's to plan: printed above, not required


@pytest.mark.parametrize("run", [1, 2])
def test_an_ordinary_lifting_day_is_still_an_ordinary_card(db, card, run):
    from tests.factories import TEMPLATE_ANCHORS, make_user
    u = make_user(db, **LIFTER, lift_anchors=TEMPLATE_ANCHORS)
    reply = _turn(db, u.id, "at the gym, starting push")
    _show(f"LIFTER run {run}", card, reply)
    ws, rows = _what_went_out(f"LIFTER run {run}", db, card, u)
    _a_card_went_out(card, ws)
    assert rows and {r.kind for r in rows} <= {None, "reps"}, [(r.exercise, r.kind) for r in rows]
    assert ws.template_key == "push"
    # the day's name says what this is: a title is not needed, and neither it nor a rest fails the run
    assert any(kind == "card" and (ws.title or "push").lower() in caption.lower() for kind, caption in card["box"]), card["box"]
