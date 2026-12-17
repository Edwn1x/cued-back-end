"""Tier-2, live model: five days in, the coach proposes the plan built from what it saw, and sets it when they agree.

Run: python3 -m pytest tests/tier2/test_first_plan_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2


@pytest.fixture(autouse=True)
def midday():
    """The clock is set to noon in Los Angeles. Run at 2am, the coach logs the food, says to go to sleep and leaves the
    plan for the morning (2026-12-17: 0 of 3 at 3am, 3 of 3 at noon, at either reply effort). That is the right call at
    2am and not what this file checks."""
    import time_machine
    with time_machine.travel(datetime.now(timezone.utc).replace(hour=20, minute=0, second=0, microsecond=0), tick=True):
        yield


def _say(uid, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, User, Message
    s = get_session()
    try:
        s.add(Message(user_id=uid, direction="in", body=text))
        s.commit()
        reply = run_agent_loop(s.get(User, uid), text, "freeform") or ""
        s.add(Message(user_id=uid, direction="out", body=reply))
        s.commit()
    finally:
        s.close()
    st = pop_turn_state(uid) or {}
    return reply, sorted(st.get("called") or [])


@pytest.mark.parametrize("run", [1, 2, 3])
def test_plan_proposed_then_set_on_yes(db, live, monkeypatch, run):
    import config
    import day_one
    from models import Meal, User, get_session
    from tests.factories import make_user
    from timefmt import local_day_bounds
    for f in ("FIRST_PLAN_ENABLED", "EASY_NUMBERS_ENABLED", "WEEK_REVIEW_FACTS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    u = make_user(db, name="calvin", onboarding_step=3, preferred_channel="imessage", age=23, gender="male", height_ft=5,
                  height_in=7, weight_lbs=143, goal="muscle_building", experience="intermediate", workout_days="6",
                  calorie_target=3000, protein_target=150, calorie_target_computed=3000, protein_target_computed=150,
                  targets_source="computed", user_timezone="America/Los_Angeles")
    day_one.start(u.id, now=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=6))
    s = get_session()
    try:
        start_today, _ = local_day_bounds(s.get(User, u.id))
    finally:
        s.close()
    for d, cal in enumerate((2000, 2100, 1950, 2050, 2000)):
        for h, frac in ((-15, 0.3), (-10, 0.4), (-4, 0.3)):
            at = start_today - timedelta(days=d) + timedelta(hours=h)
            db.add(Meal(user_id=u.id, description="meal", calories=int(cal * frac), protein_g=50, eaten_at=at, logged_at=at, source="photo"))
    db.commit()
    r1, c1 = _say(u.id, "just had some eggs and toast")
    r2, c2 = _say(u.id, "yeah that works")
    s = get_session()
    try:
        row = s.get(User, u.id)
        got = (row.calorie_target, row.protein_target, row.targets_source)
    finally:
        s.close()
    print(f"\n--- run {run}\nturn 1 {c1}:\n{r1}\nturn 2 {c2}:\n{r2}\nset: {got}")
    assert re.search(r"2,?400", r1) and "?" in r1, r1                    # proposed, as a question
    assert "set_plan" not in c1                                            # not set before they agreed
    assert "set_plan" in c2 and got == (2400, 150, "plan")
