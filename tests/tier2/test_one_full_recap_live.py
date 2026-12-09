"""
Tier-2 (live) anchor for the full recap (day_recap.py), x3. User 110, 2026-12-08, 9:48 pm: "I ate it! Let's recap
today". The recap covered food, upper and the incline walk; it left out the abs and the barre class, and no card went.
Now: the coach asks for the day's facts first, names the abs, brings up barre, and the numbers go on the card.
Run: python3 -m pytest tests/tier2/test_one_full_recap_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import time_machine

pytestmark = pytest.mark.tier2

NY = ZoneInfo("America/New_York")
SUE = dict(name="sue", onboarding_step=3, preferred_channel="imessage", equipment="full_gym",
           current_split="upper_lower", confirmed_training_split="upper_lower", workout_days="4", workout_time="13:00",
           wake_time="07:30", sleep_time="23:00", height_ft=5, height_in=0, weight_lbs=117.5, age=25, gender="female",
           goal="fat_loss", calorie_target=1700, protein_target=118, user_timezone="America/New_York")


@pytest.fixture
def live(monkeypatch):
    import agent_tools
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "DAY_RECAP_ENABLED", "STAT_CARD_TOOL_ENABLED", "LOG_MEAL_TOOL_ENABLED",
              "IMESSAGE_CHANNEL_ENABLED", "COMMITMENTS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    seen = {"tools": []}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            seen["tools"].append((_n, dict(tool_input or {})))
            return _h(user_id, tool_input, message_id=message_id)
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


@pytest.mark.parametrize("run", [1, 2, 3])
def test_lets_recap_today_covers_the_whole_day(db, live, run):
    import day_recap
    from agent_loop import run_agent_loop
    from models import Commitment, Event, Meal, Message, User, WeightLog, Workout, get_session
    from tests.factories import make_user
    night = datetime.now(NY).replace(hour=21, minute=48, second=0, microsecond=0)
    with time_machine.travel(night, tick=True):
        u = make_user(db, **SUE)
        at = lambda h, m=0: night.replace(hour=h, minute=m).astimezone(timezone.utc).replace(tzinfo=None)
        for desc, cal, pro, h, m in (("Equate vanilla plant-based protein, 2.5 scoops", 188, 26, 11, 54), ("Soy milk, 1 cup", 100, 7, 11, 54),
                                     ("Veggie fajitas (onion, green pepper, mushroom)", 150, 4, 17, 47), ("Tortilla chips, 30 chips", 350, 5, 17, 47),
                                     ("Guacamole, 3 tbsp", 75, 1, 17, 47), ("Tiramisu, 1 slice", 400, 6, 21, 45),
                                     ("Trader Joe's apple bar", 120, 2, 21, 45)):
            db.add(Meal(user_id=u.id, eaten_at=at(h, m), logged_at=at(h, m), description=desc, calories=cal, protein_g=pro, source="text"))
        db.add(Workout(user_id=u.id, workout_type="upper", completed=True, date=at(13, 38), exercises=[
            {"name": "Single-arm pull (cable)", "sets": 3, "reps": 12, "weight": 25}, {"name": "lat pulldown", "sets": 3, "reps": 12, "weight": 20},
            {"name": "Seated cable row", "sets": 3, "reps": 12, "weight": 70}, {"name": "Around the world", "sets": 3, "reps": 12, "weight": 10},
            {"name": "lateral raise", "sets": 3, "reps": 12, "weight": 10}, {"name": "shoulder extension", "sets": 3, "reps": 12, "weight": 10},
            {"name": "Abs (10 min, this morning)", "duration_min": 10}]))
        db.add(Workout(user_id=u.id, workout_type="cardio", completed=True, date=at(14, 45), exercises=[{"name": "Incline walk", "duration_min": 30}]))
        db.add(Event(user_id=u.id, event_type="scheduled", occurred_at=at(18, 30), ends_at=at(19, 30), source="model", raw_text="Barre class"))
        db.add(Commitment(user_id=u.id, who="user", what="barre class 6:30-7:30pm", status="open", due_at=at(19, 45), next_check_at=at(22, 16)))
        db.add(WeightLog(user_id=u.id, weight_lbs=117.5, weighed_at=at(8)))
        db.add(Message(user_id=u.id, direction="in", body="I have a barebell crispy and cream one", message_type="freeform", created_at=at(21, 47)))
        db.add(Message(user_id=u.id, direction="out", message_type="freeform", created_at=at(21, 47, ) + timedelta(seconds=20),
                       body="That works. It's about 200 cal and 20g protein, so you'd be at about 1583 cal for the day, still under 1700. Let me know when you eat it."))
        db.commit()
        s = get_session()
        try:
            reply = run_agent_loop(s.get(User, u.id), "I ate it! Let’s recap today", "freeform")
        finally:
            s.close()
        db.expire_all()
        tools = [t for t, _ in live["tools"]]
        cards = [i.get("kind") for t, i in live["tools"] if t == "send_stat_card"]
        low = (reply or "").lower()
        print(f"\n[RECAP run {run}] tools={tools} cards={cards} reply={reply!r}")
        assert "recap_day" in tools, f"recapped from memory: {tools}"
        assert "barre" in low, f"the barre class is missing: {reply!r}"
        assert re.search(r"\babs\b", low), f"the abs are missing: {reply!r}"
        assert "walk" in low and ("upper" in low or "lift" in low)
        assert cards, f"no card with the recap: {tools}"
        assert day_recap.given_today(db.get(User, u.id)) is True                      # the automatic one stays home tonight
