"""Tier-2, live: a listed person's replies and check-in decisions written by OpenAI (openai_bridge.py), through the
real reply loop and the real check-in decision.

Founder, 2026-12-24: his own number goes on gpt-6.2-sol, paid from a key with $1,000 of credits. Billed to that
key (a few cents a run); the last two tests also make a Claude call each.

  1. food by text                 the coach looks the food up, logs it and answers; every call of the turn is OpenAI's;
                                  the second turn reads the standing instructions the first one stored
  2. something to look up         the coach searches, and what it texts carries no citation marks
  3. a photo                      the picture reaches the model
  4. a check-in                   the decision is made by OpenAI, with the check-in's own tools
  5. OpenAI refuses the key       Claude answers that turn; the person gets a reply
  6. OpenAI goes away mid-turn    Claude finishes the turn from what OpenAI already did (the conversation in Claude's
                                  form must be one Claude accepts)

Run with production's reply effort:
    AGENT_LOOP_EFFORT=medium python3 -m pytest tests/tier2/test_openai_bridge_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import base64
import io
import logging
from datetime import datetime, timezone

import pytest

import config
import openai_bridge
from tests.factories import make_user
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2

SETTLED = dict(card_setup_at=datetime.now(timezone.utc).replace(tzinfo=None))


@pytest.fixture
def sol(live, monkeypatch, caplog):
    """A person listed for OpenAI, and a record of every call's model and usage."""
    if not config.OPENAI_API_KEY:
        pytest.skip("no OPENAI_API_KEY here")
    import agent_loop
    import heartbeat
    for f in ("SHARED_TOOL_LIST_ENABLED", "WEB_SEARCH_TOOL_ENABLED", "HEARTBEAT_WEB_SEARCH"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "NO_WAIT_REPLY_ENABLED", False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "HEARTBEAT_SCREEN_SHADOW", False)
    monkeypatch.setattr(openai_bridge, "listed", lambda user_id: True)
    seen = {"calls": []}

    def recording(real):
        def track(user_id, site, model, resp):
            u = getattr(resp, "usage", None)
            seen["calls"].append({"site": site, "model": model, "read": getattr(u, "cache_read_input_tokens", 0) or 0,
                                  "stored": getattr(u, "cache_creation_input_tokens", 0) or 0,
                                  "fresh": getattr(u, "input_tokens", 0) or 0})
            return real(user_id, site, model, resp)
        return track
    monkeypatch.setattr(agent_loop, "track", recording(agent_loop.track))
    monkeypatch.setattr(heartbeat, "track", recording(heartbeat.track))
    caplog.set_level(logging.WARNING)
    seen["fell_back"] = lambda: [r.getMessage() for r in caplog.records if "OPENAI_FALLBACK" in r.getMessage()]
    return seen


def _say(u, text, **kw) -> tuple[str, dict]:
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import User, get_session
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), text, "freeform", **kw) or ""
    finally:
        s.close()
    return reply, (pop_turn_state(u.id) or {})


def _meals(db, u) -> int:
    from models import Meal
    db.expire_all()
    return db.query(Meal).filter(Meal.user_id == u.id).count()


def _models(seen, site="agent_loop.run") -> list[str]:
    return [c["model"] for c in seen["calls"] if c["site"] == site]


def test_food_by_text_is_looked_up_logged_and_answered_by_openai(db, sol):
    u = make_user(db, name="Maya", preferred_channel="imessage", school="UC Berkeley", **SETTLED)
    r1, st1 = _say(u, "had two scrambled eggs and a slice of toast for breakfast")
    n1 = len(sol["calls"])
    r2, _ = _say(u, "and a banana just now")
    first, later = sol["calls"][0], sol["calls"][n1]
    print(f"\n[SOL meal] {r1!r}\n   tools: {[c['name'] for call in st1.get('trace', []) for c in call]}"
          f"\n   first call: read {first['read']:,} stored {first['stored']:,} fresh {first['fresh']:,}"
          f"\n[SOL next] {r2!r}\n   first call: read {later['read']:,} stored {later['stored']:,} fresh {later['fresh']:,}")
    assert not sol["fell_back"](), sol["fell_back"]()
    assert r1.strip() and r2.strip()
    assert set(_models(sol)) == {openai_bridge.model()}, _models(sol)
    assert st1.get("model") == openai_bridge.model(), "the saved turn says who wrote it"
    assert _meals(db, u) >= 1, "the food is logged"
    standing = first["read"] + first["stored"]
    assert standing > 30_000, f"the standing instructions were not stored or read: {first}"
    assert later["read"] > 0.7 * standing, f"the next turn did not read the stored standing instructions: {first} {later}"
    # Within one turn, each call reads what the call before it sent (stored or read) and stores only what is new.
    # Live 2026-12-25, the founder's first texts: each call stored his page and the turn so far again.
    turn = sol["calls"][:n1]
    assert len(turn) >= 2, "the meal took one call: nothing to compare"
    for before, after in zip(turn, turn[1:]):
        print(f"   in the turn: read {after['read']:,} stored {after['stored']:,} (the call before sent {before['read'] + before['stored']:,})")
        assert after["read"] >= 0.95 * (before["read"] + before["stored"]), f"a call did not read the call before it: {before} {after}"


