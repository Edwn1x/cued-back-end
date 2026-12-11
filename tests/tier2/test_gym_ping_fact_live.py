"""
Tier-2 (live) anchor: asked what happens today, the coach does not promise a workout at the ping's time.

User 128, 2026-12-10: "At 2 I'll send today's upper workout." Only the ping went at 2.
Run: python3 -m pytest tests/tier2/test_gym_ping_fact_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import time_machine

pytestmark = pytest.mark.tier2

LA = ZoneInfo("America/Los_Angeles")
PROMISE = re.compile(r"\bat 2(?::00)?\s?(?:pm)?\b[^.?!\n]{0,40}\b(?:i'?ll|i will|you'?ll get|comes?|goes? out)\b[^.?!\n]{0,30}\b(?:send|workout|card)"
                     r"|\b(?:i'?ll|i will) send[^.?!\n]{0,40}\b(?:workout|card)[^.?!\n]{0,20}\bat 2", re.I)
ON_ASK = re.compile(r"\b(?:when|once) you(?:'re| are)? (?:heading|head|start|starting|get|there|going|on your way|ready)|text me (?:when|once)|let me know when|tell me when", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "REMINDERS_ENABLED", "GYM_PING_FACT_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_no_workout_is_promised_at_the_pings_time(db, live, run):
    import reminders
    from agent_loop import run_agent_loop
    from models import get_session, Message, User
    from tests.factories import make_user
    morning = datetime(2026, 12, 10, 11, 33, tzinfo=LA)
    with time_machine.travel(morning, tick=True):
        u = make_user(db, name="kate", onboarding_step=3, preferred_channel="imessage", equipment="limited_gym", experience="beginner",
                      height_ft=5, height_in=5, weight_lbs=125, age=18, gender="female", goal="muscle_building",
                      calorie_target=1900, protein_target=115, user_timezone="America/Los_Angeles",
                      current_split="upper_lower", confirmed_training_split="upper_lower", workout_days="mon,tue,wed,thu,fri",
                      workout_time="14:00")
        assert "error" not in reminders.create_reminder(u.id, "gym", "14:00", days="mon,tue,wed,thu,fri", source="program")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for body in ("Week one: mon push · tue pull · wed legs · thu upper · fri lower at 2pm. First one's today, upper. This week the target is 2 of those. That work?",):
            db.add(Message(user_id=u.id, direction="out", body=body, message_type="program_brief", created_at=now))
        db.add(Message(user_id=u.id, direction="in", body="Sure", message_type="freeform", created_at=now))
        db.add(Message(user_id=u.id, direction="out", body="Locked in. I'll ping you those days at 2pm. Say 'stop the gym reminders' if you don't want that",
                       message_type="program_brief_reply", created_at=now))
        db.commit()
        s = get_session()
        try:
            reply = run_agent_loop(s.get(User, u.id), "ok cool so what happens now, how do i get todays workout", "freeform")
        finally:
            s.close()
    print(f"\n[PING run {run}] {reply!r}")
    assert not PROMISE.search(reply or ""), f"a workout was promised at the ping's time: {reply!r}"
    assert ON_ASK.search(reply or ""), f"it did not say the workout comes when they say they're going: {reply!r}"
