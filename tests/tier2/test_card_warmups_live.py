"""
Tier-2 (live): the coach plans warm-up sets on a card (CARD_WARMUPS_ENABLED, with CARD_COACH_LAYOUT_ENABLED).

A made-up lifter, texts run the way production runs a turn (tests/tier2/test_flexible_card_live._turn):

  - asks for a push day with warm-ups on the bench: the card that goes out has warm-up rows on the bench, lighter
    than its working sets and ahead of them
  - has an open push card and asks for warm-ups before the bench: they are put on that card, not a new one
  - asks for them to come off again: the warm-ups not done go
  - starts an ordinary push day and says nothing about warm-ups: printed only (whether the coach adds any is its call)

What the coach passed for `warmup` is printed for every run (-s), with what was stored.

Simulated people. Not evidence of how a real person would respond.
Live runs are answered by OpenAI from the credits key (the founder's rule, 2026-12-28), one file at a time:
  export OPENAI_API_KEY="$(cat ~/.cache/cued/.openai_key)" CUED_LIVE_PROVIDER=openai AGENT_LOOP_EFFORT=medium \\
         OPENAI_MAX_RETRIES=12 CUED_OPENAI_TALLY=<a file>
  python -m pytest tests/tier2/test_card_warmups_live.py --run-tier2 -q -p no:cacheprovider -s
then read the tally: a line with "t": "fallback" is a turn Claude wrote, and that case is run again, not counted.
"""
from __future__ import annotations

import json

import pytest

from tests.tier2.test_flexible_card_live import LIFTER, _calls, _rows, _show, _turn, live  # noqa: F401

pytestmark = pytest.mark.tier2


@pytest.fixture
def warm(live, monkeypatch):  # noqa: F811
    import config
    monkeypatch.setattr(config, "CARD_WARMUPS_ENABLED", True)
    return live


def _lifter(db):
    from tests.factories import TEMPLATE_ANCHORS, make_user
    return make_user(db, **LIFTER, lift_anchors=TEMPLATE_ANCHORS)


def _stored(tag, db, warm, user):  # noqa: F811
    for name in ("start_workout_session", "edit_card_exercise", "add_card_exercise"):
        for given, out in _calls(warm, name):
            rows = given.get("exercises")
            said = ([(r.get("name"), r.get("warmup")) for r in rows if isinstance(r, dict)] if isinstance(rows, list)
                    else {k: given.get(k) for k in ("exercise", "name", "warmup")})
            print(f"[{tag}] {name} warmup said={json.dumps(said, ensure_ascii=False)} -> {out[:90]!r}")
    ws, rows = _rows(db, user.id)
    lines: dict = {}
    for r in sorted(rows, key=lambda r: (r.exercise, not r.warmup, r.id)):
        lines.setdefault(r.exercise, []).append(("W " if r.warmup else "") + f"{(r.planned_weight or 0):g}x{r.planned_reps}")
    print(f"[{tag}] stored session={getattr(ws, 'id', None)} rows={json.dumps(lines, ensure_ascii=False)}")
    return ws, rows


def _bench(rows):
    bench = [r for r in rows if "bench" in r.exercise]
    return [r for r in bench if r.warmup], [r for r in bench if not r.warmup]


@pytest.mark.parametrize("run", [1, 2])
def test_a_push_day_asked_with_warm_ups_has_them_on_the_bench(db, warm, run):
    u = _lifter(db)
    reply = _turn(db, u.id, "at the gym, starting push. put a couple warm up sets on my bench too")
    _show(f"ASKED run {run}", warm, reply)
    ws, rows = _stored(f"ASKED run {run}", db, warm, u)
    assert ws is not None, f"no card: {warm['seen']}"
    w, work = _bench(rows)
    assert work, f"no bench on the card: {[r.exercise for r in rows]}"
    assert w, "no warm-up on the bench"
    assert max(r.planned_weight or 0 for r in w) < min(r.planned_weight or 0 for r in work)


@pytest.mark.parametrize("run", [1, 2])
def test_warm_ups_go_on_an_open_card_and_come_off_again(db, warm, run):
    u = _lifter(db)
    _turn(db, u.id, "at the gym, starting push")
    ws0, rows0 = _stored(f"OPEN run {run} (before)", db, warm, u)
    assert ws0 is not None and _bench(rows0)[1], f"no push card with a bench to start from: {warm['seen']}"
    warm["seen"].clear()
    reply = _turn(db, u.id, "can you add warm up sets before my bench on the card")
    _show(f"OPEN run {run}", warm, reply)
    ws, rows = _stored(f"OPEN run {run}", db, warm, u)
    assert ws.id == ws0.id, "a new card went out instead of the open one changing"
    assert _bench(rows)[0], "no warm-ups on the bench"
    warm["seen"].clear()
    reply = _turn(db, u.id, "actually nvm, take the warm ups off")
    _show(f"OFF run {run}", warm, reply)
    ws, rows = _stored(f"OFF run {run}", db, warm, u)
    assert ws.id == ws0.id and not _bench(rows)[0], "the warm-ups are still on the card"


def test_an_ordinary_push_day_printed_only(db, warm):
    u = _lifter(db)
    reply = _turn(db, u.id, "at the gym, starting push")
    _show("ORDINARY", warm, reply)
    ws, rows = _stored("ORDINARY", db, warm, u)
    assert ws is not None, f"no card: {warm['seen']}"
