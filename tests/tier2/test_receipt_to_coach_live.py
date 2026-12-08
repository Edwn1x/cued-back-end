"""
Tier-2 (live) anchors for RECEIPT_TO_COACH_ENABLED. The real receipt reader and the real coach, x2 each:

  (a) user 56, 2026-12-07: "ok i also had chipotle for dinner" was logged from her words (660 cal). Then she sent the
      receipt: "that's my order". Code logged it again as two more rows. Now: one bowl in the log when the turn ends.
  (b) the receipt is the first the coach hears of it: one bowl is logged, once, although it is printed over
      seven lines.
Run: python3 -m pytest tests/tier2/test_receipt_to_coach_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import base64
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

SARAH = dict(name="sarah", onboarding_step=3, preferred_channel="imessage", equipment="gym", workout_days="3",
             wake_time="09:00", sleep_time="01:00", height_ft=5, height_in=5, weight_lbs=130, age=20, gender="female",
             goal="general_health", calorie_target=1950, protein_target=92, user_timezone="America/Los_Angeles")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _receipt_image() -> dict:
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (560, 820), "white")
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", 22)
    except Exception:  # noqa: BLE001
        f = ImageFont.load_default()
    y = 30
    for t in ("CHIPOTLE MEXICAN GRILL", "2311 Telegraph Ave", "Berkeley, CA 94704", "Order #412   To Go", "-" * 36,
              "1 Chicken Bowl            10.95", "    White Rice", "    Black Beans", "    Fresh Tomato Salsa",
              "    Extra Cheese", "    Sour Cream", "    Romaine Lettuce", "-" * 36, "Subtotal                  10.95",
              "Tax                        1.12", "TOTAL                     12.07", "VISA ****4417             12.07",
              "-" * 36, "Thank you!"):
        d.text((30, y), t, fill="black", font=f)
        y += 36
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(buf.getvalue()).decode()}}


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
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "LOG_MEAL_TOOL_ENABLED", "MANAGE_LOG_TOOL_ENABLED", "READ_IMAGE_ENABLED",
              "RECEIPTS_ENABLED", "RECEIPT_RESTAURANT_MEAL_ENABLED", "RECEIPT_TO_COACH_ENABLED",
              "IMESSAGE_CHANNEL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    seen = {"tools": []}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            seen["tools"].append(_n)
            return _h(user_id, tool_input, message_id=message_id)
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


def _turn(user_id, body, image):
    from agent_loop import run_agent_loop
    from models import get_session, User
    s = get_session()
    try:
        return run_agent_loop(s.get(User, user_id), body, "image", image_data=image)
    finally:
        s.close()


def _todays(db, uid):
    from models import Meal
    db.expire_all()
    return [m for m in db.query(Meal).filter(Meal.user_id == uid, Meal.deleted_at.is_(None)).all()]


@pytest.mark.parametrize("run", [1, 2])
def test_the_receipt_for_a_meal_already_logged_does_not_add_it_again(db, live, run):
    from models import Meal, Message
    from tests.factories import make_user
    u = make_user(db, **SARAH)
    t = _now() - timedelta(minutes=1)
    db.add(Message(user_id=u.id, direction="in", body="ok i also had chipotle for dinner", message_type="freeform", created_at=t))
    db.add(Meal(user_id=u.id, eaten_at=t, logged_at=t, source="text", calories=660, protein_g=50, carbs_g=60, fat_g=22,
                description="Chipotle bowl (estimate: chicken, white rice, black beans, salsa, cheese)"))
    db.add(Message(user_id=u.id, direction="out", message_type="freeform", created_at=t + timedelta(seconds=10),
                   body="I logged Chipotle as a chicken bowl with white rice, black beans, salsa and cheese, about 660 cal "
                        "and 50g protein. Let me know what you actually got and I'll fix it."))
    db.commit()
    reply = _turn(u.id, "that's my order", _receipt_image())
    rows = _todays(db, u.id)
    total = sum(m.calories or 0 for m in rows)
    print(f"\n[RECEIPT-DUP run {run}] tools={live['tools']} rows={[(m.description[:50], m.calories) for m in rows]} reply={reply!r}")
    assert len(rows) == 1, f"one bowl, {len(rows)} rows: {[(m.description, m.calories) for m in rows]}"
    assert 550 <= total <= 1300, f"a bowl is not {total} cal"
    assert "log_meal" not in live["tools"] or "manage_log" in live["tools"]


@pytest.mark.parametrize("run", [1, 2])
def test_a_receipt_that_is_news_is_logged_once(db, live, run):
    from tests.factories import make_user
    u = make_user(db, **SARAH)
    reply = _turn(u.id, "dinner", _receipt_image())
    rows = _todays(db, u.id)
    total = sum(m.calories or 0 for m in rows)
    print(f"\n[RECEIPT-NEW run {run}] tools={live['tools']} rows={[(m.description[:50], m.calories) for m in rows]} reply={reply!r}")
    assert rows, f"nothing logged: tools={live['tools']} reply={reply!r}"
    assert len({m.meal_group_id for m in rows}) == 1 and 550 <= total <= 1300, f"one bowl logged as {total} cal in {len(rows)} rows"
