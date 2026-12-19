"""Two things from one text. Production 2026-12-18 11:06am PT (user 128): the check-in the coach wrote was

    "Morning. If you're training today, the leftover chicken thighs would make a good first meal before you go.
     That's 36g of protein before noon."

The chicken had been on her list since 12-12. The look before sending took everything after the greeting out, and
"Morning." is what she was sent.

  1. A check-in that the look leaves with nothing to say is not sent (second_look.hollowed; judged by size, not words).
  2. The coach sees how long each thing has been on the list, so it can weigh a six-day-old leftover itself.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import config
from tests.factories import make_user

WROTE = ("Morning. If you're training today, the leftover chicken thighs would make a good first meal before you go. "
         "That's 36g of protein before noon.")


def test_hollowed_is_about_size_not_wording():
    import second_look
    assert second_look.hollowed(WROTE, "Morning.")
    assert second_look.hollowed(WROTE, "Good morning, Kate.")
    assert not second_look.hollowed(WROTE, WROTE)
    assert not second_look.hollowed(WROTE, "Morning. If you're training today, eat something first.")
    assert not second_look.hollowed("You up?", "You up?"), "a short check-in that was always short is not a shell"
    assert not second_look.hollowed("Morning. Water first.", "Morning.")


def test_a_hollowed_check_in_is_not_sent_and_the_tick_says_why(db, monkeypatch):
    import heartbeat
    import second_look
    import sms
    from models import HeartbeatTick
    monkeypatch.setattr(config, "HEARTBEAT_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda *a, **k: None)
    monkeypatch.setattr(heartbeat, "night_reason", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(heartbeat, "decide", lambda user_id: (True, WROTE, {}))
    monkeypatch.setattr(second_look, "enabled", lambda: True)
    monkeypatch.setattr(second_look, "check", lambda user_id, text, kind="text": "Morning.")
    sent = []
    monkeypatch.setattr(heartbeat, "send_sms", lambda *a, **k: sent.append(a))
    heartbeat.heartbeat_tick(u.id)
    db.expire_all()
    tick = db.query(HeartbeatTick).filter_by(user_id=u.id).order_by(HeartbeatTick.id.desc()).first()
    assert sent == [], "nothing goes out"
    assert tick is not None and tick.spoke is False and "second look left nothing to say" in (tick.reason or "")

    monkeypatch.setattr(second_look, "check", lambda user_id, text, kind="text": "Morning. Eat something before you train.")
    heartbeat.heartbeat_tick(u.id)
    assert len(sent) == 1 and "Eat something" in str(sent[0]), "an ordinary fix still goes out"


def test_the_pantry_says_how_long_each_thing_has_been_on_the_list(db, monkeypatch):
    import receipts
    monkeypatch.setattr(config, "RECEIPTS_ENABLED", True)
    monkeypatch.setattr(config, "STOCK_PANTRY_TOOL_ENABLED", True)
    from models import PantryItem
    u = make_user(db)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(PantryItem(user_id=u.id, item="leftover pan-seared chicken thighs", label="leftover pan-seared chicken thighs",
                      est_grams=140, protein_per_100g=25.7, added_at=now - timedelta(days=6, hours=2), source="photo"))
    db.add(PantryItem(user_id=u.id, item="eggs", label="eggs", qty=6, added_at=now - timedelta(hours=3), source="text"))
    db.commit()
    block = receipts.pantry_context(u.id)
    chicken = next(l for l in block.splitlines() if "chicken thighs" in l)
    eggs = next(l for l in block.splitlines() if "eggs" in l.lower() and l.startswith("- "))
    assert "(on the list for 6 days)" in chicken and "on the list" not in eggs
