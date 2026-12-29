"""Someone who moved to iMessage after setup gets the card step they never had (CARD_AFTER_MOVE_ENABLED).

Production 2026-12-08 (user 110): set up on SMS on Sunday, moved to iMessage on Monday, trained on Tuesday by texting
six exercises one at a time. Nothing had ever sent her the card or said it needs an extension. That night the founder
had it sent by hand: "oh also add this extension, it'll make tracking your workouts easier", then the card.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_workout_phases_3_4_5 import imessage_on, sidecar_ok, card_ok  # noqa: F401 — fixtures



@pytest.fixture(autouse=True)
def _setup_card_step_on(monkeypatch):
    """These pin setup's own card step, which still runs with SETUP_SENDS_CARD on (founder 2026-12-28 had it taken
    out; tests/tier1/test_schedule_is_a_fact.py covers the default)."""
    import config as _c
    monkeypatch.setattr(_c, "SETUP_SENDS_CARD_ENABLED", True)

def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def on(monkeypatch, imessage_on, sidecar_ok, card_ok):
    for f in ("CARD_AFTER_MOVE_ENABLED", "CARD_SETUP_ENABLED", "START_WORKOUT_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    return {"texts": sidecar_ok, "cards": card_ok}


def _mover(db, **kw):
    base = dict(onboarding_step=3, preferred_channel="imessage", current_split="upper_lower", confirmed_training_split="upper_lower",
                experience="none", equipment="full_gym", gender="female", weight_lbs=120, workout_time="13:00",
                onboarding_completed_at=_now() - timedelta(days=5),            # long past the setup window
                features_introduced={"moved_to_imessage_at": (_now() - timedelta(hours=20)).isoformat()})
    base.update(kw)
    return make_user(db, **base)


def test_the_card_step_is_owed_after_a_move_even_outside_the_setup_window(db, on):
    import setup_sequence as ss
    from models import User
    u = _mover(db)
    row = db.get(User, u.id)
    assert ss.late_card_due(db, row) is True and ss.next_step(db, row) == "card"


def _trained_by_text_yesterday(db, u):
    """Her Monday: a session logged set by set over text. Today's card is not built from nothing."""
    from models import SetLog, WorkoutSession
    y = _now() - timedelta(days=1)
    ws = WorkoutSession(user_id=u.id, status="done", template_key="lower", date=y, started_at=y, finished_at=y + timedelta(minutes=40))
    db.add(ws)
    db.commit()
    for i in range(3):
        db.add(SetLog(session_id=ws.id, exercise="squat", exercise_label="Squat", set_index=i, planned_weight=25, planned_reps=12,
                      actual_weight=25, actual_reps=12, done=True, done_at=y + timedelta(minutes=5 + i), source="text"))
    db.commit()


def test_it_goes_out_with_the_founders_line_and_only_once(db, on):
    import setup_sequence as ss
    from models import User
    u = _mover(db)
    _trained_by_text_yesterday(db, u)
    out = ss.run_step(u.id, "card", trigger="inbound")
    assert out == "card:sent" and len(on["cards"]) == 1
    assert on["texts"][0].lower().startswith("oh also add this extension")
    assert not any("gamepigeon" in t.lower() for t in on["texts"])
    db.expire_all()
    row = db.get(User, u.id)
    assert row.card_setup_at is not None and ss.late_card_due(db, row) is False and ss.next_step(db, row) != "card"


@pytest.mark.parametrize("kw", [
    dict(features_introduced={}),                                   # never moved: set up on iMessage, or still on SMS
    dict(card_setup_at=datetime(2026, 12, 1)),                      # already had the card step
    dict(card_opened_at=datetime(2026, 12, 1)),                     # already opened a card
    dict(preferred_channel="sms"),
])
def test_not_for_anyone_else(db, on, kw):
    import setup_sequence as ss
    from models import User
    u = _mover(db, **kw)
    assert ss.late_card_due(db, db.get(User, u.id)) is False


def test_the_first_blue_text_stamps_the_move(db, on, client, monkeypatch):
    from tests.tier1.test_move_to_imessage import PHOTON_ID, SECRET, _payload, _post_inbound, _row
    monkeypatch.setattr(config, "IMESSAGE_INBOUND_FLIPS_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)
    u = make_user(db, onboarding_step=3, preferred_channel="sms", photon_user_id=PHOTON_ID, imessage_opted_in_at=None)
    assert _post_inbound(client, _payload(u.phone, "hey cued", msg_id="photon-in-move-1")).status_code == 200
    row = _row(db, u.id)
    assert row.preferred_channel == "imessage" and (row.features_introduced or {}).get("moved_to_imessage_at")


def test_switch_off_nothing_changes(db, on, monkeypatch):
    import setup_sequence as ss
    from models import User
    from workouts import card_setup
    monkeypatch.setattr(config, "CARD_AFTER_MOVE_ENABLED", False)
    u = _mover(db)
    assert ss.late_card_due(db, db.get(User, u.id)) is False
    card_setup.send_extension_intro_if_due(u.id, u.phone)
    assert "gamepigeon" in " ".join(on["texts"]).lower()
