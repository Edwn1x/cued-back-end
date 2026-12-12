"""A weight they lift is not their body weight.

Production 2026-12-09 (user 120), mid-setup, never having said what he weighs: "What if my homie does 80lbs dumbbells
incline for 6 reps 2 sets". Code's pattern for "<n> lbs" stored 80 as his body weight before the model saw the
sentence, and code's reading beat the model's. Three days later setup closed with "2950 cal and 80g protein a day"
for a 5'10" man: the numbers for someone who weighs 80 lb.

A weight with no height beside it is now the model's to read in context. Code keeps the arithmetic.
"""
from __future__ import annotations

import json

import pytest

from tests.tier1.test_berkeley_friend_onboarding import _is_extract, _new_signup


def _row(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


def _turn(db, anthropic_stub, message, extractor_says: dict, **user_kw):
    import onboarding_agent as oa
    user = _new_signup(db, onboarding_step=2, **user_kw)
    anthropic_stub.reply_with(lambda kw: json.dumps(extractor_says) if _is_extract(kw) else "ok got it. what do u usually eat")
    oa.handle_onboarding_reply(user, message)
    return _row(db, user.id)


@pytest.mark.parametrize("message", [
    "What if my homie does 80lbs dumbbells incline for 6 reps 2 sets",
    "i bench 225 lbs",
    "my best deadlift is 140 kg",
    "lost 65 lbs since last year",
])
def test_a_number_with_a_unit_is_not_stored_unless_the_model_reads_it_as_their_body(db, anthropic_stub, sms_capture, message, caplog):
    import logging
    caplog.set_level(logging.INFO)
    row = _turn(db, anthropic_stub, message, {})
    assert row.weight_lbs is None
    assert "ONBOARDING_WEIGHT_NOT_THEIRS" in caplog.text


@pytest.mark.parametrize("message,says,want", [
    ("145 lbs", {"weight_lbs": 145}, 145.0),
    ("i'm about 172.5 pounds rn", {"weight_lbs": 172.5}, 172.5),
    ("around 61 kg", {"weight_kg": 61}, 134.5),
])
def test_their_own_weight_is_stored_with_codes_arithmetic(db, anthropic_stub, sms_capture, message, says, want):
    row = _turn(db, anthropic_stub, message, says)
    assert row.weight_lbs == pytest.approx(want, abs=0.6)


def test_when_the_model_reads_a_different_number_as_theirs_that_one_is_stored(db, anthropic_stub, sms_capture):
    row = _turn(db, anthropic_stub, "my homie curls 80 lbs, im 170", {"weight_lbs": 170})
    assert row.weight_lbs == 170


def test_beside_a_height_it_is_still_codes_and_needs_no_model(db, anthropic_stub, sms_capture):
    row = _turn(db, anthropic_stub, "I weight 50 kg and 168 cm for height", {})
    assert (row.height_ft, row.height_in, row.weight_lbs) == (5, 6, 110.0)
    row = _turn(db, anthropic_stub, "5'10 and 165 lbs", {}, phone="+15550000091")
    assert (row.height_ft, row.height_in, row.weight_lbs) == (5, 10, 165.0)


def test_a_weight_already_on_file_is_not_replaced_by_a_lift(db, anthropic_stub, sms_capture):
    import onboarding_agent as oa
    user = _new_signup(db, onboarding_step=2)
    oa._store_extracted_data(user.id, {"height_ft": 5, "height_in": 10, "weight_lbs": 170})
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "nice. what do u usually eat")
    oa.handle_onboarding_reply(_row(db, user.id), "hit 185 lbs for 5 on bench today")
    assert _row(db, user.id).weight_lbs == 170


def test_the_extractor_is_told_what_counts(db):
    import inspect
    import onboarding_agent as oa
    src = inspect.getsource(oa)
    assert "THEIR OWN BODY WEIGHT" in src and "80lbs dumbbells" in src
