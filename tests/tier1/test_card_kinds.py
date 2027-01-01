"""The flexible workout card: a row has a kind, and everything that draws, sums or judges a set reads it first.

Founder, 2026-12-27: "the normal traditional workout logging cards are for people who weight train, however, he
climbs, and then theres people who mostly run ... we want to make this adaptable and flexible to different goals and
workouts". The climber (user 135) gave his goal as "Being able to manipulate my body weight around easier for rock
climbing, so being able to freely do weighted pull ups. Finger dead hangs, arm lock offs, etc". Before this, 45 lb
added to a pull-up read as a 45 lb lift and went into pounds lifted, and a hold was reps with "(sec)" in its name.

What "done" means here (the spec's list):
  - a climber's card shows +35 × 5, 10 s with "20 mm edge" under it, and their goal on top; a hold saves seconds
  - the same session's summary says 10 s ×6 and its pounds count only the loaded lifts
  - a longer hang is called a PR with what it was last time
  - a lifter with nothing set, and anyone the build is off for, gets the card, summary and totals they got before
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import TEMPLATE_ANCHORS, make_user

CLIMBER_GOAL = ("Move my body weight around easier for rock climbing: freely do weighted pull-ups, finger dead hangs, "
                "arm lock-offs")
# The session his goal describes, as the coach would list it.
HANG_DAY = [
    {"name": "weighted pull-up", "kind": "added", "weight": 35, "reps": 5, "sets": 4},
    {"name": "dead hang", "kind": "hold", "seconds": 10, "sets": 6, "detail": "20 mm edge"},
    {"name": "lock-off", "kind": "hold", "seconds": 8, "sets": 3, "detail": "90°, each side"},
    {"name": "hanging knee raise", "kind": "reps", "reps": 12, "sets": 3},
]


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _auth(tok):
    return {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}


@pytest.fixture
def kinds_on(monkeypatch):
    monkeypatch.setattr(config, "CARD_ROW_KINDS_ENABLED", True)
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True, raising=False)


@pytest.fixture
def climber(db, kinds_on):
    return make_user(db, name="Rowan", onboarding_step=3, experience="none", equipment="bodyweight", goal="strength",
                     preferred_channel="imessage",
                     goal_record={"destination": CLIMBER_GOAL, "by": "2027-05-14", "status": "active"})


def _session(user, rows=HANG_DAY, key="pull", when=None):
    from card_page import card_token
    from workouts.plan import build_session
    from workouts.start import one_off_templates
    ws = build_session(user, key, now=when or _now(), exercises=one_off_templates(rows, user))
    return ws, card_token(user.id, ws.id)


def _state(client, tok):
    r = client.get("/card/api/session", headers=_auth(tok))
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def _ex(state, slug):
    return next(e for e in state["exercises"] if e["slug"] == slug)


def _tap(client, tok, set_id, **body):
    r = client.post(f"/card/api/set/{set_id}", headers=_auth(tok), json=body or {"done": True})
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def _finish_all(client, tok, state, when=None):
    for ex in state["exercises"]:
        for st in ex["sets"]:
            _tap(client, tok, st["id"], done=True)


# ─── the rules, by kind ──────────────────────────────────────────────────────

def test_each_kind_reads_the_way_the_card_writes_it():
    from workouts import kinds
    assert kinds.text("load", 185, 5, spaced=True) == "185 × 5" and kinds.text("load", 185, 5) == "185×5"
    assert kinds.text("reps", 0, 12) == "12"
    assert kinds.text("added", 45, 5, spaced=True) == "+45 × 5"
    assert kinds.text("added", 0, 5) == "5"                       # nothing added reads as the reps
    assert kinds.text("added", 2.5, 8) == "+2.5×8"
    assert kinds.text("hold", 0, None, 10) == "10 s" and kinds.text("hold", 20, None, 10) == "+20 · 10 s"
    assert kinds.text("dist", None, None, 92, 400) == "400 m in 1:32" and kinds.text("dist", distance_m=400) == "400 m"
    # a row from before kinds: weight × reps, or the reps alone when it carried no weight
    assert kinds.text(None, 185, 5) == "185×5" and kinds.text(None, 0, 12) == "12"
    assert kinds.folded(["10 s"] * 6) == "10 s ×6" and kinds.folded(["10 s", "8 s"]) == "10 s · 8 s"
    assert [kinds.distance(m) for m in (400, 800, 1000, 1500, 1600, 1609, 5000, 804.7, 3219)] == \
        ["400 m", "800 m", "1 km", "1.5 km", "1600 m", "1 mi", "5 km", "0.5 mi", "2 mi"]
    assert kinds.clock(92) == "1:32" and kinds.clock(5) == "0:05" and kinds.clock(3725) == "1:02:05"


def test_a_bad_value_is_refused_in_words_that_say_what_is_allowed():
    from workouts import kinds
    four = ("load", "reps", "added", "hold")
    assert kinds.check("hold", seconds=10, detail="20 mm edge") is None
    assert "1 to 600" in kinds.check("hold", seconds=601)
    assert "needs seconds" in kinds.check("hold")
    assert "never negative" in kinds.check("added", weight=-5, reps=5)
    assert "40 characters" in kinds.check("hold", seconds=10, detail="x" * 41)
    assert "kind is one of load" in kinds.check("carry", reps=5)
    assert "kind is one of" in kinds.check("dist", distance_m=400, allowed=four)      # intervals not on for them
    assert "seconds goes with kind hold or dist" in kinds.check("added", weight=10, reps=5, seconds=10)
    assert "metres" in kinds.check("dist", seconds=90)
    assert kinds.check("dist", distance_m=400, seconds=92) is None


def test_a_pr_is_better_on_one_measure_and_no_worse_on_the_other():
    from workouts import kinds
    v = lambda w=0, r=0, s=0, d="", m=0: {"weight": w, "reps": r, "seconds": s, "detail": d, "distance_m": m}  # noqa: E731
    # added: more weight for at least as many reps, or more reps at the same weight
    before = [v(45, 5), v(25, 10)]
    assert kinds.beaten("added", v(50, 5), before) == v(45, 5)
    assert kinds.beaten("added", v(45, 6), before) == v(45, 5)
    assert kinds.beaten("added", v(45, 5), before) is None            # matched, not beaten
    assert kinds.beaten("added", v(35, 8), before) is None            # lighter with more reps than the heavy day: no
    assert kinds.beaten("added", v(50, 3), before) is None            # heavier but fewer reps: no
    assert kinds.beaten("added", v(50, 5), []) is None                # a first time is a baseline
    # hold: longer at the same detail with at least the same added weight
    hangs = [v(0, 0, 30, "20 mm edge"), v(20, 0, 10, "20 mm edge"), v(0, 0, 60, "bar")]
    assert kinds.beaten("hold", v(20, 0, 12, "20 mm edge"), hangs) == v(20, 0, 10, "20 mm edge")
    assert kinds.beaten("hold", v(0, 0, 31, "20 mm edge"), hangs) == v(0, 0, 30, "20 mm edge")
    assert kinds.beaten("hold", v(0, 0, 45, "20 mm edge"), hangs)     # 60 s on the bar is another hold
    assert kinds.beaten("hold", v(10, 0, 12, "20 mm edge"), hangs) is None
    assert kinds.beaten("hold", v(0, 0, 12, "15 mm edge"), hangs) is None       # first time on the smaller edge
    assert kinds.beaten("hold", v(0, 0, 31, "20 MM  edge"), hangs)    # the same detail, typed differently
    # three equal sets medal once
    assert kinds.beaten("hold", v(0, 0, 31, "20 mm edge"), hangs, [v(0, 0, 31, "20 mm edge")]) is None
    # dist: faster at the same distance
    runs = [v(s=95, m=400), v(s=200, m=800)]
    assert kinds.beaten("dist", v(s=92, m=400), runs) == v(s=95, m=400)
    assert kinds.beaten("dist", v(s=96, m=400), runs) is None and kinds.beaten("dist", v(s=92, m=600), runs) is None
    assert kinds.pr_message("hold", v(0, 0, 12), v(0, 0, 9)) == "12 s is a PR 🎉 last time was 9 s."
    assert kinds.pr_message("added", v(50, 5), v(45, 5)) == "+50 × 5 is a PR 🎉 last time was +45 × 5."
    assert kinds.pr_message("dist", v(s=92, m=400), v(s=95, m=400)) == "400 m in 1:32 is a PR 🎉 last time was 1:35."


# ─── the climber's card ──────────────────────────────────────────────────────

def test_the_climbers_card_has_his_rows_his_goal_and_saves_seconds(db, client, climber):
    ws, tok = _session(climber)
    st = _state(client, tok)
    assert st["goal"] == "Move my body weight around easier for rock climbing"
    assert st["kinds"] == ["load", "reps", "added", "hold"]
    pull, hang, lock, raises = (_ex(st, s) for s in ("weighted_pull_up", "dead_hang", "lock_off", "hanging_knee_raise"))
    assert (pull["kind"], pull["detail"], [s["text"] for s in pull["sets"]]) == ("added", "", ["+35 × 5"] * 4)
    assert (hang["kind"], hang["detail"], [s["text"] for s in hang["sets"]]) == ("hold", "20 mm edge", ["10 s"] * 6)
    assert (lock["kind"], lock["detail"], [s["text"] for s in lock["sets"]]) == ("hold", "90°, each side", ["8 s"] * 3)
    assert (raises["kind"], [s["text"] for s in raises["sets"]]) == ("reps", ["12"] * 3)
    assert hang["sets"][0]["planned_seconds"] == 10 and hang["sets"][0]["planned_reps"] is None

    # a tap on a hold saves seconds, not reps
    hid = hang["sets"][0]["id"]
    st = _tap(client, tok, hid, done=True)
    from models import SetLog
    db.expire_all()
    row = db.get(SetLog, hid)
    assert (row.done, row.actual_seconds, row.actual_reps, row.kind, row.detail) == (True, 10, None, "hold", "20 mm edge")
    # they held 12: the edit saves the seconds and marks the row edited
    st = _tap(client, tok, hid, actual_seconds=12)
    s0 = _ex(st, "dead_hang")["sets"][0]
    assert (s0["actual_seconds"], s0["text"], s0["edited"], s0["done"]) == (12, "12 s", True, True)
    # an added-weight set done at +40
    pid = pull["sets"][0]["id"]
    st = _tap(client, tok, pid, done=True, actual_weight=40, actual_reps=5)
    assert _ex(st, "weighted_pull_up")["sets"][0]["text"] == "+40 × 5"
    # nothing here is a lift: three done sets, zero pounds
    _tap(client, tok, raises["sets"][0]["id"], done=True)
    st = _state(client, tok)
    assert (st["done_count"], st["volume_lb"], st["set_count"]) == (3, 0, 16)


def test_seconds_out_of_range_are_refused_and_nothing_is_saved(db, client, climber):
    ws, tok = _session(climber)
    hid = _ex(_state(client, tok), "dead_hang")["sets"][0]["id"]
    r = client.post(f"/card/api/set/{hid}", headers=_auth(tok), json={"actual_seconds": 601})
    assert r.status_code == 400 and "1 to 600" in r.get_json()["error"]
    r = client.post(f"/card/api/set/{hid}", headers=_auth(tok), json={"actual_seconds": "ten"})
    assert r.status_code == 400
    from models import SetLog
    assert db.get(SetLog, hid).actual_seconds is None


def test_a_set_added_to_a_hold_is_a_hold_on_the_same_edge(db, client, climber):
    ws, tok = _session(climber)
    r = client.post("/card/api/set", headers=_auth(tok), json={"exercise": "dead_hang"})
    hang = _ex(r.get_json(), "dead_hang")
    assert len(hang["sets"]) == 7 and hang["sets"][-1]["text"] == "10 s" and hang["sets"][-1]["planned_seconds"] == 10
    from models import SetLog
    assert db.get(SetLog, hang["sets"][-1]["id"]).detail == "20 mm edge"


def test_the_summary_reads_each_row_by_its_kind_and_counts_only_lifts(db, client, climber):
    rows = HANG_DAY + [{"name": "bench press", "weight": 135, "reps": 5, "sets": 2}]
    ws, tok = _session(climber, rows)
    st = _state(client, tok)
    assert _ex(st, "bench_press")["kind"] == "load"
    _finish_all(client, tok, st)
    r = client.post("/card/api/finish", headers=_auth(tok), json={})
    s = r.get_json()["summary"]
    assert s["volume_lb"] == 135 * 5 * 2                      # the bench, and only the bench
    assert s["sets_done"] == 18
    by = {e["slug"]: e for e in s["exercises"]}
    assert by["dead_hang"]["texts"] == ["10 s"] * 6 and by["dead_hang"]["detail"] == "20 mm edge"
    assert by["dead_hang"]["seconds"] == [10] * 6 and by["dead_hang"]["kind"] == "hold"
    assert by["weighted_pull_up"]["texts"] == ["+35×5"] * 4
    assert "Dead hang (20 mm edge) — 10 s · 10 s · 10 s · 10 s · 10 s · 10 s" in "\n".join(
        ln[0].upper() + ln[1:] for ln in s["lines"])
    from workouts.summary import format_summary
    from workouts.summary_card import render_png, row_text, sms_text
    assert row_text(by["dead_hang"]) == "10 s ×6" and row_text(by["weighted_pull_up"]) == "+35×5 ×4"
    assert row_text(by["hanging_knee_raise"]) == "12 reps ×3" and row_text(by["bench_press"]) == "135×5 ×2"
    text = format_summary(s)
    assert "1,350 lb total" in text and "Weighted pull-up — +35×5 · +35×5 · +35×5 · +35×5" in text
    sms = sms_text(s)
    assert "(20 mm edge)   10 s ×6" in sms and "1,350 lb lifted · 18 sets" in sms
    assert render_png(s)[:4] == b"\x89PNG"
    # the total stored on the session is the same number
    from models import WorkoutSession
    db.expire_all()
    assert db.get(WorkoutSession, ws.id).total_volume_lb == 1350


def test_a_session_with_no_lift_in_it_totals_sets_not_zero_pounds(db, client, climber):
    ws, tok = _session(climber)
    st = _state(client, tok)
    from workouts.card import card_layout
    assert "lb" not in card_layout(st)["subcaption"]
    _finish_all(client, tok, st)
    s = client.post("/card/api/finish", headers=_auth(tok), json={}).get_json()
    assert s["summary"]["volume_lb"] == 0 and s["summary"]["sets_done"] == 16
    from workouts.summary import format_summary
    assert format_summary(s["summary"]).splitlines()[-1] == "16 sets"
    assert card_layout(s)["subcaption"] == "done · 16 sets — tap for the log"


def test_a_longer_hang_is_a_pr_with_what_it_was_last_time(db, client, climber):
    ws, tok = _session(climber, when=_now() - timedelta(days=3))
    st = _state(client, tok)
    _finish_all(client, tok, st)
    client.post("/card/api/finish", headers=_auth(tok), json={})

    ws2, tok2 = _session(climber)
    st = _state(client, tok2)
    hang = _ex(st, "dead_hang")
    assert [s["planned_seconds"] for s in hang["sets"]] == [10] * 6          # it repeats; nothing stepped it up
    assert _tap(client, tok2, hang["sets"][0]["id"], done=True)["pr"] is None           # the same 10 s: no PR
    out = _tap(client, tok2, hang["sets"][1]["id"], done=True, actual_seconds=12)
    assert out["pr"] == "12 s is a PR 🎉 last time was 10 s."
    assert _ex(out, "dead_hang")["sets"][1]["pr"] == "12 s is a PR 🎉 last time was 10 s."
    assert _tap(client, tok2, hang["sets"][2]["id"], done=True, actual_seconds=12)["pr"] is None   # medals once
    pull = _ex(st, "weighted_pull_up")
    out = _tap(client, tok2, pull["sets"][0]["id"], done=True, actual_weight=40, actual_reps=5)
    assert out["pr"] == "+40 × 5 is a PR 🎉 last time was +35 × 5."
    s = client.post("/card/api/finish", headers=_auth(tok2), json={}).get_json()["summary"]
    assert s["pr_count"] == 2
    assert set(s["prs"]) == {"12 s is a PR 🎉 last time was 10 s.", "+40 × 5 is a PR 🎉 last time was +35 × 5."}
    assert {e["slug"] for e in s["exercises"] if e["pr"]} == {"dead_hang", "weighted_pull_up"}


def test_added_weight_and_holds_repeat_what_was_done_and_the_coachs_numbers_win(db, client, climber):
    ws, tok = _session(climber, when=_now() - timedelta(days=3))
    st = _state(client, tok)
    for s in _ex(st, "weighted_pull_up")["sets"]:
        _tap(client, tok, s["id"], done=True, actual_weight=40, actual_reps=5)     # he went heavier than planned
    for s in _ex(st, "dead_hang")["sets"][:2]:
        _tap(client, tok, s["id"], done=True, actual_seconds=12)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    # next time, named only by kind: the plan is what he did
    again = [{"name": "weighted pull-up", "kind": "added", "sets": 4}, {"name": "dead hang", "kind": "hold", "sets": 6}]
    ws2, tok2 = _session(climber, again)
    st = _state(client, tok2)
    assert [s["text"] for s in _ex(st, "weighted_pull_up")["sets"]] == ["+40 × 5"] * 4
    hang = _ex(st, "dead_hang")
    assert [s["text"] for s in hang["sets"]] == ["12 s"] * 6 and hang["detail"] == "20 mm edge"   # same edge as last time
    from workouts.session_ops import reset_active_session
    reset_active_session(climber.id)
    # the coach passes numbers: they are the plan, whatever was done before
    ws3, tok3 = _session(climber, [{"name": "dead hang", "kind": "hold", "seconds": 7, "sets": 5, "detail": "15 mm edge"}])
    hang = _ex(_state(client, tok3), "dead_hang")
    assert [s["text"] for s in hang["sets"]] == ["7 s"] * 5 and hang["detail"] == "15 mm edge"


def test_a_lift_added_on_the_card_takes_the_kind_it_had_or_the_one_asked_for(db, client, climber):
    ws, tok = _session(climber, when=_now() - timedelta(days=2))
    st = _state(client, tok)
    _finish_all(client, tok, st)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    ws2, tok2 = _session(climber, [{"name": "hanging knee raise", "kind": "reps", "reps": 12, "sets": 3}])
    # by name alone: it is the hold it was last time, on the same edge
    r = client.post("/card/api/exercise", headers=_auth(tok2), json={"name": "dead hang", "sets": 3})
    hang = _ex(r.get_json(), "dead_hang")
    assert (hang["kind"], hang["detail"], [s["text"] for s in hang["sets"]]) == ("hold", "20 mm edge", ["10 s"] * 3)
    # the library's plank is a hold with a plain name
    r = client.post("/card/api/exercise", headers=_auth(tok2), json={"name": "plank", "sets": 2})
    plank = _ex(r.get_json(), "plank")
    assert (plank["label"], plank["kind"], [s["text"] for s in plank["sets"]]) == ("plank", "hold", ["30 s"] * 2)
    # the card's own form names the kind
    r = client.post("/card/api/exercise", headers=_auth(tok2),
                    json={"name": "weighted dip", "kind": "added", "weight": 25, "reps": 8, "sets": 3})
    dip = _ex(r.get_json(), "weighted_dip")
    assert (dip["kind"], [s["text"] for s in dip["sets"]]) == ("added", ["+25 × 8"] * 3)
    r = client.post("/card/api/exercise", headers=_auth(tok2),
                    json={"name": "front lever", "kind": "hold", "seconds": 900, "sets": 3})
    assert r.status_code == 400 and "1 to 600" in r.get_json()["error"]
    r = client.post("/card/api/exercise", headers=_auth(tok2), json={"name": "400 repeats", "kind": "dist", "distance_m": 400})
    assert r.status_code == 400 and "kind is one of" in r.get_json()["error"]          # intervals are not on
    # a lift named with no kind is the lift it always was
    r = client.post("/card/api/exercise", headers=_auth(tok2), json={"name": "bench press", "weight": 135, "reps": 5})
    bench = _ex(r.get_json(), "bench_press")
    assert (bench["kind"], bench["sets"][0]["text"]) == ("load", "135 × 5")
    # swap a row for a hold
    r = client.post("/card/api/exercise/hanging_knee_raise/swap", headers=_auth(tok2),
                    json={"name": "l-sit", "kind": "hold", "seconds": 15})
    lsit = _ex(r.get_json(), "l_sit")
    assert (lsit["kind"], [s["text"] for s in lsit["sets"]]) == ("hold", ["15 s"] * 3)


def test_the_librarys_sec_rows_are_holds_with_plain_names_for_those_it_is_on_for(db, client, kinds_on):
    from card_page import card_token
    from workouts.plan import build_session
    u = make_user(db, name="Divya", equipment="bodyweight", onboarding_step=3)
    ws = build_session(u, "pull", now=_now())
    st = _state(client, card_token(u.id, ws.id))
    plank, row = _ex(st, "plank"), _ex(st, "inverted_row")
    assert (plank["label"], plank["kind"], plank["sets"][0]["text"], plank["sets"][0]["planned_seconds"]) == \
        ("plank", "hold", "30 s", 30)
    assert (row["kind"], row["sets"][0]["text"]) == ("reps", "10")


def test_intervals_are_their_own_switch(db, client, climber, monkeypatch):
    monkeypatch.setattr(config, "CARD_INTERVALS_ENABLED", True)
    ws, tok = _session(climber, [{"name": "400 m repeats", "kind": "dist", "distance_m": 400, "seconds": 95, "sets": 4}],
                       when=_now() - timedelta(days=2))
    st = _state(client, tok)
    assert st["kinds"] == ["load", "reps", "added", "hold", "dist"]
    rep = _ex(st, "400_m_repeat")
    assert (rep["kind"], [s["text"] for s in rep["sets"]]) == ("dist", ["400 m in 1:35"] * 4)
    _tap(client, tok, rep["sets"][0]["id"], done=True)
    s = client.post("/card/api/finish", headers=_auth(tok), json={}).get_json()["summary"]
    assert s["volume_lb"] == 0 and s["exercises"][0]["texts"] == ["400 m in 1:35"]
    ws2, tok2 = _session(climber, [{"name": "400 m repeats", "kind": "dist", "distance_m": 400, "sets": 4}])
    rep = _ex(_state(client, tok2), "400_m_repeat")
    assert rep["sets"][0]["text"] == "400 m in 1:35"                                   # repeats last time
    out = _tap(client, tok2, rep["sets"][0]["id"], done=True, actual_seconds=92)
    assert out["pr"] == "400 m in 1:32 is a PR 🎉 last time was 1:35."


# ─── what the rest of the system is told ─────────────────────────────────────

def test_the_coach_sees_the_open_card_as_it_reads(db, client, climber):
    ws, tok = _session(climber)
    st = _state(client, tok)
    _tap(client, tok, _ex(st, "dead_hang")["sets"][0]["id"], done=True, actual_seconds=12)
    from workouts.session_ops import card_lines
    lines = card_lines(db, ws.id)
    assert "weighted pull-up 4 × +35×5" in lines
    assert "dead hang (20 mm edge) DID 12 s (still planned: 5 × 10 s)" in lines and "lock-off (90°, each side) 3 × 8 s" in lines
    assert "hanging knee raise 3×12" in lines


def test_a_finished_card_shows_the_coach_what_was_never_done(db, client, climber, monkeypatch):
    """Production 2026-12-30: a leg card ended with an incline walk row nobody touched. The coach was shown it like
    the plan of a lift, told her she had done it, and after she logged a real incline walk said she had done two."""
    monkeypatch.setattr(config, "CARD_WORDS_FROM_COACH_ENABLED", True)
    rows = HANG_DAY + [{"name": "stair climb", "kind": "dist", "detail": "level 6", "sets": 1}]
    ws, tok = _session(climber, rows)
    st = _state(client, tok)
    _tap(client, tok, _ex(st, "dead_hang")["sets"][0]["id"], done=True, actual_seconds=12)
    for s in _ex(st, "hanging_knee_raise")["sets"]:
        _tap(client, tok, s["id"], done=True)
    from workouts.session_ops import card_lines, recent_close_brief
    assert "still planned" in card_lines(db, ws.id), "an open card still has its plan to come"
    client.post("/card/api/finish", headers=_auth(tok), json={})
    lines = card_lines(db, ws.id, closed=True)
    assert "stair climb NOT DONE" in lines, lines
    assert "weighted pull-up NOT DONE (it was planned as 4 × +35×5; no set was ticked)" in lines, lines   # their own name for it
    assert "dead hang (20 mm edge) DID 12 s (skipped: 5 × 10 s)" in lines and "still planned" not in lines, lines
    assert "hanging knee raise DID" in lines and "hanging knee raise NOT DONE" not in lines
    brief = recent_close_brief(climber)
    assert brief and "stair climb NOT DONE" in brief, brief


def test_a_closed_hang_session_reaches_the_log_and_45_added_is_not_a_45_lb_lift(db, client, climber):
    ws, tok = _session(climber)
    _finish_all(client, tok, _state(client, tok))
    from workouts.session_ops import mirror_to_legacy
    from workouts.summary import finish_session
    finish_session(ws.id)
    wid = mirror_to_legacy(ws.id, confirm_today=False)
    from models import Workout
    w = db.get(Workout, wid)
    by = {e["name"]: e for e in w.exercises}
    assert by["dead hang (20 mm edge)"] == {"name": "dead hang (20 mm edge)", "sets": 6, "kind": "hold", "text": "10 s ×6"}
    assert by["weighted pull-up"]["text"] == "+35×5 ×4" and "weight" not in by["weighted pull-up"]
    assert by["hanging knee raise"]["reps"] == 12
    from day_recap import _exercise_bits
    assert "dead hang (20 mm edge) 10 s ×6" in _exercise_bits(w.exercises)
    # nothing in it is read as a lift by the plan's fallback or the profile page's lift chart
    from workouts.plan import _legacy_baseline
    assert _legacy_baseline(db, climber.id, "weighted_pull_up") is None


def test_the_review_is_given_holds_as_holds_and_cannot_step_them(db, client, climber):
    ws, tok = _session(climber)
    st = _state(client, tok)
    for s in _ex(st, "dead_hang")["sets"][:4]:
        _tap(client, tok, s["id"], done=True)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    from workouts.review import _bound_decisions, facts_text, session_facts
    f = session_facts(ws.id)
    text = facts_text(f)
    assert "- dead hang (20 mm edge): plan 6 × 10 s → did 10 s · 10 s · 10 s · 10 s" in text
    assert "- weighted pull-up: plan 4 × +35×5 → did skipped [skipped]" in text
    assert _bound_decisions(f, {"dead_hang": {"weight": 20, "reps": 12}, "weighted_pull_up": {"weight": 60}}) == {}


def test_a_texted_set_on_a_hold_goes_to_the_coach_not_to_the_reps_column(db, client, climber):
    ws, tok = _session(climber, [{"name": "dead hang", "kind": "hold", "seconds": 10, "sets": 3}])
    from workouts.session_ops import apply_text_update
    assert apply_text_update(climber.id, "190x4") is None
    assert apply_text_update(climber.id, "135 for 3 sets 7 reps") is None
    from models import SetLog
    assert not db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(True)).count()
    # the coach's log onto the open card: seconds when they said how long, else as planned
    from agent_tools import handle_log_workout
    out = handle_log_workout(climber.id, {"exercises": [{"name": "dead hang", "sets": 2, "seconds": 12}]})
    assert out.startswith("ok"), out
    db.expire_all()
    done = db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(True)).order_by(SetLog.id).all()
    assert [(r.actual_seconds, r.actual_reps) for r in done] == [(12, None), (12, None)]


# ─── the pieces on top: goal line, benchmarks, timer ─────────────────────────

@pytest.mark.parametrize("goal, line", [
    (CLIMBER_GOAL, "Move my body weight around easier for rock climbing"),
    ("The physique Brad Pitt had in Fight Club", "The physique Brad Pitt had in Fight Club"),
    ("More defined muscles and visible abs, losing fat while keeping muscle",
     "More defined muscles and visible abs, losing fat while keeping muscle"),
    ("Run a half marathon on March 21 and get back into lifting / building strength regularly",
     "Run a half marathon on March 21 and get back into lifting / building…"),
    ("Go to the gym 3-4 times a week plus cardio 1-2 times a week through Jan 1, then reassess",
     "Go to the gym 3-4 times a week plus cardio 1-2 times a week through…"),
    ("A mini cut: the first 5 pounds", "A mini cut: the first 5 pounds"),
])
def test_the_goal_line_is_their_goal_cut_to_one_line(goal, line):
    import card_layout
    assert card_layout.cut(goal) == line and len(line) <= card_layout.GOAL_MAX + 1


def test_no_goal_on_file_no_line_and_the_line_can_be_taken_off(db, client, kinds_on):
    import card_layout
    u = make_user(db, name="Sam", onboarding_step=3, lift_anchors=TEMPLATE_ANCHORS)
    ws, tok = _session(u, [{"name": "bench press", "weight": 135, "reps": 5, "sets": 2}])
    assert "goal" not in _state(client, tok)
    u.goal_record = {"destination": "Bench 225", "by": "2027-05-14", "status": "active"}
    db.commit()
    assert _state(client, tok)["goal"] == "Bench 225"
    assert card_layout.save(u.id, their_words="i don't need the goal up there", goal_line=False)["ok"]
    db.expire_all()
    assert "goal" not in _state(client, tok)


def test_benchmarks_are_computed_from_their_sets_and_show_once_there_is_one(db, client, climber):
    import card_layout
    r = card_layout.save(climber.id, their_words="put my hang times on the card",
                         benchmarks=["Weighted Pull-Ups", "dead hang", "lock off"])
    assert r["ok"] and [b["best"] for b in r["bests"]] == [None, None, None]
    ws, tok = _session(climber, when=_now() - timedelta(days=4))
    st = _state(client, tok)
    assert "benchmarks" not in st                                   # nothing logged yet: no line, never a made-up best
    _tap(client, tok, _ex(st, "weighted_pull_up")["sets"][0]["id"], done=True, actual_weight=45, actual_reps=5)
    _tap(client, tok, _ex(st, "dead_hang")["sets"][0]["id"], done=True)
    _tap(client, tok, _ex(st, "dead_hang")["sets"][1]["id"], done=True, actual_seconds=14)
    st = _state(client, tok)
    # found under the name his card gives the row, however the coach spelled it before he had logged one
    # each best names the row it is on their card (`slug`), so the page can put it beside its exercise
    assert st["benchmarks"] == [{"slug": "weighted_pull_up", "label": "weighted pull-up", "best": "+45 × 5"},
                                {"slug": "dead_hang", "label": "dead hang", "best": "14 s"}]
    db.expire_all()
    from models import User
    saved = db.get(User, climber.id).features_introduced["card_layout"]
    assert len(saved["benchmarks"]) == 3 and saved["words"] == "put my hang times on the card"
    # picked again now that he has logged them: saved under the rows themselves
    r = card_layout.save(climber.id, their_words="put my hang times on the card", benchmarks=["Weighted Pull-Ups", "dead hang"])
    assert [b["slug"] for b in r["layout"]["benchmarks"]] == ["weighted_pull_up", "dead_hang"]
    assert [b["best"] for b in r["bests"]] == ["+45 × 5", "14 s"]
    assert not card_layout.save(climber.id, their_words="more", benchmarks=["a", "b", "c", "d"])["ok"]
    assert not card_layout.save(climber.id, their_words="x")["ok"]
    # a best on a smaller edge is its own benchmark: the card shows the edge he last hung on
    client.post("/card/api/finish", headers=_auth(tok), json={})
    ws2, tok2 = _session(climber, [{"name": "dead hang", "kind": "hold", "seconds": 6, "sets": 2, "detail": "15 mm edge"}])
    st = _state(client, tok2)
    _tap(client, tok2, _ex(st, "dead_hang")["sets"][0]["id"], done=True)
    assert {"slug": "dead_hang", "label": "dead hang", "best": "6 s"} in _state(client, tok2)["benchmarks"]


def test_the_timer_needs_the_intervals_switch(db, client, climber, monkeypatch):
    import card_layout
    assert "not available" in card_layout.save(climber.id, their_words="add a timer", timer=True)["error"]
    monkeypatch.setattr(config, "CARD_INTERVALS_ENABLED", True)
    assert card_layout.save(climber.id, their_words="add a timer", timer=True)["ok"]
    ws, tok = _session(climber)
    db.expire_all()
    assert _state(client, tok)["timer"] is True


# ─── nobody else's card, summary or totals change ────────────────────────────

LIFTER = dict(name="Nau", onboarding_step=3, current_split="ppl", preferred_channel="sms", height_ft=5, height_in=6,
              weight_lbs=139, age=20, gender="male", goal="fat_loss,muscle_building", lift_anchors=TEMPLATE_ANCHORS)
STATE_KEYS = {"ok", "session", "exercises", "bodyweight", "volume_lb", "done_count", "set_count", "updated_at"}
SET_KEYS = {"id", "index", "planned_weight", "planned_reps", "actual_weight", "actual_reps", "done", "edited", "source", "pr"}


def _strip(state):
    """A state without what changes run to run."""
    out = {k: v for k, v in state.items() if k not in ("updated_at",)}
    out["session"] = {k: v for k, v in state["session"].items() if k not in ("started_at", "finished_at")}
    return out


def test_weight_typed_onto_a_bodyweight_row_makes_it_an_added_weight_row(db, client, kinds_on):
    """Push-ups with a plate on the back. A bodyweight move the library knows is a reps row; weight typed onto it is
    weight added, so the row reads +45 × 5 from that set on, is not summed as a lift, and is planned that way next
    time. A row the library does not know keeps the weight it always had to type in."""
    u = make_user(db, **LIFTER)
    rows = [{"name": "push up", "sets": 3, "reps": 10}, {"name": "barbell row", "sets": 1, "reps": 8, "weight": 135},
            {"name": "ring support", "sets": 2, "reps": 30}]
    ws, tok = _session(u, rows, when=_now() - timedelta(days=3))
    st = _state(client, tok)
    assert (_ex(st, "pushup")["kind"], _ex(st, "pushup")["sets"][0]["text"]) == ("reps", "10")
    assert _ex(st, "ring_support")["kind"] == "load"
    _tap(client, tok, _ex(st, "pushup")["sets"][0]["id"], done=True)                               # bodyweight
    got = _tap(client, tok, _ex(st, "pushup")["sets"][1]["id"], done=True, actual_weight=45, actual_reps=5)
    push = _ex(got, "pushup")
    assert push["kind"] == "added" and [s["text"] for s in push["sets"]] == ["10", "+45 × 5", "10"]
    _tap(client, tok, _ex(st, "barbell_row")["sets"][0]["id"], done=True)
    s = client.post("/card/api/finish", headers=_auth(tok), json={}).get_json()["summary"]
    row = _ex(st, "barbell_row")["sets"][0]
    assert s["volume_lb"] == row["planned_weight"] * row["planned_reps"]     # the plate on his back is not a 45 lb lift
    assert next(e for e in s["exercises"] if e["slug"] == "pushup")["texts"] == ["10", "+45×5"]
    # next time the push-ups are the added-weight row he made them, at his best set; no rule steps it up
    ws2, tok2 = _session(u, rows[:1])
    again = _ex(_state(client, tok2), "pushup")
    assert again["kind"] == "added" and [s["text"] for s in again["sets"]] == ["+45 × 5"] * 3
    # done with his body alone, a reps row stays a reps row and moves up in reps as it always did
    v = make_user(db, **LIFTER)
    ws3, tok3 = _session(v, rows[:1], when=_now() - timedelta(days=3))
    st3 = _state(client, tok3)
    for one in _ex(st3, "pushup")["sets"]:
        _tap(client, tok3, one["id"], done=True)
    client.post("/card/api/finish", headers=_auth(tok3), json={})
    ws4, tok4 = _session(v, [{"name": "push up", "sets": 3}])
    nxt = _ex(_state(client, tok4), "pushup")
    assert nxt["kind"] == "reps" and nxt["sets"][0]["planned_reps"] > 10


def test_with_the_build_off_the_card_state_is_what_it_was_key_for_key(db, client):
    assert config.CARD_ROW_KINDS_ENABLED is False
    from card_page import card_token
    from workouts.plan import build_session
    lifter = make_user(db, **LIFTER, goal_record={"destination": "Bench 225", "by": "2027-05-14", "status": "active"})
    home = make_user(db, name="Divya", equipment="bodyweight", onboarding_step=3)
    ws = build_session(lifter, "push", now=_now())
    st = _state(client, card_token(lifter.id, ws.id))
    assert set(st) == STATE_KEYS and all(set(e) == {"slug", "label", "sets", "bodyweight"} for e in st["exercises"])
    assert all(set(s) == SET_KEYS for e in st["exercises"] for s in e["sets"])
    from models import SetLog
    assert {r.kind for r in db.query(SetLog).filter(SetLog.session_id == ws.id)} == {None}
    # the bodyweight library is written the way it was: seconds in the reps column, "(sec)" in the name
    ws2 = build_session(home, "pull", now=_now())
    st2 = _state(client, card_token(home.id, ws2.id))
    plank = _ex(st2, "plank")
    assert (plank["label"], plank["sets"][0]["planned_reps"], plank["bodyweight"]) == ("plank (sec)", 30, True)
    assert set(st2) == STATE_KEYS
    # a kind asked for by someone it is off for is not taken: the row is the lift it always was
    r = client.post("/card/api/exercise", headers=_auth(card_token(lifter.id, ws.id)),
                    json={"name": "dead hang", "kind": "hold", "seconds": 10, "weight": 0, "reps": 10})
    hang = _ex(r.get_json(), "dead_hang")
    assert set(hang) == {"slug", "label", "sets", "bodyweight"} and hang["sets"][0]["planned_reps"] == 10
    from workouts.start import kind_row_error, one_off_templates
    assert "not available" in kind_row_error(HANG_DAY[1], lifter)
    assert [t.kind for t in one_off_templates(HANG_DAY, lifter)] == [None] * 4


def test_a_lifter_it_is_on_for_gets_the_same_rows_totals_and_summary(db, client, monkeypatch):
    """The founder's own account: every number and every line he was sent before is still what he is sent; the state
    only gains keys."""
    from card_page import card_token
    from workouts.plan import build_session
    from workouts.summary import format_summary
    from workouts.summary_card import sms_text

    def run(on: bool):
        monkeypatch.setattr(config, "CARD_ROW_KINDS_ENABLED", on)
        u = make_user(db, **LIFTER)
        when = datetime(2026, 12, 20, 22, 0)
        ws = build_session(u, "push", now=when)
        tok = card_token(u.id, ws.id)
        st = _state(client, tok)
        bench = _ex(st, "bench_press")
        _tap(client, tok, bench["sets"][0]["id"], done=True)
        _tap(client, tok, bench["sets"][1]["id"], done=True, actual_weight=140, actual_reps=4)
        st = _state(client, tok)
        s = client.post("/card/api/finish", headers=_auth(tok), json={}).get_json()["summary"]
        s["minutes"] = 0
        return _strip(st), s, format_summary(s), sms_text(s)

    off_state, off_sum, off_text, off_sms = run(False)
    on_state, on_sum, on_text, on_sms = run(True)
    assert (on_text, on_sms) == (off_text, off_sms)
    assert {k: v for k, v in on_sum.items() if k != "exercises"} == {k: v for k, v in off_sum.items() if k != "exercises"}
    assert on_sum["exercises"] == off_sum["exercises"]
    assert on_state["kinds"] == ["load", "reps", "added", "hold"]
    for e_on, e_off in zip(on_state["exercises"], off_state["exercises"]):
        assert (e_on["kind"], e_on["detail"]) == ("load", "")
        for s_on, s_off in zip(e_on["sets"], e_off["sets"]):
            same = {k: v for k, v in s_on.items() if k in SET_KEYS - {"id"}}
            assert same == {k: v for k, v in s_off.items() if k != "id"}
            assert s_on["text"] == f"{s_on['actual_weight'] if s_on['actual_weight'] is not None else s_on['planned_weight']:g} × " \
                                   f"{s_on['actual_reps'] if s_on['actual_reps'] is not None else s_on['planned_reps']}"
    assert (on_state["volume_lb"], on_state["done_count"]) == (off_state["volume_lb"], off_state["done_count"])


def test_it_is_on_for_the_founders_account_alone(db, client, monkeypatch):
    for name in ("CARD_ROW_KINDS_ENABLED", "CARD_COACH_LAYOUT_ENABLED", "CARD_INTERVALS_ENABLED"):
        monkeypatch.setattr(config, name, False)
    from card_page import card_token
    from workouts import kinds
    from workouts.plan import build_session
    me, other = make_user(db, **LIFTER), make_user(db, **{**LIFTER, "name": "sam"})
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    assert kinds.offered(me) == kinds.KINDS and kinds.offered(other) == () and not kinds.enabled()
    mine = _state(client, card_token(me.id, build_session(me, "push", now=_now()).id))
    theirs = _state(client, card_token(other.id, build_session(other, "push", now=_now()).id))
    assert "kinds" in mine and set(theirs) == STATE_KEYS


# ─── the page's own requests ─────────────────────────────────────────────────

def test_the_bodies_the_card_page_sends_are_taken_as_the_page_means_them(db, climber, client, monkeypatch):
    """Word for word what card.html (cued-site) sent when it was run against this backend on 2026-12-27: numbers the
    form left blank arrive as "", sets as a string, seconds and metres as numbers, and a choice the person never
    tapped arrives as no kind at all."""
    monkeypatch.setattr(config, "CARD_INTERVALS_ENABLED", True)
    from models import SetLog
    ws0, tok0 = _session(climber, when=_now() - timedelta(days=7))
    _finish_all(client, tok0, _state(client, tok0))
    client.post("/card/api/finish", headers=_auth(tok0), json={})
    ws, tok = _session(climber)
    st = _state(client, tok)

    def post(path, body, code=200):
        r = client.post(path, headers=_auth(tok), json=body)
        assert r.status_code == code, r.get_data(as_text=True)
        return r.get_json()

    def texts(state, slug):
        return [s["text"] for s in _ex(state, slug)["sets"]]

    hang = _ex(st, "dead_hang")["sets"]
    # the hold timer stopped early: one request, done and the seconds really held
    out = post(f"/card/api/set/{hang[0]['id']}", {"done": True, "actual_seconds": 7})
    assert texts(out, "dead_hang")[0] == "7 s" and _ex(out, "dead_hang")["sets"][0]["done"]
    # a longer hang typed in, then ticked
    post(f"/card/api/set/{hang[1]['id']}", {"actual_seconds": 12})
    out = post(f"/card/api/set/{hang[1]['id']}", {"done": True})
    assert _ex(out, "dead_hang")["sets"][1]["pr"] == "12 s is a PR 🎉 last time was 10 s."
    # "+ add weight" on a reps row
    knee = _ex(st, "hanging_knee_raise")["sets"][0]
    out = post(f"/card/api/set/{knee['id']}", {"actual_reps": knee["planned_reps"], "actual_weight": 10})
    assert _ex(out, "hanging_knee_raise")["kind"] == "added"
    assert texts(out, "hanging_knee_raise")[0] == f"+10 × {knee['planned_reps']}"
    # + set
    out = post("/card/api/set", {"exercise": "dead_hang"})
    assert len(texts(out, "dead_hang")) == 7 and texts(out, "dead_hang")[-1] == "10 s"
    # + exercise, a timed hold with a detail
    out = post("/card/api/exercise", {"name": "front lever", "weight": "", "sets": "2", "kind": "hold", "seconds": 6, "detail": "tuck"})
    assert texts(out, "front_lever") == ["6 s", "6 s"] and _ex(out, "front_lever")["detail"] == "tuck"
    # + exercise with the choice left alone: no kind is sent, and a known bodyweight move is counted in reps
    out = post("/card/api/exercise", {"name": "push ups", "weight": "", "reps": "15", "sets": "2"})
    assert _ex(out, "pushup")["kind"] == "reps" and texts(out, "pushup") == ["15", "15"]
    # one that is already on the card, and a hold with no seconds: said in words the page shows as they are
    r = post("/card/api/exercise", {"name": "dead hang", "weight": "", "reps": "10", "sets": "3"}, 409)
    assert r["error"] == "dead hang is already in this session — add a set to it instead"
    r = post("/card/api/exercise", {"name": "flag hold", "weight": "", "sets": "3", "kind": "hold"}, 400)
    assert r["error"] == "a hold needs seconds (1 to 600): how long each one is held"
    # distance + time
    out = post("/card/api/exercise", {"name": "400 m repeats", "sets": "2", "kind": "dist", "seconds": 92, "distance_m": 400})
    assert texts(out, "400_m_repeat") == ["400 m in 1:32"] * 2
    # swap rows that are not done for a hold
    out = post("/card/api/exercise/lock_off/swap", {"name": "l-sit", "weight": "", "sets": "3", "kind": "hold", "seconds": 10})
    assert texts(out, "l_sit") == ["10 s"] * 3 and not [e for e in out["exercises"] if e["slug"] == "lock_off"]
    db.expire_all()
    row = db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == "dead_hang").order_by(SetLog.id).first()
    assert (row.kind, row.actual_seconds, row.actual_reps, row.done) == ("hold", 7, None, True)


# ─── the story card (workouts/share_card.py) reads the kind ──────────────────

def test_the_story_card_of_a_hang_session_leads_with_the_hang_pr_in_seconds(db, climber, client):
    """A finished hang session as a picture for a story: the headline is the longer hang, in seconds, with what it
    was last time; the rows read as the card did; and there are no pounds, because nothing on it was a loaded lift."""
    from models import WorkoutSession, get_session
    from workouts import share_card as sc
    from workouts.summary import summarize
    ws0, tok0 = _session(climber, when=_now() - timedelta(days=7))
    _finish_all(client, tok0, _state(client, tok0))
    client.post("/card/api/finish", headers=_auth(tok0), json={})
    ws, tok = _session(climber)
    st = _state(client, tok)
    hang = _ex(st, "dead_hang")["sets"]
    _tap(client, tok, hang[0]["id"], done=True)
    _tap(client, tok, hang[1]["id"], actual_seconds=12)
    _tap(client, tok, hang[1]["id"], done=True)
    for s in _ex(st, "weighted_pull_up")["sets"]:
        _tap(client, tok, s["id"], done=True)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    s2 = get_session()
    try:
        summ = summarize(s2, s2.get(WorkoutSession, ws.id))
    finally:
        s2.close()
    assert {"slug": "dead_hang", "prev_weight": None, "prev_reps": None, "text": "12 s", "prev_text": "10 s"} in summ["pr_details"]
    f = sc.fields(summ, label="pull day")
    assert f["headline"] == {"kind": "pr", "value": "12 s", "lift": "dead hang", "label": "new dead hang pr.",
                             "sub": "last time was 10 s."}
    rows = {r["label"]: r["segments"] for r in f["rows"]}
    assert rows["dead hang"] == [("10 s", False), ("12 s", True)]
    assert rows["weighted pull-up"] == [("+35×5 ×4", False)]
    assert {b["label"]: b["gold"] for b in f["balls"]} == {"weighted pull-up": None, "dead hang": 1}
    # the styles that show each lift by its best set say a hang in seconds and added weight with its plus sign
    assert {r["label"]: (r["top"], r["pr"]) for r in f["rows"]} == {"weighted pull-up": ("+35×5", False),
                                                                   "dead hang": ("12 s", True)}
    assert [(r["label"], r["top"], r["pr"]) for r in f["ranked"]] == [("weighted pull-up", "+35×5", False),
                                                                      ("dead hang", "12 s", True)]
    assert f["volume"] == 0 and f["comparison"] == ""          # added weight is not pounds lifted
    for style in sc.STYLES:
        data, mime = sc.render(style, summ, label="pull day")
        assert mime in ("image/png", "image/jpeg") and len(data) > 10_000


def test_the_story_card_leads_with_a_lift_pr_when_there_is_one_and_reads_a_lifters_summary_as_it_did():
    from workouts import share_card as sc
    lift = {"label": "Bench press", "slug": "bench_press", "pr": True, "sets": [(185.0, 5), (190.0, 4)]}
    hang = {"label": "dead hang", "slug": "dead_hang", "pr": True, "kind": "hold", "detail": "20 mm edge", "pr_at": 1,
            "sets": [(0.0, 0), (0.0, 0)], "seconds": [10, 12], "texts": ["10 s", "12 s"]}
    s = {"template_key": "push", "weekday": "wed", "minutes": 30, "volume_lb": 1685, "pr_count": 2, "sets_done": 4,
         "pr_details": [{"slug": "bench_press", "prev_weight": 185.0, "prev_reps": 3},
                        {"slug": "dead_hang", "prev_weight": None, "prev_reps": None, "text": "12 s", "prev_text": "10 s"}],
         "exercises": [hang, lift]}
    assert sc.headline(s)["value"] == "190 × 4" and sc.headline(s)["sub"] == "last time was 185 × 3."
    # an added-weight PR is never read as a lift of that weight
    added = {"label": "weighted pull up", "slug": "weighted_pull_up", "pr": True, "kind": "added", "pr_at": 0,
             "sets": [(40.0, 5)], "seconds": [None], "texts": ["+40×5"]}
    s2 = {**s, "volume_lb": 0, "pr_count": 1, "exercises": [added],
          "pr_details": [{"slug": "weighted_pull_up", "prev_weight": None, "prev_reps": None, "text": "+40 × 5",
                          "prev_text": "+35 × 5"}]}
    assert sc.headline(s2) == {"kind": "pr", "value": "+40 × 5", "lift": "weighted pull up",
                               "label": "new weighted pull up pr.", "sub": "last time was +35 × 5."}


# ─── a first card that waits on the lift question keeps the coach's list ─────
#
# Production answers the first-card question in code before the coach's turn (app.process_buffered_message →
# calibrate.handle_pending_card_reply), and the coach's own two ways to send the waiting card are set_lift_anchors and
# start_workout_session(no_anchors=true). Each of them sent the DAY that was waiting, by its name. A list the coach had
# written (pull-ups, hangs and one row) came back as that day's default lifts: a deadlift day for a climber.

MIXED_DAY = HANG_DAY[:2] + [{"name": "barbell row", "sets": 3, "reps": 8}]
THE_LIST = [("weighted_pull_up", "added")] * 4 + [("dead_hang", "hold")] * 6 + [("barbell_row", None)] * 3


@pytest.fixture
def no_sends(monkeypatch):
    """Nothing leaves: the session is built, each text is kept here, and the card goes as texts (no iMessage)."""
    from workouts import card
    import workouts.start as start_mod
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)
    monkeypatch.setattr(start_mod, "_resolve_channel", lambda uid: "sms")
    sent = []
    monkeypatch.setattr(start_mod, "send_sms", lambda phone, body, **kw: sent.append(body) or {"sid": f"m{len(sent)}"})
    return sent


def _never_had_a_card(db):
    """At a gym with weights, never sent a card, and nothing is known about what they lift."""
    return make_user(db, onboarding_step=3, experience="intermediate", equipment="full_gym", current_split="none",
                     preferred_channel="imessage")


def _went_out(db, user_id):
    from models import SetLog, WorkoutSession
    db.expire_all()
    ws = (db.query(WorkoutSession).filter(WorkoutSession.user_id == user_id)
          .order_by(WorkoutSession.id.desc()).first())
    return ws, (db.query(SetLog).filter(SetLog.session_id == ws.id).order_by(SetLog.id).all() if ws else [])


def _asked(user_id, key="pull", rows=MIXED_DAY):
    from workouts.start import NeedsAnchors, start_workout_session
    with pytest.raises(NeedsAnchors) as e:
        start_workout_session(user_id, key, one_off=rows)
    return str(e.value)


def test_a_list_that_waits_on_the_lift_question_is_the_card_that_goes_out(db, kinds_on, no_sends):
    from agent_tools import dispatch_tool
    from workouts.calibrate import handle_pending_card_reply, peek_pending_card, pending_rows
    from workouts.start import start_workout_session

    # the question is about the one lift on the list, and the coach is told its list is kept
    u = _never_had_a_card(db)
    ask = _asked(u.id)
    assert "what weight they use for barbell row" in ask.lower() and "bench and squat" not in ask
    assert "Your list is kept" in ask and "no_anchors=true" in ask and "set_lift_anchors" in ask
    assert pending_rows(u.id) == MIXED_DAY and pending_rows(u.id, "pull") == MIXED_DAY and pending_rows(u.id, "push") is None

    # 1. the answer is read in code, with a number: the list goes out, the row at what they said. A bare "row" could
    # be any row and is not the barbell row (workouts/exercise_names.py): that answer is the coach's to read.
    assert handle_pending_card_reply(u.id, "i row 135 for 8") is False
    assert handle_pending_card_reply(u.id, "barbell row 135 for 8") is True
    ws, rows = _went_out(db, u.id)
    assert [(r.exercise, r.kind) for r in rows] == THE_LIST and ws.template_key == "pull"
    hang, row = rows[4], rows[-1]
    assert (hang.planned_seconds, hang.detail, hang.planned_reps) == (10, "20 mm edge", None)
    assert (row.planned_weight, row.planned_reps) == (135.0, 8)
    assert peek_pending_card(u.id) is None and pending_rows(u.id) is None

    # 2. the answer is read in code, "no clue": the list goes out, the row at a starting guess
    v = _never_had_a_card(db)
    _asked(v.id)
    assert handle_pending_card_reply(v.id, "no clue honestly") is True
    ws, rows = _went_out(db, v.id)
    assert [(r.exercise, r.kind) for r in rows] == THE_LIST and rows[-1].planned_weight > 0

    # 3. the coach reads the answer and saves the number: the card the tool sends is the list
    w = _never_had_a_card(db)
    _asked(w.id)
    out = dispatch_tool("set_lift_anchors", {"lifts": [{"exercise": "row", "weight": 135, "reps": 8}]}, w.id)
    assert out.startswith("error: none of those was saved") and "could be several lifts" in out, out
    out = dispatch_tool("set_lift_anchors", {"lifts": [{"exercise": "barbell row", "weight": 135, "reps": 8}]}, w.id)
    assert out.startswith("ok: saved") and "already went out" in out and "the list you wrote before asking" in out, out
    ws, rows = _went_out(db, w.id)
    assert [(r.exercise, r.kind) for r in rows] == THE_LIST and rows[-1].planned_weight == 135.0

    # 4. the coach is told "just start me light" and calls the start tool again with no list, as it was told it may
    x = _never_had_a_card(db)
    _asked(x.id)
    r = start_workout_session(x.id, None, no_anchors=True)
    ws, rows = _went_out(db, x.id)
    assert [(s.exercise, s.kind) for s in rows] == THE_LIST and r["template_key"] == "pull" and r["one_off"] is True
    assert pending_rows(x.id) is None

    # a different day asked for by name is that day: the waiting list is not put on it
    y = _never_had_a_card(db)
    _asked(y.id)
    start_workout_session(y.id, "push", no_anchors=True)
    ws, rows = _went_out(db, y.id)
    assert ws.template_key == "push" and not {"dead_hang", "weighted_pull_up"} & {s.exercise for s in rows}

    # and a list sent again by the coach is the list it sends, whatever was waiting
    z = _never_had_a_card(db)
    _asked(z.id)
    start_workout_session(z.id, "pull", no_anchors=True, one_off=HANG_DAY[1:2])
    ws, rows = _went_out(db, z.id)
    assert {s.exercise for s in rows} == {"dead_hang"}


def test_when_the_answer_is_the_coachs_to_read_it_is_told_the_waiting_card_is_its_list(db, kinds_on, no_sends, monkeypatch):
    """A first card that will go out by itself (iMessage, never had a card): code steps aside and the coach reads the
    answer. What it is told about the waiting card is the list it wrote and the question it asked."""
    import sms
    from models import User
    from workouts.calibrate import handle_pending_card_reply, pending_rows
    from workouts.card_setup import ask_text, first_card_goes_alone, pending_ask_line
    monkeypatch.setattr(config, "FIRST_CARD_ALONE_ENABLED", True, raising=False)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    u = _never_had_a_card(db)
    _asked(u.id)
    assert first_card_goes_alone(u.id) is True
    assert handle_pending_card_reply(u.id, "no clue honestly") is False and pending_rows(u.id) == MIXED_DAY
    db.expire_all()
    line = pending_ask_line(db.get(User, u.id))
    assert "what weight they use for barbell row (your own question" in line.lower() and ask_text(u) not in line
    assert "It is the list you wrote (weighted pull-up, dead hang, barbell row), not their saved day" in line
    assert "set_lift_anchors" in line and "no_anchors=true" in line
    # a day that waits with no list reads as it did
    from workouts.calibrate import set_pending_card
    v = _never_had_a_card(db)
    set_pending_card(v.id, "pull")
    db.expire_all()
    plain = pending_ask_line(db.get(User, v.id))
    assert f': "{ask_text(v)}" Nothing else has been sent' in plain and "the list you wrote" not in plain
    assert "The pull card is held until that is answered. set_lift_anchors" in plain


def test_a_waiting_list_lapses_with_its_question(db, kinds_on, no_sends, monkeypatch):
    """Three hours on, the question is no longer waiting (as before), and neither is the list."""
    from workouts import calibrate
    from workouts.start import start_workout_session
    u = _never_had_a_card(db)
    _asked(u.id)
    later = _now() + timedelta(hours=4)
    monkeypatch.setattr(calibrate, "_utcnow", lambda: later)
    assert calibrate.peek_pending_card(u.id) is None and calibrate.pending_rows(u.id) is None
    assert calibrate.handle_pending_card_reply(u.id, "no clue honestly") is False
    start_workout_session(u.id, "pull", no_anchors=True)
    ws, rows = _went_out(db, u.id)
    assert "dead_hang" not in {s.exercise for s in rows}


def test_a_list_with_no_lift_to_pick_a_weight_for_goes_out_without_the_question(db, kinds_on, no_sends):
    """Pull-ups written with no kind, hangs, and a row done with nothing on it: no weight on this card is a guess."""
    from workouts.start import start_workout_session
    u = _never_had_a_card(db)
    r = start_workout_session(u.id, "pull", one_off=HANG_DAY[1:3] + [{"name": "pull ups", "sets": 3, "reps": 8},
                                                                     {"name": "wrist roller", "sets": 2, "reps": 10}])
    assert (r["no_lifts"], r["estimated"], r["one_off"]) == (True, False, True)
    ws, rows = _went_out(db, u.id)
    assert {s.exercise for s in rows} == {"dead_hang", "lock_off", "pull_up", "wrist_roller"}


def test_with_the_build_off_a_waiting_card_is_the_days_name_and_nothing_else(db, no_sends):
    """Everyone the build is off for: the question, what is kept and the card that follows are what they were. (The
    list is forgotten there too: that is how the first-card question has always worked, and it is left alone here.)"""
    from models import User
    from workouts.calibrate import handle_pending_card_reply, pending_rows
    u = _never_had_a_card(db)
    ask = _asked(u.id)
    assert ask == ("first card and nothing is known about what they lift — ask in ONE line what they bench and squat for "
                   "~5 (or the main lifts of today's day), then set_lift_anchors with what they say (the card goes out on "
                   "its own) — or, if they don't know / say just start light, call start_workout_session with "
                   "no_anchors=true")
    db.expire_all()
    assert set(db.get(User, u.id).lift_anchors["_pending_card"]) == {"key", "at", "setup"} and pending_rows(u.id) is None
    assert handle_pending_card_reply(u.id, "no clue honestly") is True
    ws, rows = _went_out(db, u.id)
    assert "dead_hang" not in {s.exercise for s in rows} and all(s.kind is None for s in rows)
