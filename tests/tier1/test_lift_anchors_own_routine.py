"""Stated weights for lifts on their own routine are kept, a variant is not the base lift, and the coach is told
plainly what was NOT saved.

Live 2026-12-13 (user 108): "squats with 60lbs 100lb leg opening 20lb on cable side and back kick backs 160lb on leg
press". set_lift_anchors saved squat and leg press, returned "(couldn't place: hip abduction machine, cable
kickback)", and the reply said "I've saved those as your starting numbers: squat 60, leg press 160, abduction 100
and cable kickbacks 20". A minute later "bulgarian split squat 40" went on file as her squat. The founder: "the
coach shouldve known to do this on its own".
"""
from __future__ import annotations

import pytest

from tests.factories import make_user

LEGS = {"legs": [
    {"slug": "squat", "label": "squat", "sets": 3, "reps": 10, "default_weight": 135, "plate_step": 5},
    {"slug": "bulgarian_split_squat", "label": "bulgarian split squat", "sets": 3, "reps": 10, "default_weight": 25, "plate_step": 5},
    {"slug": "hip_abduction_machine", "label": "hip abduction machine", "sets": 3, "reps": 10, "default_weight": 60, "plate_step": 5},
    {"slug": "cable_kickbacks", "label": "cable kickbacks", "sets": 3, "reps": 10, "default_weight": 10, "plate_step": 5},
]}


@pytest.mark.parametrize("name,slug", [("bulgarian split squat", None), ("front squat", None), ("squat", "squat"),
                                       ("back squat", "squat"), ("leg press", "leg_press"), ("bench", "bench_press")])
def test_a_variant_is_not_the_base_lift(name, slug):
    from workouts.calibrate import anchor_slug
    assert anchor_slug(name) == slug


def test_weights_for_lifts_on_their_own_routine_are_kept(db):
    from models import get_session, User
    from workouts.calibrate import set_anchors
    u = make_user(db, custom_templates=LEGS)
    r = set_anchors(u.id, [{"exercise": "squat", "weight": 60, "reps": 10},
                           {"exercise": "bulgarian split squat", "weight": 40, "reps": 10},
                           {"exercise": "hip abduction", "weight": 100, "reps": 10},
                           {"exercise": "cable kickback", "weight": 20, "reps": 10},
                           {"exercise": "leg opening", "weight": 100}], source="model")
    assert set(r["saved"]) == {"squat", "bulgarian_split_squat", "hip_abduction_machine", "cable_kickbacks"}
    assert r["rejected"] == ["leg opening"]
    s = get_session()
    try:
        la = s.get(User, u.id).lift_anchors
    finally:
        s.close()
    assert la["squat"]["weight"] == 60 and la["bulgarian_split_squat"]["weight"] == 40


def test_the_coach_is_told_plainly_what_was_not_saved(db):
    from agent_tools import handle_set_lift_anchors
    u = make_user(db)
    out = handle_set_lift_anchors(u.id, {"lifts": [{"exercise": "squat", "weight": 60, "reps": 10},
                                                   {"exercise": "hip abduction machine", "weight": 100}]})
    assert out.startswith("ok: saved")
    assert "NOT saved: hip abduction machine" in out
    assert "do not tell them you saved them" in out
    assert "save_routine" in out
