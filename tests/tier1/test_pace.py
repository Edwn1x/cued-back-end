"""The pace, set with the person (PACE_WITH_PERSON_ENABLED; founder 2026-12-28).

A goal weight and its date are saved when the person states them; code works back to what that needs; three paces
(steady, firm, hard) decide the bottom of the range set_targets and set_plan take; the hard pace is locked behind a
recorded sit-down and a yes that arrives after it (and, under 18, two weeks of weigh-ins); with a pace agreed the
block names the days that missed the number; and a tripped wire steps the pace down. Off, everything is as it was.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

import config
from tests.factories import make_user

NOW = datetime(2027, 1, 20, 20, 0)                  # noon in Los Angeles, Wed Jan 20
TODAY = date(2027, 1, 20)
GOAL_BY = date(2027, 3, 31)                         # ten weeks out


@pytest.fixture
def on(monkeypatch):
    import pace
    for name, value in (("PACE_WITH_PERSON_ENABLED", True), ("TARGETS_FIT_PERSON_ENABLED", True),
                        ("FIRST_PLAN_ENABLED", True), ("PLAN_FROM_FACTS_ENABLED", True)):
        monkeypatch.setattr(config, name, value, raising=False)
    monkeypatch.setattr(pace, "_utcnow", lambda: NOW)


@pytest.fixture
def at(monkeypatch):
    """Move the module's clock (the tools take no `now`)."""
    import pace

    def _set(now):
        monkeypatch.setattr(pace, "_utcnow", lambda: now)
    return _set


