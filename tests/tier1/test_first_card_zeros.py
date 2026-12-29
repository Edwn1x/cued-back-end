"""A first card with nothing known about what they lift goes out with 0 on the lifts (FIRST_CARD_ZEROS).

Founder, 2026-12-28, of the coach asking what someone benches before their first card, demo or not: "what if we just
give them the either an empty card or cards with exercises and zeros for place holders". The card goes now; each
loaded lift reads 0 for them to fill in; holds, added-weight and bodyweight rows keep their numbers; warm-ups (worked
off a weight that is not there) are left off; the coach is told the zeros are placeholders.
"""
from __future__ import annotations

import pytest

import config
from tests.tier1.test_card_kinds import (MIXED_DAY, THE_LIST, _never_had_a_card, _went_out, kinds_on,  # noqa: F401
                                         no_sends)


@pytest.fixture
def zeros_on(monkeypatch):
    monkeypatch.setattr(config, "FIRST_CARD_ZEROS_ENABLED", True)


def test_default_is_on():
    src = open(config.__file__).read()
    assert 'FIRST_CARD_ZEROS_ENABLED = os.getenv("FIRST_CARD_ZEROS_ENABLED", "true")' in src


def test_the_list_goes_now_with_zeros_on_the_lift_only(db, kinds_on, no_sends, zeros_on):
    from workouts.calibrate import peek_pending_card
    from workouts.start import start_workout_session
    u = _never_had_a_card(db)
    r = start_workout_session(u.id, "pull", one_off=MIXED_DAY)
    assert r["placeholders"] is True and r["estimated"] is True
    ws, rows = _went_out(db, u.id)
    assert [(x.exercise, x.kind) for x in rows] == THE_LIST
    hang, row = rows[4], rows[-1]
    assert (hang.planned_seconds, hang.detail) == (10, "20 mm edge")          # a hold keeps its numbers
    assert rows[0].planned_weight == MIXED_DAY[0].get("weight", rows[0].planned_weight)   # added weight untouched
    assert row.planned_weight == 0 and row.planned_reps == 8                   # the lift: 0, reps kept
    assert peek_pending_card(u.id) is None                                     # nothing waits on a question


def test_a_template_day_goes_with_zeros_and_no_warm_ups(db, kinds_on, no_sends, zeros_on, monkeypatch):
    monkeypatch.setattr(config, "CARD_WARMUPS_ENABLED", True, raising=False)
    from workouts.start import start_workout_session
    u = _never_had_a_card(db)
    r = start_workout_session(u.id, "push")
    assert r["placeholders"] is True
    ws, rows = _went_out(db, u.id)
    loaded = [x for x in rows if (x.kind or "load") == "load"]
    assert loaded and all((x.planned_weight or 0) == 0 for x in loaded)
    assert not any(getattr(x, "warmup", False) for x in rows)


def test_someone_with_lifts_on_file_gets_real_numbers(db, kinds_on, no_sends, zeros_on):
    from workouts.start import start_workout_session
    from agent_tools import dispatch_tool
    u = _never_had_a_card(db)
    dispatch_tool("set_lift_anchors", {"lifts": [{"exercise": "bench", "weight": 135, "reps": 5}]}, u.id)
    from workouts.calibrate import pop_pending_card
    pop_pending_card(u.id)
    db.expire_all()
    ws, rows = _went_out(db, u.id)
    if ws is None:
        r = start_workout_session(u.id, "push")
        assert not r.get("placeholders")
        ws, rows = _went_out(db, u.id)
    assert any((x.planned_weight or 0) > 0 for x in rows if (x.kind or "load") == "load")


def test_the_coach_is_told_they_are_placeholders(zeros_on):
    from agent_tools import _first_card_alone_note
    note = _first_card_alone_note({"estimated": True, "placeholders": True})
    assert "0 on every lift, as placeholders" in note and "put in what they use" in note


def test_the_setup_card_no_longer_asks_first(db, kinds_on, zeros_on):
    from workouts.start import first_card_would_ask
    u = _never_had_a_card(db)
    assert first_card_would_ask(u.id) is False


def test_off_asks_as_before(db, kinds_on, no_sends, monkeypatch):
    from workouts.start import NeedsAnchors, start_workout_session
    monkeypatch.setattr(config, "FIRST_CARD_ZEROS_ENABLED", False)
    u = _never_had_a_card(db)
    with pytest.raises(NeedsAnchors):
        start_workout_session(u.id, "pull", one_off=MIXED_DAY)
