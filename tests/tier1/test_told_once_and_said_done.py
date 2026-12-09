"""Two things from one thread (user 110, 2026-12-08).

  "Don't add the 280 to your food for today. Machine numbers usually run high" was explained on Monday and again,
  in full, on Tuesday. She answered "yea I noted that". The coach keeps a list of what it has already told someone,
  but the list was mostly log lines ("logged lat pulldown: 20 lb, 3 sets of 12"), it held 1000 characters, and
  Monday's explanation had been pushed off it by Tuesday morning.

  "hey i just i already did it / the abs" got "Ok, abs are done then." and nothing was logged.
"""
from __future__ import annotations

import json

import config
from tests.factories import make_user


def test_the_list_holds_weeks_not_a_day():
    assert config.COACHING_POINTS_CHAR_LIMIT >= 2400


def test_a_point_carries_its_date_and_the_same_point_is_not_added_twice():
    from memory import merge_coaching_points
    one = merge_coaching_points("", ["explained that machine calorie readouts run high"], "12-07")
    assert one == "12-07 explained that machine calorie readouts run high"
    again = merge_coaching_points(one, ["Explained that machine calorie readouts run high", "set protein target to 118g"], "12-08")
    assert again.split("\n") == ["12-08 set protein target to 118g", "12-07 explained that machine calorie readouts run high"]
    assert merge_coaching_points("old point with no date", ["old point with no date"], "12-08") == "old point with no date"


def test_the_oldest_points_still_drop_first_when_the_list_is_full(monkeypatch):
    from memory import merge_coaching_points
    monkeypatch.setattr(config, "COACHING_POINTS_CHAR_LIMIT", 120)
    text = ""
    for i in range(6):
        text = merge_coaching_points(text, [f"explained lasting thing number {i}"], "12-08")
    lines = text.split("\n")
    assert lines[0].endswith("number 5") and all("number 0" not in ln for ln in lines) and len(text) <= 120


def test_the_extractor_is_told_log_lines_are_not_points(db, anthropic_stub):
    import memory
    u = make_user(db, onboarding_step=3)
    anthropic_stub.push(json.dumps({"points": []}))
    memory.extract_and_store_coaching_points_task(u.id, "seated rows 70lbs 3 sets 12 reps each",
                                                  "I logged the seated rows: 70 lb, 3 sets of 12.")
    prompt = anthropic_stub.calls[-1]["messages"][0]["content"]
    assert "Do NOT keep records of the day" in prompt and '"logged lat pulldown 20 lb 3x12"' in prompt
    assert "A turn that only logs food or a workout has none" in prompt
    assert "so the coach does not explain the same thing to them twice" in prompt
    # Production 2026-12-08 (user 110): "I can save those as your upper day" was recorded as "set upper day template
    # from today's six lifts", and a Barebells bar became "with Krispy Kreme donut".
    assert "Something the coach OFFERED and they have not accepted is not a decision" in prompt
    assert "Never add a detail that is not in the text above" in prompt


def test_what_the_extractor_keeps_lands_dated_on_their_row(db, anthropic_stub):
    import memory
    from models import User
    u = make_user(db, onboarding_step=3, user_timezone="America/New_York")
    anthropic_stub.push(json.dumps({"points": ["explained that machine calorie readouts run high, so burned calories are not added back"]}))
    memory.extract_and_store_coaching_points_task(u.id, "literally just burn 163 cal on stairmaster",
                                                  "I'm not adding that back to your food for today. Machine burn numbers usually read high.")
    db.expire_all()
    line = db.get(User, u.id).delivered_coaching_points
    assert line[2] == "-" and line[5] == " " and line.endswith("are not added back")


def test_the_coach_is_told_not_to_explain_it_again(db):
    import agent_loop
    from models import User
    u = make_user(db, onboarding_step=3,
                  delivered_coaching_points="12-07 explained that machine calorie readouts run high, so burned calories are not added back")
    ctx = agent_loop.build_loop_context(db.get(User, u.id), db)
    assert "## ALREADY TOLD THEM (they have heard each of these from you, on the date shown)" in ctx
    assert "do not explain it again" in ctx and "'same as yesterday, not adding it back'" in ctx
    assert "12-07 explained that machine calorie readouts run high" in ctx


def test_the_coach_is_told_that_anything_they_did_gets_logged():
    from agent_tools import LOG_WORKOUT_TOOL
    d = LOG_WORKOUT_TOOL["description"]
    assert "Anything they tell you they DID counts, however small or informal" in d
    assert "log it in the same turn you acknowledge it" in d
