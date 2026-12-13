"""
Tier-2 (live) anchor: asked about their day, the coach sends the today card first and lists what they ate under it.

User 132, 2026-12-12: "What did I eat today" got three text sections (lunch, dinner, today) and no card.
Founder: "a stat card followed by the text would have been great in this scenerio".

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_day_card_first_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

TOTALS = re.compile(r"1,?640|116\s?g")


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "DATA_TEXT_LAYOUT_ENABLED", "STAT_CARD_TOOL_ENABLED",
              "DAY_CARD_FIRST_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "STAT_CARD_ASK_IN_CODE_ENABLED", False)        # the coach's own choice is what is measured
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _fernando(db):
    from models import Meal
    from tests.factories import make_user
    u = make_user(db, name="fernando", onboarding_step=3, preferred_channel="imessage", experience="intermediate",
                  height_ft=5, height_in=8, weight_lbs=170, age=21, gender="male", goal="fat_loss,strength",
                  calorie_target=2300, protein_target=164, user_timezone="America/Los_Angeles")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for mins, desc, cal, pro in ((40, "chicken thighs, 2 skin-on, about 8 oz cooked (lunch)", 500, 52),
                                 (40, "roasted potatoes, 1.5 cups (lunch)", 320, 6),
                                 (5, "chicken thighs, 2 skin-on, about 8 oz cooked (dinner)", 500, 52),
                                 (5, "roasted potatoes, 1.5 cups (dinner)", 320, 6)):
        db.add(Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, source="text",
                    eaten_at=now - timedelta(seconds=mins), logged_at=now - timedelta(seconds=mins)))
    db.commit()
    return u


def _ask(db, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, User
    u = _fernando(db)
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), text, "freeform")
    finally:
        s.close()
    return reply or "", pop_turn_state(u.id)


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("text", ["What did I eat today", "how am i doing today"])
def test_asked_about_the_day_the_card_goes_first_and_the_text_does_not_repeat_it(db, live, text, run):
    reply, turn = _ask(db, text)
    print(f"\n[DAY {text!r} run {run}] cards={turn.get('stat_cards')} first={turn.get('stat_cards_first')} reply={reply!r}")
    assert "macros" in (turn.get("stat_cards") or []), f"no today card: {reply!r}"
    assert "macros" in (turn.get("stat_cards_first") or []), "the card was not put before the text"
    assert not TOTALS.search(reply), f"the totals on the card were repeated in the text: {reply!r}"
    if "eat" in text:
        assert re.search(r"chicken", reply, re.I) and re.search(r"potato", reply, re.I), f"the list is missing: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_an_ordinary_log_keeps_its_today_line_in_the_text(db, live, run):
    reply, turn = _ask(db, "also had a banana just now")
    print(f"\n[LOG run {run}] cards={turn.get('stat_cards')} reply={reply!r}")
    assert re.search(r"1,?7\d\d", reply), f"the new day total is not in the text: {reply!r}"
