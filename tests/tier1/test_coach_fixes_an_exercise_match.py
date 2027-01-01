"""
The coach fixes which exercise a name is, for one person (fix_exercise_match, workouts/exercise_links.py, 2026-12-30).

Code links a name to a library lift only when it is exactly that lift. Where that is wrong for someone, the coach
says what it is (link, unlink, rename, merge) and code moves everything of theirs under that name: the open card,
past sets, logged workouts, their saved routine, a stated weight kept under the name. The fix is kept per person and
the one matcher reads it first, so the next time they say the name it is what the coach set. The result says what
code had, what it is now and what moved; the coach's `why` is kept with the fix and logged.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import pytest

from tests.factories import make_user, TEMPLATE_ANCHORS

LIFTER = dict(onboarding_step=3, current_split="ppl", split_pointer_day="legs", lift_anchors=dict(TEMPLATE_ANCHORS))


def _session(db, user, rows, *, days_ago=3, status="done", key="push"):
    """A session with one set per row: (id, label, weight, reps, done)."""
    from models import WorkoutSession, SetLog
    ws = WorkoutSession(user_id=user.id, date=datetime.utcnow() - timedelta(days=days_ago), template_key=key,
                        status=status)
    db.add(ws); db.flush()
    idx: dict[str, int] = {}
    for slug, label, w, r, done in rows:
        i = idx.get(slug, 0)
        idx[slug] = i + 1
        db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w,
                      planned_reps=r, actual_weight=w if done else None, actual_reps=r if done else None, done=done,
                      done_at=ws.date if done else None, source="card"))
    db.commit()
    return ws.id


def _sets(user_id, session_id=None):
    from models import get_session, SetLog, WorkoutSession
    s = get_session()
    try:
        q = (s.query(SetLog).join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
             .filter(WorkoutSession.user_id == user_id))
        if session_id:
            q = q.filter(SetLog.session_id == session_id)
        return [(r.session_id, r.exercise, r.exercise_label, r.set_index) for r in q.order_by(SetLog.id).all()]
    finally:
        s.close()


def _user(uid):
    from models import get_session, User
    s = get_session()
    try:
        u = s.get(User, uid)
        s.expunge(u)
        return u
    finally:
        s.close()


def _state(sid):
    from models import get_session, WorkoutSession
    from card_page import build_state
    s = get_session()
    try:
        return build_state(s, s.get(WorkoutSession, sid))
    finally:
        s.close()


def _fix(uid, **kw):
    from agent_tools import dispatch_tool
    return dispatch_tool("fix_exercise_match", kw, uid)


# ─── link ────────────────────────────────────────────────────────────────────

def test_link_moves_their_history_onto_the_library_lift_and_keeps_their_words(db, caplog):
    u = make_user(db, **LIFTER)
    past = _session(db, u, [("db_incline", "db incline", 50, 10, True)] * 3, days_ago=4)
    open_ = _session(db, u, [("db_incline", "db incline", 50, 10, False)] * 3 + [("bench_press", "bench", 135, 5, False)],
                     days_ago=0, status="active")
    with caplog.at_level(logging.INFO, logger="cued.exercise_links"):
        out = _fix(u.id, action="link", name="db incline", to="incline db press", why="said db incline is their incline dumbbell press")
    assert out.startswith("ok: 'db incline' was their own exercise 'db incline' by code's own matching; it is now the "
                          "built-in lift 'incline db press', shown as 'db incline'."), out
    assert "3 sets on their open card" in out and "3 sets in 1 past workout" in out, out
    # every set of theirs under that name, the open card's too, is the library lift now, in their words
    for sid in (past, open_):
        rows = [r for r in _sets(u.id, sid) if r[2] == "db incline"]
        assert {(r[1], r[2]) for r in rows} == {("incline_db_press", "db incline")} and len(rows) == 3
    # the fix is kept for them with the coach's why, and logged
    link = _user(u.id).exercise_links["db incline"]
    assert (link["id"], link["label"], link["action"], link["code_had"]) == ("incline_db_press", None, "link", "db_incline")
    assert link["why"] == "said db incline is their incline dumbbell press"
    assert any("EXERCISE_MATCH_FIXED" in m and "said db incline" in m for m in caplog.messages)


def test_after_a_link_the_coachs_word_wins_the_next_time_they_say_the_name(db):
    from workouts.start import start_workout_session
    from workouts.parse import parse_set_text
    from workouts.exercise_names import links_for, catalog_slug
    u = make_user(db, **LIFTER)
    _session(db, u, [("db_incline", "db incline", 55, 10, True)] * 3, days_ago=4)
    assert catalog_slug("db incline") is None                         # code alone: their own exercise
    _fix(u.id, action="link", name="db incline", to="incline db press", why="same lift")
    sid = start_workout_session(u.id, "push", one_off=[{"name": "DB Incline", "sets": 3, "reps": 10}])["session_id"]
    (ex,) = _state(sid)["exercises"]
    assert (ex["slug"], ex["label"]) == ("incline_db_press", "db incline")
    # planned from their history of it, now under the library lift: their 55 for 10 moved up a step, not a stock 40
    assert {s["planned_weight"] for s in ex["sets"]} == {60}
    # a terse text and the coach's text log land on that row
    links = links_for(u.id)
    assert parse_set_text("db incline 60x10", [(ex["slug"], ex["label"])], links).exercise == "incline_db_press"
    from agent_tools import _log_into_open_session
    out = _log_into_open_session(u.id, [{"name": "db incline", "sets": 1, "reps": 10, "weight": 60}], None)
    assert out.startswith("ok: logged 1 sets"), out
    (ex,) = _state(sid)["exercises"]
    assert [s["done"] for s in ex["sets"]] == [True, False, False]


def test_link_only_takes_a_built_in_lift_and_changes_nothing_when_it_is_not_one(db):
    u = make_user(db, **LIFTER)
    _session(db, u, [("rear_delt_pull", "rear delt pull", 15, 12, True)])
    out = _fix(u.id, action="link", name="rear delt pull", to="cable rear delt thing", why="x")
    assert out.startswith("error: 'cable rear delt thing' is not one of the built-in lifts, so nothing was changed")
    assert "incline db press" in out and "use merge" in out
    assert _user(u.id).exercise_links is None
    assert _sets(u.id)[0][1:3] == ("rear_delt_pull", "rear delt pull")


# ─── unlink ──────────────────────────────────────────────────────────────────

def test_unlink_takes_the_name_off_the_library_lift_and_leaves_its_other_names_and_weight(db):
    from workouts.start import start_workout_session
    from workouts.calibrate import anchor_slug
    from workouts.exercise_names import links_for, catalog_slug
    anchors = dict(TEMPLATE_ANCHORS, calf_raise={"weight": 90, "reps": 12, "source": "model", "at": "2026-12-01T00:00:00"})
    u = make_user(db, **dict(LIFTER, lift_anchors=anchors))
    past = _session(db, u, [("calf_raise", "calf raise", 100, 12, True)] * 2 + [("calf_raise", "standing calf raise", 90, 12, True)])
    out = _fix(u.id, action="unlink", name="calf raise", why="their calf raise is the seated machine")
    assert out.startswith("ok: 'calf raise' was the built-in lift 'calf raise' by code's own matching; it is now "
                          "their own exercise 'calf raise'."), out
    assert "Left as it was: the stated weight or planned target on file for the built-in calf raise" in out
    rows = _sets(u.id, past)
    assert [r[1] for r in rows if r[2] == "calf raise"] == ["calf_raise_own"] * 2      # never the library's id
    assert [r[1] for r in rows if r[2] == "standing calf raise"] == ["calf_raise"]        # another name: stays
    assert _user(u.id).lift_anchors["calf_raise"]["weight"] == 90                         # not theirs to move
    # next time: their own exercise everywhere code reads the name
    links = links_for(u.id)
    assert anchor_slug("calf raise", links) is None
    sid = start_workout_session(u.id, "legs", one_off=[{"name": "calf raises", "sets": 2, "reps": 12}])["session_id"]
    (ex,) = _state(sid)["exercises"]
    assert (ex["slug"], ex["label"]) == ("calf_raise_own", "calf raises")
    assert {s["planned_weight"] for s in ex["sets"]} == {100}                 # their own last time, moved with it
    # nobody else's matching changes
    assert catalog_slug("calf raise") == "calf_raise"


def test_unlink_of_a_name_that_is_already_their_own_changes_nothing(db):
    u = make_user(db, **LIFTER)
    out = _fix(u.id, action="unlink", name="incline walk", why="x")
    assert out.startswith("ok: nothing changed: 'incline walk' is already their own exercise 'incline walk'"), out
    assert _user(u.id).exercise_links is None


# ─── rename ──────────────────────────────────────────────────────────────────

def test_rename_moves_sets_logged_workouts_their_routine_and_a_stated_weight(db):
    from models import Workout, get_session
    from workouts.start import start_workout_session
    routine = {"legs": [{"slug": "hip_abduction_machine", "label": "hip abduction machine", "sets": 3, "reps": 12,
                         "default_weight": 0, "plate_step": 5},
                        {"slug": "squat", "label": "squat", "sets": 3, "reps": 5, "default_weight": 135, "plate_step": 5}]}
    anchors = dict(TEMPLATE_ANCHORS, hip_abduction_machine={"weight": 100, "reps": 12, "source": "model",
                                                            "at": "2026-12-01T00:00:00"})
    u = make_user(db, **dict(LIFTER, custom_templates=routine, lift_anchors=anchors,
                             program={"exercises": {"legs": ["hip abduction machine", "squat"]}}))
    past = _session(db, u, [("hip_abduction_machine", "hip abduction machine", 100, 12, True)] * 2, key="legs")
    db.add(Workout(user_id=u.id, workout_type="legs", completed=True, date=datetime.utcnow() - timedelta(days=10),
                   exercises=[{"name": "hip abduction machine", "sets": 3, "reps": 12, "weight": 95},
                              {"name": "squat", "sets": 3, "reps": 5, "weight": 135}]))
    db.commit()
    out = _fix(u.id, action="rename", name="hip abduction machine", to="Hip Abduction", why="they call it hip abduction")
    assert out.startswith("ok: 'hip abduction machine' was their own exercise 'hip abduction machine' by code's own "
                          "matching; it is now their own exercise 'hip abduction'."), out
    for said in ("2 sets in 1 past workout", "1 logged-workout entry", "1 row of their saved legs day",
                 "their stated weight for it"):
        assert said in out, (said, out)
    assert {r[1:3] for r in _sets(u.id, past)} == {("hip_abduction", "hip abduction")}
    me = _user(u.id)
    assert me.custom_templates["legs"][0]["slug"] == "hip_abduction" and me.custom_templates["legs"][0]["label"] == "hip abduction"
    assert me.custom_templates["legs"][1]["slug"] == "squat"
    assert me.program["exercises"]["legs"] == ["hip abduction", "squat"]
    assert "hip_abduction_machine" not in me.lift_anchors and me.lift_anchors["hip_abduction"]["weight"] == 100
    s = get_session()
    try:
        (w,) = s.query(Workout).filter(Workout.user_id == u.id).all()
        assert w.exercises[0]["name"] == "hip abduction" and w.exercises[0]["slug"] == "hip_abduction"
        assert w.exercises[1] == {"name": "squat", "sets": 3, "reps": 5, "weight": 135}
    finally:
        s.close()
    # the old name, said again, is the renamed exercise under its new name
    sid = start_workout_session(u.id, "legs", one_off=[{"name": "hip abduction machine", "sets": 2, "reps": 12}])["session_id"]
    (ex,) = _state(sid)["exercises"]
    assert (ex["slug"], ex["label"]) == ("hip_abduction", "hip abduction")
    # and their legs day card carries it
    from workouts.templates import custom_templates_for
    assert [t.slug for t in custom_templates_for(_user(u.id))["legs"]] == ["hip_abduction", "squat"]


# ─── merge ───────────────────────────────────────────────────────────────────

def test_merge_joins_two_names_and_their_sets_follow_on_one_card(db):
    u = make_user(db, **LIFTER)
    both = _session(db, u, [("dumbbell_rear_delt_pull", "dumbbell rear delt pull", 15, 12, True)] * 2
                    + [("rear_delt_pull", "rear delt pull", 15, 12, True)] * 2, days_ago=5)
    one = _session(db, u, [("rear_delt_pull", "rear delt pull", 17.5, 12, True)] * 3, days_ago=2)
    out = _fix(u.id, action="merge", name="rear delt pull", to="dumbbell rear delt pull", why="same exercise")
    assert out.startswith("ok: 'rear delt pull' was their own exercise 'rear delt pull' by code's own matching; it is "
                          "now their own exercise 'dumbbell rear delt pull'."), out
    assert "5 sets in 2 past workouts" in out, out
    rows = _sets(u.id, both)
    assert {r[1:3] for r in rows} == {("dumbbell_rear_delt_pull", "dumbbell rear delt pull")}
    assert sorted(r[3] for r in rows) == [0, 1, 2, 3]                # the joined sets come after, no two set 1s
    assert {r[1:3] for r in _sets(u.id, one)} == {("dumbbell_rear_delt_pull", "dumbbell rear delt pull")}


def test_merge_on_the_open_card_makes_one_row(db):
    u = make_user(db, **LIFTER)
    sid = _session(db, u, [("rear_delt_pull", "rear delt pull", 15, 12, True), ("rear_delt_pull", "rear delt pull", 15, 12, False),
                           ("face_pull", "face pull", 40, 15, False)], days_ago=0, status="active")
    _session(db, u, [("face_pull", "face pull", 40, 15, True)], days_ago=6)
    out = _fix(u.id, action="merge", name="rear delt pull", to="face pull", why="what they call rear delt pull is the face pull")
    assert "it is now the built-in lift 'face pull'" in out and "2 sets on their open card" in out, out
    ex = {e["slug"]: e for e in _state(sid)["exercises"]}
    assert list(ex) == ["face_pull"] and len(ex["face_pull"]["sets"]) == 3
    assert [r[3] for r in _sets(u.id, sid)] == [1, 2, 0]


def test_merge_into_a_name_they_do_not_have_changes_nothing_and_says_what_they_have(db):
    u = make_user(db, **LIFTER)
    _session(db, u, [("rear_delt_pull", "rear delt pull", 15, 12, True), ("face_pull", "face pull", 40, 15, True)])
    out = _fix(u.id, action="merge", name="rear delt pull", to="reverse pec deck", why="x")
    assert out.startswith("error: they have nothing on file called 'reverse pec deck', so nothing was merged"), out
    assert "rear delt pull" in out and "face pull" in out
    assert _user(u.id).exercise_links is None


# ─── what the tool asks for ──────────────────────────────────────────────────

@pytest.mark.parametrize("given,said", [
    (dict(action="link", name="db incline", to="incline db press"), "error: `why` is required"),
    (dict(action="swap", name="db incline", to="incline db press", why="x"), "error: action must be one of"),
    (dict(action="link", name="  ", to="incline db press", why="x"), "error: `name` is required"),
    (dict(action="rename", name="db incline", why="x"), "error: `to` is required for rename"),
])
def test_what_it_needs(db, given, said):
    u = make_user(db, **LIFTER)
    assert _fix(u.id, **given).startswith(said)


def test_a_later_fix_replaces_an_earlier_one_and_says_both(db):
    from workouts.exercise_names import links_for
    from workouts.parse import parse_set_text
    u = make_user(db, **LIFTER)
    _session(db, u, [("bench_press", "bench", 135, 5, True)])
    out = _fix(u.id, action="unlink", name="bench", why="their bench is a smith machine bench")
    assert "it is now their own exercise 'bench'" in out
    assert parse_set_text("bench 135x5", [], links_for(u.id)).exercise == "bench"
    out = _fix(u.id, action="link", name="bench", to="bench press", why="it is the barbell bench after all")
    assert ("was the built-in lift 'bench press', shown as 'bench' by code's own matching, and their own exercise "
            "'bench' by an earlier fix; it is now the built-in lift 'bench press', shown as 'bench'") in out, out
    assert _sets(u.id)[0][1] == "bench_press"
    assert _user(u.id).exercise_links["bench"]["was"] == "bench"


def test_it_is_one_of_the_coachs_tools_and_not_a_setup_one(db):
    from agent_loop import reply_tools
    import capability_index
    import intake
    u = make_user(db, **LIFTER)
    for tools in (reply_tools(u), reply_tools(None)):
        (t,) = [t for t in tools if t["name"] == "fix_exercise_match"]
        assert t["input_schema"]["properties"]["action"]["enum"] == ["link", "unlink", "rename", "merge"]
        assert t["input_schema"]["required"] == ["action", "name", "why"]
    assert capability_index.tool_info("fix_exercise_match")["group"] == "training"
    assert "fix_exercise_match" in intake.EXCLUDED_TOOLS


def test_the_card_add_and_a_stated_weight_follow_the_coachs_word_too(db):
    from models import get_session, WorkoutSession
    from workouts.start import start_workout_session
    from card_page import add_exercise
    from agent_tools import handle_set_lift_anchors
    u = make_user(db, **LIFTER)
    _fix(u.id, action="link", name="db incline", to="incline db press", why="same lift")
    out = handle_set_lift_anchors(u.id, {"lifts": [{"exercise": "db incline", "weight": 50}]})
    assert out.startswith("ok: saved incline db press 50"), out
    sid = start_workout_session(u.id, "legs", one_off=[{"name": "squat"}])["session_id"]
    s = get_session()
    try:
        added = add_exercise(s, s.get(WorkoutSession, sid), "db incline")
    finally:
        s.close()
    assert added["ok"] and (added["slug"], added["label"]) == ("incline_db_press", "db incline"), added
