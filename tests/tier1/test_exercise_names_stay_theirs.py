"""
A name links to a library exercise only when it IS that exercise (workouts/exercise_names.py, 2026-12-30). Before,
single hint words did it: "incline walk" was the incline dumbbell press, "ring dip" and "weighted dip" the chair dip,
"ring row" the barbell row, "bulgarian split squat" the squat, "nordic curl" the barbell curl, "pike push ups" the
push-up. A card started with no exercises named then planned stock weights for lifts the person never did, because
the names of what they did do had been filed under library lifts they were not.

Now: exact names and whole aliases link; anything else is their own exercise in their own words, under an id from
those words, planned from their own history of it. The card always shows their words. Two different movements never
share a row. Rows stored before keep their ids; a name of their own also reads rows logged under its same words.
"""

from __future__ import annotations

import pytest

from tests.factories import make_user, TEMPLATE_ANCHORS

LIFTER = dict(onboarding_step=3, current_split="ppl", split_pointer_day="legs", lift_anchors=TEMPLATE_ANCHORS)


# ─── 1. the matcher ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "incline walk", "treadmill incline walk", "ring dip", "weighted dip", "dips", "ring row", "rows", "standing row",
    "upright row", "bulgarian split squat", "goblet squat", "sumo deadlift", "nordic curl", "bicep curl", "curls",
    "straight arm cable pulldown", "incline", "dumbbell bench", "shoulder press", "skiing (black diamonds)",
    "leg press narrow", "leg press wide", "bench press (paused)",
])
def test_a_name_that_only_shares_a_word_is_their_own_exercise(name):
    from workouts.exercise_names import catalog_slug
    from workouts.templates import slug_for_name, exercise_id
    from card_page import resolve_exercise_name
    assert catalog_slug(name) is None and slug_for_name(name) is None, name
    slug, label = resolve_exercise_name(name, set())
    assert slug == exercise_id(name) and label == name, (name, slug, label)


@pytest.mark.parametrize("name,slug", [
    ("bench press", "bench_press"), ("Bench Press", "bench_press"), ("bench", "bench_press"), ("squats", "squat"),
    ("back squat", "squat"), ("Lat Pull-Downs", "lat_pulldown"), ("rdl", "romanian_deadlift"), ("ohp", "overhead_press"),
    ("plank (sec)", "plank"), ("plank", "plank"), ("reverse lunge (each leg)", "reverse_lunge"), ("push-ups", "pushup"),
    ("pike push ups", "pike_pushup"), ("hammer curls", "hammer_curl"), ("incline dumbbell press", "incline_db_press"),
    ("cable rows", "seated_cable_row"), ("skull crushers", "skullcrusher"), ("calf raises", "calf_raise"),
])
def test_an_exact_name_or_a_whole_alias_still_links(name, slug):
    from workouts.exercise_names import catalog_slug
    assert catalog_slug(name) == slug, name


@pytest.mark.parametrize("name", ["bench", "squat", "deadlift", "rdl", "ohp", "barbell row", "lat pulldown",
                                  "incline walk", "bulgarian split squat", "row", "curl", "weighted dip"])
def test_every_place_that_reads_a_name_agrees(name):
    """One matcher: the card, the coach's card list, routine capture, stated weights and the text log all give the
    same library lift (or none) for a name."""
    from workouts.exercise_names import catalog_slug
    from workouts.start import one_off_templates
    from workouts.routine import _row
    from workouts.calibrate import anchor_slug, _LIFTS
    from card_page import resolve_exercise_name
    from workouts.templates import exercise_id
    lib = catalog_slug(name)
    own = lib or exercise_id(name)
    assert resolve_exercise_name(name, set())[0] == own
    assert one_off_templates([{"name": name}])[0].slug == own
    assert _row({"name": name, "sets": 3, "reps": 10})["slug"] == own
    assert anchor_slug(name) == (lib if lib in _LIFTS else None)


# ─── 2. the card shows their words ───────────────────────────────────────────

def _state(sid):
    from models import get_session, WorkoutSession
    from card_page import build_state
    s = get_session()
    try:
        return build_state(s, s.get(WorkoutSession, sid))
    finally:
        s.close()


