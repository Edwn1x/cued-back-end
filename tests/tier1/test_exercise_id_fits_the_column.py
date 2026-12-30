"""
An exercise the library does not have is stored under an id made from its name, in set_logs.exercise, a column 40
characters wide (and its label in exercise_label, 60 wide). A text log into an open card built that id up to 60
characters long: a long name made the insert fail and nothing the person said was logged. Every writer now goes
through workouts.templates.exercise_id, which never passes 40 and gives two long names that start alike two ids.
"""

from __future__ import annotations

from tests.factories import make_user, TEMPLATE_ANCHORS

LONG_A = "single arm landmine press from half kneeling with a slow three second lowering"
LONG_B = "single arm landmine press from half kneeling with a pause at the bottom of each rep"


def test_exercise_id_short_names_are_as_they_were():
    from workouts.templates import exercise_id
    assert exercise_id("Pull ups") == "pull_up"          # plural endings off since 2026-12-30 (exercise_names.key)
    assert exercise_id("  cable  Y-raise ") == "cable_y_raise"
    assert exercise_id("") is None and exercise_id(None) is None and exercise_id("!!") is None
    forty = "a" * 40
    assert exercise_id(forty) == forty


def test_exercise_id_long_names_fit_and_stay_apart():
    from workouts.templates import exercise_id, EXERCISE_ID_MAX
    a, b = exercise_id(LONG_A), exercise_id(LONG_B)
    assert len(a) <= EXERCISE_ID_MAX and len(b) <= EXERCISE_ID_MAX
    assert LONG_A[:40] == LONG_B[:40]          # the two names share their first 40 characters
    assert a != b                              # and still get two ids
    assert exercise_id(LONG_A) == a            # the same name, the same id
    assert exercise_id(LONG_A.upper()) == a    # case does not count
    assert a.startswith("single_arm_landmine_press")


def _open_card(db, user):
    from workouts.start import start_workout_session
    return start_workout_session(user.id, "legs")["session_id"]


def _rows(sid):
    from models import get_session, SetLog
    s = get_session()
    try:
        return [(r.exercise, r.exercise_label, r.done, r.actual_reps) for r in
                s.query(SetLog).filter(SetLog.session_id == sid).order_by(SetLog.id).all()]
    finally:
        s.close()


def test_a_long_name_texted_into_an_open_card_is_logged(db):
    from agent_tools import _log_into_open_session
    user = make_user(db, onboarding_step=3, current_split="ppl", split_pointer_day="legs", lift_anchors=TEMPLATE_ANCHORS)
    sid = _open_card(db, user)
    out = _log_into_open_session(user.id, [{"name": LONG_A, "sets": 2, "reps": 8, "weight": 45},
                                           {"name": LONG_B, "sets": 1, "reps": 6, "weight": 45}], None)
    assert out.startswith("ok: logged 3 sets"), out
    rows = _rows(sid)
    a = [r for r in rows if r[1] and r[1].startswith("single arm landmine press from half kneeling with a slow")]
    b = [r for r in rows if r[1] and r[1].startswith("single arm landmine press from half kneeling with a pause")]
    assert len(a) == 2 and len(b) == 1, rows
    assert all(len(r[0]) <= 40 and len(r[1]) <= 60 and r[2] and r[3] for r in a + b)
    assert a[0][0] != b[0][0]                  # two exercises, not one

    # A second report of the same long name lands on the same rows' id, not a third exercise.
    out = _log_into_open_session(user.id, [{"name": LONG_A, "sets": 1, "reps": 7, "weight": 50}], None)
    assert out.startswith("ok:"), out
    ids = {r[0] for r in _rows(sid) if r[1] and r[1].startswith("single arm landmine press")}
    assert len(ids) == 2


def test_a_long_name_on_a_one_off_card_and_from_the_card_page(db):
    from workouts.start import start_workout_session
    from card_page import add_exercise
    from models import get_session, WorkoutSession
    user = make_user(db, onboarding_step=3, current_split="ppl", split_pointer_day="legs", lift_anchors=TEMPLATE_ANCHORS)
    r = start_workout_session(user.id, None, one_off=[{"name": LONG_A, "sets": 3, "reps": 8, "weight": 40}],
                              no_anchors=True)
    sid = r["session_id"]
    rows = _rows(sid)
    assert rows and all(len(x[0]) <= 40 and len(x[1]) <= 60 for x in rows), rows
    s = get_session()
    try:
        ws = s.get(WorkoutSession, sid)
        out = add_exercise(s, ws, LONG_B, 2, 40.0, 8)
        assert out["ok"], out
        assert len(out["slug"]) <= 40 and out["slug"] != rows[0][0]
    finally:
        s.close()


def test_a_long_routine_row_saves_an_id_that_fits():
    from workouts.routine import _slugify
    from workouts.templates import _custom_template
    assert len(_slugify(LONG_A)) <= 40 and _slugify(LONG_A) != _slugify(LONG_B)
    # a row saved before this with a longer id still makes a card row that fits
    t = _custom_template({"slug": "x" * 55, "label": "y" * 80, "sets": 3, "reps": 8, "default_weight": 20})
    assert t is not None and len(t.slug) <= 40 and len(t.label) <= 60
