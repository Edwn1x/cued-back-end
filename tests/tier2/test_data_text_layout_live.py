"""
Tier-2 (live) anchors: the coach lays out a text that reports data, and only that.

Founder, 2026-12-10: "this should also be the default formatting for log texts and stuff like that."
Run: python3 -m pytest tests/tier2/test_data_text_layout_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

ED = dict(name="ed", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", height_ft=5, height_in=9,
          weight_lbs=165, age=21, gender="male", goal="muscle_gain", calorie_target=2600, protein_target=150,
          user_timezone="America/Los_Angeles", wake_time="09:00", sleep_time="01:00")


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
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "DATA_TEXT_LAYOUT_ENABLED", "REMINDERS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    seen = {"tools": []}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen["tools"].append(_n)
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


def _say(db, text, prior=()):
    from agent_loop import run_agent_loop
    from models import get_session, User
    from tests.factories import make_user
    u = make_user(db, **ED)
    s = get_session()
    try:
        reply = None
        for t in list(prior) + [text]:
            reply = run_agent_loop(s.get(User, u.id), t, "freeform")
            s.expire_all()
        import data_layout
        return data_layout.layout(reply or "")        # as it leaves through the door (sms.send_sms)
    finally:
        s.close()


def _laid_out(reply: str) -> bool:
    return "• " in reply and any(ord(c) >= 0x1D5D4 and ord(c) <= 0x1D607 for c in reply)     # bullets + a bold label


@pytest.mark.parametrize("run", [1, 2])
def test_a_meal_with_several_items_is_laid_out(db, live, run):
    reply = _say(db, "just had 3 scrambled eggs, 2 slices of sourdough with butter, a banana and a chobani vanilla greek yogurt")
    print(f"\n[LOG run {run}] tools={live['tools']}\n{reply}")
    assert "log_meal" in live["tools"]
    assert _laid_out(reply), f"a four-item log went out as prose: {reply!r}"
    assert reply.count("\n\n") >= 1 and len(reply) < 700


@pytest.mark.parametrize("text", ["had a premier protein shake", "im so tired today, barely slept",
                                  "is oatmeal good before a workout or should i eat something else"])
def test_one_item_or_plain_talk_stays_a_sentence(db, live, text):
    reply = _say(db, text)
    print(f"\n[TALK {text[:24]!r}] tools={live['tools']}\n{reply}")
    assert not _laid_out(reply), f"laid out a text that is not data: {reply!r}"


def test_a_correction_and_reminders_set_print_for_reading(db, live):
    fixed = _say(db, "actually it was only 2 eggs and no butter", prior=["just had 3 scrambled eggs, 2 slices of sourdough with butter, a banana and a chobani vanilla greek yogurt"])
    print(f"\n[CORRECTION] tools={live['tools']}\n{fixed}")
    live["tools"].clear()
    rem = _say(db, "remind me saturday at 10:30am, 1:30pm and 7pm to work on my poli sci essay")
    print(f"\n[REMINDERS] tools={live['tools']}\n{rem}")
    assert fixed and rem
