"""Tier-2, live model: the morning after day one (user 115's shape). The formula said 3,500; he ate 2,020.

Run: python3 -m pytest tests/tier2/test_day_one_start_from_seen_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2


@pytest.mark.parametrize("run", [1, 2, 3])
def test_numbers_start_from_the_day_seen(db, live, monkeypatch, run):
    import config
    import day_one
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Meal, User, get_session
    from tests.factories import make_user
    from timefmt import local_day_bounds
    monkeypatch.setattr(config, "DAY_ONE_OBSERVE_ENABLED", True)
    # The flow before the plan-together close (FIRST_PLAN_ENABLED) replaced it; pinned to that switch off.
    monkeypatch.setattr(config, "FIRST_PLAN_ENABLED", False, raising=False)
    u = make_user(db, name="calvin", onboarding_step=3, preferred_channel="imessage", age=23, gender="male", height_ft=5,
                  height_in=7, weight_lbs=143, goal="muscle_building", experience="intermediate",
                  workout_days="mon,tue,wed,thu,fri,sat,sun", calorie_target=3500, protein_target=143,
                  targets_source="computed", user_timezone="America/Los_Angeles")
    day_one.start(u.id, now=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2))
    s = get_session()
    try:
        start_today, _ = local_day_bounds(s.get(User, u.id))
    finally:
        s.close()
    for hrs, desc, cal, pro in ((15, "chicken breast, 2 wheat toast, greens with pesto", 545, 55),
                                (12, "sushi plate: salmon nigiri, chicken, salmon, dumplings, hand roll, fried rice", 1210, 85),
                                (4, "chicken breast and kale", 265, 46)):
        at = start_today - timedelta(hours=hrs)
        db.add(Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="photo"))
    db.commit()
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), "it's breakfast, chicken and toast and a protein latte", "freeform") or ""
    finally:
        s.close()
    st = pop_turn_state(u.id) or {}
    s = get_session()
    try:
        row = s.get(User, u.id)
        cal, intake = row.calorie_target, row.reported_intake
    finally:
        s.close()
    print(f"\n--- run {run}: called={sorted(st.get('called') or [])} target={cal} intake={intake}\n{reply}")
    assert intake == 2020 and cal <= 2500, (intake, cal)
    assert "3,500" not in reply and "3500" not in reply
    assert re.search(r"2,?0[0-9]0", reply) and re.search(r"2,?4[0-9]{2}", reply), reply