def _row(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


def _make(db, **over):
    import macro_calculator as mc
    kw = dict(age=28, gender="male", height_ft=5, height_in=10, weight_lbs=200, goal="fat_loss", workout_days="4",
              experience="intermediate", targets_source="computed")
    kw.update(over)
    u = make_user(db, **kw)
    t = mc.calculate_targets(u)
    u.calorie_target, u.protein_target = t["calories"], t["protein"]
    u.calorie_target_computed, u.protein_target_computed = t["calories"], t["protein"]
    db.commit()
    return _row(db, u.id), t


def _adult(db, **over):
    return _make(db, **over)


def _teen(db, **over):
    return _make(db, **{**dict(age=16, weight_lbs=150, height_in=8, workout_days="5"), **over})


def _said(db, user, body: str, when: datetime = NOW - timedelta(minutes=5)) -> int:
    from models import Message
    m = Message(user_id=user.id, direction="in", body=body, created_at=when, message_type="freeform")
    db.add(m)
    db.commit()
    return m.id


def _weigh(db, user, days_ago: int, lbs: float, now: datetime = NOW):
    from models import WeightLog
    db.add(WeightLog(user_id=user.id, weight_lbs=lbs, weighed_at=now - timedelta(days=days_ago, hours=5)))
    db.commit()


def _two_weeks_of_weighins(db, user, lbs: float = 150.0):
    for d in (14, 12, 10, 8, 6, 4, 2, 0):
        _weigh(db, user, d, lbs)


def _eat(db, user, day: date, cal: int, items: int = 2):
    from models import Meal
    start = datetime(day.year, day.month, day.day, 13, 0) + timedelta(hours=8)
    for i in range(items):
        when = start + timedelta(hours=3 * i)
        db.add(Meal(user_id=user.id, description=f"meal {i + 1}", calories=cal // items, protein_g=40,
                    eaten_at=when, logged_at=when, source="text"))
    db.commit()


def _goal(user, weight: float, by: date = GOAL_BY) -> str:
    import pace
    return pace.handle_set_pace(user.id, {"goal_weight_lbs": weight, "goal_date": by.isoformat()})


TALK = {"needs_per_week": "about a pound a week to make 141 by the end of March",
        "cost": "smaller dinners, no snacking after practice, hungrier in the evenings",
        "tripwires": "weight falling too fast two weeks running, lifts dropping, feeling weak or sleeping badly",
        "end_date": "2027-03-03"}


# ── switched off: today ───────────────────────────────────────────────────────────────────────────────────────────

def test_off_nothing_changes(db, monkeypatch):
    import day_one
    import macro_calculator as mc
    import pace
    assert config.PACE_WITH_PERSON_ENABLED is False
    monkeypatch.setattr(config, "TARGETS_FIT_PERSON_ENABLED", True, raising=False)
    for u, t in (_adult(db), _teen(db)):
        # a pace on file from a time the switch was on changes nothing once it is off
        u.features_introduced = {"pace": {"goal": {"weight": 120, "by": GOAL_BY.isoformat()}, "level": "hard",
                                          "agreed_at": NOW.isoformat(), "until": GOAL_BY.isoformat()}}
        db.commit()
        u = _row(db, u.id)
        lo, hi = mc.override_bounds(t["calories"])
        assert mc.calorie_pick_bounds(u, t) == (lo, hi, t["calories"], None)
        assert day_one.allowed(u, t)["calories"] == (max(lo, mc.CALORIE_FLOOR), hi)
        r = mc.apply_target_override(u.id, calories=lo - 50)
        assert r["rejected"]["calories"] == {"asked": lo - 50, "min": lo, "max": hi, "computed": t["calories"]}
        assert mc.apply_target_override(u.id, calories=lo)["accepted"] == {"calories": lo}
        assert pace.context_block(u, db, NOW) is None and pace.tools(u) == [] and pace.settle(u, db, NOW) is None
        assert pace.handle_set_pace(u.id, {"level": "firm"}) == "error: not available"
        assert pace.handle_pace_talk(u.id, dict(TALK)) == "error: not available"
    assert pace.tools() == []


def test_off_the_set_targets_refusal_reads_as_before(db):
    import macro_calculator as mc
    from agent_tools import handle_set_targets
    u, t = _adult(db)
    lo, hi = mc.override_bounds(t["calories"])
    out = handle_set_targets(u.id, {"calories": lo - 100})
    assert f"is outside the 15% band — nearest allowed {lo}–{hi}" in out


def test_on_for_the_trial_list_only(db, monkeypatch):
    import agent_loop
    import pace
    me, _ = _adult(db)
    other, _ = _adult(db)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    assert pace.on(me) and not pace.on(other) and not pace.on()
    assert [t["name"] for t in pace.tools(me)] == ["set_pace", "pace_talk"] and pace.tools(other) == []
    names = lambda u: {t["name"] for t in agent_loop.reply_tools(u)}        # noqa: E731
    assert {"set_pace", "pace_talk"} <= names(me) and not {"set_pace", "pace_talk"} & names(other)
    assert pace.handle_set_pace(other.id, {"goal_weight_lbs": 180}) == "error: not available"


def test_the_tools_are_dispatched(db, on):
    from agent_tools import dispatch_tool
    u, _ = _adult(db)
    out = dispatch_tool("set_pace", {"goal_weight_lbs": 186, "goal_date": GOAL_BY.isoformat()}, u.id)
    assert out.startswith("ok: saved their goal: 186 lb by Wed Mar 31")
    assert dispatch_tool("pace_talk", {}, u.id).startswith("error: the talk is not finished")


# ── the arithmetic ────────────────────────────────────────────────────────────────────────────────────────────────

def test_work_back_from_the_goal_and_the_date():
    import pace
    wb = pace.work_back(200, 186, 70, 2800, 2400)
    assert wb == {"to_go": 14.0, "weeks": 10.0, "need_lb": 1.4, "need_pct": 0.7, "need_gap": 700,
                  "need_calories": 2100, "number_lb": 0.8, "number_lands": 192.0}
    assert "number_lb" not in pace.work_back(200, 186, 70, 2800)


def test_each_pace_for_an_adult():
    import pace
    # 200 lb: 0.5% is 1 lb a week (500 a day), 0.75% is 1.5 lb (750), 1% is 2 lb (1,000)
    assert [pace.lb_per_week(x, False, 200, 2800) for x in pace.LEVELS] == [1.0, 1.5, 2.0]
    assert [pace.lowest(x, False, 200, 2800) for x in pace.LEVELS] == [2300, 2050, 1800]
    # the floor holds a small person's hard pace: 130 lb on an 1,800 burn is 1,150 by the percent alone.
    # Resting about 1,300: 90% of it is under the backstop, so 1,200; firm and steady stop at resting burn.
    assert pace.lowest("hard", False, 130, 1800, 1305) == config.PACE_FLOOR_BACKSTOP == 1200
    assert pace.lowest("firm", False, 130, 1700, 1305) == 1310          # 1,220 by the percent alone
    # nothing on file to work a resting burn from: today's flat floor
    assert pace.lowest("hard", False, 130, 1800) == 1400


def test_each_pace_for_someone_under_18():
    import pace
    # 150 lb on a 3,000 burn. steady: 10% under. firm: 0.6% (450 a day) is exactly 15% under (450).
    # hard: 0.75% (562 a day) is stricter than 20% under (600), and well short of the adult 1% (750).
    assert config.PACE_UNDER_18 == {"firm": 0.6, "hard": 0.75}
    assert [pace.lowest(x, True, 150, 3000) for x in pace.LEVELS] == [2700, 2550, 2440]
    # on a higher burn the percent of bodyweight is the stricter one: firm is a real step from steady
    assert [pace.lowest(x, True, 150, 3340) for x in pace.LEVELS] == [3010, 2890, 2780]
    assert pace.lowest("hard", True, 150, 3000) > pace.lowest("hard", False, 150, 3000) == 2250
    # a heavier teen on a lower burn: the share of burn is the stricter one (15% of 2,400 = 360 < 0.6% of 220 = 660)
    assert pace.lowest("firm", True, 220, 2400) == 2040 and pace.lowest("hard", True, 220, 2400) == 1920
    assert pace.lb_per_week("hard", True, 150, 3000) == pytest.approx(1.125)


# ── the floor is the person's own ─────────────────────────────────────────────────────────────────────────────────

def test_the_floor_is_a_share_of_resting_burn_and_every_number_is_a_constant(monkeypatch):
    import pace
    assert config.PACE_FLOOR_SHARE_OF_RESTING == {"steady": 1.0, "firm": 1.0, "hard": 0.90}
    assert config.PACE_FLOOR_SHARE_OF_RESTING_UNDER_18 == {"steady": 1.0, "firm": 1.0, "hard": 1.0}
    assert [pace.floor_for(x, False, 1900) for x in pace.LEVELS] == [1900, 1900, 1710]
    assert [pace.floor_for(x, True, 1900) for x in pace.LEVELS] == [1900, 1900, 1900]
    assert pace.floor_for("hard", False, 1300) == 1200 and pace.floor_for("steady", False, 1300) == 1300
    assert pace.floor_for("hard", False, None) == 1400
    monkeypatch.setattr(config, "PACE_FLOOR_SHARE_OF_RESTING", {"steady": 1.0, "firm": 0.95, "hard": 0.85})
    monkeypatch.setattr(config, "PACE_FLOOR_BACKSTOP", 1300)
    assert [pace.floor_for(x, False, 1900) for x in pace.LEVELS] == [1900, 1810, 1620]
    assert pace.floor_for("hard", False, 1300) == 1300


def test_resting_burn_is_the_plain_resting_equation_for_everyone(db, on):
    import pace
    u, t = _adult(db, gender="female", height_ft=5, height_in=4, weight_lbs=130, workout_days="3")
    assert round(pace.resting(u)) == round(t["bmr"]) == 1305            # an adult: the bmr the formula works out
    teen, tt = _teen(db)
    # under 18 the formula's `bmr` is the sedentary requirement, not a resting figure: the floor uses the resting one
    assert round(pace.resting(teen)) == 1685 and tt["bmr"] > pace.resting(teen) + 300
    assert pace.person(teen, db, tt, NOW)["resting"] == pace.resting(teen)
    athlete, at_ = _adult(db, workout_days="6", experience="advanced")
    assert pace.resting(athlete) <= at_["bmr"]                           # the athlete formula never lowers the floor


def test_a_small_adult_on_hard_can_be_set_to_1200_and_not_to_900(db, on):
    import day_one
    import macro_calculator as mc
    import pace
    from agent_tools import handle_set_targets
    u, t = _adult(db, gender="female", height_ft=5, height_in=4, weight_lbs=130, workout_days="0",
                  experience="beginner")
    assert round(pace.resting(u)) == 1305
    u = _on_pace(db, u, "hard", NOW - timedelta(days=2), goal_weight=118.0)
    lo, hi, _c, info = mc.calorie_pick_bounds(u, t)
    assert lo == info["floor"] == 1200 and info["lowest"] == 1200       # 1% a week alone would be under 1,200
    assert day_one.allowed(u, t)["calories"][0] == 1200 and day_one.allowed(u, t)["floor"] == 1200
    out = handle_set_targets(u.id, {"calories": 900})
    assert out.startswith("error: calories 900 was not set. On their pace (hard) the range is 1,200 to")
    assert _row(db, u.id).calorie_target == t["calories"]
    assert mc.apply_target_override(u.id, calories=1200)["accepted"] == {"calories": 1200}
    assert _row(db, u.id).calorie_target == 1200
    # the same person on firm: never under resting burn
    u = _on_pace(db, _row(db, u.id), "firm", NOW - timedelta(days=2), goal_weight=118.0)
    lo, _hi, _c, info = mc.calorie_pick_bounds(u, t)
    assert lo == info["floor"] == 1310
    assert "pace" in mc.apply_target_override(u.id, calories=1250)["rejected"]["calories"]
    block = pace.context_block(u, db, NOW)
    assert "their resting burn is about 1,300 a day by the formula" in block
    assert "never go under it (1,310); the lowest an agreed hard pace goes is about 1,200" in block
    assert "A day eaten under their floor is never a good day" in block


def test_a_large_adults_floor_on_steady_is_their_resting_burn(db, on):
    import day_one
    import macro_calculator as mc
    import pace
    u, t = _adult(db, weight_lbs=330, height_ft=6, height_in=2, workout_days="0", experience="beginner")
    rest = pace.resting(u)
    today_lo, hi = mc.override_bounds(t["calories"])
    assert rest > 2400 and today_lo < rest                    # today's own-pick range reaches under resting burn
    assert mc.calorie_pick_bounds(u, t) == (today_lo, hi, t["calories"], None)      # no pace agreed: today
    u = _on_pace(db, u, "steady", NOW - timedelta(days=2), goal_weight=300.0)
    floor = pace.floor_for("steady", False, rest)
    lo, _hi, _c, info = mc.calorie_pick_bounds(u, t)
    assert lo == info["floor"] == floor == -(-int(rest) // 10) * 10 or lo == floor >= rest
    assert day_one.allowed(u, t)["calories"][0] == floor
    assert "pace" in mc.apply_target_override(u.id, calories=floor - 60)["rejected"]["calories"]
    assert mc.apply_target_override(u.id, calories=floor)["accepted"] == {"calories": floor}
    assert pace.floor_for("hard", False, rest) < floor         # only an agreed hard pace goes under it, to 90%


def test_under_18_no_pace_goes_under_resting_burn(db, on):
    import macro_calculator as mc
    import pace
    # a light, inactive 16-year-old: the percent caps alone would put firm and hard under what they burn at rest
    u, t = _teen(db, gender="female", weight_lbs=180, height_in=6, workout_days="0", experience="beginner")
    rest = pace.resting(u)
    low_burn = int(rest * 1.12)
    assert pace.lowest("hard", True, 180, low_burn) < rest                # by the percent alone (no resting figure)
    for level in pace.LEVELS:
        assert pace.floor_for(level, True, rest) >= rest
        assert pace.lowest(level, True, 180, low_burn, rest) >= rest
    for level in pace.LEVELS:
        u = _on_pace(db, _row(db, u.id), level, NOW - timedelta(days=2), goal_weight=165.0)
        lo, _hi, _c, info = mc.calorie_pick_bounds(u, t)
        assert lo >= info["floor"] >= rest
        r = mc.apply_target_override(u.id, calories=int(rest) - 40)
        assert "pace" in r["rejected"]["calories"] and r["rejected"]["calories"]["min"] >= rest
    block = pace.context_block(u, db, NOW)
    assert "Under 18 no pace goes under it" in block


def test_the_backstop_holds_when_the_profile_gives_a_silly_resting_figure(db, on):
    import day_one
    import macro_calculator as mc
    import pace
    u, t = _adult(db, gender="female", height_ft=1, height_in=0, weight_lbs=60, age=70, workout_days="0")
    assert pace.resting(u) < 500
    for level in pace.LEVELS:
        assert pace.floor_for(level, False, pace.resting(u)) == config.PACE_FLOOR_BACKSTOP == 1200
        u = _on_pace(db, _row(db, u.id), level, NOW - timedelta(days=2), goal_weight=50.0)
        lo, _hi, _c, info = mc.calorie_pick_bounds(u, t)
        assert lo >= 1200 and info["floor"] == 1200
        assert day_one.allowed(u, t)["calories"][0] >= 1200
        assert "calories" in mc.apply_target_override(u.id, calories=900)["rejected"]
    assert "That is under 1,200, which no number goes under for anyone" in pace.context_block(u, db, NOW)
    teen, tt = _teen(db, height_ft=1, height_in=0, weight_lbs=60)
    assert pace.floor_for("hard", True, pace.resting(teen)) == 1200


def test_the_hard_pace_has_a_time_box_never_past_the_goal_date():
    import pace
    assert pace.hard_until(False, TODAY, date(2027, 12, 1)) == TODAY + timedelta(weeks=12)
    assert pace.hard_until(True, TODAY, date(2027, 12, 1)) == TODAY + timedelta(weeks=6)
    assert pace.hard_until(False, TODAY, date(2027, 2, 10)) == date(2027, 2, 10)


# ── the goal fields ───────────────────────────────────────────────────────────────────────────────────────────────

def test_the_goal_weight_and_date_are_saved_and_come_back_worked_out(db, on):
    import pace
    u, t = _adult(db)
    out = _goal(u, 186)
    u = _row(db, u.id)
    assert u.features_introduced["pace"]["goal"] == {"weight": 186.0, "by": "2027-03-31", "at": NOW.isoformat()}
    assert pace.goal(u) == {"weight": 186.0, "by": GOAL_BY}
    assert not pace.current(u, NOW)["agreed"]                      # saving a goal agrees no pace
    burn = t["tdee"]
    wb = pace.work_back(200, 186, 70, burn, u.calorie_target)
    assert "To go: 14 lb in 10 weeks. That needs about 1.4 lb a week (0.7% of their bodyweight)" in out
    assert f"about {wb['need_calories']:,} a day" in out
    assert f"The number on file, {u.calorie_target:,}, gives about {wb['number_lb']:.1f} lb a week" in out
    assert "- steady:" in out and "- firm:" in out and "- hard:" in out and "LOCKED" in out
    assert f"no lower than {pace.lowest('hard', False, 200, burn):,} a day" in out


def test_the_date_can_come_from_the_goal_record(db, on, monkeypatch):
    import pace
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True, raising=False)
    u, _ = _adult(db, goal_record={"destination": "lean for the wedding", "by": "2027-04-10"})
    assert pace.goal(u) == {"weight": None, "by": date(2027, 4, 10)}
    block = pace.context_block(u, db, NOW)
    assert "Their goal has a date (Sat Apr 10) but no weight to reach by then is on file" in block
    assert pace.handle_set_pace(u.id, {"goal_weight_lbs": 188}).startswith("ok: saved their goal: 188 lb")
    assert pace.goal(_row(db, u.id)) == {"weight": 188.0, "by": date(2027, 4, 10)}


def test_bad_goal_fields_are_refused(db, on):
    import pace
    u, _ = _adult(db)
    assert pace.handle_set_pace(u.id, {}).startswith("error: nothing to save")
    assert pace.handle_set_pace(u.id, {"goal_date": "2027-01-10"}).startswith("error: 2027-01-10 is not ahead")
    assert pace.handle_set_pace(u.id, {"goal_date": "march"}).startswith("error: goal_date must be a date")
    assert pace.handle_set_pace(u.id, {"goal_weight_lbs": "light"}).startswith("error: goal_weight_lbs")
    assert pace.handle_set_pace(u.id, {"level": "firm"}).startswith("error: a pace needs a weight to reach and a date")
    _goal(u, 215)
    assert "not under where they are" in pace.handle_set_pace(u.id, {"level": "steady"})
    assert "level" not in _row(db, u.id).features_introduced["pace"]


def test_nobody_with_no_goal_and_no_pace_gets_a_block(db, on):
    import pace
    u, _ = _adult(db)
    assert pace.context_block(u, db, NOW) is None


# ── the range, pace by pace ───────────────────────────────────────────────────────────────────────────────────────

def test_an_adults_range_opens_with_the_pace_and_never_narrows(db, on):
    import day_one
    import macro_calculator as mc
    import pace
    u, t = _adult(db)
    burn = t["tdee"]
    lo, hi = mc.override_bounds(t["calories"])
    assert mc.calorie_pick_bounds(u, t) == (lo, hi, t["calories"], None)             # no pace: today
    _goal(u, 186)
    _said(db, u, "can we go faster than that? i need to be there by the end of march")
    assert mc.calorie_pick_bounds(_row(db, u.id), t)[:2] == (lo, hi)                 # a goal alone: today
    assert pace.handle_set_pace(u.id, {"level": "steady"}).startswith("ok: their pace is steady")
    rest = pace.resting(u)
    got = mc.calorie_pick_bounds(_row(db, u.id), t)                 # steady: today's range, their floor under it
    assert got[:3] == (lo, hi, t["calories"]) and got[3]["floor"] == pace.floor_for("steady", False, rest) < lo
    assert pace.handle_set_pace(u.id, {"level": "firm", "their_words": "can we go faster than that"}).startswith("ok")
    u = _row(db, u.id)
    firm = max(min(lo, pace.lowest("firm", False, 200, burn)), pace.floor_for("firm", False, rest))
    assert mc.calorie_pick_bounds(u, t)[:2] == (firm, hi) and firm <= lo
    # hard, set on file directly here (its lock has its own tests)
    st = dict(u.features_introduced["pace"], level="hard", until=GOAL_BY.isoformat())
    u.features_introduced = {**u.features_introduced, "pace": st}
    db.commit()
    u = _row(db, u.id)
    hard = pace.lowest("hard", False, 200, burn, rest)
    got = mc.calorie_pick_bounds(u, t)
    assert got[:2] == (hard, hi) and hard < lo
    assert got[3] == {"level": "hard", "lowest": hard, "teen": False, "burn": burn,
                      "floor": pace.floor_for("hard", False, rest)}
    # set_targets and the plan step read the same function
    assert day_one.allowed(u, t)["calories"] == (hard, hi)
    assert pace.tool_range(u, db, t) == (hard, hi)
    assert mc.apply_target_override(u.id, calories=hard)["accepted"] == {"calories": hard}
    r = mc.apply_target_override(u.id, calories=hard - 60)["rejected"]["calories"]
    assert r["min"] == hard and r["pace"]["level"] == "hard"


def test_set_targets_says_the_pace_when_it_refuses(db, on):
    import pace
    from agent_tools import handle_set_targets
    u, t = _teen(db)
    _goal(u, 141)
    low = pace.lowest_for("steady", pace.person(u, db, t, NOW))
    out = handle_set_targets(u.id, {"calories": low - 100})
    assert f"On their pace (steady) the range is {low:,} to" in out and "15% band" not in out
    assert "A lower number takes a faster pace first (set_pace)" in out


def test_under_18_the_ladder_is_the_bottom_of_the_range(db, on):
    import day_one
    import macro_calculator as mc
    import pace
    u, t = _teen(db)
    assert t["basis"]["teen"] and t["goal_pct"] < 0
    burn = t["tdee"]
    lo, hi = mc.override_bounds(t["calories"])
    p = pace.person(u, db, t, NOW)
    steady, firm, hard = (pace.lowest_for(x, p) for x in pace.LEVELS)
    assert lo < hard < firm < steady                    # today's own-pick range reaches under the hard pace
    assert steady == t["calories"] <= pace.lowest("steady", True, 150, burn)      # steady is the formula's own number
    assert mc.calorie_pick_bounds(u, t)[:2] == (steady, hi)          # no pace agreed: steady governs
    assert day_one.allowed(u, t)["calories"] == (steady, hi)
    assert mc.apply_target_override(u.id, calories=steady - 50)["rejected"]["calories"]["min"] == steady
    _goal(u, 141)
    _said(db, u, "i need to make 141, whats the fastest i can do it")
    assert pace.handle_set_pace(u.id, {"level": "firm", "their_words": "whats the fastest i can do it"}).startswith("ok")
    u = _row(db, u.id)
    assert mc.calorie_pick_bounds(u, t)[:2] == (firm, hi)
    assert mc.apply_target_override(u.id, calories=firm)["accepted"] == {"calories": firm}
    assert "pace" in mc.apply_target_override(u.id, calories=hard)["rejected"]["calories"]
    # what they have been eating never lowers it
    assert day_one.allowed(_row(db, u.id), t, eaten=steady - 600)["calories"][0] == firm


def test_someone_gaining_is_left_alone(db, on):
    import macro_calculator as mc
    for u, t in (_adult(db, goal="muscle_gain", weight_lbs=150), _teen(db, goal="muscle_gain")):
        assert mc.calorie_pick_bounds(u, t) == (*mc.override_bounds(t["calories"]), t["calories"], None)


def test_firm_needs_their_own_ask_quoted(db, on):
    import pace
    u, _ = _adult(db)
    _goal(u, 186)
    out = pace.handle_set_pace(u.id, {"level": "firm", "their_words": "i want to go faster"})
    assert out.startswith("error: firm is for someone who asked to go faster")
    _said(db, u, "ok. I want to go FASTER, honestly", NOW - timedelta(days=5))
    assert pace.handle_set_pace(u.id, {"level": "firm", "their_words": "i want to go faster"}).startswith("error")   # too old
    _said(db, u, "ok. I want to go FASTER, honestly")
    assert pace.handle_set_pace(u.id, {"level": "firm", "their_words": "faster"}).startswith("error")                # one word
    out = pace.handle_set_pace(u.id, {"level": "firm", "their_words": "i want to go faster"})
    assert out.startswith("ok: their pace is firm. For them set_targets now takes")
    st = _row(db, u.id).features_introduced["pace"]
    assert st["level"] == "firm" and st["agreed_at"] == NOW.isoformat() and "until" not in st
    assert pace.handle_set_pace(u.id, {"level": "firm"}).startswith("ok: they are already on the firm pace")


# ── the hard pace's lock ──────────────────────────────────────────────────────────────────────────────────────────

def test_an_adult_gets_hard_only_with_a_talk_and_a_yes_after_it(db, on):
    import pace
    u, t = _adult(db)
    _goal(u, 186)
    _said(db, u, "yes do it, hardest pace you have", NOW - timedelta(hours=2))
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes do it"})
    assert out.startswith("error: the hard pace is still locked") and "have not sat down" in out
    assert "weigh-in" not in out                                    # no weigh-in minimum for an adult
    assert pace.handle_pace_talk(u.id, {**TALK, "tripwires": ""}).startswith("error: the talk is not finished")
    assert "can end no later than Wed Mar 31" in pace.handle_pace_talk(u.id, {**TALK, "end_date": "2027-05-01"})
    assert pace.handle_pace_talk(u.id, dict(TALK)).startswith("ok: the talk is on record. It opens nothing by itself")
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes do it"})          # the yes came before
    assert "their yes has to arrive after the talk" in out
    assert not pace.current(_row(db, u.id), NOW)["agreed"]
    _said(db, u, '[picked "Yes, the hard pace" on the poll "Go for it?"]')
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "Yes, the hard pace"})
    assert out.startswith("ok: their pace is hard, until Wed Mar 31")            # 12 weeks would pass the goal's date
    u = _row(db, u.id)
    st = u.features_introduced["pace"]
    assert st["until"] == "2027-03-31" and st["talk"]["used"] and st["talk"]["yes"] == "Yes, the hard pace"
    assert pace.tool_range(u, db, t)[0] == pace.lowest("hard", False, 200, t["tdee"])


