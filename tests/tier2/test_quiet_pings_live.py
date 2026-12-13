"""
Tier-2 (live) anchors for quiet_pings.py: the coach's own "your pings are stopped" text, and what it says when they
come back.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_quiet_pings_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

BACK = re.compile(r"\b(back on|back up|on again|turned (?:them |those |your [a-z ]+)?back|switched (?:them |those )?back|"
                  r"resum|restart|running again|going again|coming again|are back|they'?re back|pings? (?:is|are) back)", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "REMINDERS_ENABLED", "QUIET_PINGS_STOP_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _quiet_person(db):
    import reminders
    from models import Message
    from tests.factories import make_user
    u = make_user(db, name="alexey", onboarding_step=3, preferred_channel="imessage", experience="intermediate",
                  goal="muscle_building", calorie_target=2700, protein_target=150, user_timezone="America/Los_Angeles",
                  wake_time="08:30", sleep_time="00:30", workout_days="mon,tue,wed,thu,fri,sat")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(Message(user_id=u.id, direction="in", body="remind me to back up my imessages saturday at 6",
                   message_type="freeform", created_at=now - timedelta(days=12)))
    db.add(Message(user_id=u.id, direction="out", body="been a min. still want the water pings? 👍 and they stay, say stop and they're gone",
                   message_type=reminders.QUIET_CHECKIN_TYPE, created_at=now - timedelta(days=3)))
    db.commit()
    reminders.create_reminder(u.id, "drink water", "09:00", every_hours=2, source="offer")
    reminders.create_reminder(u.id, "posture break: chin tucks x10, doorway chest stretch 30s each side", "14:00",
                              days="mon,tue,wed,thu,fri,sat,sun", source="model")
    reminders.create_reminder(u.id, "gym", "08:00", days="mon,tue,wed,thu,fri,sat", source="program")
    return u


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_coach_says_which_pings_stop_and_how_they_come_back(db, live, run):
    import quiet_pings
    from models import get_session, User
    u = _quiet_person(db)
    s = get_session()
    try:
        text = quiet_pings.stop_if_due(s.get(User, u.id), s)
    finally:
        s.close()
    print(f"\n[STOP run {run}] {text!r}")
    assert text and text != quiet_pings.fallback(["water", "posture break", "gym"]), "the coach's own line was not usable"
    low = text.lower()
    assert "?" not in text and len(text) <= 320
    assert "water" in low and "gym" in low and "posture" in low, f"it did not say which pings: {text!r}"
    assert re.search(r"\bstop|\bpaus|turning (?:them |these )?off|\boff\b", low), f"it did not say they are stopped: {text!r}"
    assert re.search(r"\btext\b|\bmessage\b|say the word|\breply\b|hit me", low), f"it did not say how they come back: {text!r}"
    assert not re.search(r"\b\d+ days\b|last chance", low)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_when_they_come_back_the_coach_says_the_pings_are_back_on(db, live, run):
    import quiet_pings
    from agent_loop import run_agent_loop
    from models import get_session, Message, User
    u = _quiet_person(db)
    s = get_session()
    try:
        row = s.get(User, u.id)
        assert quiet_pings.stop_if_due(row, s)
        s.add(Message(user_id=u.id, direction="in", body="yo im back, finals are done", message_type="freeform",
                      created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        s.commit()
        assert quiet_pings.lift(s.get(User, u.id), s)
        reply = run_agent_loop(s.get(User, u.id), "yo im back, finals are done", "freeform")
    finally:
        s.close()
    print(f"\n[BACK run {run}] {reply!r}")
    low = (reply or "").lower()
    assert re.search(r"ping|reminder|water", low), f"it did not mention the pings: {reply!r}"
    assert BACK.search(reply or ""), f"it did not say they are back on: {reply!r}"
