"""Targets that fit the person (TARGETS_FIT_PERSON_ENABLED; founder, 2026-12-07).

Two sign-ups on the first weekend of the new coach were handed a first number that ran high:

  user 108: 5'0", 140 lb, 19, sex "prefer not to say", "go to gym 6-9pm depending on the day", eats about 2150, wants
            to lose 15 lb  →  2500 cal
  user 110: 5'0", 118 lb, 25, female, "then workout in the afternoon/evening", had been eating 1000  →  2000 cal

Three inputs did it, not the deficit rule: a sex that was not given was computed as male; "depending on the day"
was stored as all seven days, which switches to the formula built for athletes; and on a cut what they say they
eat was ignored. And when user 108 asked for 100 g of protein, 15% of the computed number made 110 g "the lowest I
can set it", explained as "the app only lets me".

With the switch on:
  - sex not given: halfway between the two formulas, and the number is given with what that choice does
  - "most days" / "depends": four days assumed, said in the summary, asked about
  - on a cut the first number starts at what they eat now, when that sits between a safe floor and the formula
  - a protein pick is bounded by their size and goal, explained as a coach would
  - two weeks after a lower pick, if they are eating well above it, the coach offers once to raise it
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "TARGETS_FIT_PERSON_ENABLED", True)


class _U:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def __getattr__(self, k):
        return None


U108 = dict(age=19, gender="prefer_not_to_say", height_ft=5, height_in=0, weight_lbs=140.0, avg_steps=20000,
            experience="advanced", goal="fat_loss", workout_days="4", reported_intake=2150)
U110 = dict(age=25, gender="female", height_ft=5, height_in=0, weight_lbs=118.0, experience="advanced",
            goal="fat_loss,muscle_building", workout_days="4", reported_intake=1000)


def _calc(**kw):
    import macro_calculator as mc
    return mc.calculate_targets(_U(**kw))


# ── sex not given ────────────────────────────────────────────────────────────

def test_sex_not_given_sits_halfway_between_the_two_formulas():
    male, female = _calc(**{**U108, "gender": "male"}), _calc(**{**U108, "gender": "female"})
    mid = _calc(**U108)
    assert female["bmr"] < mid["bmr"] < male["bmr"]
    assert abs(mid["bmr"] - (male["bmr"] + female["bmr"]) / 2) <= 1
    assert mid["sex_assumed"] == "midpoint" and male["sex_assumed"] is None and female["sex_assumed"] is None
    assert _calc(**{**U108, "gender": None})["sex_assumed"] == "midpoint"


def test_switched_off_sex_not_given_is_the_male_formula_as_before(monkeypatch):
    monkeypatch.setattr(config, "TARGETS_FIT_PERSON_ENABLED", False)
    assert _calc(**U108)["bmr"] == _calc(**{**U108, "gender": "male"})["bmr"]
    assert _calc(**U108)["sex_assumed"] is None


def test_the_number_is_given_with_what_the_choice_does(db):
    import macro_calculator as mc
    import onboarding_agent as oa
    u = make_user(db, onboarding_step=2, **{**U108, "reported_intake": 0})
    said = oa.numbers_sentence(u, mc.calculate_targets(u))
    assert "ur sex changes that number by about" in said and "halfway between the two" in said
    assert "Tell me if you want it exact" in said
    known = make_user(db, phone="+15550007771", onboarding_step=2, **{**U108, "gender": "female", "reported_intake": 0})
    assert "halfway" not in oa.numbers_sentence(known, mc.calculate_targets(known))


def test_when_they_tell_the_coach_their_sex_the_numbers_are_recomputed(db):
    from agent_tools import dispatch_tool, set_targets_tool
    from models import User
    import macro_calculator as mc
    u = make_user(db, onboarding_step=3, **U108)
    t = mc.calculate_targets(u)
    u.calorie_target, u.protein_target, u.targets_source = t["calories"], t["protein"], "computed"
    db.commit()
    assert "sex" in set_targets_tool()["input_schema"]["properties"]
    out = dispatch_tool("set_targets", {"sex": "female"}, u.id)
    db.expire_all()
    row = db.get(User, u.id)
    assert out.startswith("ok: recorded sex female") and row.gender == "female"
    assert row.calorie_target == mc.calculate_targets(row)["calories"] <= t["calories"]


# ── training days ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,vague", [
    ("I do omad I ate all my cals at night I go to bed very late 3-4 wake up at 9 go to gym 6-9pm depending on the day "
     "and I get at least 20k steps", True),                                                    # user 108
    ("lifting most days", True), ("i train whenever i can honestly", True),
    ("i go to the gym every day", False), ("gym 5 days a week depending on classes", False),
    ("i lift mon wed fri", False), ("it depends", False), ("most days i eat like trash", False),
])
def test_how_often_said_vaguely(text, vague):
    import onboarding_agent as oa
    assert oa.vague_training_days(text) is vague


def test_every_day_invented_by_the_extractor_is_caught():
    """User 110: "... and then workout in the afternoon/evening ..." was stored as mon through sun."""
    import onboarding_agent as oa
    said = "I usually eat broccoli + eggs or chicken for lunch and then workout in the afternoon/evening"
    assert oa.invented_every_day("mon,tue,wed,thu,fri,sat,sun", said) is True
    assert oa.invented_every_day("mon,tue,wed,thu,fri,sat,sun", "i train every day") is False
    assert oa.invented_every_day("mon,wed,fri", said) is False
    assert oa.invented_every_day("mon,tue,wed,thu,fri,sat,sun", "mon through sun, 7 days") is False


def test_four_days_are_assumed_said_in_the_summary_and_asked_about(db, anthropic_stub, sms_capture):
    import onboarding_agent as oa
    from models import User
    anthropic_stub.reply_with(lambda kw: '{"workout_days": "mon,tue,wed,thu,fri,sat,sun"}')
    u = make_user(db, onboarding_step=2, workout_days=None, **{k: v for k, v in U108.items() if k != "workout_days"})
    oa.absorb_turn(u, "wake up at 9 go to gym 6-9pm depending on the day")
    db.expire_all()
    row = db.get(User, u.id)
    assert row.workout_days == "4" and oa.training_days_estimated(row) is True
    summary = oa._build_confirmation_summary(row)
    assert "training 4 days a week" in summary and "(my guess, tell me which days it usually is)" in summary
    # named days replace the guess
    anthropic_stub.reply_with(lambda kw: '{"workout_days": "mon,wed,fri"}')
    oa.absorb_turn(row, "usually mon wed fri")
    db.expire_all()
    row = db.get(User, u.id)
    assert row.workout_days == "mon,wed,fri" and oa.training_days_estimated(row) is False


def test_days_they_already_gave_are_not_replaced_by_a_guess(db, anthropic_stub, sms_capture):
    import onboarding_agent as oa
    from models import User
    anthropic_stub.reply_with(lambda kw: "{}")
    u = make_user(db, onboarding_step=2, **{**U108, "workout_days": "mon,wed,fri"})
    oa.absorb_turn(u, "i go to the gym whenever i can")
    db.expire_all()
    assert db.get(User, u.id).workout_days == "mon,wed,fri"


def test_four_days_is_not_the_athlete_formula():
    assert _calc(**U110)["bmr_formula"] == "mifflin"
    assert _calc(**{**U110, "workout_days": "mon,tue,wed,thu,fri,sat,sun"})["bmr_formula"] == "ten_haaf"
    assert _calc(**U110)["calories"] <= 1750                                  # she was handed 2000


def test_telling_the_coach_the_real_count_recomputes(db):
    from agent_tools import dispatch_tool
    from models import User
    import macro_calculator as mc
    u = make_user(db, onboarding_step=3, **{**U110, "reported_intake": 0})
    u.features_introduced = {"training_days_estimated": {"words": "most days"}}
    t = mc.calculate_targets(u)
    u.calorie_target, u.protein_target, u.targets_source = t["calories"], t["protein"], "computed"
    db.commit()
    out = dispatch_tool("set_targets", {"training_days": 6}, u.id)
    db.expire_all()
    row = db.get(User, u.id)
    assert out.startswith("ok: recorded 6 training days a week") and row.workout_days == "6"
    assert "training_days_estimated" not in (row.features_introduced or {})
    assert row.calorie_target > t["calories"] and "moved from" in out


# ── a cut starts at what they eat ────────────────────────────────────────────

def test_on_a_cut_the_first_number_is_what_they_eat_when_that_is_between_the_floor_and_the_formula():
    t = _calc(**{**U110, "reported_intake": 1500})
    assert t["calories"] == 1500 and t["cut_from_intake"]["full_calories"] > 1500
    assert t["protein"] >= 80


def test_below_the_floor_the_formula_stands():
    """User 110 had been eating 1000 a day. That is not a starting point."""
    t = _calc(**U110)
    assert t["cut_from_intake"] is None and t["calories"] >= 1650


def test_above_the_formula_nothing_changes():
    t = _calc(**{**U110, "reported_intake": 2600})
    assert t["cut_from_intake"] is None and t["calories"] == _calc(**{**U110, "reported_intake": 0})["calories"]


def test_user_108_is_not_told_to_eat_more_than_they_do():
    t = _calc(**U108)
    assert t["calories"] <= 2150                                              # they were handed 2500


def test_a_gain_still_ramps_up_as_before():
    t = _calc(age=21, gender="male", height_ft=5, height_in=10, weight_lbs=150.0, experience="beginner",
              goal="muscle_building", workout_days="4", reported_intake=2000)
    assert t["ramp"] and t["cut_from_intake"] is None


def test_the_summary_says_where_the_cut_starts(db):
    import macro_calculator as mc
    import onboarding_agent as oa
    u = make_user(db, onboarding_step=2, **{**U110, "reported_intake": 1500})
    said = oa.numbers_sentence(u, mc.calculate_targets(u))
    assert "You said you eat about 1500 cal now, so we start right there: 1500 cal" in said
    assert "the scale tells us where to go from there" in said and "we adjust in a few weeks" not in said


# ── protein ──────────────────────────────────────────────────────────────────

def _with_targets(db, **over):
    import macro_calculator as mc
    u = make_user(db, onboarding_step=3, **{**U108, **over})
    t = mc.calculate_targets(u)
    u.calorie_target, u.protein_target, u.targets_source = t["calories"], t["protein"], "computed"
    u.calorie_target_computed, u.protein_target_computed = t["calories"], t["protein"]
    db.commit()
    return u, t


def test_a_protein_pick_is_bounded_by_their_size_and_goal(db):
    """User 108, 2026-12-06: "My protein goal is only 100g" → "The lowest I can set it is 110g ... The app only let's
    me move your target about 15% from the number it works out for you"."""
    from agent_tools import dispatch_tool
    from models import User
    import macro_calculator as mc
    u, t = _with_targets(db)
    lo, hi = mc.protein_pick_bounds(u, t)
    assert lo == 90 and hi >= 150                                             # 0.7 g per lb of a 128 lb reference weight
    out = dispatch_tool("set_targets", {"protein_g": 100}, u.id)
    db.expire_all()
    row = db.get(User, u.id)
    assert "ok: set protein 100" in out and row.protein_target == 100 and row.targets_source == "user"
    assert (row.features_introduced or {}).get("protein_pick_at")