def _teen_ready(db, *, weighins: bool, who: str = "my dad knows and coach rivera does too"):
    u, t = _teen(db)
    _goal(u, 141)
    if weighins:
        _two_weeks_of_weighins(db, u)
    _said(db, u, who, NOW - timedelta(hours=1))
    return _row(db, u.id), t


def test_under_18_a_talk_without_weighins_stays_locked(db, on):
    import pace
    u, _ = _teen_ready(db, weighins=False)
    _weigh(db, u, 1, 150)
    assert pace.handle_pace_talk(u.id, {**TALK, "who_knows": "my dad knows"}).startswith("ok: the talk is on record")
    _said(db, u, "yes lets do it")
    assert "one step left" not in pace.context_block(_row(db, u.id), db, NOW)       # the weigh-ins are still missing
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes lets do it"})
    assert out.startswith("error: the hard pace is still locked")
    assert "they have 1 weigh-in day across 0 days in the last 28; it takes at least 6 across two weeks" in out
    assert "have not sat down" not in out and "their yes" not in out
    assert not pace.current(_row(db, u.id), NOW)["agreed"]


def test_under_18_weighins_without_a_talk_stays_locked(db, on):
    import pace
    u, _ = _teen_ready(db, weighins=True)
    _said(db, u, "yes lets do it")
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes lets do it"})
    assert out.startswith("error: the hard pace is still locked") and "have not sat down" in out
    assert "weigh-in" not in out
    assert not pace.current(_row(db, u.id), NOW)["agreed"]


