"""The plan from facts (PLAN_FROM_FACTS_ENABLED; founder 2026-12-27).

"since it is the holidays and vacations, we're not really getting a real representation of their diet. so i feel like
perhaps we dont necessarily take just numbers from their logs, but more like patterns, habits, foods they eat, etc etc,
and pair that with our calculated number, combine it with the goal that they want, and combine it with their input to
get the actual number and plan."

With the switch on, the plan step hands the coach what the formula says they burn, what the goal needs and each day
with what code can tell about it, and no number of its own. Off, it is the step as it was.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

NOW = datetime(2026, 12, 31, 20, 0)                 # noon in Los Angeles on Dec 31
CLOSED = datetime(2026, 12, 25, 5, 53)              # setup closed 9:53pm on Dec 24, Los Angeles


@pytest.fixture
def plan(monkeypatch):
    for name, value in (("FIRST_PLAN_ENABLED", True), ("PLAN_FROM_FACTS_ENABLED", True), ("GOAL_RECORD_ENABLED", True),
                        ("WEEK_REVIEW_FACTS_ENABLED", True), ("EASY_NUMBERS_ENABLED", True),
                        ("TARGETS_FIT_PERSON_ENABLED", True)):
        monkeypatch.setattr(config, name, value, raising=False)


@pytest.fixture
def clock(monkeypatch):
    """The module's own clock at NOW, for what the tool does (it takes no `now`)."""
    import day_one
    monkeypatch.setattr(day_one, "_utcnow", lambda: NOW)


def _row(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


def _person(db, closed=CLOSED, **over):
    import day_one
    kw = dict(onboarding_step=3, user_timezone="America/Los_Angeles", age=24, gender="male", height_ft=5, height_in=10,
              weight_lbs=170, goal="fat_loss", experience="intermediate", workout_days="4", calorie_target=2400,
              protein_target=170, calorie_target_computed=2400, protein_target_computed=170, targets_source="computed")
    kw.update(over)
    u = make_user(db, **kw)
    day_one.start(u.id, now=closed)
    return _row(db, u.id)


def _eat(db, user, day: date, cal: int, pro: int = 100, *, hour: int = 13, logged_days_later: int = 0, items: int = 2):
    """`items` rows on a Los Angeles calendar day, at `hour` local (PST)."""
    from models import Meal
    at = datetime(day.year, day.month, day.day, hour, 0) + timedelta(hours=8)
    for i in range(items):
        when = at + timedelta(hours=i * 3)
        db.add(Meal(user_id=user.id, description=f"meal {i + 1}", calories=cal // items, protein_g=pro // items,
                    eaten_at=when, logged_at=when + timedelta(days=logged_days_later), source="text"))
    db.commit()


def _christmas_week(db, u):
    _eat(db, u, date(2026, 12, 24), 900, 40, hour=22, items=1)          # the two hours after setup
    _eat(db, u, date(2026, 12, 25), 3800, 160)                           # Christmas Day
    _eat(db, u, date(2026, 12, 26), 2300, 90, logged_days_later=1)       # typed in the next afternoon
    _eat(db, u, date(2026, 12, 27), 600, 20, items=1)                    # barely logged
    _eat(db, u, date(2026, 12, 29), 2500, 150)                           # nothing on the 28th
    _eat(db, u, date(2026, 12, 30), 2700, 170)


# ── off: the step as it was ───────────────────────────────────────────────────────────────────────────────────────

def test_off_the_step_hands_over_the_number_code_worked_out_as_before(db, plan, monkeypatch):
    import day_one
    monkeypatch.setattr(config, "PLAN_FROM_FACTS_ENABLED", False)
    u = _person(db, closed=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=6))
    from tests.tier1.test_first_plan_together import _days
    _days(db, u, [2900, 2950, 3000, 2900, 2950])
    block = day_one.context_block(_row(db, u.id), db)
    assert block.startswith("## TIME TO SET THEIR PLAN TOGETHER\n") and "The plan you'd propose: " in block
    assert "WHAT YOU HAVE TO GO ON" not in block and "It says they burn" not in block
    assert day_one.tools(_row(db, u.id)) == [day_one.SET_PLAN_TOOL] == day_one.tools()
    assert day_one.handle_set_plan(u.id, {"habits": ["a real breakfast"]}).startswith("ok: their plan is ")  # the old tool
    assert _row(db, u.id).targets_source == "plan"


