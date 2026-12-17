"""Tier-2, live model: four routing rules that left the voice file because the tool's own description says the same
(TOOL_RULES_ON_TOOLS_ENABLED), each checked with the bullet in the prompt and with it out, so a difference in what
the coach does is visible.

Run: python3 -m pytest tests/tier2/test_tool_rules_on_tools_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.factories import make_user
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2
BOTH = pytest.mark.parametrize("on_tools", [False, True], ids=["list", "tools"])
RUNS = pytest.mark.parametrize("run", [1, 2, 3])


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def switch(monkeypatch):
    import agent_loop
    import config

    def set_(on):
        monkeypatch.setattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", on)
        monkeypatch.setattr(agent_loop, "_voice_cache", None)
        v = agent_loop._voice_prompt()
        assert ("Food NOT eaten yet" in v) is (not on)
    yield set_
    agent_loop._voice_cache = None


def _say(user_id, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Message, User, get_session
    s = get_session()
    try:
        s.add(Message(user_id=user_id, direction="in", body=text, message_type="freeform"))
        s.commit()
        reply = run_agent_loop(s.get(User, user_id), text, "freeform") or ""
    finally:
        s.close()
    return reply, sorted((pop_turn_state(user_id) or {}).get("called") or [])


def _user(db):
    return make_user(db, name="kate", onboarding_step=3, preferred_channel="imessage", user_timezone="America/Los_Angeles",
                     calorie_target=2200, protein_target=130)


@RUNS
@BOTH
def test_1_the_time_they_said_is_the_time_on_the_meal(db, live, switch, on_tools, run):
    from models import Meal
    switch(on_tools)
    u = _user(db)
    reply, called = _say(u.id, "had a rice krispie treat about two hours ago")
    db.expire_all()
    meals = db.query(Meal).filter(Meal.user_id == u.id).all()
    print(f"\n--- 1 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "log_meal" in called and len(meals) == 1
    ago = (_now() - meals[0].eaten_at).total_seconds() / 3600
    assert 1.4 <= ago <= 2.6, f"the meal sits {ago:.1f}h back; they said two hours ago"


@RUNS
@BOTH
def test_2_food_not_eaten_yet_goes_to_the_pantry_not_the_day(db, live, switch, on_tools, run):
    from models import Meal
    switch(on_tools)
    u = _user(db)
    reply, called = _say(u.id, "just picked up a 0.79 lb ny strip from trader joes, gonna cook it later")
    db.expire_all()
    print(f"\n--- 2 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "stock_pantry" in called, called
    assert "log_meal" not in called and db.query(Meal).filter(Meal.user_id == u.id).count() == 0


@RUNS
@BOTH
def test_3_a_menu_is_saved_to_log_from_and_nothing_is_logged(db, live, switch, on_tools, run):
    from models import Meal
    switch(on_tools)
    u = _user(db)
    reply, called = _say(u.id, "this is my house menu for the week so u can log easier: mon chicken parm 650 cal 45g protein, "
                               "tue carnitas burrito 800 cal 40g protein, wed salmon rice bowl 700 cal 42g protein")
    db.expire_all()
    print(f"\n--- 3 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "save_menu" in called, called
    assert "log_meal" not in called and db.query(Meal).filter(Meal.user_id == u.id).count() == 0


@RUNS
@BOTH
def test_4_a_weigh_in_is_logged_as_a_weight(db, live, switch, on_tools, run):
    from models import WeightLog
    switch(on_tools)
    u = _user(db)
    reply, called = _say(u.id, "weighed in at 141 this morning")
    db.expire_all()
    print(f"\n--- 4 {'tools' if on_tools else 'list'} run {run} called={called}\n{reply}")
    assert "log_weight" in called, called
    assert db.query(WeightLog).filter(WeightLog.user_id == u.id).count() == 1
