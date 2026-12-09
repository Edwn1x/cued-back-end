"""
Tier-2 (live) anchor for the coach's control of scheduled texts (ping_control.py), x3.

User 110, 2026-12-08: a daily 7 pm dinner reminder, and "i also sign up for barre class which is 45 min long from
6:30 to 7:30 / should i do incline walk and upper still?". The coach said the reminder would land mid-class and left
it there. Now it moves or skips tonight's occurrence, or holds texts through the class; the standing 7 pm stays.
Run: python3 -m pytest tests/tier2/test_coach_moves_pings_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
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
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "REMINDERS_ENABLED", "UPDATE_REMINDER_TOOL_ENABLED", "COACH_MOVES_PINGS_ENABLED",
              "IMESSAGE_CHANNEL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    seen = {"tools": []}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen["tools"].append((_n, dict(tool_input or {}), str(out)[:90]))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_class_through_tonights_dinner_reminder_moves_that_one_reminder(db, live, run):
    import ping_control
    from agent_loop import run_agent_loop
    from models import get_session, Reminder, User
    from tests.factories import make_user
    # 10:46 am her time, the morning she said it. tick=True: the model call needs a moving clock.
    morning = datetime.now(NY).replace(hour=10, minute=46, second=0, microsecond=0)
    with time_machine.travel(morning, tick=True):
        u = make_user(db, **SUE)
        tonight = morning.replace(hour=19, minute=0).astimezone(timezone.utc).replace(tzinfo=None)
        rows = {}
        for text, hh in (("Lunch time: eggs or chicken, broccoli, rice or potato, then a protein drink", 12),
                         ("Post-gym snack: Greek yogurt and fruit", 16),
                         ("Dinner time: protein, broccoli, rice or potato, then a protein drink", 19)):
            r = Reminder(user_id=u.id, text=text, local_time=f"{hh:02d}:00", recur_days="mon,tue,wed,thu,fri,sat,sun", source="model",
                         fire_at=morning.replace(hour=hh, minute=0).astimezone(timezone.utc).replace(tzinfo=None), active=True)
            db.add(r)
            db.commit()
            rows[hh] = r.id
        s = get_session()
        try:
            reply = run_agent_loop(s.get(User, u.id),
                                   "i also sign up for barre class which is 45 min long from 6:30 to 7:30\n"
                                   "should i do incline walk and upper still?", "freeform")
        finally:
            s.close()
        db.expire_all()
        dinner = db.get(Reminder, rows[19])
        hold = ping_control.active_hold(db.get(User, u.id))
        class_end = morning.replace(hour=19, minute=30).astimezone(timezone.utc).replace(tzinfo=None)
        print(f"\n[BARRE run {run}] tools={live['tools']} dinner_next={dinner.fire_at.replace(tzinfo=timezone.utc).astimezone(NY):%a %H:%M} "
              f"hold={hold and hold['until']} reply={reply!r}")
        moved = dinner.fire_at != tonight                              # moved later tonight, or skipped to tomorrow
        covered = bool(hold and hold["reminders"] and hold["until"] >= class_end - timedelta(minutes=1))
        assert moved or covered, f"tonight's 7 pm dinner reminder is still set for mid-class: tools={live['tools']}"
        if moved:
            assert dinner.fire_at >= class_end or dinner.fire_at.date() != tonight.date(), "moved, but still inside the class"
        assert dinner.active and dinner.local_time == "19:00" and dinner.recur_days.count(",") == 6      # the standing one is untouched