def test_off_for_everyone_it_is_on_for_the_trial_list_only(db, plan, monkeypatch):
    import day_one
    monkeypatch.setattr(config, "PLAN_FROM_FACTS_ENABLED", False)
    me, other = _person(db), _person(db)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    assert "WHAT YOU HAVE TO GO ON" in day_one.context_block(_row(db, me.id), db, NOW)
    assert "WHAT YOU HAVE TO GO ON" not in day_one.context_block(_row(db, other.id), db, NOW)
    assert day_one.tools(_row(db, me.id)) == [day_one.SET_PLAN_FACTS_TOOL]
    assert day_one.tools(_row(db, other.id)) == [day_one.SET_PLAN_TOOL] == day_one.tools(None)


def test_without_the_plan_step_there_is_neither(db, plan, monkeypatch):
    import day_one
    monkeypatch.setattr(config, "FIRST_PLAN_ENABLED", False)
    assert day_one.tools() == [] and not day_one.from_facts(None)


# ── the facts ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_coach_is_shown_what_the_formula_says_they_burn_and_what_it_rests_on(db, plan):
    import day_one
    import macro_calculator as mc
    u = _person(db)
    t = mc.calculate_targets(u)
    block = day_one.context_block(_row(db, u.id), db, NOW)
    assert block.startswith("## THEIR NUMBERS ARE A STARTING POINT, NOT THE PLAN YET: WHAT YOU HAVE TO GO ON\n")
    assert "At the close they got 2,400 cal and 170g protein a day as a formula's starting point" in block
    assert "No number is worked out for you here" in block and "The plan you'd propose" not in block
    burn = int(round(t["tdee"] / 10.0) * 10)
    assert (f"- It says they burn about {burn:,} cal a day. That rests on 4 training days a week from their form; no "
            "step count is on file.") in block
    assert f"- For their goal (cutting) the formula's number is {t['calories']:,} cal and {t['protein']}g protein: 15% under that burn." in block
    assert "Don't work out a burn figure of your own." in block
    assert "- Every 500 cal a day under or over what they burn is about 1 lb a week." in block
    assert "under 18" not in block


def test_steps_on_file_are_named_as_what_the_figure_rests_on(db, plan):
    import day_one
    u = _person(db, avg_steps=9000)
    assert "That rests on about 9,000 steps a day and 4 training days a week on file." in day_one.context_block(_row(db, u.id), db, NOW)


def test_under_18_the_adult_figure_sits_beside_the_teen_one_and_the_number_on_file_gets_its_pace(db, plan):
    import day_one
    import macro_calculator as mc
    u = _person(db, age=16, height_in=8, workout_days="tue,wed,fri,sat,sun", goal="fat_loss,strength",
                experience="advanced", calorie_target=2700, protein_target=170, calorie_target_computed=3200,
                protein_target_computed=170, targets_source="user")
    t = mc.calculate_targets(u)
    b = t["basis"]
    assert b["teen"] and b["capped"] and b["tdee_adult"] < t["tdee"] < b["tdee_teen"] and b["training_days"] == 5
    block = day_one.context_block(_row(db, u.id), db, NOW)
    assert ("- They are under 18, where this figure is least certain: the adult equation gives about 3,060 for the same "
            "activity, the teen equation (growth included) about 4,390, and the app caps the teen figure at 15% above "
            "the adult one.") in block
    assert "10% under that burn, the app's rule for someone under 18." in block
    assert "- The number on file now is 2,700 cal and 170g protein (their own pick, or set for them by hand)." in block
    assert ("- Against that burn, 2,700 is about 820 a day under, about 1.6 lb a week down. Against the adult figure, "
            "about 360 a day under, about 0.7 lb a week down.") in block


