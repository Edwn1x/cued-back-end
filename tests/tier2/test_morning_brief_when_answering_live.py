"""
Tier-2 (live): someone who is answering gets a short good morning.

Production 2026-12-15 to 12-28: morning check-ins went from 5 to 11 a day to 1 to 5 after 12-25, when the check-in
started reading the person first. That held people in a stretch of silence, as meant, and also people who were
answering: of those who texted the day before, about 45% got a morning text before and 25 to 35% after ("8am and his
first meal usually lands around 2pm, so there's no gap yet and nothing specific to say"). Founder, 2026-12-28: "it can
atleast tell them good morning, give them a weather update, remind them of the goal for the day and what not.
something short and brief no?"

A made-up lifter who texted yesterday afternoon and left two of the coach's evening texts unanswered, 25 minutes
after waking on a workout day: the check-in sends a short morning text, x3. Someone silent for five days is printed
for comparison (the code's ceiling allows one text in that stretch, so a text there is not a failure).
Run: python3 -m pytest tests/tier2/test_morning_brief_when_answering_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.tier2

JO = dict(name="jo", onboarding_step=3, preferred_channel="imessage", equipment="gym", current_split="upper_lower",
          wake_time="07:45", sleep_time="23:30", height_ft=5, height_in=6, weight_lbs=140, age=21, gender="female",
          goal="muscle_gain", calorie_target=2300, protein_target=130, workout_time="17:00")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _tz_and_day(local_hour: int, local_min: int):
    n = datetime.now(timezone.utc)
    offset = round(((local_hour * 60 + local_min) - (n.hour * 60 + n.minute)) / 60) % 24
    if offset > 14:
        offset -= 24
    tz = f"Etc/GMT-{offset}" if offset >= 0 else f"Etc/GMT+{-offset}"
    from zoneinfo import ZoneInfo
    return tz, n.astimezone(ZoneInfo(tz))


def _setup(db, monkeypatch, *, silent_days: float):
    import config
    import sms
    import weather
    from models import Message
    from tests.factories import make_user
    import json, os
    from pathlib import Path
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():                               # production's switches (the morning material rides several)
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    monkeypatch.setattr(config, "HEARTBEAT_RHYTHM_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "_send_imessage_poll", lambda phone, title, options: "POLL1", raising=False)
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    monkeypatch.setattr(weather, "weather_line", lambda user, *a, **k: "48° and clear, 61° by 3pm", raising=False)
    tz, local = _tz_and_day(8, 10)
    day = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][local.weekday()]
    u = make_user(db, **dict(JO, user_timezone=tz, wake_time=f"{(local - timedelta(minutes=25)):%H:%M}",
                             workout_days=day, created_at=_now() - timedelta(days=30)))
    t = _now() - timedelta(days=silent_days)
    db.add(Message(user_id=u.id, direction="in", body="upper done, bench went up 5", message_type="freeform", created_at=t))
    db.add(Message(user_id=u.id, direction="out", body="Nice, that's the 5 we wanted. Lower is next.",
                   message_type="freeform", created_at=t + timedelta(seconds=30)))
    if silent_days > 2:
        db.add(Message(user_id=u.id, direction="out", body="how did lower go?", message_type="heartbeat",
                       created_at=t + timedelta(days=2)))
    else:
        # The production shape (12-25 to 12-28): they texted in the afternoon, then left the coach's evening texts
        # unanswered, and the morning read as "two of my texts are still unanswered, nothing new".
        ev = _now() - timedelta(hours=11)
        db.add(Message(user_id=u.id, direction="out", body="Good day: 2 meals logged and upper done. Lower tomorrow.",
                       message_type="heartbeat", created_at=ev))
        db.add(Message(user_id=u.id, direction="out", body="want me to plan your week before monday?",
                       message_type="heartbeat", created_at=ev + timedelta(hours=1)))
    db.commit()
    return u


@pytest.mark.parametrize("run", [1, 2, 3])
def test_someone_answering_gets_a_short_good_morning(db, monkeypatch, run):
    import heartbeat
    from models import User
    u = _setup(db, monkeypatch, silent_days=0.7)
    row = db.get(User, u.id)
    assert heartbeat.guardrail_reason(row, db) is None
    assert "## MORNING OPEN" in heartbeat._proactive_context(row, db), "no morning material: the setup is off"
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[ANSWERING run {run}] spoke={spoke} :: {payload!r}")
    assert spoke is True, f"held the good morning: {payload!r}"
    assert len(str(payload)) < 400, "not short"


@pytest.mark.parametrize("run", [1, 2])
def test_for_comparison_someone_silent_five_days(db, monkeypatch, run):
    import heartbeat
    from models import User
    u = _setup(db, monkeypatch, silent_days=5)
    reason = heartbeat.guardrail_reason(db.get(User, u.id), db)
    if reason:
        print(f"\n[SILENT run {run}] held by code: {reason}")
        return
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[SILENT run {run}] spoke={spoke} :: {payload!r}")
