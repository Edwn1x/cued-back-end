"""Warm-up sets (CARD_WARMUPS_ENABLED).

Founder, 2026-12-28, on warm-up tags: "can we actually add these". Strong tags a set as a warm-up and leaves it out of
its charts and metrics; StrongLifts builds a ramp of them (the empty bar first) and counts none of it toward volume,
history or the next session's weights.

What "done" means here:
  - a set can be marked a warm-up from the card, and unmarked; the card can add a ramp of them to a lift
  - warm-ups come first in their exercise, are ticked like any set, and carry `warmup: true` in the state
  - they never earn a PR and are never the number a PR is measured against
  - they are not in the total, the set count, the summary, "last time", or what the next card plans
  - the coach reads them as warm-ups, and with the coach's switch on it can plan them (`warmup` on a row)
  - with the build off nothing changes: no key, no route, no tool field, and a `warmup` sent anyway is not read
"""
from __future__ import annotations

from datetime import timedelta

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_card_coach_tools import _rows, _tool, card_tools, coach_on, quiet  # noqa: F401
from tests.tier1.test_card_kinds import _auth, _ex, _now, _state, _tap, kinds_on  # noqa: F401

BENCH = [{"name": "bench press", "sets": 3, "reps": 5, "weight": 185}]


@pytest.fixture
def warm_on(monkeypatch, kinds_on):  # noqa: F811
    monkeypatch.setattr(config, "CARD_WARMUPS_ENABLED", True)


def _person(db):
    return make_user(db, name="Imani", onboarding_step=3, experience="intermediate", equipment="full_gym",
                     goal="strength", preferred_channel="imessage", gender="female", weight_lbs=150)


def _card(user, rows=BENCH, when=None):
    """A card with its rows planned at the weight each row names. (With no history the planner would pick its own
    first weight from their size; these tests are about what is built around a weight, so they pin it.)"""
    from card_page import card_token
    from models import SetLog, get_session
    from workouts.plan import build_session
    from workouts.start import one_off_templates
    ws = build_session(user, "push", now=when or _now(), exercises=one_off_templates(rows, user))
    s = get_session()
    try:
        for row in s.query(SetLog).filter(SetLog.session_id == ws.id).all():
            row.planned_weight = float(next(r["weight"] for r in rows if r["name"].replace(" ", "_") == row.exercise))
        s.commit()
    finally:
        s.close()
    return ws, card_token(user.id, ws.id)


def _add_warmups(client, tok, slug="bench_press", **body):
    return client.post(f"/card/api/exercise/{slug}/warmups", headers=_auth(tok), json=body)


def _shape(state):
    """[(weight, reps, warm-up?)] of the bench's rows as the card lists them."""
    return [(s["planned_weight"], s["planned_reps"], bool(s.get("warmup"))) for s in _ex(state, "bench_press")["sets"]]


# ─── the ramp, as code writes it ─────────────────────────────────────────────

def test_the_ramp_starts_light_and_climbs_to_most_of_the_working_weight():
    from workouts.warmups import ramp
    assert ramp("bench_press", 225, 5) == [(45.0, 8), (120.0, 5), (190.0, 3)]          # the empty bar first
    assert ramp("squat", 315, 5) == [(45.0, 8), (120.0, 5), (195.0, 3), (270.0, 2)]     # heavier: one more step
    assert ramp("bench_press", 135, 5) == [(45.0, 8), (115.0, 5)]
    assert ramp("deadlift", 405, 3)[0] == (135.0, 8), "a deadlift starts with plates on, not from the empty bar"
    assert ramp("incline_db_press", 60, 10) == [(25.0, 10), (50.0, 5)]                  # dumbbells: no bar
    assert ramp("bench_press", 185, 5, 1) == [(110.0, 8)]                               # the number asked for
    assert ramp("bench_press", 45, 5) == [] and ramp("bench_press", 0, 10) == []        # nothing lighter to start at
    for slug, w, r in (("bench_press", 225, 5), ("lat_pulldown", 120, 12), ("deadlift", 405, 3)):
        steps = ramp(slug, w, r)
        assert all(lb < w for lb, _ in steps) and [lb for lb, _ in steps] == sorted({lb for lb, _ in steps})
        assert all(rr <= max(r, 10) for _, rr in steps)


# ─── on the card ─────────────────────────────────────────────────────────────

def test_the_card_adds_a_ramp_in_front_of_the_working_sets(db, client, warm_on):
    ws, tok = _card(_person(db))
    st = _state(client, tok)
    assert st["warmups"] is True
    assert _shape(st) == [(185.0, 5, False)] * 3
    r = _add_warmups(client, tok)
    assert r.status_code == 200, r.get_data(as_text=True)
    st = r.get_json()
    assert _shape(st) == [(45.0, 8, True), (100.0, 5, True), (155.0, 3, True)] + [(185.0, 5, False)] * 3
    assert st["set_count"] == 3, "the count at the top is the working sets"
    assert [s["index"] for s in _ex(st, "bench_press")["sets"]] == [-3, -2, -1, 0, 1, 2]
    # asked again: the ramp is redone, not doubled; with 0, the warm-ups not yet ticked go
    assert _shape(_add_warmups(client, tok, sets=1).get_json())[:2] == [(110.0, 8, True), (185.0, 5, False)]
    assert _shape(_add_warmups(client, tok, sets=0).get_json()) == [(185.0, 5, False)] * 3


