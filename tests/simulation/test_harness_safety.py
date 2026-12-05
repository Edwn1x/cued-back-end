"""The build simulation cannot reach prod, cannot send, and only moves time when told.

Tier 1: the model is the stub, the user's texts come from a fixed writer. These are properties of
the harness, not of the coach.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from sim import clock as ck
from sim import persona_cards as pc
from sim import persona_user as pu
from sim import timeline as tl
from tests.simulation import harness as h


def _card(kind="engaged") -> dict:
    """A persona with no model call: the numbers counted from the synthetic thread, a fixed voice."""
    numbers = pc.behaviour(tl.load_json(tl.FIXTURE))
    return {"name": "robin", "kind": kind, "source": "synthetic", "numbers": numbers,
            "facts": {"age": "18 to 22", "gender": "male", "goal": "fat_loss", "experience": "none", "equipment": "full_gym",
                      "hard_part": "consistency", "diet": "omnivore", "height": "5'9\"", "weight_lb": 182.0},
            "style": "short", "examples": ["ok"], "opening_text": "hey cued", "engages_with": ["food"], "ignores": ["water"],
            "food_situation": "dining hall", "schedule": "class till 5", "backstory": "They want to lose fat.",
            "life_events": [{"day": 1, "what": "midterm", "on_calendar": True}]}


def _sim(client, monkeypatch, tmp_path, **kw):
    kw.setdefault("card", _card())
    kw.setdefault("writer", lambda *a, **k: ["ok"])
    kw.setdefault("days", 1)
    kw.setdefault("school", "ucsb")
    kw.setdefault("prod_flags", False)           # the harness's own properties, on code defaults
    return h.BuildSim(client, monkeypatch, persona="robin", out_dir=tmp_path, **kw)


def test_it_refuses_any_database_that_is_not_local(client, monkeypatch, tmp_path):
    import models

    class _Url:
        host = "postgres.railway.internal"

    class _Engine:
        url = _Url()
    assert h.assert_throwaway_database() in ("127.0.0.1", "localhost", "local socket", "::1")
    monkeypatch.setattr(models, "engine", _Engine())
    with pytest.raises(h.Blocked, match="local throwaway database"):
        h.assert_throwaway_database()
    with pytest.raises(h.Blocked):
        _sim(client, monkeypatch, tmp_path)


def test_nothing_is_sent_and_every_other_outbound_call_is_refused(client, monkeypatch, tmp_path, sms_capture):
    import requests
    sim = _sim(client, monkeypatch, tmp_path)
    result = sim.run()
    assert result["captured_sends"] >= 1                       # the coach's first text was captured...
    assert sms_capture == []                                   # ...and never reached the test suite's own SMS capture, let alone Twilio
    assert any(i["type"] == "coach" for i in result["items"])
    # nothing that could send or change anything gets out, to any address
    for verb in (requests.post, requests.put, requests.patch, requests.delete):
        with pytest.raises(requests.exceptions.ConnectionError, match="blocked by the simulation"):
            verb("https://example.com/anything", timeout=1)
    with pytest.raises(requests.exceptions.ConnectionError):
        requests.post("https://api.twilio.com/2010-04-01/Accounts/x/Messages.json", data={}, timeout=1)
    # and a service the app holds credentials for is never dialled, even to read
    for url in ("https://api.twilio.com/2010-04-01/Accounts.json", "https://www.googleapis.com/calendar/v3/users/me",
                "https://spectrum.photon.codes/users", "https://web-production-90171c.up.railway.app/admin"):
        with pytest.raises(requests.exceptions.ConnectionError, match="blocked by the simulation"):
            requests.get(url, timeout=1)
    # the app's own sidecar address is answered by the harness and recorded, never dialled
    before = len(sim.sent)
    r = requests.post(f"http://{h.SIDECAR_HOST}:8080/send-card", json={"phone": sim.phone, "url": "x"}, timeout=1)
    assert r.status_code == 200 and r.json()["ok"] and r.json()["card_session"]["id"].startswith("sim-card")
    assert sim.sent[before:] == [{"kind": "sidecar/send-card", "phone": sim.phone}]


def test_the_clock_moves_only_when_told_and_never_backwards(client, monkeypatch, tmp_path):
    real_before = datetime.now()
    sim = _sim(client, monkeypatch, tmp_path)
    result = sim.run()
    assert sim.moves == sorted(sim.moves) and len(sim.moves) > 3
    assert sim.moves[0].startswith("2027-01")                  # the made-up week, not today
    stamps = [i["t"] for i in result["items"]]
    assert stamps == sorted(stamps)
    assert result["ended_at"] < ck.fmt(sim.end)
    assert abs((datetime.now() - real_before).total_seconds()) < 120   # the real clock is back when the run ends


def test_a_run_is_repeatable_from_its_seed(client, monkeypatch, tmp_path, _truncate):
    import models
    from sqlalchemy import text

    def once(seed):
        tables = ", ".join(t.name for t in reversed(models.Base.metadata.sorted_tables))
        with models.engine.begin() as conn:
            conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        r = _sim(client, monkeypatch, tmp_path, seed=seed, mode="realistic").run()
        return [(i["type"], i["t"]) for i in r["items"] if i["type"] == "them"], r["turns"], r["hidden"]
    a, b, c = once(7), once(7), once(8)
    assert a == b
    assert a[2] != c[2] or a[0] != c[0]                        # a different seed is a different life


def test_responsive_mode_always_replies_and_every_transcript_is_labelled(client, monkeypatch, tmp_path):
    sim = _sim(client, monkeypatch, tmp_path, mode="responsive")
    result = sim.run()
    assert result["turns"] and all(t["replied"] for t in result["turns"])
    assert result["label"] == "Simulated user. Not evidence of how a real user would respond."
    md = next(tmp_path.glob("*.md")).read_text()
    assert pu.LABEL in md and "Mode: Responsive" in md and "## What the coach could not see" in md
    assert result["checks"]["berkeley_words_to_a_non_berkeley_user"] is not None
    assert result["database"] in ("127.0.0.1", "localhost", "local socket", "::1")


def test_the_sign_up_goes_through_the_real_route(client, monkeypatch, tmp_path, db):
    from models import User
    sim = _sim(client, monkeypatch, tmp_path, kind="student", school="ucsb")
    sim.run()
    u = db.query(User).filter(User.phone == sim.phone).one()
    assert u.name == "Robin" and u.school == "ucsb" and u.signup_source == "simulation"
    assert u.preferred_channel == "imessage" and u.imessage_opted_in_at is not None


def test_prod_switches_are_applied_from_a_file_of_plain_flags_only(client, monkeypatch, tmp_path):
    import json
    import config
    f = tmp_path / "flags.json"
    f.write_text(json.dumps({"SINGLE_AGENT_LOOP_ENABLED": "true", "HEARTBEAT_ENABLED": "true", "WATER_GIF_ENABLED": "false",
                             "ANTHROPIC_API_KEY": "sk-not-a-flag", "REPLY_HOLD_USER_IDS": "101", "NOT_A_REAL_FLAG_ENABLED": "true",
                             "IMESSAGE_CHANNEL_ENABLED": "false"}))
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", False)
    sim = _sim(client, monkeypatch, tmp_path, prod_flags=True, flags_file=f)
    assert sim.flags == {"SINGLE_AGENT_LOOP_ENABLED": True, "HEARTBEAT_ENABLED": True, "WATER_GIF_ENABLED": False}
    assert config.SINGLE_AGENT_LOOP_ENABLED is True and config.IMESSAGE_CHANNEL_ENABLED is True
    assert config.HEARTBEAT_STANDING_QUIET_ENABLED is True
    missing = h.apply_prod_flags(monkeypatch, tmp_path / "nope.json")
    assert missing == {}


def test_reading_a_public_page_is_allowed_and_recorded(client, monkeypatch, tmp_path):
    """The coach looks things up. GET to a public address passes through to the real call (stubbed
    here so the test itself stays offline) and is written down."""
    import requests
    calls = []

    class _Page:
        status_code, text = 200, "menu"

    monkeypatch.setattr(requests.sessions.Session, "request", lambda self, method, url, *a, **k: calls.append((method, url)) or _Page())
    sim = _sim(client, monkeypatch, tmp_path)
    assert requests.get("https://dining.example.edu/menu", timeout=1).text == "menu"
    assert calls == [("get", "https://dining.example.edu/menu")] or calls == [("GET", "https://dining.example.edu/menu")]
    assert sim.reads == ["dining.example.edu/menu"]


def test_overrides_set_only_switches_and_refuse_anything_else(monkeypatch):
    import config
    from tests.simulation import harness as h
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_USER_IDS", frozenset(), raising=False)
    got = h.apply_overrides(monkeypatch, {"INTAKE_IN_LOOP_ENABLED": "true", "INTAKE_IN_LOOP_USER_IDS": "4, 9"})
    assert config.INTAKE_IN_LOOP_ENABLED is True and config.INTAKE_IN_LOOP_USER_IDS == frozenset({4, 9})
    assert got == {"INTAKE_IN_LOOP_ENABLED": "true", "INTAKE_IN_LOOP_USER_IDS": "4, 9"}
    for bad in ("DATABASE_URL", "ANTHROPIC_API_KEY", "IMESSAGE_CHANNEL_ENABLED", "NOT_A_REAL_THING_ENABLED"):
        with pytest.raises(ValueError):
            h.apply_overrides(monkeypatch, {bad: "true"})