def test_too_low_is_refused_in_a_coachs_words_not_the_apps(db):
    from agent_tools import dispatch_tool, set_targets_tool
    u, _t = _with_targets(db)
    out = dispatch_tool("set_targets", {"protein_g": 60}, u.id)
    assert out.startswith("error: protein 60g was not set")
    assert "protects muscle at their size while they are cutting is about 90g" in out and "Offer 90g" in out
    assert "15%" not in out and "band —" not in out
    d = set_targets_tool()["description"]
    assert "15%" not in d and "NEVER mention a band, a percentage, 'the app'" in d


def test_not_cutting_the_floor_is_lower(db):
    import macro_calculator as mc
    u, t = _with_targets(db, goal="muscle_building", gender="male", reported_intake=0)
    assert mc.protein_pick_bounds(u, t)[0] == 80                              # 0.55 g/lb would be 70: the minimum holds


def test_calories_keep_their_existing_limit(db):
    from agent_tools import dispatch_tool
    u, t = _with_targets(db)
    out = dispatch_tool("set_targets", {"calories": t["calories"] - 900}, u.id)
    assert "error: calories" in out and "nearest allowed" in out


def test_switched_off_the_tool_and_the_limit_are_as_before(db, monkeypatch):
    from agent_tools import dispatch_tool, set_targets_tool, SET_TARGETS_TOOL
    u, t = _with_targets(db)
    monkeypatch.setattr(config, "TARGETS_FIT_PERSON_ENABLED", False)
    assert set_targets_tool() is SET_TARGETS_TOOL
    out = dispatch_tool("set_targets", {"protein_g": 100}, u.id)
    assert "outside the 15% band" in out