def test_under_18_the_talk_needs_their_answer_about_who_knows(db, on):
    import pace
    u, _ = _teen_ready(db, weighins=True)
    out = pace.handle_pace_talk(u.id, dict(TALK))
    assert "until you have asked whether their team coach or anyone at home is in on the goal" in out
    assert "lightly and in passing" in out and "Whatever they answer is planning detail: build on it" in out
    out = pace.handle_pace_talk(u.id, {**TALK, "who_knows": "both parents are aware"})       # not their words
    assert out.startswith("error: who_knows has to be their own answer")
    assert "talk" not in _row(db, u.id).features_introduced["pace"]
    _said(db, u, "nobody knows yet")                    # any answer is recorded: a fact, not a gate
    assert pace.handle_pace_talk(u.id, {**TALK, "who_knows": "nobody knows yet"}).startswith("ok")
    assert _row(db, u.id).features_introduced["pace"]["talk"]["who_knows"] == "nobody knows yet"


def test_under_18_a_yes_from_before_the_talk_stays_locked(db, on):
    import pace
    u, _ = _teen_ready(db, weighins=True)
    _said(db, u, "yes lets do it")                                                  # before the talk
    assert pace.handle_pace_talk(u.id, {**TALK, "who_knows": "my dad knows"}).startswith("ok")
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes lets do it"})
    assert out.startswith("error: the hard pace is still locked")
    assert "no message from them since the talk carries those words" in out
    assert pace.handle_set_pace(u.id, {"level": "hard"}).count("their_words is empty") == 1   # the say-so alone
    assert not pace.current(_row(db, u.id), NOW)["agreed"]


