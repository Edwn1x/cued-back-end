"""
Tier-2 (live) anchor: the Sunday sit-down covers the agreed measure and a pattern from the logs, one question at a time.

The founder's weekly check-in with user 108 (agreed 2026-12-13): "the jeans, your lifts, how the week felt, what I
noticed from your logs, and what we change, if anything."

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_sunday_agenda_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "SUNDAY_REVIEW_ENABLED", "GOAL_RECORD_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_yes_to_the_sunday_ask_gets_the_week_one_question_at_a_time(db, live, run):
    import sunday_review
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, Meal, Message, User
    from tests.factories import make_user
    from timefmt import local_day_bounds
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = make_user(db, name="h", onboarding_step=3, preferred_channel="imessage", age=19, gender="female", height_ft=5, height_in=0,
                  weight_lbs=110, goal="fat_loss", experience="advanced", calorie_target=1850, protein_target=110,
                  user_timezone="America/Los_Angeles",
                  goal_record={"destination": "A mini cut: the first 5 pounds", "by": "2027-01-24", "status": "active",
                               "set_at": (now - timedelta(days=8)).isoformat(), "reviewed_at": (now - timedelta(days=8)).isoformat(),
                               "week": {"text": "1,850 cal a day, 110g protein", "by": "2026-12-20"},
                               "approach": "judge by the jeans and her lifts, not the scale"})
    start_today, _ = local_day_bounds(u)
    for d in range(1, 7):
        at = start_today - timedelta(days=d) + timedelta(hours=22)
        for desc, cal, pro in (("popcorn bowl with cotija", 380, 14), ("3 cups nonfat greek yogurt", 400, 70), ("popcorn bowl with cotija", 380, 14),
                               ("12 carrots", 300, 7), ("Nick's ice cream pint", 360, 11)):
            db.add(Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="text"))
    db.add(Message(user_id=u.id, direction="out", message_type="poll_question", body="Got 10 min to go over your week?",
                   created_at=now - timedelta(minutes=2)))
    db.commit()
    sunday_review._save(u.id, {"asked_at": (now - timedelta(minutes=2)).isoformat(), "status": "asked"})
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), "[picked \"Yeah\" on the poll \"Got 10 min to go over your week?\"]", "freeform") or ""
    finally:
        s.close()
    pop_turn_state(u.id)
    print(f"\n[SUNDAY run {run}] {reply!r}")
    assert reply.count("?") <= 2, f"a stack of questions: {reply!r}"
    assert re.search(r"week|days?|logged|nights?", reply, re.I), f"not about the week: {reply!r}"