# ── two weeks on ─────────────────────────────────────────────────────────────

def _meals(db, user, grams_per_day, days, since):
    from models import Meal
    for i in range(days):
        at = since + timedelta(days=i, hours=20)
        for _ in range(2):
            db.add(Meal(user_id=user.id, eaten_at=at, logged_at=at, description="meal", calories=700,
                        protein_g=grams_per_day / 2))
    db.commit()


def test_two_weeks_after_a_lower_pick_the_coach_is_told_they_already_eat_more(db):
    import adaptive_targets as at
    from models import User
    u, t = _with_targets(db)
    picked = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(days=15)
    u.protein_target, u.targets_source = 100, "user"
    u.features_introduced = {"protein_pick_at": picked.isoformat()}
    db.commit()
    _meals(db, u, 126, 8, picked)
    db.expire_all()
    note = at.protein_pick_note(db.get(User, u.id), db)
    assert note.startswith("## THEIR PROTEIN PICK, TWO WEEKS ON") and "They chose 100g" in note
    assert "averaged 126g" in note and "offer ONCE" in note and "set_targets only on their yes" in note


@pytest.mark.parametrize("days_ago,grams,logged", [(6, 126, 8), (15, 105, 8), (15, 126, 3), (30, 126, 8)])
def test_nothing_is_said_too_early_too_late_or_without_the_evidence(db, days_ago, grams, logged):
    import adaptive_targets as at
    from models import User
    u, _t = _with_targets(db)
    picked = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(days=days_ago)
    u.protein_target, u.targets_source = 100, "user"
    u.features_introduced = {"protein_pick_at": picked.isoformat()}
    db.commit()
    _meals(db, u, grams, min(logged, days_ago), picked)
    db.expire_all()
    assert at.protein_pick_note(db.get(User, u.id), db) == ""