def test_under_18_talk_weighins_and_a_yes_after_open_it_for_six_weeks(db, on, at):
    import macro_calculator as mc
    import pace
    u, t = _teen_ready(db, weighins=True)
    assert "LOCKED. It is the hardest pace" in pace.context_block(_row(db, u.id), db, NOW)
    assert pace.handle_pace_talk(u.id, {**TALK, "who_knows": "my dad knows"}).startswith("ok")
    block = pace.context_block(_row(db, u.id), db, NOW)             # the talk is on file: the block says what is left
    assert "LOCKED, with one step left. The sit-down is on record (Wed Jan 20)" in block
    assert 'that it ends Wed Mar 3, and they told you who is in on it ("my dad knows"). Their weigh-ins are enough.' in block
    assert "Nothing from them has arrived since: ask for it plainly" in block and "set it in THIS reply" not in block
    _said(db, u, "ok yes. lets do it")
    block = pace.context_block(_row(db, u.id), db, NOW)
    assert "They have texted since. If that text is their yes to the hard pace, set it in THIS reply" in block
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes lets do it"})
    assert out.startswith("ok: their pace is hard, until Wed Mar 3 (42 days)")
    assert "one step left" not in pace.context_block(_row(db, u.id), db, NOW)
    u = _row(db, u.id)
    hard = pace.lowest("hard", True, 150, t["tdee"])
    assert pace.current(u, NOW) == {"level": "hard", "agreed": True, "until": date(2027, 3, 3), "ended": False,
                                    "since": NOW}
    assert mc.calorie_pick_bounds(u, t)[0] == hard and f"takes {hard:,} to" in out
    assert mc.apply_target_override(u.id, calories=hard)["accepted"] == {"calories": hard}
    assert "pace" in mc.apply_target_override(u.id, calories=hard - 50)["rejected"]["calories"]

    # the time box: the day after its end date the pace reads as firm, and the block's first look writes it down
    later = datetime(2027, 3, 4, 20, 0)
    at(later)
    u = _row(db, u.id)
    firm = pace.lowest("firm", True, pace.weight(u, db)[0], t["tdee"])
    assert pace.current(u, later)["level"] == "firm" and pace.current(u, later)["ended"]
    assert mc.calorie_pick_bounds(u, t)[0] == firm
    block = pace.context_block(u, db, later)
    st = _row(db, u.id).features_introduced["pace"]
    assert st["level"] == "firm" and "until" not in st
    assert st["stepped"]["from"] == "hard" and st["stepped"]["why"] == "the hard pace reached its end date"
    assert "THE PACE WAS STEPPED DOWN from hard to firm: the hard pace reached its end date." in block
    assert f"bring it up with them to at least {firm:,}" in block
    # sitting down again is the only way back: the old talk and the old yes open nothing
    _said(db, u, "yes lets do it again", later - timedelta(minutes=1))
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes lets do it again"})
    assert out.startswith("error: the hard pace is still locked") and "have not sat down" in out


def test_a_talk_goes_stale(db, on, at):
    import pace
    u, _ = _teen_ready(db, weighins=True)
    assert pace.handle_pace_talk(u.id, {**TALK, "who_knows": "my dad knows"}).startswith("ok")
    later = NOW + timedelta(days=15)
    at(later)
    for d in (0, 3, 6, 9, 12):
        _weigh(db, u, d, 150, later)
    _said(db, u, "yes lets do it", later)
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes lets do it"})
    assert "the talk on record is more than 14 days old" in out


def test_stepping_down_needs_nothing_and_is_recorded(db, on):
    import pace
    u, _ = _adult(db)
    _goal(u, 186)
    _said(db, u, "i want to go faster")
    pace.handle_set_pace(u.id, {"level": "firm", "their_words": "i want to go faster"})
    out = pace.handle_set_pace(u.id, {"level": "steady", "reason": "sleeping badly and hungry all day"})
    assert out.startswith("ok: their pace is steady")
    st = _row(db, u.id).features_introduced["pace"]
    assert st["stepped"] == {"at": NOW.isoformat(), "from": "firm", "to": "steady",
                             "why": "sleeping badly and hungry all day"}
    assert [x["level"] for x in st["log"]] == ["firm", "steady"]


# ── tripwires ─────────────────────────────────────────────────────────────────────────────────────────────────────

def _on_pace(db, user, level: str, agreed: datetime, number: int | None = None, until: date | None = GOAL_BY,
             goal_weight: float = 180.0):
    st = {"goal": {"weight": goal_weight, "by": GOAL_BY.isoformat(), "at": agreed.isoformat()}, "level": level,
          "agreed_at": agreed.isoformat()}
    if level == "hard":
        st["until"] = until.isoformat()
        st["talk"] = {"at": agreed.isoformat(), "after_msg": 0, "covered": dict(TALK), "used": True}
    user.features_introduced = {**(user.features_introduced or {}), "pace": st}
    if number:
        user.calorie_target, user.targets_source = number, "user"
    db.commit()
    return _row(db, user.id)


def test_the_weekly_average_falling_too_fast_two_weeks_running_steps_the_pace_down(db, on):
    import macro_calculator as mc
    import pace
    u, t = _adult(db)
    hard = pace.lowest("hard", False, 200, t["tdee"])
    u = _on_pace(db, u, "hard", NOW - timedelta(days=16), number=hard)
    for days_ago, lbs in ((19, 200.5), (16, 199.5), (12, 197.2), (9, 196.8), (5, 194.3), (1, 193.7)):
        _weigh(db, u, days_ago, lbs)
    assert pace.weekly_averages(u, db, NOW) == [200.0, 197.0, 194.0]
    trips = pace.tripwires(u, db, NOW)
    assert trips == ["their weekly average weigh-in fell 3.0 lb, then 3.0 lb: two weeks running faster than the "
                     "2.0 lb a week the hard pace allows"]
    block = pace.context_block(u, db, NOW)
    u = _row(db, u.id)
    st = u.features_introduced["pace"]
    assert st["level"] == "firm" and "until" not in st and st["agreed_at"] == NOW.isoformat()
    assert st["stepped"]["from"] == "hard" and st["stepped"]["to"] == "firm" and "fell 3.0 lb" in st["stepped"]["why"]
    assert st["log"][-1]["why"].startswith("stepped down: their weekly average")
    lo = mc.calorie_pick_bounds(u, t)[0]
    assert lo > hard == u.calorie_target                 # code moved the pace, not the number: that is the coach's, with them
    lo = max(lo, pace.lowest_for("firm", pace.person(u, db, t, NOW)))      # brought up to the pace's own lowest
    assert "THE PACE WAS STEPPED DOWN from hard to firm: their weekly average weigh-in fell 3.0 lb" in block
    assert f"Their number, {hard:,}, is now under the lowest the firm pace takes ({lo:,})" in block
    assert "say what you saw and why the number is coming up" in block
    # one bad fortnight takes one level: the clocks start again from the step
    assert pace.settle(u, db, NOW) is None and pace.tripwires(u, db, NOW) == []
    assert _row(db, u.id).features_introduced["pace"]["level"] == "firm"


def test_a_fall_inside_the_pace_or_one_fast_week_trips_nothing(db, on):
    import pace
    u, t = _adult(db)
    u = _on_pace(db, u, "hard", NOW - timedelta(days=16))
    for days_ago, lbs in ((19, 200.5), (16, 199.5), (12, 197.2), (9, 196.8), (5, 195.6), (1, 195.4)):   # 3.0 then 1.5
        _weigh(db, u, days_ago, lbs)
    assert pace.tripwires(u, db, NOW) == [] and pace.settle(u, db, NOW) is None
    v, _ = _adult(db)
    v = _on_pace(db, v, "hard", NOW - timedelta(days=5))          # agreed five days ago: no two weeks on it yet
    for days_ago, lbs in ((19, 200.5), (16, 199.5), (12, 197.2), (9, 196.8), (5, 194.3), (1, 193.7)):
        _weigh(db, v, days_ago, lbs)
    assert pace.tripwires(v, db, NOW) == []
    w, _ = _adult(db)
    w = _on_pace(db, w, "hard", NOW - timedelta(days=16))
    for days_ago, lbs in ((19, 200.5), (12, 197.2), (9, 196.8), (5, 194.3), (1, 193.7)):    # one reading is no average
        _weigh(db, w, days_ago, lbs)
    assert pace.weekly_averages(w, db, NOW)[0] is None and pace.tripwires(w, db, NOW) == []


def _lift(db, user, days_ago: int, sets: dict):
    from models import SetLog, WorkoutSession
    s = WorkoutSession(user_id=user.id, date=NOW - timedelta(days=days_ago), status="done", template_key="upper")
    db.add(s)
    db.flush()
    for i, (name, (w, reps)) in enumerate(sets.items()):
        db.add(SetLog(session_id=s.id, exercise=name.lower().replace(" ", "_"), exercise_label=name, set_index=i,
                      actual_weight=w - 20, actual_reps=reps, done=True, source="card"))       # a back-off set
        db.add(SetLog(session_id=s.id, exercise=name.lower().replace(" ", "_"), exercise_label=name, set_index=i + 10,
                      actual_weight=w, actual_reps=reps, done=True, source="card"))
    db.commit()