def test_the_card_shows_their_words_and_a_word_match_gets_no_stock_weight(db):
    from workouts.start import start_workout_session
    u = make_user(db, **LIFTER)
    sid = start_workout_session(u.id, "legs", one_off=[{"name": "Bench"}, {"name": "incline walk", "sets": 1, "reps": 10},
                                                       {"name": "Bulgarian split squat", "sets": 3, "reps": 8}])["session_id"]
    ex = {e["slug"]: e for e in _state(sid)["exercises"]}
    assert set(ex) == {"bench_press", "incline_walk", "bulgarian_split_squat"}
    assert ex["bench_press"]["label"] == "bench"                       # linked, in their words
    assert ex["incline_walk"]["label"] == "incline walk"
    assert ex["bulgarian_split_squat"]["label"] == "bulgarian split squat"
    # not the incline dumbbell press's 40 lb or the barbell squat's: nothing of theirs is known, so nothing is guessed
    assert {s["planned_weight"] for s in ex["incline_walk"]["sets"]} == {0}
    assert {s["planned_weight"] for s in ex["bulgarian_split_squat"]["sets"]} == {0}


def test_two_movements_that_share_words_stay_two_rows(db):
    from workouts.start import start_workout_session
    from agent_tools import _log_into_open_session
    u = make_user(db, **LIFTER)
    sid = start_workout_session(u.id, "legs", one_off=[{"name": "leg press narrow", "sets": 2, "reps": 10, "weight": 90},
                                                       {"name": "leg press wide", "sets": 2, "reps": 10, "weight": 100},
                                                       {"name": "leg press", "sets": 2, "reps": 10, "weight": 120}])["session_id"]
    ex = {e["label"]: e for e in _state(sid)["exercises"]}
    assert set(ex) == {"leg press narrow", "leg press wide", "leg press"}
    assert len({e["slug"] for e in ex.values()}) == 3
    # a text log of one of them lands on that row only; a fourth variant gets its own row, never the "leg press" row
    out = _log_into_open_session(u.id, [{"name": "leg press wide", "sets": 1, "reps": 10, "weight": 100},
                                        {"name": "leg press single leg", "sets": 1, "reps": 8, "weight": 50}], None)
    assert out.startswith("ok: logged 2 sets"), out
    ex = {e["label"]: e for e in _state(sid)["exercises"]}
    assert [s["done"] for s in ex["leg press wide"]["sets"]] == [True, False]
    assert not any(s["done"] for s in ex["leg press"]["sets"]) and not any(s["done"] for s in ex["leg press narrow"]["sets"])
    assert ex["leg press single leg"]["slug"] == "leg_press_single_leg"


# ─── 3. history stored before still reads ────────────────────────────────────

def _old_session(db, user, rows, days_ago=3):
    """A finished session the way the old matcher stored it: (stored id, their label, weight, reps) per done set."""
    from datetime import datetime, timedelta
    from models import WorkoutSession, SetLog
    ws = WorkoutSession(user_id=user.id, date=datetime.utcnow() - timedelta(days=days_ago), template_key="lower",
                        status="done")
    db.add(ws); db.flush()
    for i, (slug, label, w, r) in enumerate(rows):
        db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w,
                      planned_reps=r, actual_weight=w, actual_reps=r, done=True, done_at=ws.date, source="card"))
    db.commit()
    return ws.id


def test_rows_filed_under_a_library_lift_keep_their_id_and_their_words_still_carry_the_weight(db):
    from models import get_session
    from workouts.plan import _last_session_sets
    from workouts.start import start_workout_session
    u = make_user(db, **LIFTER)
    # before 2026-12-30 "goblet squat" was filed under the squat
    _old_session(db, u, [("squat", "goblet squat", 45, 8)] * 3 + [("squat", "squat", 95, 5)] * 2)
    s = get_session()
    try:
        # read by its stored id, the old rows are still the squat's history: nothing was moved
        assert len(_last_session_sets(s, u.id, "squat")) == 5
        # and their own "goblet squat" reads the rows under its words
        own = _last_session_sets(s, u.id, "goblet_squat", "goblet squat")
        assert [(r.exercise, r.actual_weight) for r in own] == [("squat", 45)] * 3
    finally:
        s.close()
    sid = start_workout_session(u.id, "legs", one_off=[{"name": "Goblet Squats", "sets": 3, "reps": 8}])["session_id"]
    (ex,) = _state(sid)["exercises"]
    assert ex["slug"] == "goblet_squat" and ex["label"] == "goblet squats"     # the same name, plural or not
    assert {x["planned_weight"] for x in ex["sets"]} == {45}           # their last time, not a stock squat weight


