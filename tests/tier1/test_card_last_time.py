"""What they did last time, under each exercise on the card (CARD_ROW_KINDS_ENABLED).

The card showed today's plan and nothing of the last session, so a person had to remember what they lifted or scroll
their texts for it. For someone row kinds are on for, each exercise in the card state now carries `last`: one line,
written by code from their own logged sets, of what they did the last time that exercise was on a card of theirs.

What "done" means here:
  - `last` is the newest earlier session's done sets of that exercise, as the card writes a set
  - sets that are all the same fold ('10 s ×6'); a lift done at one weight names the weight once ('185 × 5, 5, 4')
  - an exercise they have never done has no `last`; neither does one whose last time cannot be held against today's
    rows (a hang on another edge, an interval of another distance, another kind of row)
  - a deleted session is not "last time", and sets they did not tick are not what they did
  - with the build off the state is what it was, key for key
"""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import config
from tests.factories import make_user
from tests.tier1.test_card_kinds import HANG_DAY, LIFTER, _auth, _ex, _now, _session, _state, _tap, kinds_on  # noqa: F401


def _row(kind=None, *, w=None, r=None, s=None, m=None, done=True, detail=None):
    return SimpleNamespace(kind=kind, done=done, detail=detail, actual_weight=w, actual_reps=r, actual_seconds=s,
                           actual_distance_m=m, planned_weight=w, planned_reps=r, planned_seconds=s, planned_distance_m=m)


def _person(db, **more):
    return make_user(db, name="Noor", onboarding_step=3, experience="none", equipment="bodyweight", goal="strength",
                     preferred_channel="imessage", **more)


def _do(client, tok, ex, *numbers):
    """Tick the exercise's sets in order, each with the numbers given (a dict), or as planned (None)."""
    for st, body in zip(ex["sets"], numbers):
        _tap(client, tok, st["id"], done=True, **(body or {}))


# ─── the line, as code writes it ─────────────────────────────────────────────

def test_one_line_says_a_whole_earlier_session_of_an_exercise():
    from workouts.kinds import last_text
    assert last_text([_row(w=185, r=5), _row(w=185, r=5), _row(w=185, r=4)]) == "185 × 5, 5, 4"     # one weight, said once
    assert last_text([_row(w=185, r=5), _row(w=185, r=5), _row(w=185, r=5)]) == "185 × 5, 5, 5"
    assert last_text([_row(w=185, r=5), _row(w=195, r=3)]) == "185 × 5, 195 × 3"                      # two weights: each set
    assert last_text([_row("load", w=62.5, r=8)]) == "62.5 × 8"
    assert last_text([_row("added", w=35, r=5), _row("added", w=35, r=4)]) == "+35 × 5, 4"
    assert last_text([_row("hold", s=10)] * 6) == "10 s ×6"                                           # all the same: folded
    assert last_text([_row("hold", s=10), _row("hold", s=10), _row("hold", s=8)]) == "10 s, 10 s, 8 s"
    assert last_text([_row("reps", r=12)] * 3) == "12 ×3"
    assert last_text([_row("reps", r=12), _row("reps", r=10)]) == "12, 10"
    assert last_text([_row("dist", s=92, m=400), _row("dist", s=95, m=400)]) == "400 m in 1:32, 400 m in 1:35"
    # what they did, not what was planned: a set left unticked is not in the line, and nothing done is no line
    assert last_text([_row(w=185, r=5), _row(w=185, r=5, done=False)]) == "185 × 5"
    assert last_text([_row(w=185, r=5, done=False)]) == "" and last_text([]) == ""


# ─── on the card ─────────────────────────────────────────────────────────────

def test_the_card_says_what_they_did_last_time_under_each_exercise(db, client, kinds_on):
    noor = _person(db)
    ws, tok = _session(noor, when=_now() - timedelta(days=3))
    st = _state(client, tok)
    assert all("last" not in e for e in st["exercises"]), "a first card has no last time"
    _do(client, tok, _ex(st, "dead_hang"), None, None, {"actual_seconds": 8})        # three of the six hangs, the third cut short
    _do(client, tok, _ex(st, "weighted_pull_up"), None, {"actual_weight": 35, "actual_reps": 4})
    client.post("/card/api/finish", headers=_auth(tok), json={})

    ws2, tok2 = _session(noor)
    st = _state(client, tok2)
    assert _ex(st, "dead_hang")["last"] == "10 s, 10 s, 8 s"
    assert _ex(st, "weighted_pull_up")["last"] == "+35 × 5, 4"
    assert "last" not in _ex(st, "lock_off") and "last" not in _ex(st, "hanging_knee_raise"), "nothing ticked, nothing to say"
    # today's own sets are not "last time": ticking one changes nothing in the line
    out = _tap(client, tok2, _ex(st, "dead_hang")["sets"][0]["id"], done=True, actual_seconds=12)
    assert _ex(out, "dead_hang")["last"] == "10 s, 10 s, 8 s"