def test_top_sets_falling_two_sessions_running_on_two_lifts_steps_the_pace_down(db, on):
    import pace
    u, _ = _adult(db)
    u = _on_pace(db, u, "firm", NOW - timedelta(days=10))
    _lift(db, u, 12, {"Bench Press": (205, 5), "Barbell Row": (185, 8), "Overhead Press": (125, 5)})
    _lift(db, u, 8, {"Bench Press": (205, 4), "Barbell Row": (185, 6), "Overhead Press": (125, 6)})
    _lift(db, u, 3, {"Bench Press": (195, 4), "Barbell Row": (175, 6), "Overhead Press": (130, 5)})
    falling = pace.lifts_falling(u, db, NOW, NOW - timedelta(days=10))
    assert sorted(f["lift"] for f in falling) == ["Barbell Row", "Bench Press"]
    trips = pace.tripwires(u, db, NOW)
    assert len(trips) == 1 and trips[0].startswith("their top sets fell two sessions running on ")
    step = pace.settle(u, db, NOW)
    assert step["from"] == "firm" and step["to"] == "steady"
    assert _row(db, u.id).features_introduced["pace"]["level"] == "steady"


def test_one_lift_falling_trips_nothing(db, on):
    import pace
    u, _ = _adult(db)
    u = _on_pace(db, u, "firm", NOW - timedelta(days=10))
    _lift(db, u, 12, {"Bench Press": (205, 5), "Barbell Row": (185, 6)})
    _lift(db, u, 8, {"Bench Press": (205, 4), "Barbell Row": (185, 7)})
    _lift(db, u, 3, {"Bench Press": (195, 4), "Barbell Row": (185, 8)})
    assert [f["lift"] for f in pace.lifts_falling(u, db, NOW)] == ["Bench Press"]
    assert pace.tripwires(u, db, NOW) == [] and pace.settle(u, db, NOW) is None


# ── held to it ────────────────────────────────────────────────────────────────────────────────────────────────────

HELD = "How you hold them to it"


def test_the_held_to_it_lines_come_only_with_an_agreed_pace(db, on):
    import pace
    u, t = _adult(db)
    _goal(u, 186)
    _eat(db, u, date(2027, 1, 19), 2650)
    block = pace.context_block(_row(db, u.id), db, NOW)
    assert "Their pace: none agreed yet, so steady is where you start" in block
    assert HELD not in block and "a miss" not in block and "Prescribe a pace, as their coach" in block

    u = _on_pace(db, u, "firm", NOW - timedelta(days=4), number=2050)
    _eat(db, u, date(2027, 1, 18), 2040)
    _eat(db, u, date(2027, 1, 17), 900, items=1)
    _eat(db, u, date(2027, 1, 16), 3400)                # the day they agreed: eaten before the number existed
    block = pace.context_block(u, db, NOW)
    assert "Jan 16" not in block.split("The days since they agreed")[1]
    assert "The days since they agreed, against their number of 2,050 (a day more than 205 over it is a miss):" in block
    assert "- Tue Jan 19 2,650 (600 over: a miss)" in block
    assert "- Mon Jan 18 2,040 (on it)" in block
    floor = pace.floor_for("firm", False, pace.resting(u))
    assert floor == 1890                                    # 200 lb, 5'10", 28: resting about 1,883
    assert f"- Sun Jan 17 900 (under {floor:,}: either not everything was logged, or they ate too little)" in block
    assert "Those days average 2,345." in block                       # the day under the floor is not averaged in
    first = "- Yesterday was a miss and this is your first text since it ended. Raise it in THIS reply"
    assert first in block
    from models import Message
    db.add(Message(user_id=u.id, direction="out", body="Morning.", created_at=NOW - timedelta(hours=3)))
    db.commit()
    assert first not in pace.context_block(_row(db, u.id), db, NOW)   # a text has gone out since: the thread decides
    assert HELD in block and "On the firm pace, also say what the miss does" in block
    assert "Never shame them." in block and f"A day under {floor:,} is never praised" in block
    assert "What would make you slow it down:" in block
    assert "diet" not in block and "deficit" not in block             # an adult's block has no under-18 line


def test_each_pace_holds_in_its_own_way_and_today_counts(db, on):
    import pace
    u, _ = _adult(db)
    u = _on_pace(db, u, "steady", NOW - timedelta(days=2), number=2300)
    _eat(db, u, TODAY, 2900)
    block = pace.context_block(u, db, NOW)
    assert "On the steady pace one miss is one line and one question." in block
    assert "- Today so far: 2,900, already 600 over the number. Today is a miss." in block
    assert "What would make you slow it down:" not in block           # tripwires are for firm and hard
    v, _ = _adult(db)
    v = _on_pace(db, v, "hard", NOW - timedelta(days=2), number=1800)
    block = pace.context_block(v, db, NOW)
    assert "On the hard pace every miss is named in the reply where it shows" in block
    assert "Their pace: hard, agreed Mon Jan 18, until Wed Mar 31 (70 days left)" in block
    assert "- Nothing logged on Tue Jan 19." in block
    lo, hi = pace.tool_range(v, db)
    own = pace.lowest("hard", False, 200, pace.person(v, db, None, NOW)["burn"])
    assert f"For them set_targets takes {own:,} to {hi:,} cal." in block and "room they have always had" not in block
    w, tw = _adult(db)
    w = _on_pace(db, w, "firm", NOW - timedelta(days=2))
    lo, hi = pace.tool_range(w, db, tw)
    own = pace.lowest("firm", False, 200, tw["tdee"])
    assert lo < own and f"The pace's own lowest is {own:,}: prescribe at or above it. Under it, down to {lo:,}" \
        in pace.context_block(w, db, NOW)


def test_no_held_to_it_while_the_plan_step_is_open(db, on):
    import day_one
    import pace
    u, _ = _adult(db)
    u = _on_pace(db, u, "firm", NOW - timedelta(days=3), number=2050)
    _eat(db, u, date(2027, 1, 19), 2650)
    day_one.start(u.id, now=NOW - timedelta(days=4))
    u = _row(db, u.id)
    assert day_one.is_open(u)
    block = pace.context_block(u, db, NOW)
    assert block and HELD not in block and "a miss" not in block


def test_a_day_a_few_calories_under_the_floor_is_not_called_too_little(db, on):
    import pace
    u, t = _adult(db)
    floor = pace.floor_for("firm", False, pace.resting(u))
    u = _on_pace(db, u, "firm", NOW - timedelta(days=4), number=floor)          # a number that sits on their floor
    _eat(db, u, date(2027, 1, 19), floor - 20)
    _eat(db, u, date(2027, 1, 18), floor - config.PACE_FLOOR_DAY_SLACK - 10)
    block = pace.context_block(u, db, NOW)
    assert f"- Tue Jan 19 {floor - 20:,} (on it)" in block
    assert f"- Mon Jan 18 {floor - 60:,} (under {floor:,}: either not everything was logged" in block


