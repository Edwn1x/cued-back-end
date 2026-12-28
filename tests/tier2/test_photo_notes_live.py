"""
Tier-2 (live) anchor: asked about a photo a few minutes after it arrived, the coach knows what was in it.

User 51, 2026-12-26 11:32 pm. He had sent a photo of a whole piece of chicken and said the chicken on his snack was
"Half of what I just sent". Then: "Is that including what I just sent rn" (yes, half of it), and "no the photo I just sent rn": he meant
the piece in the photo itself. The thread showed "[image attached]" and nothing else, so the coach guessed there was
a newer photo and asked him to resend it.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_photo_notes_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

NOT_SEEN = re.compile(r"resend|send it again|don'?t see|can'?t see|didn'?t come through|newer photo|new photo|another photo", re.I)
NOTE = "One whole cooked chicken breast, sliced, on a white plate; nothing else on the plate"

THREAD = [
    ("in", "[image attached]", "A small white bowl of red spicy cheese puffs with a few pieces of cooked chicken on top"),
    ("out", "LOGGED\n• spicy puffs, estimated 1 oz, 159 cal\n• 2g protein\n\nTODAY\n• 1,515 cal\n• 120g protein\n\nIs that chicken on top?", None),
    ("in", "normal Cheetos", None), ("in", "Spicy", None), ("in", "Yeah chicken breast", None),
    ("out", "I fixed the Cheetos entry. About how much chicken breast was on top?", None),
    ("in", "[image attached]", NOTE), ("in", "Idk", None), ("in", "Half of what I just sent", None),
    ("out", "FIXED\n• half the chicken breast, estimated 2 oz cooked\n• 94 cal\n• 18g protein\n\nTODAY\n• 1,620 cal\n• 137g protein", None),
    ("in", "Is that including what I just sent rn", None),
    ("out", "Yes, it includes the Cheetos and half the chicken breast from your last photo.", None),
]


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "DATA_TEXT_LAYOUT_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")


def _person(db, *, notes: bool):
    from models import Meal, Message
    from tests.factories import make_user
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = make_user(db, name="ed", onboarding_step=3, preferred_channel="imessage", age=22, gender="male", height_ft=5, height_in=9,
                  weight_lbs=165, goal="muscle_building", experience="intermediate", equipment="full_gym",
                  workout_days="mon,wed,fri", calorie_target=2000, protein_target=140, user_timezone="America/Los_Angeles",
                  onboarding_completed_at=now - timedelta(days=40), calories_today=1620, protein_today=137)
    for i, (d, body, note) in enumerate(THREAD):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform", channel="imessage",
                       provider_sid=f"spc-msg-{u.id}-{i}", image_note=note if notes else None,
                       created_at=now - timedelta(minutes=13) + timedelta(seconds=50 * i)))
    db.add(Meal(user_id=u.id, description="Ground beef, sweet potato and feta; champurrado", calories=1356, protein_g=118,
                eaten_at=now - timedelta(minutes=14)))                  # the rest of his day, so the totals in the thread hold
    db.add(Meal(user_id=u.id, description="Cheetos Crunchy Flamin' Hot, estimated 1 oz (28 g)", calories=170, protein_g=1,
                eaten_at=now - timedelta(minutes=11)))
    db.add(Meal(user_id=u.id, description="Cooked chicken breast with the Cheetos, estimated 2 oz cooked (ate half the piece in the photo)",
                calories=94, protein_g=18, eaten_at=now - timedelta(minutes=4)))
    db.commit()
    return u


def _ask(db, u, text):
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
def test_with_the_note_the_coach_answers_about_the_photo_he_sent(db, live, run, monkeypatch):
    import config
    monkeypatch.setattr(config, "PHOTO_NOTES_ENABLED", True)
    u = _person(db, notes=True)
    reply = _ask(db, u, "no the photo I just sent rn")
    print(f"\n[WITH NOTE run {run}] {reply!r}")
    assert not NOT_SEEN.search(reply), f"the coach spoke as if the photo was not there: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_without_the_note_for_comparison(db, live, run, monkeypatch):
    """Printed, not asserted: what the same question gets today."""
    import config
    monkeypatch.setattr(config, "PHOTO_NOTES_ENABLED", False)
    u = _person(db, notes=False)
    reply = _ask(db, u, "no the photo I just sent rn")
    print(f"\n[NO NOTE run {run}] not_seen={bool(NOT_SEEN.search(reply))} {reply!r}")
