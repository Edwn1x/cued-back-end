"""
Tier-2 (live) anchor: a meal told mid-setup comes back laid out, with the one setup question under it.

User 115, 2026-12-10 1:51 pm: "Well I ate some egg and chicken with toasts today, some ethipoean food, and I think
I will just have soy milk for dinner" → one paragraph with the amounts buried in it.
Run: python3 -m pytest tests/tier2/test_setup_logs_laid_out_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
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
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "DATA_TEXT_LAYOUT_ENABLED", "INTAKE_IN_LOOP_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", None)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_USER_IDS", ())
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_meal_told_mid_setup_is_laid_out_and_still_ends_on_a_question(db, live, run):
    import intake
    from models import Message, User
    from tests.factories import make_user
    u = make_user(db, name="calvin", onboarding_step=2, preferred_channel="imessage", occupation_kind="student",
                  age=19, gender="male", height_ft=5, height_in=8, weight_lbs=143, goal="muscle_gain",
                  user_timezone="America/Los_Angeles")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    thread = [("out", "Ok, March 31 it is. Walk me through a normal day for you, from waking up to sleeping: what you eat, when you train, and when you crash."),
              ("out", "Hey calvin, big chest and arms is very doable. No rush on the rest, start whenever you want. What have you eaten so far today? Pic or text, I'll count it up.")]
    for i, (d, body) in enumerate(thread):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="onboarding", created_at=now - timedelta(minutes=20 - 10 * i)))
    db.commit()
    assert intake.handle_turn(db.get(User, u.id),
                              "Well I ate some egg and chicken with toasts today, some ethipoean food, and I think I will just have soy milk for dinner",
                              "freeform")
    db.expire_all()
    out = [m.body for m in db.query(Message).filter(Message.user_id == u.id, Message.direction == "out").order_by(Message.id)][len(thread):]
    reply = "\n---\n".join(out)
    print(f"\n[SETUP LOG run {run}]\n{reply}")
    assert "• " in reply and any(0x1D5D4 <= ord(c) <= 0x1D607 for c in reply), f"a two-meal log mid-setup went out as prose: {reply!r}"
    assert "?" in reply.split("\n")[-1] or "?" in reply, "setup stalled: no question"
    last_bullet = max(i for i, l in enumerate(reply.split("\n")) if l.startswith("• "))
    assert all("?" not in l for l in reply.split("\n")[:last_bullet + 1]), "the question ran into the bullets"