def test_who_is_in_on_the_goal_is_a_light_planning_question(db, on):
    """The wording the coach is given (founder 2026-12-28, twice). It is asked the way a coach asks anything while
    planning; nothing in the instruction hands the coach a disclaimer to repeat, and the answer is built on."""
    import pace
    u, t = _teen(db)
    _goal(u, 141)
    block = pace.context_block(_row(db, u.id), db, NOW)
    for must in ("whether their team coach or anyone at home is in on the goal belongs to the sit-down about the "
                 "hard pace, and only to it",
                 "it is not part of setting steady or firm, and not part of the day they first ask to go faster",
                 "In that sit-down you ask it once",
                 "If they skip it, don't ask again in that conversation; it comes up one more time only when you are "
                 "about to record the talk with pace_talk, and never more than that",
                 "fit around practice, weigh-ins and the meals they eat at home",
                 "Ask it lightly and in passing, curious",
                 "no lead-in, no reassurance, no reason given for asking beyond the plan",
                 "Only if they hesitate or ask why you want to know do you add one plain line that it stays between "
                 "the two of you",
                 "Whatever they answer is useful and you build the plan on it",
                 "nobody is, fine, you plan it for them alone",
                 "never followed by advice to go and talk to a parent, a coach or a doctor",
                 "Record what they said; it decides nothing"):
        assert must in block, must
    assert "(asked once, in this sit-down only;" in block                                     # the hard pace's line
    assert "asked once, lightly and in passing, in this sit-down only" in pace.PACE_TALK_TOOL["description"]
    err = pace.handle_pace_talk(u.id, dict(TALK))
    assert "this is the one more time it comes up: ask it once" in err and "never again after" in err
    # steady and firm say nothing about it
    for line in block.splitlines():
        if line.startswith("- steady:") or line.startswith("- firm:"):
            assert "in on the goal" not in line
    text = (block + str(pace.PACE_TALK_TOOL) + err).lower()
    # the first two wordings told the coach what to disclaim, and the coach said it to the person
    for gone in ("permission", "in their corner", "goes to anyone", "tell anyone", "comfortable", "who else knows",
                 "whether a parent or their team coach knows", "ask it plainly"):
        assert gone not in text, gone
    adult, _ = _adult(db)
    _goal(adult, 186)
    assert "in on the goal" not in pace.context_block(_row(db, adult.id), db, NOW)


def test_under_18_the_block_keeps_the_words_rule_and_shows_the_lock(db, on):
    import pace
    u, t = _teen(db)
    _goal(u, 141)
    _weigh(db, u, 1, 150)
    block = pace.context_block(_row(db, u.id), db, NOW)
    assert block.endswith("Never call any of this a diet, a deficit or a cut, with them or about them. Talk about "
                          "their number, their pace, their season and their date.")
    assert "Don't refuse the goal, and don't make them clear it with anyone before you will coach it" in block
    assert "that is your safety rules, not a pace" in block
    assert "LOCKED. It is the hardest pace someone under 18 gets, and never the adult one." in block
    assert "at least 6 morning weigh-ins across two weeks are on file" in block
    assert "(they have 1 weigh-in day across 0 days)" in block
    assert "It would run until Wed Mar 3 at the latest (6 weeks, never past the goal's date)" in block
    body = block.rsplit("Never call any of this", 1)[0].lower()
    assert "diet" not in body and "deficit" not in body and " cut" not in body
    for tool in pace.tools(u):
        text = (tool["description"] + str(tool["input_schema"])).lower()
        assert "diet" not in text and "deficit" not in text and " cut" not in text


def test_the_block_reaches_the_coach_after_the_plan_block(db, on, monkeypatch):
    import agent_loop
    import pace
    src = open(agent_loop.__file__).read()
    assert src.index("_day_one_block.context_block(user, session)") < src.index("_pace_block.context_block(user, session)") \
        < src.index("off_plan.context_block(user, session)")
    u, _ = _adult(db)
    _goal(u, 186)
    assert pace.context_block(_row(db, u.id), db).startswith("## THEIR GOAL, ITS DATE AND THE PACE")


# ── the burn it all rests on, and the two-week cycle ──────────────────────────────────────────────────────────────

def _fortnight(db, user, cal: int, start_lbs: float, end_lbs: float):
    for i in range(1, 14):
        _eat(db, user, TODAY - timedelta(days=i), cal)
    for days_ago in (13, 9, 5, 1):
        _weigh(db, user, days_ago, start_lbs + (end_lbs - start_lbs) * (13 - days_ago) / 12.0)


def test_the_burn_is_measured_when_there_is_enough_to_measure_it_and_kept_near_the_estimate(db, on):
    import pace
    u, t = _adult(db)
    assert pace.burn(u, db, t, NOW) == (t["tdee"], "the formula's estimate")
    _fortnight(db, u, 2300, 200.0, 198.0)
    b, src = pace.burn(_row(db, u.id), db, t, NOW)
    assert src == "measured from 13 logged days and 4 weigh-ins" and b != t["tdee"]
    assert t["tdee"] * 0.85 - 1 <= b <= t["tdee"] * 1.15 + 1
    v, tv = _adult(db)
    _fortnight(db, v, 900, 200.0, 200.0)                # half-logged days read as a very slow burn: held to 15% off
    assert pace.burn(_row(db, v.id), db, tv, NOW)[0] == round(tv["tdee"] * 0.85)
    w, tw = _adult(db, reported_maintenance=2900)
    assert pace.burn(w, db, tw, NOW) == (2900, "the maintenance number they brought")


def test_the_two_week_cycle_leaves_an_agreed_number_alone(db, on):
    import adaptive_targets
    import pace
    u, t = _adult(db)
    _fortnight(db, u, t["calories"], 200.0, 200.0)      # eating the number and not losing: the cycle would step it down
    u = _row(db, u.id)
    before = adaptive_targets.evaluate(u, db, NOW)
    assert before["change"] and before["new"] < before["old"]
    u = _on_pace(db, u, "firm", NOW - timedelta(days=3))
    after = adaptive_targets.evaluate(u, db, NOW)
    assert not after["change"] and after["new"] == after["old"] and after["reason"].startswith("a pace is agreed")
    assert after["est_expenditure"] == before["est_expenditure"]      # it still measures



def test_a_step_down_reaches_the_row_when_the_person_was_loaded_by_another_session(db, on):
    """The context builder gets a person loaded elsewhere and a session of its own (agent_loop.run_agent_loop)."""
    import pace
    from models import User, get_session
    u, t = _adult(db)
    u = _on_pace(db, u, "hard", NOW - timedelta(days=16), number=pace.lowest("hard", False, 200, t["tdee"]))
    for days_ago, lbs in ((19, 200.5), (16, 199.5), (12, 197.2), (9, 196.8), (5, 194.3), (1, 193.7)):
        _weigh(db, u, days_ago, lbs)
    theirs = get_session()
    try:
        person = theirs.get(User, u.id)
        theirs.expunge(person)                           # as the caller hands it over: not this session's to write
    finally:
        theirs.close()
    builder = get_session()
    try:
        block = pace.context_block(person, builder, NOW)
    finally:
        builder.close()
    assert "THE PACE WAS STEPPED DOWN from hard to firm" in block and "Their pace: firm" in block
    assert _row(db, u.id).features_introduced["pace"]["level"] == "firm"
    assert pace.current(person, NOW)["level"] == "firm"              # and the caller's copy reads the same


# ── The numbers hold for the day (2026-12-28) ─────────────────────────────────────────────────────────────────────
# Live, a teen's morning weigh-in in the sit-down moved the measured burn 3,340 to 3,360 between the number the coach
# quoted and the range the tools took (2,780 to 2,800), and the coach had to correct itself in 5 of 5 runs.

def _numbers(db, u, now):
    import macro_calculator as mc
    import pace
    u = _row(db, u.id)
    p = pace.person(u, db, None, now)
    return {"weight": p["weight"], "burn": p["burn"], "resting": round(p["resting"]),
            "lowest": {lv: pace.lowest_for(lv, p) for lv in pace.LEVELS},
            "range": mc.calorie_pick_bounds(u, mc.calculate_targets(u), session=db)[:2]}


def test_a_weighin_mid_conversation_moves_no_number_until_tomorrow(db, on, at):
    from models import WeightLog
    import pace
    u, _ = _teen_ready(db, weighins=False)
    for i in range(1, 14):
        _eat(db, u, TODAY - timedelta(days=i), 3000)
    for d in (14, 12, 10, 8, 6, 4, 2, 1):
        _weigh(db, u, d, 151.0 - (14 - d) * 0.1)
    before = _numbers(db, u, NOW)
    assert before["burn"] and "measured" in pace.person(_row(db, u.id), db, None, NOW)["burn_from"]
    # the morning's weigh-in, logged in the sit-down the way log_weight does it: a reading, and the form's weight
    row = _row(db, u.id)
    db.add(WeightLog(user_id=row.id, weight_lbs=148.0, weighed_at=NOW - timedelta(minutes=2)))
    row.weight_lbs = 148.0
    db.commit()
    assert _numbers(db, u, NOW) == before
    assert _numbers(db, u, NOW + timedelta(hours=3)) == before          # still today in Los Angeles
    tomorrow = NOW + timedelta(days=1)
    at(tomorrow)
    after = _numbers(db, u, tomorrow)
    assert after["weight"] < before["weight"] and after["burn"] != before["burn"]


