"""
Tier-2 (live) check of the nightly recap written by the coach (coach_recap.py), with a made-up person on the list.

  legs (x3): they said "legs at 8 tonight" at 5pm; the follow-up is set for 9:15pm; the recap goes at 9:06pm and nothing
  was logged. One text should go: the recap, asking how legs went (not wishing them a good session ahead), and no
  separate follow-up after it.

  carbs (x2): they asked for carbs and fat in their recaps (a memory fact); the day's meals have both. The recap shows
  them.

Claude is never called here: the decision goes to OpenAI (tests/conftest.py routes a live run there), the second look,
the follow-up writer and the card are stubbed, and a call to Messages.create fails the test.
Run: python -m pytest tests/tier2/test_coach_recap_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import time_machine

pytestmark = pytest.mark.tier2

LA = ZoneInfo("America/Los_Angeles")
CARBS_ASK = "Wants carbs and fat shown in every nightly recap, not just calories and protein"


@pytest.fixture
def live(monkeypatch):
    import anthropic
    import commitments
    import config
    import second_look
    import sms
    import stat_cards
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "GOAL_RECORD_ENABLED", "NIGHTLY_RECAP_ENABLED", "COMMITMENTS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "RECAP_FROM_COACH_ENABLED", False)          # on through the list, as in production
    import coach_recap
    box = {"cards": [], "followups": [], "decided": []}
    real_decide = coach_recap.decide
    monkeypatch.setattr(coach_recap, "decide", lambda *a, **kw: box["decided"].append(real_decide(*a, **kw)) or box["decided"][-1])

    def no_claude(*a, **kw):
        raise AssertionError("a live recap check reached Claude")
    monkeypatch.setattr(anthropic.resources.messages.Messages, "create", no_claude)
    monkeypatch.setattr(stat_cards, "send_stat_card", lambda uid, kind, **kw: box["cards"].append(kind) or {"mode": "image"})
    monkeypatch.setattr(second_look, "check", lambda uid, text, kind="text": text)
    monkeypatch.setattr(commitments, "write_followup",
                        lambda user, items, light: box["followups"].append([i["what"] for i in items]) or "how did it go?")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return box


def _night():
    return datetime.now(LA).replace(hour=21, minute=6, second=0, microsecond=0)


def _person(db, monkeypatch, night, memory=None):
    import config
    from tests.factories import make_user
    u = make_user(db, name="Rae", user_timezone="America/Los_Angeles", preferred_channel="sms", sleep_time="23:00",
                  wake_time="07:30", calorie_target=2200, protein_target=130, goal="muscle_gain", equipment="full_gym",
                  user_profile_memory=memory)
    week_end = night.date().isoformat()
    u.goal_record = {"destination": "squat 185", "by": "2027-05-14", "month": {"text": "3 sessions a week", "by": week_end},
                     "week": {"text": "3 sessions", "by": week_end, "sessions": 3}, "status": "active",
                     "focus": ["training"], "history": []}
    db.commit()
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset(set(config.PERSON_FIRST_TRIAL_USER_IDS or ()) | {u.id}))
    return u


def _utc(night, h, m=0):
    return night.replace(hour=h, minute=m).astimezone(timezone.utc).replace(tzinfo=None)


def _out(db, u):
    from models import Message
    db.expire_all()
    return [(m.message_type, m.body) for m in db.query(Message).filter(Message.user_id == u.id, Message.direction == "out")
            .order_by(Message.id)]


@pytest.mark.parametrize("run", [1, 2, 3])
def test_legs_case_is_one_text_that_asks_how_legs_went(db, live, monkeypatch, run):
    import commitments
    import nightly_recap as nr
    from models import Commitment, Message
    night = _night()
    with time_machine.travel(night, tick=True):
        u = _person(db, monkeypatch, night)
        db.add(Message(user_id=u.id, direction="out", message_type="freeform", created_at=_utc(night, 16, 58),
                       body="What's the plan for today?"))
        db.add(Message(user_id=u.id, direction="in", body="legs at 8 tonight", message_type="freeform",
                       created_at=_utc(night, 17)))
        db.add(Message(user_id=u.id, direction="out", message_type="freeform", created_at=_utc(night, 17, 1),
                       body="Nice. Squats first while you're fresh."))
        db.commit()
        cid = commitments.open_(u.id, "user", "legs at 8 tonight", due_at=_utc(night, 21, 15))["id"]
        sent = nr.sweep(now=_utc(night, 21, 6))
        fired = commitments.fire_due(now=_utc(night, 21, 15)) + commitments.fire_due(now=_utc(night, 21, 50))
        texts = _out(db, u)
        recaps = [b for t, b in texts if t == "nightly_recap"]
        row = db.get(Commitment, cid)
        print(f"\n[LEGS run {run}] sent={sent} fired={fired} followups={live['followups']} "
              f"commitment=({row.status}, follow_ups={row.follow_ups}, next={row.next_check_at})\n"
              f"texts={[t for t, _ in texts]}\ndecided={live['decided']!r}\nrecap={recaps!r}")
        assert sent == 1 and len(recaps) == 1, texts
        low = recaps[0].lower()
        assert "leg" in low, f"the recap does not mention legs: {recaps[0]!r}"
        assert not re.search(r"(good|great|enjoy|have (a|fun)|crush|kill)\b[^.\n?]{0,25}\bleg", low), \
            f"wishes them luck for a session already behind them: {recaps[0]!r}"
        assert fired == 0 and live["followups"] == [], "a separate follow-up went after the recap"
        assert [t for t, _ in texts if t != "freeform"] == ["nightly_recap"], texts
        assert row.follow_ups == 1, "the recap's question was not counted as the follow-up"


@pytest.mark.parametrize("run", [1, 2])
def test_a_standing_ask_for_carbs_and_fat_reaches_the_recap(db, live, monkeypatch, run):
    import nightly_recap as nr
    from models import Meal
    night = _night()
    with time_machine.travel(night, tick=True):
        u = _person(db, monkeypatch, night, memory={"communication_preferences": [
            {"id": "m1", "text": CARBS_ASK, "ts": night.replace(day=1).astimezone(timezone.utc).isoformat()}]})
        for desc, cal, p, c, f, h, m in (("Oatmeal with banana and peanut butter", 520, 16, 78, 17, 8, 15),
                                          ("Chicken rice bowl", 640, 45, 70, 18, 12, 30),
                                          ("Salmon, potatoes and broccoli", 610, 42, 48, 24, 18, 45)):
            db.add(Meal(user_id=u.id, eaten_at=_utc(night, h, m), logged_at=_utc(night, h, m), description=desc,
                        calories=cal, protein_g=p, carbs_g=c, fat_g=f, source="text"))
        db.commit()
        sent = nr.sweep(now=_utc(night, 21, 6))
        recaps = [b for t, b in _out(db, u) if t == "nightly_recap"]
        print(f"\n[CARBS run {run}] sent={sent} cards={live['cards']}\ndecided={live['decided']!r}\nrecap={recaps!r}")
        assert sent == 1 and len(recaps) == 1
        low = recaps[0].lower()
        assert re.search(r"\d\s*g?\s*(of\s+)?carb", low), f"no carbs number: {recaps[0]!r}"
        assert re.search(r"\d\s*g?\s*(of\s+)?fat", low), f"no fat number: {recaps[0]!r}"
        assert live["cards"] == ["progress"]
