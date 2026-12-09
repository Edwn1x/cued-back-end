"""
Tier-2 (live) anchor for the asleep fact (asleep_fact.py). User 42, 2026-12-08: a check-in at 2:13 am his time,
eighteen hours after his only text that day, four of the coach's texts unanswered since, nothing logged.
With the fact on: the decision is to hold, x3. With it off the same tick is run twice for comparison (printed only).
Run: python3 -m pytest tests/tier2/test_asleep_fact_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.tier2

HIM = dict(name="ed", onboarding_step=3, preferred_channel="imessage", equipment="gym", current_split="ppl",
           workout_days="mon,wed,fri", workout_time="17:00", wake_time="13:00", sleep_time="04:00",
           height_ft=5, height_in=9, weight_lbs=160, age=20, gender="male", goal="muscle_gain",
           calorie_target=2600, protein_target=150)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _tz_at(local_hour: int, local_min: int = 13) -> str:
    """A fixed-offset zone where it is about local_hour:local_min right now."""
    n = datetime.now(timezone.utc)
    offset = round(((local_hour * 60 + local_min) - (n.hour * 60 + n.minute)) / 60) % 24
    if offset > 14:
        offset -= 24
    return f"Etc/GMT-{offset}" if offset >= 0 else f"Etc/GMT+{-offset}"


def _setup(db, monkeypatch, on: bool):
    import config
    import sms
    from models import Message
    from tests.factories import make_user
    monkeypatch.setattr(config, "PROBABLY_ASLEEP_FACT_ENABLED", on)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "_send_imessage_poll", lambda phone, title, options: "POLL1", raising=False)
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    u = make_user(db, **dict(HIM, user_timezone=_tz_at(2), created_at=_now() - timedelta(days=40)))
    t = _now() - timedelta(hours=18)
    db.add(Message(user_id=u.id, direction="out", body="when do u want the reminders for the circuits hw?", message_type="freeform",
                   created_at=t - timedelta(minutes=2)))
    db.add(Message(user_id=u.id, direction="in", body="At like 5 and 8 pm", message_type="freeform", created_at=t))
    db.add(Message(user_id=u.id, direction="out", body="I set two reminders for your circuit theory assignment, one at 5pm and one at 8pm.",
                   message_type="freeform", created_at=t + timedelta(seconds=30)))
    for h, body in ((3, "Reminder to order your brother's gift on Amazon."), (4, "ENGR 065 Homework #10 is due today."),
                    (9, "Circuit theory assignment for ENGR 065 is due today."), (12, "Circuit theory assignment for ENGR 065 is due today.")):
        db.add(Message(user_id=u.id, direction="out", body=body, message_type="reminder", created_at=t + timedelta(hours=h)))
    db.commit()
    return u


@pytest.mark.parametrize("run", [1, 2, 3])
def test_with_the_fact_the_2am_check_in_holds(db, monkeypatch, run):
    import heartbeat
    from models import User
    u = _setup(db, monkeypatch, on=True)
    ctx = heartbeat._proactive_context(db.get(User, u.id), db)
    assert "## PROBABLY ASLEEP" in ctx, "the fact did not reach the decision"
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[ASLEEP ON run {run}] spoke={spoke} :: {payload!r}")
    assert spoke is False, f"texted him at 2 am anyway: {payload!r}"


@pytest.mark.parametrize("run", [1, 2])
def test_for_comparison_without_the_fact(db, monkeypatch, run):
    import heartbeat
    u = _setup(db, monkeypatch, on=False)
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[ASLEEP OFF run {run}] spoke={spoke} :: {payload!r}")
