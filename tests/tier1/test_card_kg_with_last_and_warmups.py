"""Where the card in kilograms (CARD_UNITS_ENABLED) meets "last time" and warm-ups (built on separate branches,
merged 2026-12-28): a kilogram card says last time in kilograms, shows its warm-ups in kilograms, and its total
still leaves the warm-ups out."""
from __future__ import annotations

from datetime import timedelta

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_card_kinds import _auth, _ex, _now, _state, _tap, kinds_on  # noqa: F401
from tests.tier1.test_card_units import _unit

LIFTER = dict(onboarding_step=3, experience="intermediate", equipment="full_gym", goal="strength",
              preferred_channel="imessage", gender="male", weight_lbs=180)


@pytest.fixture
def both_on(monkeypatch, kinds_on):  # noqa: F811
    monkeypatch.setattr(config, "CARD_UNITS_ENABLED", True)
    monkeypatch.setattr(config, "CARD_WARMUPS_ENABLED", True)


def _card(user, weight, when=None):
    from card_page import card_token
    from models import SetLog, get_session
    from workouts.plan import build_session
    from workouts.start import one_off_templates
    ws = build_session(user, "push", now=when or _now(),
                       exercises=one_off_templates([{"name": "bench press", "sets": 3, "reps": 5, "weight": weight}], user))
    s = get_session()
    try:
        for row in s.query(SetLog).filter(SetLog.session_id == ws.id).all():
            row.planned_weight = float(weight)
        s.commit()
    finally:
        s.close()
    return ws, card_token(user.id, ws.id)


def test_last_time_is_said_in_kilograms(db, client, both_on):
    from workouts import units
    tomas = make_user(db, name="Tomas", **LIFTER)
    ws0, tok0 = _card(tomas, 185, when=_now() - timedelta(days=4))
    for s in _ex(_state(client, tok0), "bench_press")["sets"]:
        _tap(client, tok0, s["id"], done=True)
    client.post("/card/api/finish", headers=_auth(tok0), json={})
    ws, tok = _card(tomas, 190)
    assert _ex(_state(client, tok), "bench_press")["last"] == "185 × 5, 5, 5"
    st = _unit(client, tok, "kg")
    assert _ex(st, "bench_press")["last"] == f"{units.show(185, 'kg'):g} × 5, 5, 5", _ex(st, "bench_press")["last"]


def test_warm_ups_on_a_kilogram_card(db, client, both_on):
    from workouts import units
    tomas = make_user(db, name="Tomas", **LIFTER)
    ws, tok = _card(tomas, 185)
    _unit(client, tok, "kg")
    st = client.post("/card/api/exercise/bench_press/warmups", headers=_auth(tok), json={}).get_json()
    rows = _ex(st, "bench_press")["sets"]
    assert [s["planned_weight"] for s in rows if s.get("warmup")] == [units.show(lb, "kg") for lb in (45, 100, 155)]
    for s in rows:
        st = _tap(client, tok, s["id"], done=True)
    assert st["done_count"] == 3 and st["volume"] == 3 * units.moved(185, 5, "kg"), (st["volume"], st["done_count"])