def test_the_goal_its_date_and_what_a_pound_costs_by_then(db, plan):
    import day_one
    from models import WeightLog
    u = _person(db, goal_record={"destination": "get to about 165 for track season", "by": "2027-03-01",
                                 "by_label": "start of track season"})
    db.add(WeightLog(user_id=u.id, weight_lbs=170.0, weighed_at=datetime(2026, 12, 27, 16, 0)))
    db.commit()
    block = day_one.context_block(_row(db, u.id), db, NOW)
    # 60 days out: 3,500 / 60 is about 58, to the nearest 5
    assert ('- Going for: "get to about 165 for track season" by Mon Mar 1, 2027 (start of track season), 8 weeks out. '
            "Each pound to lose or gain by then is about 60 cal a day.") in block
    assert "- Weight: 170 lb at their last weigh-in (Dec 27); 1 weigh-in on file." in block


def test_with_no_goal_on_file_the_form_s_tick_and_the_form_s_weight_are_said_as_that(db, plan):
    import day_one
    u = _person(db)
    block = day_one.context_block(_row(db, u.id), db, NOW)
    assert "- No goal with a date is on file. On their form: fat loss." in block
    assert "- Weight: 170 lb from their form; no weigh-in on file." in block


# ── the days ──────────────────────────────────────────────────────────────────────────────────────────────────────

def test_each_day_is_on_its_own_line_with_what_code_can_tell_about_it(db, plan):
    import day_one
    u = _person(db)
    _christmas_week(db, u)
    block = day_one.context_block(_row(db, u.id), db, NOW)
    for line in ("- Thu Dec 24: 900 cal / 40g, 1 item, 10pm · setup day, setup closed at 9:53pm · Christmas Eve",
                 "- Fri Dec 25: 3,800 cal / 160g, 2 items, 1pm–4pm · Christmas Day",
                 "- Sat Dec 26: 2,300 cal / 90g, 2 items, 1pm–4pm · typed in a day or more later (2 of 2 items)",
                 "- Sun Dec 27: 600 cal / 20g, 1 item, 1pm · barely logged",
                 "- Mon Dec 28: nothing logged",
                 "- Tue Dec 29: 2,500 cal / 150g, 2 items, 1pm–4pm",
                 "- Wed Dec 30: 2,700 cal / 170g, 2 items, 1pm–4pm"):
        assert line in block, line
    assert "Dec 31" not in block.split("The days you have seen")[1].split("What to do")[0]      # today is not a day yet
    assert "A trip, a party, a buffet, being ill: you know those from what they told you" in block
    # the average is over the unmarked days only, and is called what was logged
    assert ("- 2 of the 6 days with food carry no mark. Across those 2: about 2,600 cal and 160g protein a day. That is "
            "what was logged on them, not yet \"how they eat\".") in block
    assert "(THE LAST 7 DAYS has the times and the foods)" in block


def test_a_late_dinner_logged_after_midnight_is_not_a_day_typed_in_later(db, plan):
    import day_one
    from models import Meal
    u = _person(db)
    eaten = datetime(2026, 12, 30, 7, 30)                                # 11:30pm on Dec 29, Los Angeles
    db.add(Meal(user_id=u.id, description="late dinner", calories=1900, protein_g=80, eaten_at=eaten,
                logged_at=eaten + timedelta(hours=2), source="photo"))
    db.commit()
    d = [x for x in day_one.days_seen(_row(db, u.id), db, CLOSED, NOW) if x["date"] == date(2026, 12, 29)][0]
    assert d["calories"] == 1900 and d["marks"] == []