def test_last_time_is_the_newest_earlier_session_and_never_a_deleted_one(db, client, kinds_on):
    from models import WorkoutSession
    noor = _person(db)
    for days, secs in ((9, 7), (5, 9), (2, 11)):
        ws, tok = _session(noor, when=_now() - timedelta(days=days))
        _do(client, tok, _ex(_state(client, tok), "dead_hang"), {"actual_seconds": secs}, {"actual_seconds": secs})
        client.post("/card/api/finish", headers=_auth(tok), json={})
    newest = ws.id
    ws4, tok4 = _session(noor)
    assert _ex(_state(client, tok4), "dead_hang")["last"] == "11 s ×2"
    db.get(WorkoutSession, newest).status = "deleted"
    db.commit()
    assert _ex(_state(client, tok4), "dead_hang")["last"] == "9 s ×2"


def test_a_last_time_that_cannot_be_held_against_todays_rows_is_left_out(db, client, kinds_on):
    noor = _person(db)
    bar = [dict(HANG_DAY[1], detail="bar"), {"name": "frog pump", "kind": "reps", "reps": 12, "sets": 2}]
    ws, tok = _session(noor, rows=bar, when=_now() - timedelta(days=2))
    st = _state(client, tok)
    push = "frog_pump"                                   # not a library lift: it keeps its slug whatever its kind
    _do(client, tok, _ex(st, "dead_hang"), None, None)
    _do(client, tok, _ex(st, push), None, None)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    # today the hang is on a 20 mm edge, and the frog pump carries weight: neither is what was done last time
    today = [HANG_DAY[1], {"name": "frog pump", "kind": "added", "weight": 10, "reps": 8, "sets": 2}]
    ws2, tok2 = _session(noor, rows=today)
    st = _state(client, tok2)
    assert [e["slug"] for e in st["exercises"]] == ["dead_hang", push]
    assert "last" not in _ex(st, "dead_hang"), "40 s on a bar says nothing about a 20 mm edge"
    assert "last" not in _ex(st, push), "another kind of row"
    # and the same rows as last time do carry it: the check above is not passing for want of a session
    ws3, tok3 = _session(noor, rows=bar)
    st = _state(client, tok3)
    assert (_ex(st, "dead_hang")["last"], _ex(st, push)["last"]) == ("10 s ×2", "12 ×2")


def test_a_lifter_it_is_on_for_reads_last_time_in_weight_and_reps(db, client, kinds_on):
    from card_page import card_token
    from workouts.plan import build_session
    u = make_user(db, **LIFTER)
    ws = build_session(u, "push", now=_now() - timedelta(days=4))
    tok = card_token(u.id, ws.id)
    bench = _ex(_state(client, tok), "bench_press")
    w = bench["sets"][0]["planned_weight"]
    _do(client, tok, bench, None, None, {"actual_weight": w, "actual_reps": 3})
    client.post("/card/api/finish", headers=_auth(tok), json={})
    ws2 = build_session(u, "push", now=_now())
    st = _state(client, card_token(u.id, ws2.id))
    r = bench["sets"][0]["planned_reps"]
    assert _ex(st, "bench_press")["last"] == f"{w:g} × {r}, {r}, 3"


def test_with_the_build_off_no_exercise_carries_last(db, client):
    assert config.CARD_ROW_KINDS_ENABLED is False
    from card_page import card_token
    from workouts.plan import build_session
    u = make_user(db, **LIFTER)
    ws = build_session(u, "push", now=_now() - timedelta(days=4))
    tok = card_token(u.id, ws.id)
    _do(client, tok, _ex(_state(client, tok), "bench_press"), None, None)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    ws2 = build_session(u, "push", now=_now())
    st = _state(client, card_token(u.id, ws2.id))
    assert all(set(e) == {"slug", "label", "sets", "bodyweight"} for e in st["exercises"])