def test_a_set_can_be_marked_a_warm_up_and_unmarked(db, client, warm_on):
    ws, tok = _card(_person(db))
    sid = _ex(_state(client, tok), "bench_press")["sets"][0]["id"]
    st = _tap(client, tok, sid, warmup=True, actual_weight=95)
    assert _ex(st, "bench_press")["sets"][0]["warmup"] is True and st["set_count"] == 2
    st = _tap(client, tok, sid, warmup=False)
    assert "warmup" not in _ex(st, "bench_press")["sets"][0] and st["set_count"] == 3


def test_warm_ups_are_ticked_like_any_set_and_counted_nowhere(db, client, warm_on):
    ws, tok = _card(_person(db))
    st = _add_warmups(client, tok).get_json()
    for s in _ex(st, "bench_press")["sets"]:
        out = _tap(client, tok, s["id"], done=True)
        assert out["pr"] is None or not s.get("warmup")
    assert out["done_count"] == 3 and out["volume_lb"] == 3 * 185 * 5, "45×8, 100×5 and 155×3 are not work"
    client.post("/card/api/finish", headers=_auth(tok), json={})
    from models import WorkoutSession, get_session
    from workouts.summary import summarize
    s = get_session()
    try:
        summ = summarize(s, s.get(WorkoutSession, ws.id))
    finally:
        s.close()
    assert summ["volume_lb"] == 2775 and summ["sets_done"] == 3
    assert summ["exercises"][0]["sets"] == [(185.0, 5)] * 3
    assert "45" not in summ["lines"][0]


def test_a_warm_up_never_earns_a_pr_and_is_never_the_bar_one_is_measured_against(db, client, warm_on):
    imani = _person(db)
    ws0, tok0 = _card(imani, [{"name": "bench press", "sets": 2, "reps": 5, "weight": 135}], when=_now() - timedelta(days=4))
    st = _state(client, tok0)
    a, b = _ex(st, "bench_press")["sets"]
    _tap(client, tok0, a["id"], done=True)                                            # 135×5, the work
    _tap(client, tok0, b["id"], done=True, warmup=True, actual_weight=185, actual_reps=1)   # a heavy single, marked a warm-up
    client.post("/card/api/finish", headers=_auth(tok0), json={})
    ws, tok = _card(imani, [{"name": "bench press", "sets": 1, "reps": 5, "weight": 150}])
    sid = _ex(_state(client, tok), "bench_press")["sets"][0]["id"]
    assert _tap(client, tok, sid, done=True)["pr"], "150×5 beats 135×5; the 185 single was a warm-up"
    # and a warm-up heavier than anything before earns nothing
    ws2, tok2 = _card(imani, [{"name": "bench press", "sets": 1, "reps": 5, "weight": 150}], when=_now() + timedelta(days=2))
    sid = _ex(_state(client, tok2), "bench_press")["sets"][0]["id"]
    assert _tap(client, tok2, sid, done=True, warmup=True, actual_weight=225, actual_reps=1)["pr"] is None


def test_last_time_and_the_next_plan_read_only_the_working_sets(db, client, warm_on):
    imani = _person(db)
    ws0, tok0 = _card(imani, when=_now() - timedelta(days=4))
    st = _add_warmups(client, tok0).get_json()
    sets = _ex(st, "bench_press")["sets"]
    _tap(client, tok0, sets[0]["id"], done=True)                       # the bar; the other two warm-ups skipped
    for s in sets[3:]:
        _tap(client, tok0, s["id"], done=True)                         # every working set as planned
    client.post("/card/api/finish", headers=_auth(tok0), json={})
    from workouts.plan import build_session
    from workouts.templates import ExerciseTemplate
    nxt = build_session(imani, "push", now=_now(), exercises=[ExerciseTemplate("bench_press", "bench press", 3, 5, 185.0, 5.0)])
    from card_page import card_token
    st = _state(client, card_token(imani.id, nxt.id))
    assert _ex(st, "bench_press")["last"] == "185 × 5, 5, 5", "the bar for 8 is not last time"
    assert [s["planned_weight"] for s in _ex(st, "bench_press")["sets"]] == [190.0] * 3, \
        "every working set was hit, so the next card adds a step; skipped warm-ups do not hold it back"