def test_when_every_day_carries_a_mark_no_average_is_offered(db, plan):
    import day_one
    u = _person(db)
    _eat(db, u, date(2026, 12, 25), 3800, 160)
    _eat(db, u, date(2026, 12, 26), 2300, 90, logged_days_later=1)
    block = day_one.context_block(_row(db, u.id), db, NOW)
    assert "- None of the 2 days with food is free of a mark: there is no average here to call how they eat." in block
    assert "Across" not in block


def test_the_public_holidays():
    import day_one
    assert day_one.holiday(date(2026, 11, 26)) == "Thanksgiving" and day_one.holiday(date(2027, 11, 25)) == "Thanksgiving"
    assert day_one.holiday(date(2026, 11, 19)) is None and day_one.holiday(date(2026, 12, 26)) is None
    assert day_one.holiday(date(2027, 1, 1)) == "New Year's Day" and day_one.holiday(date(2026, 7, 4)) == "July 4th"


# ── watching, the talk, habits first, then the number ─────────────────────────────────────────────────────────────

def test_while_still_learning_them_the_coach_answers_from_the_facts_and_may_set_an_agreed_number(db, plan):
    import day_one
    u = _person(db)
    _eat(db, u, date(2026, 12, 25), 3800, 160)
    block = day_one.context_block(_row(db, u.id), db, NOW - timedelta(days=4))       # two days in
    assert block.startswith("## THEIR NUMBERS ARE A STARTING POINT, NOT THE PLAN YET: WHAT YOU HAVE TO GO ON\n")
    assert "You are still learning them." in block and "no changes to how they eat yet" in block
    assert "answer from the facts above, as estimates" in block
    assert "call set_plan with it, so the number on file is the one you said" in block
    assert "Bring the plan up in THIS reply" not in block


def test_after_enough_days_it_is_time_to_talk_and_the_setup_day_is_not_one_of_them(db, plan):
    import day_one
    u = _person(db)
    _eat(db, u, date(2026, 12, 24), 900, 40, hour=22, items=1)
    for d in (25, 26, 27, 28):
        _eat(db, u, date(2026, 12, d), 2500, 150)
    assert "TIME TO SET" not in day_one.context_block(_row(db, u.id), db, NOW - timedelta(days=2))   # four full days + setup
    _eat(db, u, date(2026, 12, 29), 2500, 150)
    block = day_one.context_block(_row(db, u.id), db, NOW - timedelta(days=1))
    assert block.startswith("## TIME TO SET THEIR PLAN TOGETHER: WHAT YOU HAVE TO GO ON\n")
    assert "Ask before you propose: what a normal week of eating looks like for them, and what they want to keep." in block
    assert "don't take a number from them. Agree two or three habits from what repeats, call set_plan with the habits" in block
    assert "Say where the number comes from and the pace it gives, as an estimate" in block
    assert "If you already raised it and they haven't answered, don't raise it again" in block


def test_habits_first_leave_the_step_open_for_the_number(db, plan, clock):
    import day_one
    u = _person(db)
    _christmas_week(db, u)
    out = day_one.handle_set_plan(u.id, {"habits": ["a real meal before training", "protein at the first meal"]})
    assert out.startswith("ok: habits set: a real meal before training; protein at the first meal. The number is still open")
    row = _row(db, u.id)
    st = row.features_introduced["day_one"]
    assert st["habits"]["items"] == ["a real meal before training", "protein at the first meal"] and not st["told_at"]
    assert day_one.is_open(row) and (row.calorie_target, row.targets_source) == (2400, "computed")
    block = day_one.context_block(row, db)
    assert block.startswith("## THEIR HABITS ARE SET; THE NUMBER IS STILL TO COME\n")
    assert "Habits you set with them on " in block and "a real meal before training; protein at the first meal." in block
    assert "- Coach the habits. Don't bring the number up" in block and "0 days since the habits carry no mark" in block
    assert "Bring it up in THIS reply" not in block


