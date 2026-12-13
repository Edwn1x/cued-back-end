"""During setup the model reads what a message means. Code's patterns store nothing.

Production 2026-12-09 (user 120). He put 5'10 and 170 lb on the sign-up form. Mid-setup he texted "What if my homie
does 80lbs dumbbells incline for 6 reps 2 sets". Code's pattern for "<n> lbs" ran before the model, stored 80 as
his body weight over the 170, and its reading beat the model's. Setup closed three days later with "2950 cal and
80g protein a day": the numbers for an 80 lb man.

The same patterns read "been sick for 3 days" as three training days, a roommate's height and weight as theirs,
and a goal weight as the current one. A pattern cannot tell whose number it is, so it no longer decides.
"""
from __future__ import annotations

import json

import pytest

from tests.tier1.test_berkeley_friend_onboarding import _is_extract, _new_signup


def _row(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


def _turn(db, anthropic_stub, message, model_reads: dict, **user_kw):
    import onboarding_agent as oa
    user = _new_signup(db, onboarding_step=2, **user_kw)
    anthropic_stub.reply_with(lambda kw: json.dumps(model_reads) if _is_extract(kw) else "ok got it. what do u usually eat")
    oa.handle_onboarding_reply(user, message)
    return _row(db, user.id)


def test_a_friends_dumbbells_do_not_replace_the_weight_he_gave_on_the_form(db, anthropic_stub, sms_capture):
    row = _turn(db, anthropic_stub, "What if my homie does 80lbs dumbbells incline for 6 reps 2 sets", {},
                height_ft=5, height_in=10, weight_lbs=170)
    assert (row.height_ft, row.height_in, row.weight_lbs) == (5, 10, 170)


@pytest.mark.parametrize("message,pattern_would_store", [
    ("What if my homie does 80lbs dumbbells incline for 6 reps 2 sets", {"weight_lbs": 80.0}),
    ("i bench 225 lbs", {"weight_lbs": 225.0}),
    ("my best deadlift is 140 kg", {"weight_lbs": 309.0}),
    ("i want to get down to 150 lbs", {"weight_lbs": 150.0}),
    ("my roommate is 6'4 and like 230", {"height_ft": 6, "height_in": 4, "weight_lbs": 230.0}),
    ("been sick for 3 days", {"workout_days": "3"}),
    ("ran 5 days in a row then crashed", {"workout_days": "5"}),
])
def test_what_a_pattern_matches_is_not_stored_when_the_model_reads_nothing_about_them(db, anthropic_stub, sms_capture,
                                                                                    message, pattern_would_store):
    from onboarding_agent import parse_stats
    assert parse_stats(message) == pattern_would_store          # the pattern still matches; it just no longer decides
    row = _turn(db, anthropic_stub, message, {})
    assert (row.height_ft, row.weight_lbs, row.workout_days) == (None, None, None)


@pytest.mark.parametrize("message,model_reads,want", [
    ("145 lbs", {"weight_lbs": 145}, (None, None, 145.0)),
    ("around 61 kg", {"weight_kg": 61}, (None, None, 134.5)),
    ("168 and 50", {"height_cm": 168, "weight_kg": 50}, (5, 6, 110.0)),
    ("my homie curls 80 lbs, im 170", {"weight_lbs": 170}, (None, None, 170.0)),
    ("im 5 ft 10, 180 pounds", {"height_ft": 5, "height_in": 10, "weight_lbs": 180}, (5, 10, 180.0)),
])
def test_what_the_model_reads_as_theirs_is_stored_and_code_does_the_units(db, anthropic_stub, sms_capture, message, model_reads, want):
    row = _turn(db, anthropic_stub, message, model_reads)
    assert (row.height_ft, row.height_in) == want[:2]
    assert row.weight_lbs == pytest.approx(want[2], abs=0.6)


def test_a_stat_riding_with_a_meal_is_read_by_the_model_too(db, anthropic_stub, monkeypatch):
    import onboarding_agent as oa
    import onboarding_meals
    user = _new_signup(db, onboarding_step=2, height_ft=5, height_in=10, weight_lbs=170)
    calls = []

    def _handler(kw):
        calls.append(1)
        return "{}"
    anthropic_stub.reply_with(_handler)
    assert onboarding_meals.absorb_stats(user.id, "had a burrito and benched 185 lbs") == {}
    assert _row(db, user.id).weight_lbs == 170 and len(calls) == 1
    assert onboarding_meals.absorb_stats(user.id, "had a burrito and a coke") == {} and len(calls) == 1   # nothing stat-like: no call
    anthropic_stub.reply_with(lambda kw: json.dumps({"weight_lbs": 172}))
    assert onboarding_meals.absorb_stats(user.id, "had a burrito, im 172 lbs now btw") == {"weight_lbs": 172}
    assert _row(db, user.id).weight_lbs == 172


def test_the_extractor_is_told_whose_weight_counts():
    import inspect
    import onboarding_agent as oa
    src = inspect.getsource(oa._extract_data_from_message)
    assert "THEIR OWN BODY WEIGHT" in src and "80lbs dumbbells" in src
