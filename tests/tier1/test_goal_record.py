"""A goal on file for every person, in front of the coach on every turn (build plan step 2.1).

Founder, 2026-12-04: "we also want clear goals for each person, so that should be something
established and talked well through early on ... long term goals such as 'by the end of the
semester/quarter what is your goal vs 1 month in vs by the end of week 1' and starting off
small and reasonable and making the plan that actually sticks."

Three horizons on one record: the destination in THEIR words with a date, the one-month
milestone and this week's target (the coach's). Data and tools only: nothing here texts anyone.

  - the destination is theirs: setting or changing it needs words they actually sent
  - the milestones are the coach's: it can move them freely, and every version is kept
  - one GOAL block, at the top of the context for a reply, a heartbeat tick and a setup turn
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

TODAY = date(2026, 12, 4)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Jordan", user_timezone="America/Los_Angeles", occupation_kind="student",
              place_id="berkeley", school="uc berkeley", calorie_target=2400, protein_target=140)
    kw.update(over)
    return make_user(db, **kw)


def _said(db, user, text, minutes_ago=1):
    from models import Message
    at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes_ago)
    db.add(Message(user_id=user.id, direction="in", body=text, message_type="freeform", created_at=at))
    db.commit()


def _row(db, user):
    from models import User
    db.expire_all()
    return db.get(User, user.id)


GOAL = dict(destination="bench 225 and actually look like i lift", by_date="2027-05-14", by_label="end of spring semester",
            why="wants to feel strong by summer", month_milestone="3 sessions a week, bench 185 for 5",
            week_target="2 sessions and log dinner 4 days", week_sessions=2, week_food_days=4,
            their_words="bench 225 and actually look like i lift")


def _set(user, **over):
    import goals
    return goals.set_goal(user.id, **{**GOAL, **over}, today=TODAY)


# ── the record ────────────────────────────────────────────────────────────────

def test_a_goal_is_stored_with_its_three_horizons(db):
    import goals
    user = _user(db)
    _said(db, user, "honestly i wanna bench 225 and actually look like i lift by summer")
    r = _set(user)
    assert r["ok"] is True
    g = goals.get(_row(db, user))
    assert g["destination"] == GOAL["destination"] and g["by"] == "2027-05-14" and g["by_label"] == "end of spring semester"
    assert g["month"] == {"text": GOAL["month_milestone"], "by": "2027-01-03"}
    assert g["week"] == {"text": GOAL["week_target"], "by": "2026-12-13", "sessions": 2, "food_days": 4}
    assert g["status"] == "active" and g["set_at"] and g["history"] == []


@pytest.mark.parametrize("bad,why", [
    (dict(destination=""), "destination"),
    (dict(destination="x" * 400), "destination"),
    (dict(by_date="soon"), "by_date"),
    (dict(by_date="2026-11-01"), "future"),
    (dict(by_date="2030-01-01"), "two years"),
    (dict(week_target=""), "week_target"),
    (dict(week_sessions=9), "week_sessions"),
    (dict(month_by="2028-01-01"), "month"),
])
def test_what_a_goal_must_be(db, bad, why):
    user = _user(db)
    _said(db, user, GOAL["their_words"])
    r = _set(user, **bad)
    assert r["ok"] is False and why in r["error"]


def test_the_destination_has_to_be_something_they_said(db):
    """They name the destination. A goal the coach made up for them is refused."""
    import goals
    user = _user(db)
    _said(db, user, "idk just wanna get in shape i guess")
    r = _set(user)                                        # "bench 225…" was never said
    assert r["ok"] is False and "their own words" in r["error"]
    assert goals.get(_row(db, user)) is None
    r = _set(user, destination="get in shape", their_words="just wanna get in shape")
    assert r["ok"] is True


def test_changing_the_destination_needs_their_words_too_and_keeps_the_old_one(db):
    import goals
    user = _user(db)
    _said(db, user, GOAL["their_words"], minutes_ago=30)
    _set(user)
    # the coach decides on its own that the goal should be something else: refused
    r = goals.set_goal(user.id, **{**GOAL, "destination": "lose 10 lbs", "their_words": "lose 10 lbs"}, today=TODAY)
    assert r["ok"] is False and "their own words" in r["error"]
    assert goals.get(_row(db, user))["destination"] == GOAL["destination"]
    # they say it: allowed, and the old goal is kept in the history with why it changed
    _said(db, user, "actually forget bench, i just wanna lose 10 lbs before summer")
    r = goals.set_goal(user.id, **{**GOAL, "destination": "lose 10 lbs before summer", "their_words": "i just wanna lose 10 lbs before summer",
                                   "change_reason": "they changed their mind"}, today=TODAY)
    assert r["ok"] is True
    g = goals.get(_row(db, user))
    assert g["destination"] == "lose 10 lbs before summer"
    assert [h["destination"] for h in g["history"]] == [GOAL["destination"]]
    assert g["history"][0]["reason"] == "they changed their mind" and g["history"][0]["replaced_at"]


def test_words_from_last_week_are_not_a_confirmation(db):
    user = _user(db)
    _said(db, user, GOAL["their_words"], minutes_ago=60 * 24 * 9)
    assert _set(user)["ok"] is False


def test_the_milestones_are_the_coachs_to_move(db):
    import goals
    user = _user(db)
    _said(db, user, GOAL["their_words"])
    _set(user)
    r = goals.update_milestones(user.id, week_target="1 session, finals week", week_sessions=1, week_food_days=None,
                                note="finals", today=date(2026, 12, 14))
    assert r["ok"] is True
    g = goals.get(_row(db, user))
    assert g["week"] == {"text": "1 session, finals week", "by": "2026-12-20", "sessions": 1, "food_days": None}
    assert g["destination"] == GOAL["destination"] and g["reviewed_at"]
    assert [(h["week"]["text"], h["reason"]) for h in g["history"]] == [(GOAL["week_target"], "finals")]


def test_no_milestones_without_a_goal(db):
    import goals
    user = _user(db)
    r = goals.update_milestones(user.id, week_target="2 sessions", today=TODAY)
    assert r["ok"] is False and "no goal" in r["error"]


def test_the_history_does_not_grow_forever(db):
    import goals
    user = _user(db)
    _said(db, user, GOAL["their_words"])
    _set(user)
    for i in range(goals.HISTORY_LIMIT + 6):
        goals.update_milestones(user.id, week_target=f"week {i}", today=TODAY + timedelta(days=7 * i))
    assert len(goals.get(_row(db, user))["history"]) == goals.HISTORY_LIMIT


# ── the block ─────────────────────────────────────────────────────────────────

def test_the_block_says_all_three_and_how_far_out(db):
    import goals
    user = _user(db)
    _said(db, user, GOAL["their_words"])
    _set(user)
    block = goals.context_block(_row(db, user), today=date(2026, 12, 8))
    assert block.startswith("## GOAL")
    assert '"bench 225 and actually look like i lift"' in block and "end of spring semester" in block and "22 weeks" in block
    assert "3 sessions a week, bench 185 for 5" in block and "2 sessions and log dinner 4 days" in block
    assert "Sun Dec 13" in block


def test_a_week_target_whose_date_has_passed_is_flagged_not_hidden(db):
    import goals
    user = _user(db)
    _said(db, user, GOAL["their_words"])
    _set(user)
    block = goals.context_block(_row(db, user), today=date(2026, 12, 16))
    assert "ended Sun Dec 13" in block and "no target set for this week" in block


def test_no_goal_no_block_and_switched_off_no_block(db, monkeypatch):
    import goals
    user = _user(db)
    assert goals.context_block(_row(db, user), today=TODAY) is None
    _said(db, user, GOAL["their_words"])
    _set(user)
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", False)
    assert goals.context_block(_row(db, user), today=TODAY) is None


def test_the_block_is_at_the_top_for_a_reply_a_tick_and_a_setup_turn(db, monkeypatch):
    """One place (build_loop_context) feeds all three, including the early return a setup turn takes."""
    import goals
    import intake
    from agent_loop import build_loop_context
    user = _user(db)
    _said(db, user, GOAL["their_words"])
    _set(user)
    row = _row(db, user)
    ctx = build_loop_context(row, db)                              # a reply, and the first block of a heartbeat tick
    assert "## GOAL" in ctx and ctx.index("## GOAL") < 400
    import heartbeat, inspect
    assert "build_loop_context(user, session)" in inspect.getsource(heartbeat)
    # a setup turn: the loop's context is the SETUP block, with the goal still above it
    mid = _user(db, onboarding_step=2)
    _said(db, mid, GOAL["their_words"])
    _set(mid)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_ENABLED", True)
    intake.begin_turn(mid.id, {"mode": "friend", "missing": [("injuries", "any injuries")], "card_missing": []})
    try:
        ctx = build_loop_context(_row(db, mid), db)
    finally:
        intake.end_turn(mid.id)
    assert "## GOAL" in ctx and "## SETUP IN PROGRESS" in ctx and ctx.index("## GOAL") < ctx.index("## SETUP IN PROGRESS")


# ── the tools ─────────────────────────────────────────────────────────────────

def test_the_tools_are_offered_only_when_switched_on(db, monkeypatch):
    import goals
    assert [t["name"] for t in goals.tools()] == ["goal_dates", "set_goal", "update_goal_milestones"]
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", False)
    assert goals.tools() == []


def test_goal_dates_tool_reasons_from_their_school_calendar(db, monkeypatch):
    from agent_tools import dispatch_tool
    import goals
    monkeypatch.setattr(goals, "_today", lambda user: TODAY)
    user = _user(db)
    out = dispatch_tool("goal_dates", {}, user.id)
    assert "end of spring semester" in out and "23 weeks" in out and "end of fall semester (2 weeks out)" in out
    out = dispatch_tool("goal_dates", {"event_name": "spring break trip", "event_date": "2027-03-20"}, user.id)
    assert "spring break trip" in out and "15 weeks" in out


def test_set_goal_tool_refuses_in_plain_words_and_stores_on_success(db, monkeypatch):
    from agent_tools import dispatch_tool
    import goals
    monkeypatch.setattr(goals, "_today", lambda user: TODAY)
    user = _user(db)
    args = {k: v for k, v in GOAL.items()}
    out = dispatch_tool("set_goal", args, user.id)
    assert out.startswith("error: goal_kind is missing")           # their numbers are computed from it
    args["goal_kind"] = ["muscle_building", "strength"]
    out = dispatch_tool("set_goal", args, user.id)
    assert out.startswith("error:") and "their own words" in out and goals.get(_row(db, user)) is None
    _said(db, user, GOAL["their_words"])
    out = dispatch_tool("set_goal", args, user.id)
    assert out.startswith("saved") and goals.get(_row(db, user))["destination"] == GOAL["destination"]
    assert _row(db, user).goal == "muscle_building,strength"
    out = dispatch_tool("update_goal_milestones", {"week_target": "3 sessions", "week_sessions": 3, "note": "week one went well"}, user.id)
    assert out.startswith("saved") and goals.get(_row(db, user))["week"]["sessions"] == 3


def test_the_tools_do_nothing_when_switched_off(db, monkeypatch):
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", False)
    user = _user(db)
    assert dispatch_tool("set_goal", dict(GOAL), user.id).startswith("error:")