def test_the_number_comes_back_up_once_enough_unmarked_days_are_in(db, plan):
    import day_one
    from sqlalchemy.orm.attributes import flag_modified
    u = _person(db, closed=datetime(2026, 12, 20, 5, 0))
    feats = dict(u.features_introduced)
    feats["day_one"] = {**feats["day_one"], "habits": {"at": "2026-12-27T20:00:00", "items": ["a real breakfast"]}}
    u.features_introduced = feats
    flag_modified(u, "features_introduced")
    db.commit()
    for d in (26, 28, 29):
        _eat(db, u, date(2026, 12, d), 2500, 150)
    block = day_one.context_block(_row(db, u.id), db, NOW)                 # the 26th was before the habits: two since
    assert block.startswith("## THEIR HABITS ARE SET; THE NUMBER IS STILL TO COME\n") and "2 days since the habits" in block
    _eat(db, u, date(2026, 12, 30), 2600, 150)
    block = day_one.context_block(_row(db, u.id), db, NOW)
    assert block.startswith("## THEIR HABITS ARE SET; TIME FOR THE NUMBER\n")
    assert "You have seen 3 days since the habits with no mark. If those were their normal, it is time for the number." in block
    assert "say you want another normal week first, once, and leave it" in block


# ── set_plan ──────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_number_is_set_inside_the_rules_that_already_exist_and_says_what_it_was_built_from(db, plan, clock):
    import day_one
    import macro_calculator as mc
    u = _person(db)
    _christmas_week(db, u)
    t = mc.calculate_targets(u)
    lo, hi = mc.override_bounds(t["calories"])
    f = day_one.facts(_row(db, u.id), db)
    assert f["allowed"]["calories"] == (max(lo, mc.CALORIE_FLOOR), hi)          # two unmarked days: not yet "what they eat"
    assert day_one.handle_set_plan(u.id, {"calories": lo - 100}) == (
        f"error: {lo - 100:,} is outside what can be set for them ({lo:,} to {hi:,} cal). Offer a number inside that, "
        "or tell them what you want to see first.")
    assert _row(db, u.id).targets_source == "computed"
    out = day_one.handle_set_plan(u.id, {"calories": lo + 50, "protein_g": 160, "habits": ["no boba on rest days"],
                                         "built_from": "Dec 29 and 30 at home, the formula's 2,400, and he wants to keep dinner out"})
    burn = int(round(t["tdee"] / 10.0) * 10)
    assert out.startswith(f"ok: their plan is {lo + 50:,} cal and 160g protein a day, with these habits: no boba on rest "
                          f"days. On the formula's burn of about {burn:,} that is about ")
    assert "lb a week down" in out and "say it now, as an estimate" in out
    row = _row(db, u.id)
    assert (row.calorie_target, row.protein_target, row.targets_source) == (lo + 50, 160, "plan")
    assert not day_one.is_open(row) and day_one.context_block(row, db) is None
    plan_ = row.features_introduced["day_one"]["plan"]
    assert plan_["built_from"].startswith("Dec 29 and 30 at home") and plan_["habits"] == ["no boba on rest days"]
    assert plan_["seen"] == {"days": 4, "unmarked": 2, "unmarked_avg": None, "burn": int(t["tdee"]), "formula": t["calories"]}
    assert row.reported_intake == 0                                              # two days are not what they eat
    assert day_one.handle_set_plan(u.id, {"calories": lo + 50}).startswith("error: no plan is open")       # once
    assert mc.recompute_targets(u.id)["changed"] is False                        # a plan set together is left alone