def test_a_lookup_searches_and_texts_no_citation_marks(db, sol):
    u = make_user(db, name="Priya", preferred_channel="imessage", school="UC Berkeley", **SETTLED)
    reply, state = _say(u, "can you look up the calories in a chipotle chicken burrito bowl with white rice, black beans, "
                           "fajita veggies and mild salsa")
    print(f"\n[SOL search] searched={state.get('web_search_used')} :: {reply!r}")
    assert not sol["fell_back"](), sol["fell_back"]()
    assert reply.strip() and state.get("web_search_used"), f"asked to look something up, the coach did not search: {reply!r}"
    assert "](" not in reply and "utm_source" not in reply, f"a citation mark reached the text: {reply!r}"


def test_a_photo_reaches_the_model(db, sol):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (480, 320), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((60, 110, 420, 210), fill=(20, 60, 200))
    d.text((150, 150), "PURPLE OCTOPUS 4471", fill="white")
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    photo = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}}
    u = make_user(db, name="Jon", preferred_channel="imessage", school="UC Berkeley", **SETTLED)
    reply, _ = _say(u, "random one, not food: what number is written on this sign?", image_data=photo)
    print(f"\n[SOL photo] {reply!r}")
    assert not sol["fell_back"](), sol["fell_back"]()
    assert "4471" in reply, f"the picture did not reach the model: {reply!r}"


def test_a_check_in_is_decided_by_openai(db, sol):
    import heartbeat
    u = make_user(db, name="Sam", preferred_channel="imessage", school="UC Berkeley", **SETTLED)
    spoke, payload, search = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[SOL check-in] spoke={spoke} stop={search.get('stop')} :: {payload!r}")
    assert not sol["fell_back"](), sol["fell_back"]()
    assert _models(sol, "heartbeat.decide") and set(_models(sol, "heartbeat.decide")) == {openai_bridge.model()}
    assert (payload or "").strip(), "a decision carries the text to send or the reason for silence"
    assert not str(payload).startswith("truncated"), payload


def test_a_refused_key_is_answered_by_claude(db, sol, monkeypatch):
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-not-a-real-key")
    u = make_user(db, name="Ana", preferred_channel="imessage", school="UC Berkeley", **SETTLED)
    reply, state = _say(u, "morning! slept great")
    print(f"\n[FALLBACK first call] {reply!r}\n   {sol['fell_back']()}")
    assert reply.strip() and len(sol["fell_back"]()) == 1
    assert set(_models(sol)) == {config.AGENT_LOOP_MODEL} and state.get("model") == config.AGENT_LOOP_MODEL
    assert not openai_bridge.on_for(u.id), "a refused key is not tried again straight away"


def test_claude_finishes_a_turn_openai_began(db, sol, monkeypatch):
    """OpenAI answers the first call (it looks the food up), then is gone. Claude is handed what OpenAI did, in its
    own form, and has to accept it, log the food and answer."""
    import shared_tools
    monkeypatch.setattr(config, "OPENAI_MAX_RETRIES", 0)
    monkeypatch.setattr(shared_tools, "_refused", False)
    real, n = openai_bridge._post, {"calls": 0}

    def once(body):
        n["calls"] += 1
        return real(body) if n["calls"] == 1 else (503, {"error": {"code": "server_is_overloaded", "message": "test"}}, {})
    monkeypatch.setattr(openai_bridge, "_post", once)
    u = make_user(db, name="Lee", preferred_channel="imessage", school="UC Berkeley", **SETTLED)
    reply, state = _say(u, "had two scrambled eggs and a slice of toast for breakfast")
    models = _models(sol)
    print(f"\n[HANDOVER] {reply!r}\n   calls by: {models}\n   tools: {[c['name'] for call in state.get('trace', []) for c in call]}")
    assert models[0] == openai_bridge.model() and models[1:] and set(models[1:]) == {config.AGENT_LOOP_MODEL}, models
    assert n["calls"] == 2 and len(sol["fell_back"]()) == 1
    assert not shared_tools._refused, "Claude refused the handed-over turn with the shared list's message in it"
    assert reply.strip() and _meals(db, u) >= 1, "the turn was finished: the food is logged and they got a reply"