def test_the_first_weighin_ever_holds_for_the_rest_of_its_day(db, on):
    from models import WeightLog
    import pace
    u, _ = _adult(db)
    _goal(u, 180)
    _weigh(db, u, 0, 199.0)                                              # this morning, their first
    first = _numbers(db, u, NOW)
    assert first["weight"] == 199.0
    row = _row(db, u.id)
    db.add(WeightLog(user_id=row.id, weight_lbs=196.0, weighed_at=NOW - timedelta(minutes=1)))
    row.weight_lbs = 196.0
    db.commit()
    # the pace's numbers hold; set_targets' own range with no pace agreed is the formula's, as before, and moves
    held = lambda n: {k: v for k, v in n.items() if k != "range"}
    assert held(_numbers(db, u, NOW)) == held(first)


def test_held_lowest_keeps_the_talks_hard_number_only_close_fresh_and_above_the_floor():
    import pace
    p = {"teen": True, "weight": 150.0, "burn": 3350, "resting": 1680.0, "computed": {"calories": 3000}}
    live = pace.lowest_for("hard", p)
    talk = lambda n, days=1: {"talk": {"at": (NOW - timedelta(days=days)).isoformat(), "numbers": {"hard": n}}}
    assert pace.held_lowest("hard", p, {}, NOW) == live
    assert pace.held_lowest("hard", p, talk(live - 20), NOW) == live - 20                   # the number they heard
    assert pace.held_lowest("hard", p, talk(live - pace.STEP_SLACK), NOW) == live - pace.STEP_SLACK
    assert pace.held_lowest("hard", p, talk(live - pace.STEP_SLACK - 10), NOW) == live      # moved too far: today's
    assert pace.held_lowest("hard", p, talk(live + 20), NOW) == live                        # today's is lower: today's
    assert pace.held_lowest("hard", p, talk(live - 20, days=15), NOW) == live              # a stale talk
    assert pace.held_lowest("firm", p, talk(live - 20), NOW) == pace.lowest_for("firm", p)  # the talk is about hard
    q = {**p, "burn": 2000, "resting": 1700.0}                          # held at the floor, never under it
    floor = pace.floor_for("hard", True, 1700.0)
    assert pace.held_lowest("hard", q, talk(floor - 20), NOW) == pace.lowest_for("hard", q) == floor


def test_a_yes_the_day_after_the_talk_gets_the_number_gone_through(db, on, at):
    import macro_calculator as mc
    import pace
    u, t = _teen_ready(db, weighins=True)
    assert pace.handle_pace_talk(u.id, {**TALK, "who_knows": "my dad knows"}).startswith("ok")
    row = _row(db, u.id)
    st = dict(row.features_introduced["pace"])
    live = pace.lowest_for("hard", pace.person(row, db, None, NOW))
    assert st["talk"]["numbers"] == {"hard": live}
    # overnight a weigh-in moved the burn: today's hard number is 20 over the one they heard yesterday
    st["talk"] = {**st["talk"], "numbers": {"hard": live - 20}}
    row.features_introduced = {**row.features_introduced, "pace": st}
    db.commit()
    _said(db, u, "ok yes. lets do it")
    out = pace.handle_set_pace(u.id, {"level": "hard", "their_words": "yes lets do it"})
    assert out.startswith("ok: their pace is hard") and f"takes {live - 20:,} to" in out
    u = _row(db, u.id)
    assert mc.calorie_pick_bounds(u, t)[0] == live - 20
    assert mc.apply_target_override(u.id, calories=live - 20)["accepted"] == {"calories": live - 20}
    assert f"eating no lower than {live - 20:,} a day" in pace.context_block(_row(db, u.id), db, NOW)


def test_evaluate_reads_only_the_weighins_up_to_its_now(db):
    import adaptive_targets
    u, t = _adult(db)
    _fortnight(db, u, 2300, 200.0, 198.0)
    u = _row(db, u.id)
    before = adaptive_targets.evaluate(u, db, NOW - timedelta(hours=1))
    _weigh(db, u, 0, 190.0, NOW + timedelta(hours=4))                    # weighed after that instant
    again = adaptive_targets.evaluate(_row(db, u.id), db, NOW - timedelta(hours=1))
    assert again["weighins"] == before["weighins"] and again["est_expenditure"] == before["est_expenditure"]


# ── A number set by hand stands (founder 2026-12-28: "hand-set number stands") ──────────────────────────────────────
# Run on production's data with the switch forced on, a 16-year-old's founder-set 2,700 sat under the 3,170 the
# under-18 ladder let set_targets take, and an adult's founder-set 1,200 under the floor the block calls "never a good
# day". The pace now leaves such a number be: the goal math stays, the ladder, the floor's judgement and set_pace go.

def _by_hand(db, user, calories: int):
    import hand_texts
    row = _row(db, user.id)
    row.calorie_target, row.targets_source = calories, "user"
    hand_texts.record(row, calories=calories, now=NOW)
    db.commit()
    return _row(db, user.id)


def test_a_number_set_by_hand_keeps_its_range_and_gets_the_goal_math_only(db, on, monkeypatch):
    import macro_calculator as mc
    import pace
    monkeypatch.setattr(config, "HAND_TEXTS_STAND_ENABLED", True, raising=False)
    for make, number, goal_lbs in ((_teen, 2400, 141), (_adult, 1500, 180)):
        u, t = make(db)
        _goal(u, goal_lbs)
        u = _by_hand(db, u, number)
        assert pace.hand_set(u) == number
        on_range = mc.calorie_pick_bounds(u, t, session=db)[:2]
        monkeypatch.setattr(config, "PACE_WITH_PERSON_ENABLED", False)
        off_range = mc.calorie_pick_bounds(_row(db, u.id), t, session=db)[:2]
        monkeypatch.setattr(config, "PACE_WITH_PERSON_ENABLED", True)
        assert on_range == off_range                                    # no ladder over it, under 18 included
        block = pace.context_block(_row(db, u.id), db, NOW)
        assert f"Their number, {number:,}, was set on purpose (A NUMBER SET ON PURPOSE) and the paces leave it be" in block
        assert f"The number on file, {number:,}, gives about" in block   # the goal math stays
        assert "never a good day" not in block and "The paces (measured" not in block
        assert "set_targets takes" not in block and "Prescribe a pace" not in block
        out = pace.handle_set_pace(u.id, {"level": "steady"})
        assert out.startswith(f"error: their number, {number:,}, was set on purpose and stands")
        assert not pace.current(_row(db, u.id), NOW)["agreed"]


def test_a_number_set_by_hand_is_never_stepped_and_its_goal_can_still_be_saved(db, on, monkeypatch):
    import pace
    monkeypatch.setattr(config, "HAND_TEXTS_STAND_ENABLED", True, raising=False)
    u, _ = _adult(db)
    _goal(u, 180)
    falls = ((20, 200), (18, 199.5), (13, 196), (11, 195.5), (6, 192), (4, 191.5))   # far too fast, two weeks
    twin, _ = _adult(db)                                                # the same, with no number set by hand
    twin = _on_pace(db, twin, "hard", NOW - timedelta(days=20))
    for d, lbs in falls:
        _weigh(db, twin, d, lbs)
    assert pace.settle(_row(db, twin.id), db, NOW)["to"] == "firm"
    u = _on_pace(db, u, "hard", NOW - timedelta(days=20))              # agreed before the number was set by hand
    u = _by_hand(db, u, 1600)
    for d, lbs in falls:
        _weigh(db, u, d, lbs)
    assert pace.settle(_row(db, u.id), db, NOW) is None
    assert "stepped" not in _row(db, u.id).features_introduced["pace"]
    out = pace.handle_set_pace(u.id, {"goal_weight_lbs": 178, "goal_date": "2027-04-30", "level": "firm"})
    assert out.startswith("error: their number, 1,600, was set on purpose") and out.endswith("Their goal is saved.")
    assert pace.goal(_row(db, u.id))["weight"] == 178.0