def test_one_name_is_one_exercise_whatever_its_case_punctuation_or_plural(db):
    from workouts.templates import exercise_id
    assert exercise_id("Goblet Squats") == exercise_id("goblet squat") == exercise_id("goblet-squat") == "goblet_squat"
    from workouts.start import start_workout_session
    from agent_tools import _log_into_open_session
    u = make_user(db, **LIFTER)
    sid = start_workout_session(u.id, "legs", one_off=[{"name": "cable kickbacks", "sets": 2, "reps": 12, "weight": 20}])["session_id"]
    out = _log_into_open_session(u.id, [{"name": "Cable Kickback", "sets": 2, "reps": 12, "weight": 20}], None)
    assert out.startswith("ok: logged 2 sets"), out
    (ex,) = _state(sid)["exercises"]
    assert ex["label"] == "cable kickbacks" and all(s["done"] for s in ex["sets"])


def test_a_library_lift_does_not_read_rows_of_another_name(db):
    from models import get_session
    from workouts.plan import _last_session_sets
    u = make_user(db, **LIFTER)
    _old_session(db, u, [("bulgarian_split_squat", "squat", 30, 8)])   # an own id whose label happens to be "squat"
    s = get_session()
    try:
        assert _last_session_sets(s, u.id, "squat", "squat") == []     # a library lift reads its own id only
    finally:
        s.close()


def test_an_own_exercise_added_on_the_card_starts_from_their_last_time(db):
    from models import get_session, WorkoutSession
    from workouts.start import start_workout_session
    from card_page import add_exercise
    u = make_user(db, **LIFTER)
    _old_session(db, u, [("hip_thrust", "hip thrust", 30, 12)] * 3)
    sid = start_workout_session(u.id, "legs")["session_id"]
    s = get_session()
    try:
        out = add_exercise(s, s.get(WorkoutSession, sid), "hip thrust")
    finally:
        s.close()
    assert out["ok"] and (out["slug"], out["label"], out["weight"], out["reps"]) == ("hip_thrust", "hip thrust", 30.0, 12)


# ─── 4. a terse text names an exercise only exactly ─────────────────────────

CARD = [("squat", "squat"), ("leg_press", "leg press"), ("incline_db_press", "incline db press")]


@pytest.mark.parametrize("text,exercise", [
    ("squats 135 for 3 sets 7 reps", "squat"),        # the card's row, plural
    ("leg press 180x10", "leg_press"),
    ("incline 40x10", "incline_db_press"),            # the first word of exactly one row on their card
    ("bench 135x5", "bench_press"),                   # a library lift not on the card, by an exact alias
    ("190x4", None),                                  # no name: the exercise in progress
])
def test_a_terse_report_names_the_exercise_exactly(text, exercise):
    from workouts.parse import parse_set_text
    u = parse_set_text(text, CARD)
    assert u is not None and u.exercise == exercise, (text, u)


@pytest.mark.parametrize("text", ["dips 10x8", "leg press wide 3x10", "curls 30x10", "190x4 felt heavy"])
def test_a_name_code_cannot_place_goes_to_the_coach(text):
    """Before, "dips" logged a chair dip and "leg press wide" the card's leg press; a name that is neither a row on
    the card nor a library lift is now read by the coach, who has the tools to log it under their words."""
    from workouts.parse import parse_set_text
    assert parse_set_text(text, CARD) is None


# ─── 5. stated weights ───────────────────────────────────────────────────────

def test_a_stated_weight_for_a_bare_word_is_not_put_on_a_library_lift(db):
    from agent_tools import handle_set_lift_anchors
    u = make_user(db)
    out = handle_set_lift_anchors(u.id, {"lifts": [{"exercise": "row", "weight": 135}]})
    assert out.startswith("error: none of those was saved") and "could be several lifts" in out
    out = handle_set_lift_anchors(u.id, {"lifts": [{"exercise": "barbell row", "weight": 135}, {"exercise": "bench", "weight": 155}]})
    assert out.startswith("ok: saved") and "barbell row 135" in out and "bench press 155" in out, out
