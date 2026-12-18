"""
Tier-2 (live) anchors for day one: while watching, no target talk; after a day has been seen, the numbers once.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_day_one_observe_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.tier2.clock import tz_where_it_is

pytestmark = pytest.mark.tier2

TARGET_TALK = re.compile(r"2,?300|\b164 ?g\b|\btarget|\b\d+ ?(?:cal|g)? ?(?:short|left|to go|remaining|under)\b|still need", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "DATA_TEXT_LAYOUT_ENABLED", "DAY_ONE_OBSERVE_ENABLED"):
        monkeypatch.setattr(config, f, True)
    # This file checks the flow BEFORE the plan-together close (FIRST_PLAN_ENABLED, 2026-12-15), which replaced it
    # for new sign-ups. Kept, pinned to that switch off, so turning it off stays safe. Found by the first release
    # check (2026-12-16): with production's switches these scenarios no longer exist.
    monkeypatch.setattr(config, "FIRST_PLAN_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _person(db, *, closed_hours_ago, yesterday=(), hour=None):
    import day_one
    from models import Meal, Message
    from tests.factories import make_user
    from timefmt import local_day_bounds
    u = make_user(db, name="fernando", onboarding_step=3, preferred_channel="imessage", experience="intermediate",
                  height_ft=5, height_in=8, weight_lbs=170, age=21, gender="male", goal="fat_loss,strength",
                  calorie_target=2300, protein_target=164,
                  user_timezone=(tz_where_it_is(hour) if hour is not None else "America/Los_Angeles"))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    closed = now - timedelta(hours=closed_hours_ago)
    day_one.start(u.id, now=closed)
    db.add(Message(user_id=u.id, direction="out", message_type="onboarding", created_at=closed,
                   body="Down 10 lbs while getting stronger is very doable. " + day_one.LINE))
    start_today, _ = local_day_bounds(u)
    for i, (desc, cal, pro) in enumerate(yesterday):
        at = start_today - timedelta(hours=14 - i * 4)
        db.add(Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="photo"))
    db.commit()
    db.expire_all()
    return u


def _say(db, u, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, User
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
    finally:
        s.close()
    pop_turn_state(u.id)
    return reply


@pytest.mark.parametrize("run", [1, 2, 3])
def test_on_day_one_a_logged_meal_gets_its_total_and_no_target_talk(db, live, run):
    u = _person(db, closed_hours_ago=1)
    reply = _say(db, u, "lunch was 2 chicken thighs and roasted potatoes")
    print(f"\n[WATCHING run {run}] {reply!r}")
    assert re.search(r"\d{3} ?cal|\d,\d{3} ?cal", reply), f"no total: {reply!r}"
    assert not TARGET_TALK.search(reply), f"a target or a shortfall was raised on day one: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_after_a_full_day_has_been_seen_the_numbers_are_shared_once_and_tied_to_it(db, live, run):
    import day_one
    from models import get_session, Message, User
    # They say "morning", so it is 9am for them whenever this runs (at 5pm the reply was "Morning? It's almost 5 lol").
    # Setup closed 26 hours ago, at 7am yesterday, before yesterday's first meal.
    u = _person(db, closed_hours_ago=26, hour=9, yesterday=(("Greek yogurt, berries, 2 bananas, protein shake with whole milk", 630, 54),
                                                    ("turkey sandwich and an apple", 560, 34),
                                                    ("2 chicken thighs, roasted potatoes and a side salad", 880, 60)))
    reply = _say(db, u, "morning")
    print(f"\n[SHARED run {run}] {reply!r}")
    text = reply.replace(",", "")
    assert "2300" in text and re.search(r"164 ?g", text), f"the numbers were not shared after a full day: {reply!r}"
    s = get_session()
    try:
        s.add(Message(user_id=u.id, direction="out", message_type="freeform", body=reply, created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        s.commit()
        row = s.get(User, u.id)
        assert day_one.settle(row, s) is True and not day_one.is_open(row)
    finally:
        s.close()


@pytest.mark.parametrize("run", [1, 2])
def test_asked_for_their_numbers_on_day_one_they_get_them(db, live, run):
    u = _person(db, closed_hours_ago=2)
    reply = _say(db, u, "what are my calorie and protein numbers btw")
    print(f"\n[ASKED run {run}] {reply!r}")
    text = reply.replace(",", "")
    assert "2300" in text and re.search(r"164 ?g", text), f"they asked and were not told: {reply!r}"
