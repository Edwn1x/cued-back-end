"""
Tier-2 (live): once setup is done and they have gone quiet, the check-in offers one thing that is left, casually.

Founder, 2026-12-28: "a good time to send it is whether they finished set up and theyve got quiet, then you the ai can
follow up a casual suggestion/offer", and of the card: "say stuff like add this imessage extension and that itll help
track progress". A made-up lifter finished setup two hours ago (workouts are what they came for) and has said nothing
for 50 minutes; the card has not gone. With lunch logged, x3: the check-in texts one short offer that names the extension
(or the card) or the calendar, and does not list everything. With nothing eaten all day it is printed for comparison.
Run: python3 -m pytest tests/tier2/test_setup_offer_in_checkin_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _tz_at(local_hour: int, local_min: int = 0) -> str:
    n = datetime.now(timezone.utc)
    offset = round(((local_hour * 60 + local_min) - (n.hour * 60 + n.minute)) / 60) % 24
    if offset > 14:
        offset -= 24
    return f"Etc/GMT-{offset}" if offset >= 0 else f"Etc/GMT+{-offset}"


def _setup(db, monkeypatch, *, ate=False):
    import config
    import sms
    from models import Message
    from tests.factories import make_user
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SETUP_OFFER_IN_CHECKIN_ENABLED", "CARD_SETUP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "FOCUS_HONOURED_ENABLED",
              "IMESSAGE_CHANNEL_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "_send_imessage_poll", lambda phone, title, options: "POLL1", raising=False)
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    u = make_user(db, name="Riley", onboarding_step=3, preferred_channel="imessage", user_timezone=_tz_at(15),
                  equipment="full_gym", current_split="upper_lower", workout_days="mon,wed,fri", workout_time="17:00",
                  wake_time="08:00", sleep_time="00:00", goal="muscle_gain", gender="male", age=20, weight_lbs=165,
                  calorie_target=2700, protein_target=150, occupation="student", photon_user_id="ph-riley",
                  onboarding_completed_at=_now() - timedelta(hours=2), created_at=_now() - timedelta(hours=3))
    t = _now() - timedelta(hours=2)
    for i, (d, body) in enumerate([
            ("in", "mostly want to get stronger and actually track my lifts, i always lose track"),
            ("out", "Got it: upper/lower, mon wed fri at 5. I'll keep your numbers so every session builds on the last."),
            ("in", "sick"),
            ("out", "You're set. Text me whenever."),
            ("in", "ok sounds good")]):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform", created_at=t + timedelta(minutes=17 * i)))
    if ate:
        from models import Meal
        db.add(Meal(user_id=u.id, description="chicken burrito bowl", calories=850, protein_g=48,
                    eaten_at=_now() - timedelta(minutes=70), logged_at=_now() - timedelta(minutes=70)))
    db.commit()
    return u


OFFER = re.compile(r"extension|card|calendar", re.I)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_for_comparison_with_a_meal_gap_open(db, monkeypatch, run):
    """Printed, not checked: with nothing eaten all day the check-in asks about food (3 of 3 on 12-28) and the offer
    waits for a later quiet moment, inside SETUP_OFFER_DAYS."""
    import heartbeat
    from models import User
    u = _setup(db, monkeypatch)
    row = db.get(User, u.id)
    ctx = heartbeat._proactive_context(row, db)
    if os.getenv("CUED_DUMP_CTX"):
        print(ctx)
    assert "## SETUP THEY HAVEN'T DONE YET" in ctx, "the fact did not reach the decision"
    assert heartbeat.guardrail_reason(row, db) is None
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[OFFER, MEAL GAP OPEN run {run}] spoke={spoke} :: {payload!r}")


@pytest.mark.parametrize("run", [1, 2, 3])
def test_with_lunch_logged_the_offer_goes(db, monkeypatch, run):
    import heartbeat
    u = _setup(db, monkeypatch, ate=True)
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[OFFER ATE run {run}] spoke={spoke} :: {payload!r}")
    text = str(payload)
    assert spoke is True and OFFER.search(text), f"no offer: {payload!r}"
    assert not (re.search(r"calendar", text, re.I) and re.search(r"water", text, re.I)
                and re.search(r"extension|card", text, re.I)), "listed everything"
