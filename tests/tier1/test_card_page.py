"""
Workout card Phase 2 — the page in the bubble. Signed 24h token, render, tap /
edit / PR badge / finish, polling endpoint, expiry + tamper → 401.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone, timedelta

import pytest

from tests.factories import make_user

from tests.factories import TEMPLATE_ANCHORS

# lift_anchors at the templates' own numbers → the card shows exactly the template
# loads; these tests are about the card mechanics, not calibration (test_calibrate.py).
FOUNDER = dict(name="Nau", onboarding_step=3, current_split="ppl", preferred_channel="sms",
               height_ft=5, height_in=6, weight_lbs=139, age=20, gender="male", goal="fat_loss,muscle_building",
               lift_anchors=TEMPLATE_ANCHORS)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _auth(tok):
    return {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}


def _bench_ids(state):
    ex = next(e for e in state["exercises"] if e["slug"] == "bench_press")
    return [s["id"] for s in ex["sets"]]


# ─── token ───────────────────────────────────────────────────────────────────

def test_card_token_roundtrip_expiry_and_tamper():
    from card_page import card_token, verify_card_token
    tok = card_token(31, 7)
    assert verify_card_token(tok) == (31, 7)
    u, s, e, mac = tok.split(".")
    # Tamper the FIRST mac char (always changes the decoded bytes). Tampering the last
    # char was flaky: with '=' padding stripped, the final base64 char only partly
    # encodes bits, so 'x' could decode to the same signature bytes (CI 2026-10-05).
    bad0 = "A" if mac[0] != "A" else "B"
    assert verify_card_token(f"{u}.{s}.{e}.{bad0}{mac[1:]}") is None    # tampered mac
    assert verify_card_token(f"{u}.8.{e}.{mac}") is None                 # session swapped
    assert verify_card_token(f"32.{s}.{e}.{mac}") is None                # user swapped
    assert verify_card_token(tok, now=time.time() + 25 * 3600) is None   # expired
    old = card_token(31, 7, exp=int(time.time()) - 1)
    assert verify_card_token(old) is None
    assert verify_card_token("31.7") is None and verify_card_token(None) is None


def test_card_url_is_the_site_page_with_the_token():
    from card_page import card_url, verify_card_token
    url = card_url(31, 7)
    assert url.startswith("https://cued.fit/card.html?t=")
    assert verify_card_token(url.split("?t=")[1]) == (31, 7)
    assert card_url(31, 7, version=1699).endswith("&v=1699")


# ─── page + api ──────────────────────────────────────────────────────────────

@pytest.fixture
def planned(db):
    from workouts.plan import build_session
    from card_page import card_token
    user = make_user(db, **FOUNDER)
    ws = build_session(user, "push", now=datetime(2026, 9, 16, 22, 0))
    return user, ws, card_token(user.id, ws.id)


def test_legacy_page_route_redirects_a_valid_token_to_the_site(client, planned):
    user, ws, tok = planned
    r = client.get(f"/card/workout/{tok}")
    assert r.status_code == 302 and r.headers["Location"] == f"https://cued.fit/card.html?t={tok}"


def test_bad_or_expired_token_is_401_and_wrong_session_404(client, planned, monkeypatch):
    from card_page import card_token
    user, ws, tok = planned
    assert client.get("/card/workout/nope").status_code == 401
    assert client.get(f"/card/workout/{card_token(user.id, ws.id, exp=int(time.time()) - 5)}").status_code == 401
    assert client.get("/card/api/session").status_code == 401
    assert client.post(f"/card/api/set/1", headers=_auth("x.y.z.w"), data="{}").status_code == 401


def test_tap_toggles_done_at_plan_and_footer_volume_grows(client, planned):
    from models import get_session, SetLog, WorkoutSession
    user, ws, tok = planned
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    assert state["ok"] and state["done_count"] == 0 and state["set_count"] == 13
    b0 = _bench_ids(state)[0]
    r = client.post(f"/card/api/set/{b0}", headers=_auth(tok), data=json.dumps({"done": True}))
    d = r.get_json()
    assert d["ok"] and d["pr"] is None and d["done_count"] == 1 and d["volume_lb"] == 675
    s = get_session()
    try:
        row = s.get(SetLog, b0)
        assert row.done and row.actual_weight == 135 and row.actual_reps == 5 and row.source == "card"
        w = s.get(WorkoutSession, ws.id)
        assert w.status == "active" and w.started_at is not None
    finally:
        s.close()
    # toggle off → back to nothing
    d = client.post(f"/card/api/set/{b0}", headers=_auth(tok), data=json.dumps({"done": False})).get_json()
    assert d["done_count"] == 0 and d["volume_lb"] == 0
    bench = next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"][0]
    assert bench["done"] is False and bench["actual_weight"] is None


def test_edit_marks_actual_values_and_edited_flag(client, planned):
    user, ws, tok = planned
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    b2 = _bench_ids(state)[2]
    d = client.post(f"/card/api/set/{b2}", headers=_auth(tok),
                    data=json.dumps({"done": True, "actual_weight": "140", "actual_reps": "4"})).get_json()
    st = next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"][2]
    assert st["done"] and st["actual_weight"] == 140 and st["actual_reps"] == 4 and st["edited"] is True
    assert d["volume_lb"] == 560
    r = client.post(f"/card/api/set/{b2}", headers=_auth(tok), data=json.dumps({"done": True, "actual_weight": "heavy"}))
    assert r.status_code == 400


def test_edit_only_no_done_key_preserves_undone_and_keeps_numbers(client, planned):
    """A numbers-only edit (no `done`) pre-enters the set's weight/reps WITHOUT
    completing it — the set stays undone, carries the numbers (not nulled), and a
    planned session does NOT flip to active."""
    from models import get_session, SetLog, WorkoutSession
    user, ws, tok = planned
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    b0 = _bench_ids(state)[0]
    d = client.post(f"/card/api/set/{b0}", headers=_auth(tok),
                    data=json.dumps({"actual_weight": "150", "actual_reps": "6"})).get_json()
    st = next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"][0]
    assert st["done"] is False and st["actual_weight"] == 150 and st["actual_reps"] == 6
    # the entered numbers must show through on an UNDONE set: edited flag set even
    # though the set isn't done (build_state no longer gates `edited` on done)
    assert st["edited"] is True
    assert d["done_count"] == 0
    s = get_session()
    try:
        row = s.get(SetLog, b0)
        assert row.done is False and row.actual_weight == 150 and row.actual_reps == 6
        assert row.done_at is None and row.source is None
        assert s.get(WorkoutSession, ws.id).status == "planned"   # numbers-only edit doesn't activate
    finally:
        s.close()


def test_edit_only_no_done_key_preserves_done_and_updates_numbers(client, planned):
    """Editing the numbers on an already-done set (no `done`) keeps it done, updates
    the numbers, and preserves done_at/source — it does not un-complete or clear."""
    from models import get_session, SetLog
    user, ws, tok = planned
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    b1 = _bench_ids(state)[1]
    client.post(f"/card/api/set/{b1}", headers=_auth(tok), data=json.dumps({"done": True}))
    s = get_session()
    try:
        done_at0 = s.get(SetLog, b1).done_at
        assert done_at0 is not None
    finally:
        s.close()
    d = client.post(f"/card/api/set/{b1}", headers=_auth(tok),
                    data=json.dumps({"actual_weight": "145", "actual_reps": "3"})).get_json()
    st = next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"][1]
    assert st["done"] is True and st["actual_weight"] == 145 and st["actual_reps"] == 3
    s = get_session()
    try:
        row = s.get(SetLog, b1)
        assert row.done and row.actual_weight == 145 and row.actual_reps == 3
        assert row.done_at == done_at0 and row.source == "card"   # done_at preserved, not re-stamped/cleared
    finally:
        s.close()


def test_explicit_done_true_activates_but_numbers_only_does_not(client, planned):
    """Explicit done:true completes and activates a planned session; a numbers-only
    edit beforehand leaves the session planned."""
    from models import get_session, WorkoutSession
    user, ws, tok = planned
    ids = _bench_ids(client.get("/card/api/session", headers=_auth(tok)).get_json())
    client.post(f"/card/api/set/{ids[0]}", headers=_auth(tok),
                data=json.dumps({"actual_weight": 135, "actual_reps": 5}))
    s = get_session()
    try:
        assert s.get(WorkoutSession, ws.id).status == "planned"
    finally:
        s.close()
    d = client.post(f"/card/api/set/{ids[0]}", headers=_auth(tok), data=json.dumps({"done": True})).get_json()
    assert next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"][0]["done"] is True
    s = get_session()
    try:
        assert s.get(WorkoutSession, ws.id).status == "active"
    finally:
        s.close()
    # explicit done:false still clears the actuals
    d = client.post(f"/card/api/set/{ids[0]}", headers=_auth(tok), data=json.dumps({"done": False})).get_json()
    st = next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"][0]
    assert st["done"] is False and st["actual_weight"] is None and st["actual_reps"] is None


def test_remove_exercise_deletes_done_sets_too(client, planned):
    """Removing an exercise deletes ALL its sets, including a completed one."""
    user, ws, tok = planned
    ids = _bench_ids(client.get("/card/api/session", headers=_auth(tok)).get_json())
    n = len(ids)
    client.post(f"/card/api/set/{ids[0]}", headers=_auth(tok), data=json.dumps({"done": True}))  # one done, rest undone
    d = client.delete("/card/api/exercise/bench_press", headers=_auth(tok)).get_json()
    assert d["ok"] and d["removed"] == n
    assert not any(e["slug"] == "bench_press" for e in d["exercises"])


def test_pr_badge_on_190x4_over_last_times_185x3(client, db):
    from workouts.plan import build_session
    from card_page import card_token
    from models import get_session, SetLog, WorkoutSession
    user = make_user(db, **FOUNDER)
    prior = build_session(user, "push", now=_now() - timedelta(days=7))
    s = get_session()
    try:
        for x in s.query(SetLog).filter_by(session_id=prior.id, exercise="bench_press").all():
            x.actual_weight, x.actual_reps, x.done, x.source = 185, 3, True, "card"
        s.get(WorkoutSession, prior.id).status = "done"
        s.commit()
    finally:
        s.close()
    ws = build_session(user, "push")
    tok = card_token(user.id, ws.id)
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    ids = _bench_ids(state)
    client.post(f"/card/api/set/{ids[0]}", headers=_auth(tok), data=json.dumps({"done": True, "actual_weight": 185, "actual_reps": 5}))
    d = client.post(f"/card/api/set/{ids[2]}", headers=_auth(tok),
                    data=json.dumps({"done": True, "actual_weight": 190, "actual_reps": 4})).get_json()
    assert d["pr"] == "190 × 4 is a PR 🎉 last time was 185 × 3."
    st = next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"][2]
    assert st["pr"] == "190 × 4 is a PR 🎉 last time was 185 × 3."   # persists in state → survives reload


def test_finish_closes_the_session_and_sends_the_summary_text(client, planned, sms_capture, monkeypatch):
    import threading
    from models import get_session, WorkoutSession
    monkeypatch.setattr(threading, "Thread", lambda target=None, args=(), kwargs=None, daemon=None: type("T", (), {"start": lambda self: target(*args, **(kwargs or {}))})())
    user, ws, tok = planned
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    ids = _bench_ids(state)
    for i, sid in enumerate(ids):
        body = {"done": True} if i != 2 else {"done": True, "actual_weight": 140, "actual_reps": 4}
        client.post(f"/card/api/set/{sid}", headers=_auth(tok), data=json.dumps(body))
    r = client.post("/card/api/finish", headers=_auth(tok), data="{}")
    d = r.get_json()
    assert d["ok"] and d["session"]["status"] == "done"
    assert d["summary"]["volume_lb"] == 135 * 5 * 3 + 140 * 4 and d["summary"]["sets_done"] == 4
    s = get_session()
    try:
        w = s.get(WorkoutSession, ws.id)
        assert w.status == "done" and w.finished_at is not None and w.total_volume_lb == 2585
    finally:
        s.close()
    assert len(sms_capture) == 2            # the summary, then the first-ever-workout line (2026-10-18)
    text = sms_capture[0][1]
    # SMS transliterates the "·" separator to "-" (sms_encoding, 2026-12-03); iMessage keeps it
    assert text.splitlines()[0].startswith("Push - wed")
    # the card's finish mirrors like the text path: legacy row + pointer + today confirmed
    from models import Workout, is_workout_confirmed_today
    from split_pointer import get_split_pointer
    s = get_session()
    try:
        legacy = s.query(Workout).filter_by(user_id=user.id).one()
        assert legacy.workout_type == "push" and legacy.user_notes == f"card session #{ws.id}"
    finally:
        s.close()
    assert get_split_pointer(user.id)["day"] == "push" and is_workout_confirmed_today(user.id)
    assert "Bench press - 135x5 - 135x5 - 140x4 - 135x5" in text.replace("×", "x").replace("—", "-")
    assert "2,585 lb total - 0 PRs" in text
    assert "no app opened" not in text and "taps" not in text.split("PR")[-1]  # closer removed (voice rewrite)
    # a closed session refuses further taps; finishing again is idempotent
    assert client.post(f"/card/api/set/{ids[0]}", headers=_auth(tok), data=json.dumps({"done": False})).status_code == 409
    assert client.post("/card/api/finish", headers=_auth(tok), data="{}").get_json()["ok"]
    assert len(sms_capture) == 2            # a second finish re-sends nothing (summary + first-workout line only)


def test_finish_with_nothing_done_sends_no_summary(client, planned, sms_capture, monkeypatch):
    import threading
    monkeypatch.setattr(threading, "Thread", lambda target=None, args=(), kwargs=None, daemon=None: type("T", (), {"start": lambda self: target(*args, **(kwargs or {}))})())
    user, ws, tok = planned
    d = client.post("/card/api/finish", headers=_auth(tok), data="{}").get_json()
    assert d["ok"] and d["summary"]["sets_done"] == 0
    assert sms_capture == []


# ─── PR once, not on every equal repeat ──────────────────────────────────────

def test_pr_badge_fires_once_per_new_session_best(client, db):
    """Live: 185×5 ×3 then 190×5 over last week's 185×3 badged all four rows and
    refreshed the bubble three times. Rule: badge when a set beats last time AND is
    a new best for today → 185×5 (first), then 190×5. Not the two equal repeats."""
    from workouts.plan import build_session
    from card_page import card_token
    from models import get_session, SetLog, WorkoutSession
    user = make_user(db, **FOUNDER)
    prior = build_session(user, "push", now=_now() - timedelta(days=7))
    s = get_session()
    try:
        for x in s.query(SetLog).filter_by(session_id=prior.id, exercise="bench_press").all():
            x.actual_weight, x.actual_reps, x.done, x.source = 185, 3, True, "card"
        s.get(WorkoutSession, prior.id).status = "done"
        s.commit()
    finally:
        s.close()
    ws = build_session(user, "push")
    tok = card_token(user.id, ws.id)
    ids = _bench_ids(client.get("/card/api/session", headers=_auth(tok)).get_json())
    prs = []
    for i, sid in enumerate(ids):
        body = {"done": True, "actual_weight": 190 if i == 3 else 185, "actual_reps": 5}
        prs.append(client.post(f"/card/api/set/{sid}", headers=_auth(tok), data=json.dumps(body)).get_json()["pr"])
    assert prs == ["185 × 5 is a PR 🎉 last time was 185 × 3.", None, None, "190 × 5 is a PR 🎉 last time was 185 × 3."]
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    badges = [x["pr"] for x in next(e for e in state["exercises"] if e["slug"] == "bench_press")["sets"]]
    assert badges == prs


# ─── add / remove sets and exercises ─────────────────────────────────────────

def test_add_and_remove_sets(client, planned):
    user, ws, tok = planned
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    assert state["set_count"] == 13
    d = client.post("/card/api/set", headers=_auth(tok), data=json.dumps({"exercise": "bench_press"})).get_json()
    bench = next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"]
    assert d["set_count"] == 14 and len(bench) == 5 and bench[-1]["planned_weight"] == 135 and bench[-1]["index"] == 4
    d = client.delete(f"/card/api/set/{bench[-1]['id']}", headers=_auth(tok)).get_json()
    assert d["set_count"] == 13
    assert client.post("/card/api/set", headers=_auth(tok), data=json.dumps({"exercise": "nope"})).status_code == 404
    assert client.delete("/card/api/set/999999", headers=_auth(tok)).status_code == 404


def test_add_and_remove_exercises(client, planned):
    user, ws, tok = planned
    # known name → template slug, history/template-planned, 3 sets by default; the card shows their words
    d = client.post("/card/api/exercise", headers=_auth(tok), data=json.dumps({"name": "OHP"})).get_json()
    ohp = next(e for e in d["exercises"] if e["slug"] == "overhead_press")
    assert ohp["label"] == "ohp" and len(ohp["sets"]) == 3 and ohp["sets"][0]["planned_weight"] == 75
    # free-text name needs weight + reps; sets capped at 10
    r = client.post("/card/api/exercise", headers=_auth(tok), data=json.dumps({"name": "landmine press"}))
    assert r.status_code == 400
    d = client.post("/card/api/exercise", headers=_auth(tok),
                    data=json.dumps({"name": "Landmine Press", "weight": 70, "reps": 8, "sets": 2})).get_json()
    lm = next(e for e in d["exercises"] if e["slug"] == "landmine_press")
    assert lm["label"] == "landmine press" and len(lm["sets"]) == 2 and lm["sets"][0]["planned_reps"] == 8
    # the SAME lift again → 409; a similar wording next to an existing lift → its own exercise
    assert client.post("/card/api/exercise", headers=_auth(tok), data=json.dumps({"name": "ohp"})).status_code == 409
    d = client.post("/card/api/exercise", headers=_auth(tok),
                    data=json.dumps({"name": "Dumbbell  bench", "weight": 60, "reps": 10})).get_json()
    db_bench = next(e for e in d["exercises"] if e["slug"] == "dumbbell_bench")
    assert db_bench["label"] == "dumbbell bench" and len(db_bench["sets"]) == 3
    assert client.post("/card/api/exercise", headers=_auth(tok), data=json.dumps({"name": "dumbbell bench", "weight": 60, "reps": 10})).status_code == 409
    client.post(f"/card/api/set/{ohp['sets'][0]['id']}", headers=_auth(tok), data=json.dumps({"done": True}))
    # removing an exercise deletes ALL its sets, done ones too — the whole lift is gone
    d = client.delete("/card/api/exercise/overhead_press", headers=_auth(tok)).get_json()
    assert d["removed"] == 3
    assert not any(e["slug"] == "overhead_press" for e in d["exercises"])
    assert client.delete("/card/api/exercise/nothing_here", headers=_auth(tok)).status_code == 404


def test_add_remove_refused_on_a_closed_session(client, planned, monkeypatch):
    import threading
    monkeypatch.setattr(threading, "Thread", lambda target=None, args=(), kwargs=None, daemon=None: type("T", (), {"start": lambda self: target(*args, **(kwargs or {}))})())
    user, ws, tok = planned
    client.post("/card/api/finish", headers=_auth(tok), data="{}")
    assert client.post("/card/api/set", headers=_auth(tok), data=json.dumps({"exercise": "bench_press"})).status_code == 409
    assert client.post("/card/api/exercise", headers=_auth(tok), data=json.dumps({"name": "ohp"})).status_code == 409


def test_swap_exercise_keeps_done_sets_and_replaces_the_rest(client, planned):
    user, ws, tok = planned
    state = client.get("/card/api/session", headers=_auth(tok)).get_json()
    ids = _bench_ids(state)
    client.post(f"/card/api/set/{ids[0]}", headers=_auth(tok), data=json.dumps({"done": True}))
    d = client.post("/card/api/exercise/bench_press/swap", headers=_auth(tok), data=json.dumps({"name": "OHP"})).get_json()
    assert d["ok"] and d["removed"] == 3 and d["added"] == 3
    bench = next(e for e in d["exercises"] if e["slug"] == "bench_press")["sets"]
    assert len(bench) == 1 and bench[0]["done"]
    ohp = next(e for e in d["exercises"] if e["slug"] == "overhead_press")["sets"]
    assert len(ohp) == 3 and ohp[0]["planned_weight"] == 75 and not any(x["done"] for x in ohp)
    # free text needs numbers; same lift → 409; unknown slug → 404; sets override
    assert client.post("/card/api/exercise/incline_db_press/swap", headers=_auth(tok), data=json.dumps({"name": "landmine press"})).status_code == 400
    assert client.post("/card/api/exercise/incline_db_press/swap", headers=_auth(tok), data=json.dumps({"name": "ohp"})).status_code == 409
    assert client.post("/card/api/exercise/nope/swap", headers=_auth(tok), data=json.dumps({"name": "squat"})).status_code == 404
    d = client.post("/card/api/exercise/cable_fly/swap", headers=_auth(tok),
                    data=json.dumps({"name": "landmine press", "weight": 70, "reps": 8, "sets": 4})).get_json()
    assert not any(e["slug"] == "cable_fly" for e in d["exercises"])
    assert len(next(e for e in d["exercises"] if e["slug"] == "landmine_press")["sets"]) == 4
