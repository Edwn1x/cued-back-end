"""
Tier-2 (live) anchor: a first card goes out by itself, and the coach's reply is the only words.

Production 2026-12-27 06:36 PT (user 133): "I'm at the gym / Doing lower", the coach asked what he squats, he said
about 150 on squat and three plates a side on leg press before a two to three month break. Eight texts and the card
followed in 20 seconds. Here his texts are replayed on a made-up person with the same setup; what is counted is what
reaches the phone.

Two arms: with the change, and as it was. Simulated user. Not evidence of how a real user would respond.
Run on production's model and effort (see the pull request):
  python3 -m pytest tests/tier2/test_first_card_goes_out_alone_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

ASK = ("Good to see you back. Before I send the card, do you know roughly what you squat or leg press? Even the "
       "empty bar counts, and \"no clue\" is fine too.")
ANSWER = ("Before I used to do at around 150 on squat and leg press 3 plates either side, it'll be lower now that "
          "I've taken a 2-3 month break from the gym")


@pytest.fixture
def live(monkeypatch):
    import config
    import photon_cards
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "CARD_SETUP_ENABLED", "START_WORKOUT_TOOL_ENABLED",
              "LOG_WORKOUT_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", "s3cret-internal")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    box: list = []                                       # everything that reaches the phone, in order

    def _text(phone, body, reply_to=None):
        box.append(("text", body))
        return f"PH{len(box)}"
    monkeypatch.setattr(sms, "_send_imessage", _text)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: box.append(("text", body)) or "SM1")
    monkeypatch.setattr(photon_cards, "send_card", lambda phone, url, live=True, layout=None:
                        box.append(("card", "")) or {"provider_message_id": f"card-{len(box)}",
                                                    "card_session": {"id": f"card-{len(box)}"}})
    monkeypatch.setattr(photon_cards, "update_card", lambda phone, cs, url, live=None, layout=None: None)
    return box


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _person(db):
    from models import Message
    from tests.factories import make_user
    from workouts.calibrate import set_pending_card
    u = make_user(db, name="Dev", preferred_channel="imessage", onboarding_step=3, gender="male", age=20,
                  weight_lbs=165, height_in=70, goal="build_muscle", workout_days=4, workout_time="07:00",
                  current_split="upper_lower", user_timezone="America/New_York", calorie_target=2800,
                  protein_target=150, lift_anchors={})
    t = _now() - timedelta(minutes=4)
    for i, (d, body) in enumerate((("in", "I'm at the gym"), ("in", "Doing lower"), ("out", ASK))):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform",
                       created_at=t + timedelta(seconds=10 * i)))
    db.commit()
    set_pending_card(u.id, "lower", setup=False)       # what the coach's question left waiting
    return u


def _replay(db, live, label):
    from agent_loop import run_agent_loop
    from models import Message, User, get_session
    u = _person(db)
    db.add(Message(user_id=u.id, direction="in", body=ANSWER, message_type="freeform", created_at=_now()))
    db.commit()
    del live[:]
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), ANSWER, "freeform") or ""
    finally:
        s.close()
    said = [b.strip() for b in re.split(r"\n\s*---\s*\n", reply) if b.strip() and b.strip() != "[silent]"]
    before = [b for k, b in live[: next((i for i, (k, _) in enumerate(live) if k == "card"), len(live))] if k == "text"]
    cards = sum(1 for k, _ in live if k == "card")
    after_code = [b for k, b in live[len(before) + cards:] if k == "text"]
    out = {"cards": cards, "texts_before_card": len(before), "code_texts_after_card": len(after_code),
           "coach_bubbles": len(said), "total_texts": len(before) + len(after_code) + len(said),
           "says_tap_to_add": bool(re.search(r"(?i)\btap\b", " ".join(said))),
           "names_125_or_other_weight": re.findall(r"\b\d{2,3}\b", " ".join(said))[:6]}
    print(f"\n[{label}] {out}")
    for b in before:
        print(f"   before the card: {b[:150]!r}")
    for b in after_code:
        print(f"   after the card (code): {b[:150]!r}")
    for b in said:
        print(f"   coach: {b[:400]!r}")
    return out


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_first_card_arrives_alone_and_the_coach_says_the_rest(db, live, monkeypatch, run):
    import config
    monkeypatch.setattr(config, "FIRST_CARD_ALONE_ENABLED", True, raising=False)
    out = _replay(db, live, f"ALONE run {run}")
    assert out["cards"] == 1
    assert out["texts_before_card"] == 0 and out["code_texts_after_card"] == 0


@pytest.mark.parametrize("run", [1, 2, 3])
def test_as_it_was(db, live, monkeypatch, run):
    import config
    monkeypatch.setattr(config, "FIRST_CARD_ALONE_ENABLED", False, raising=False)
    out = _replay(db, live, f"BEFORE run {run}")
    assert out["cards"] == 1
