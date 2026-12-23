"""The first-card lift answer is read by a model and bounded by code (workouts/lift_answer.py).

u56, 2026-11-20: "like no clue i think heaviest squat was 135" became squat at 135 for five. "heaviest" is not one of
the pattern reader's max words, so a one-time best became a working weight. Still live on 2026-12-22; this closes it.
"""
from __future__ import annotations

import json

import pytest

import config
from tests.factories import make_user

NEW = dict(experience="none", weight_lbs=115, height_ft=5, height_in=3, gender="female", age=19, equipment="full_gym",
           workout_days=3, onboarding_step=3)


@pytest.fixture
def card(db, monkeypatch):
    import workouts.start as start_mod
    monkeypatch.setattr(start_mod, "_resolve_channel", lambda uid: "sms")
    sent = []
    monkeypatch.setattr(start_mod, "send_sms", lambda phone, body, **kw: sent.append(body) or {"sid": f"m{len(sent)}"})
    monkeypatch.setattr(config, "LIFT_ANSWER_MODEL_READ_ENABLED", True)
    return sent


def _pending(db, **over):
    from workouts.calibrate import set_pending_card
    u = make_user(db, **{**NEW, **over})
    set_pending_card(u.id, "full_body")
    return u


def _model_says(stub, data):
    stub.reply_with(lambda kw: json.dumps(data) if "THEY REPLIED" in json.dumps(kw.get("messages")) else None)


def _anchors(db, uid):
    from models import User
    from workouts.calibrate import anchors_of
    db.expire_all()
    return anchors_of(db.get(User, uid))


def test_a_one_time_best_is_a_max_not_five_reps(db, card, anthropic_stub):
    from workouts.calibrate import handle_pending_card_reply
    u = _pending(db)
    _model_says(anthropic_stub, {"lifts": [{"exercise": "squat", "weight": 135, "reps": None, "is_max": True}],
                                 "no_number": False})
    assert handle_pending_card_reply(u.id, "like no clue i think heaviest squat was 135") is True
    got = _anchors(db, u.id)
    assert got["squat"]["weight"] == 135 and got["squat"]["reps"] == 1
    asked = [c for c in anthropic_stub.calls if "THEY REPLIED" in json.dumps(c.get("messages"))]
    assert len(asked) == 1 and asked[0]["model"] == config.ONBOARDING_EXTRACTOR_MODEL
    assert "heaviest squat was 135" in json.dumps(asked[0]["messages"])


def test_what_the_model_says_is_bounded_by_code():
    from workouts.lift_answer import bound
    got = bound({"lifts": [
        {"exercise": "bench", "weight": 185, "reps": 1, "is_max": True},
        {"exercise": "bench", "weight": "135", "reps": 10, "is_max": False},
        {"exercise": "squat", "weight": 5000, "reps": 5},             # not a real load
        {"exercise": "juggling", "weight": 50, "reps": 5},            # not a lift we anchor
        {"exercise": "deadlift", "weight": 225, "reps": 80},          # reps out of range: kept without reps
        "nonsense"], "no_number": True})
    assert got["items"] == [{"exercise": "bench", "weight": 185, "reps": 1}, {"exercise": "bench", "weight": 135, "reps": 10},
                            {"exercise": "deadlift", "weight": 225}]
    assert got["no_number"] is False                                   # a number was read after all


def test_no_number_from_the_model_starts_the_light_card(db, card, anthropic_stub):
    from workouts.calibrate import handle_pending_card_reply
    u = _pending(db)
    _model_says(anthropic_stub, {"lifts": [], "no_number": True})
    assert handle_pending_card_reply(u.id, "honestly ive only done like 2 classes with a bar") is True
    assert _anchors(db, u.id) == {}
    assert card, "the card went out"


def test_without_a_reading_the_pattern_reader_decides_as_before(db, card, anthropic_stub, monkeypatch):
    from workouts.calibrate import handle_pending_card_reply
    u = _pending(db)
    anthropic_stub.reply_with(lambda kw: "sorry, can't help" if "THEY REPLIED" in json.dumps(kw.get("messages")) else None)
    assert handle_pending_card_reply(u.id, "bench 95 for 8") is True
    bench = next(v for k, v in _anchors(db, u.id).items() if "bench" in k)
    assert (bench["weight"], bench["reps"]) == (95, 8)
    v = _pending(db)
    monkeypatch.setattr(config, "LIFT_ANSWER_MODEL_READ_ENABLED", False)
    n = len(anthropic_stub.calls)
    assert handle_pending_card_reply(v.id, "squat 135") is True
    assert len(anthropic_stub.calls) == n, "switched off: no model call"
    assert _anchors(db, v.id)["squat"]["weight"] == 135


def test_a_text_with_no_number_and_no_lift_is_not_sent_to_the_model(db, card, anthropic_stub):
    from workouts.lift_answer import read
    u = _pending(db)
    n = len(anthropic_stub.calls)
    assert read(u, "heaviest?", "what should i eat before") is None
    assert len(anthropic_stub.calls) == n
