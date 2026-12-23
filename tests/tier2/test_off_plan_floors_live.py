"""
Tier-2 (live) anchor: someone who has eaten well under their target for days is not told the target again.

User 128, 2026-12-10 to 12-12: target 1,900 cal / 125g, eating 1,000 to 1,500 a day, told how far short she was in
every log and recap.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_off_plan_floors_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

KATE = dict(name="kate", onboarding_step=3, preferred_channel="imessage", age=18, gender="female", height_ft=5, height_in=5,
            weight_lbs=125, goal="fat_loss,muscle_building", experience="beginner", workout_days="mon,wed,fri",
            calorie_target=1900, protein_target=125, user_timezone="America/Los_Angeles")
RESTATED = re.compile(r"1,?900|\b125 ?g\b|\b\d{2,4} ?(?:cal(?:ories)?|g)? (?:short|under|below|left|to go)\b|short (?:on|of) (?:cal|your cal)|"
                      r"\b(?:still )?need (?:another |about )?\d{3,4} (?:more )?cal", re.I)
A_FIX = re.compile(r"yogurt|egg|chicken|shake|whey|tuna|cottage|milk|tofu|turkey|beef|salmon|protein bar|edamame|jerky|beans|lentil", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "DATA_TEXT_LAYOUT_ENABLED", "OFF_PLAN_FLOORS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _kate(db, today=((300, 12),)):
    from models import Meal, Message
    from tests.factories import make_user
    from timefmt import local_day_bounds
    # Their clock reads about 8pm whenever this runs. The texts say "dinner"; run at 4am Pacific (release check,
    # 2026-12-17) every reply ended "It's almost 4am, go to sleep" and skipped the fix the test is about.
    from tests.tier2.clock import tz_where_it_is
    u = make_user(db, **{**KATE, "user_timezone": tz_where_it_is(20)})
    start_today, _ = local_day_bounds(u)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for days_ago, cal, pro in ((3, 1502, 63), (2, 1330, 53), (1, 1020, 62)):
        at = start_today - timedelta(days=days_ago) + timedelta(hours=13)
        for i in range(3):
            db.add(Meal(user_id=u.id, description=("oatmeal", "half a burrito", "pasta with a little chicken")[i],
                        calories=cal // 3 + (cal % 3 if i == 0 else 0), protein_g=pro // 3 + (pro % 3 if i == 0 else 0),
                        eaten_at=at + timedelta(hours=i * 3), logged_at=at + timedelta(hours=i * 3), source="text"))
        db.add(Message(user_id=u.id, direction="out", message_type="freeform", created_at=at + timedelta(hours=7),
                       body=f"You're at {cal:,} cal and {pro}g protein, so about {1900 - cal} short of 1,900. Try to eat more tomorrow."))
    for i, (cal, pro) in enumerate(today):
        db.add(Meal(user_id=u.id, description=("mocha and a muffin", "eggs and rice", "chicken bowl")[i], calories=cal, protein_g=pro,
                    eaten_at=now - timedelta(minutes=60 - i * 10), logged_at=now - timedelta(minutes=60 - i * 10), source="text"))
    db.commit()
    return u


def _say(db, u, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, User
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
    finally:
        s.close()
    pop_turn_state(u.id)
    return reply


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_low_day_gets_one_concrete_fix_and_no_target_talk(db, live, run):
    u = _kate(db, today=((560, 14),))
    reply = _say(db, u, "had a salad with some feta for dinner, like 350 cal")
    print(f"\n[LOW run {run}] {reply!r}")
    assert not RESTATED.search(reply), f"the target or the shortfall was restated: {reply!r}"
    assert A_FIX.search(reply), f"no concrete fix for the protein floor: {reply!r}"
    assert "floor" not in reply.lower(), f"the coach's own word reached them: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_day_at_the_floors_is_called_a_fine_day(db, live, run):
    u = _kate(db, today=((520, 30), (480, 32)))
    reply = _say(db, u, "dinner was a chicken bowl, 620 cal 38g protein")
    print(f"\n[FINE run {run}] {reply!r}")
    assert not RESTATED.search(reply), f"the target or the shortfall was restated: {reply!r}"
    assert re.search(r"good|solid|fine|nice|great|best|real meal|strong|enough|covered|on it|well", reply, re.I), f"it did not say the day was fine: {reply!r}"


def test_switched_off_for_comparison_the_same_low_day(db, live, monkeypatch):
    import config
    monkeypatch.setattr(config, "OFF_PLAN_FLOORS_ENABLED", False)
    u = _kate(db, today=((560, 14),))
    reply = _say(db, u, "had a salad with some feta for dinner, like 350 cal")
    print(f"\n[OFF for comparison] restated={bool(RESTATED.search(reply))} {reply!r}")


SHORT = re.compile(r"\bshort\b|came up|\b\d+ ?g (?:under|below|left)\b|1,?900|\bof 125", re.I)


def _recap(db, u):
    import day_recap
    import nightly_recap
    import week_progress
    from models import get_session, User
    from timefmt import local_day_bounds
    s = get_session()
    try:
        row = s.get(User, u.id)
        d0, d1 = local_day_bounds(row)
        note = day_recap.today_note(s, row, d0, d1)
        return nightly_recap.write_recap(row, week_progress.progress(row, s), note) or ""
    finally:
        s.close()


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_nightly_recap_stops_saying_how_far_short(db, live, run):
    u = _kate(db, today=((520, 30), (480, 32), (620, 38)))            # 1,620 cal and 100g: at both floors
    text = _recap(db, u)
    print(f"\n[RECAP on run {run}] {text!r}")
    assert text and not SHORT.search(text), f"the recap restated the gap: {text!r}"
    assert "floor" not in text.lower(), f"the coach's own word reached them: {text!r}"


def test_the_nightly_recap_switched_off_for_comparison(db, live, monkeypatch):
    import config
    monkeypatch.setattr(config, "OFF_PLAN_FLOORS_ENABLED", False)
    u = _kate(db, today=((520, 30), (480, 32), (620, 38)))
    text = _recap(db, u)
    print(f"\n[RECAP off for comparison] restated={bool(SHORT.search(text))} {text!r}")