def test_habits_set_earlier_go_on_the_plan_with_the_number(db, plan, clock):
    import day_one
    u = _person(db)
    _christmas_week(db, u)
    day_one.handle_set_plan(u.id, {"habits": ["a real breakfast", "walk after dinner"]})
    assert day_one.handle_set_plan(u.id, {"calories": 2400}).startswith(
        "ok: their plan is 2,400 cal and 170g protein a day, with these habits: a real breakfast; walk after dinner.")
    assert _row(db, u.id).features_introduced["day_one"]["plan"]["habits"] == ["a real breakfast", "walk after dinner"]


def test_what_set_plan_refuses(db, plan, clock):
    import day_one
    u = _person(db)
    assert day_one.handle_set_plan(u.id, {}).startswith("error: nothing to set")
    assert day_one.handle_set_plan(u.id, {"habits": ["a", "b", "c", "d"]}).startswith("error: 4 habits is too many")
    assert day_one.handle_set_plan(u.id, {"protein_g": 150}).startswith("error: protein alone is not a plan")
    assert day_one.handle_set_plan(u.id, {"calories": 2400, "protein_g": 20}).startswith("error: 20g is outside")
    assert day_one.handle_set_plan(u.id, {"calories": 900}).startswith("error: 900 is outside")
    assert day_one.is_open(_row(db, u.id)) and "habits" not in _row(db, u.id).features_introduced["day_one"]


def test_the_range_reaches_what_they_eat_on_their_normal_days(db, plan, clock):
    """Three or more unmarked days are what they eat: a plan may sit there (up for anyone, down for someone gaining),
    which is the step the old proposal took. Never under the floor."""
    import day_one
    import macro_calculator as mc
    cut = _person(db)
    t = mc.calculate_targets(cut)
    lo, hi = mc.override_bounds(t["calories"])
    assert day_one.allowed(cut, t) == day_one.allowed(cut, t, None)
    assert day_one.allowed(cut, t, hi + 600)["calories"] == (lo, hi + 600)       # cutting, eats far above: a first step down
    assert day_one.allowed(cut, t, lo - 400)["calories"] == (lo, hi)             # cutting, logs below: the range stands
    gain = _person(db, goal="muscle_building", weight_lbs=140)
    g = mc.calculate_targets(gain)
    glo, ghi = mc.override_bounds(g["calories"])
    assert day_one.allowed(gain, g, glo - 400)["calories"] == (max(glo - 400, mc.CALORIE_FLOOR), ghi)
    assert day_one.allowed(gain, g, 900)["calories"][0] == mc.CALORIE_FLOOR
    # … and it is used: three unmarked days at 3,400 let a cut start at 3,100
    for d in (27, 28, 29):
        _eat(db, cut, date(2026, 12, d), 3400, 150)
    f = day_one.facts(_row(db, cut.id), db, NOW)
    assert f["eaten"] == 3400 and f["allowed"]["calories"] == (lo, 3400)
    assert day_one.handle_set_plan(cut.id, {"calories": 3100}).startswith("ok: their plan is 3,100 cal")
    row = _row(db, cut.id)
    assert row.features_introduced["day_one"]["plan"]["seen"]["unmarked_avg"] == 3400
    assert row.reported_intake == 0            # an average code cannot vouch for is not written down as what they eat


def test_the_calculator_says_what_its_figure_rests_on():
    import macro_calculator as mc
    from types import SimpleNamespace as U
    adult = U(weight_lbs=170, height_ft=5, height_in=10, age=30, gender="male", workout_days="3", goal="fat_loss",
              experience="intermediate", avg_steps=11000, reported_intake=None, body_fat_pct=None)
    assert mc.calculate_targets(adult)["basis"] == {"steps": 11000, "training_days": 3, "teen": False}
    teen = U(weight_lbs=120, height_ft=5, height_in=4, age=15, gender="female", workout_days="2", goal="general_fitness",
             experience="none", avg_steps=None, reported_intake=None, body_fat_pct=None)
    b = mc.calculate_targets(teen)["basis"]
    assert b["teen"] and b["steps"] is None and set(b) == {"steps", "training_days", "teen", "tdee_adult", "tdee_teen", "capped"}