def test_plus_set_adds_a_working_set_and_the_coach_reads_warm_ups_as_warm_ups(db, client, warm_on):
    ws, tok = _card(_person(db))
    st = _add_warmups(client, tok).get_json()
    for s in _ex(st, "bench_press")["sets"][:2]:
        _tap(client, tok, s["id"], done=True)
    st = client.post("/card/api/set", headers=_auth(tok), json={"exercise": "bench_press"}).get_json()
    assert _shape(st)[-1] == (185.0, 5, False) and st["set_count"] == 4
    from models import get_session
    from workouts.session_ops import card_lines
    s = get_session()
    try:
        line = card_lines(s, ws.id)
    finally:
        s.close()
    assert "bench press (warm-up 45×8, 100×5 done, 1 to go)" in line and "DID" not in line, line
    assert "4×5 @ 185" in line


# ─── the coach plans them ────────────────────────────────────────────────────

def test_the_coach_can_put_warm_ups_on_a_card_it_starts(db, client, coach_on, quiet, warm_on):  # noqa: F811
    from agent_loop import reply_tools
    from agent_tools import dispatch_tool
    imani = _person(db)
    start = _tool(reply_tools(imani), "start_workout_session")
    assert "warmup" in start["input_schema"]["properties"]["exercises"]["items"]["properties"]
    assert "warmup" in _tool(reply_tools(imani), "edit_card_exercise")["input_schema"]["properties"]
    # Her first card: the coach's list is held while it asks what she lifts, and goes out on "no clue" with its warm-ups.
    out = dispatch_tool("start_workout_session", {"template_key": "push", "exercises": [dict(BENCH[0], warmup=2)]}, imani.id)
    assert out.startswith("error: first card"), out
    out = dispatch_tool("start_workout_session", {"no_anchors": True}, imani.id)
    assert out.startswith("ok:"), out
    ws, rows = _rows(db, imani.id)
    from workouts.warmups import ramp
    work = [r for r in rows if not r.warmup]
    w = work[0].planned_weight            # what the planner chose for her first time
    assert len(work) == 3 and w > 45
    assert [(r.planned_weight, r.planned_reps) for r in rows if r.warmup] == ramp("bench_press", w, 5, 2)
    assert [r.set_index for r in rows if r.warmup] == [-2, -1][-len(ramp("bench_press", w, 5, 2)):]
    # and takes them off again
    out = dispatch_tool("edit_card_exercise", {"exercise": "bench press", "warmup": 0}, imani.id)
    assert out.startswith("ok: bench press on their card now has no warm-ups left to do"), out
    assert not any(r.warmup for r in _rows(db, imani.id)[1])


def test_with_the_build_off_nothing_changes(db, client, monkeypatch, coach_on, quiet):  # noqa: F811
    from agent_loop import reply_tools
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "CARD_WARMUPS_ENABLED", False)
    imani = _person(db)
    start = _tool(reply_tools(imani), "start_workout_session")
    assert "warmup" not in start["input_schema"]["properties"]["exercises"]["items"]["properties"]
    assert "warmup" not in _tool(reply_tools(imani), "edit_card_exercise")["input_schema"]["properties"]
    out = dispatch_tool("start_workout_session", {"template_key": "push", "exercises": [dict(BENCH[0], warmup=2)],
                                                  "no_anchors": True}, imani.id)
    assert out.startswith("ok:"), out
    ws, rows = _rows(db, imani.id)
    assert len(rows) == 3 and not any(r.warmup for r in rows), "a warmup the model sends anyway is not read"
    from card_page import card_token
    tok = card_token(imani.id, ws.id)
    st = _state(client, tok)
    assert "warmups" not in st and all("warmup" not in s for s in _ex(st, "bench_press")["sets"])
    assert _add_warmups(client, tok).status_code == 404
    st = _tap(client, tok, rows[0].id, warmup=True)
    assert "warmup" not in _ex(st, "bench_press")["sets"][0] and st["set_count"] == 3


def test_a_saved_day_keeps_its_warm_ups(db, client, coach_on, quiet, warm_on):  # noqa: F811
    from agent_tools import dispatch_tool
    imani = _person(db)
    out = dispatch_tool("save_routine", {"day": "push", "exercises": [dict(BENCH[0], warmup=3)]}, imani.id)
    assert out.startswith("ok"), out
    out = dispatch_tool("start_workout_session", {"template_key": "push", "no_anchors": True}, imani.id)
    assert out.startswith("ok:"), out
    ws, rows = _rows(db, imani.id)
    assert sum(1 for r in rows if r.warmup) >= 1 and sum(1 for r in rows if not r.warmup) == 3


def test_a_texted_set_fills_a_working_set_not_a_warm_up(db, client, warm_on):
    from models import SetLog, get_session
    from workouts.session_ops import apply_text_update
    imani = _person(db)
    ws, tok = _card(imani)
    _add_warmups(client, tok)
    sid = _ex(_state(client, tok), "bench_press")["sets"][0]["id"]
    _tap(client, tok, sid, done=True)                       # the bar: the card is now open
    assert apply_text_update(imani.id, "185x5") is not None
    s = get_session()
    try:
        done = s.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(True)).all()
    finally:
        s.close()
    assert sorted((bool(r.warmup), r.actual_weight, r.actual_reps) for r in done) == [(False, 185.0, 5), (True, 45.0, 8)]
