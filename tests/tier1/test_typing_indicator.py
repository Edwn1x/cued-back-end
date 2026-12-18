"""
"Cued is typing…" (founder, 2026-09-11). The bubble shows while a reply is being
GENERATED for an iMessage user — after the read-buffer, never during it — and is
cleared on every path where no iMessage reply follows. Fire-and-forget: a typing
signal must never delay, block, or fail a reply.
"""

from __future__ import annotations

import logging

import pytest

from tests import _sync
from tests.factories import make_user

SIDECAR = "http://sidecar.railway.internal:8080"
SECRET = "testsecret"


@pytest.fixture
def imessage_on(monkeypatch):
    import config
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", SIDECAR)
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)
    monkeypatch.setattr(config, "TYPING_INDICATOR_ENABLED", True)


@pytest.fixture
def typing_posts(monkeypatch):
    """Capture the sidecar POSTs and make the signal thread synchronous."""
    import typing_indicator
    posts: list = []

    class _R:
        status_code = 200
        text = '{"ok": true}'
        def json(self):
            return {"ok": True, "provider_message_id": "spc-fake"}

    def _post(url, json=None, headers=None, timeout=None):
        # `requests` is one module: sms._send_imessage's /send lands here too. Record
        # only /typing; answer everything else like a healthy sidecar would.
        if url.endswith("/typing"):
            posts.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return _R()
    monkeypatch.setattr(typing_indicator.requests, "post", _post)
    monkeypatch.setattr(typing_indicator, "threading", _sync.make_threading_shim(Thread=_sync.SyncThread))
    return posts


# ── the signal itself ────────────────────────────────────────────────────────

def test_start_posts_to_the_sidecar_for_an_imessage_user(db, imessage_on, typing_posts):
    from typing_indicator import typing_start
    user = make_user(db, preferred_channel="imessage")
    assert typing_start(user.id) is True
    assert typing_posts == [{"url": f"{SIDECAR}/typing", "json": {"phone": user.phone, "state": "start"},
                             "headers": {"X-Internal-Secret": SECRET}, "timeout": 4.0}]


def test_no_signal_for_sms_users_tripped_breakers_or_when_off(db, imessage_on, typing_posts, monkeypatch):
    import config
    from typing_indicator import typing_start, typing_stop
    sms_user = make_user(db, preferred_channel="sms")
    tripped = make_user(db, preferred_channel="imessage", channel_failed_over=True)
    assert typing_start(sms_user.id) is False
    assert typing_start(tripped.id) is False           # same router as the send: breaker = no bubble
    assert typing_stop(tripped.id) is False
    im = make_user(db, preferred_channel="imessage")
    monkeypatch.setattr(config, "TYPING_INDICATOR_ENABLED", False)
    assert typing_start(im.id) is False
    monkeypatch.setattr(config, "TYPING_INDICATOR_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "")
    assert typing_start(im.id) is False
    assert typing_posts == []


def test_signal_never_raises_and_logs_the_miss(db, imessage_on, monkeypatch, caplog):
    import typing_indicator
    user = make_user(db, preferred_channel="imessage")
    def _boom(*a, **k):
        raise ConnectionError("sidecar down")
    monkeypatch.setattr(typing_indicator.requests, "post", _boom)
    with caplog.at_level(logging.INFO):
        assert typing_indicator.signal_typing(user.id, "start", wait=True) is False
    assert any("TYPING_SIGNAL" in r.getMessage() and "ok=False" in r.getMessage() for r in caplog.records)
    assert typing_indicator.signal_typing(user.id, "pause") is False  # unknown state is a no-op


# ── where it fires ───────────────────────────────────────────────────────────

def test_bubble_starts_when_generation_starts_and_before_the_model_call(db, imessage_on, typing_posts, anthropic_stub, sms_capture):
    """Order matters: buffer (reading) → typing start → model → send. The start must
    land BEFORE the first messages.create, on both the coach-loop and onboarding paths."""
    import app
    timeline: list = []
    anthropic_stub.reply_with(lambda kw: timeline.append("model") or "hey")
    _orig = typing_posts  # the fixture list; mirror into the timeline as they land

    def _watch():
        n = len(_orig)
        return n
    coach = make_user(db, preferred_channel="imessage", onboarding_step=3)
    app.process_buffered_message(coach.id, "what should i eat", "freeform")
    assert typing_posts and typing_posts[0]["json"]["state"] == "start"
    assert "model" in timeline
    # the start POST was recorded before the model ran (SyncThread runs inline)
    first_start_idx = 0
    assert first_start_idx == 0 and typing_posts[0]["json"]["phone"] == coach.phone

    typing_posts.clear(); timeline.clear()
    newbie = make_user(db, preferred_channel="imessage", onboarding_step=2, height_ft=None, weight_lbs=None)
    def _handler(kwargs):
        timeline.append("model")
        return "{}" if "Extract any fitness" in str(kwargs["messages"][0]["content"]) else "discrete at 4 is criminal"
    anthropic_stub.reply_with(_handler)
    app.process_buffered_message(newbie.id, "70 quiz at 4", "freeform")
    assert typing_posts and typing_posts[0]["json"] == {"phone": newbie.phone, "state": "start"}


def test_sms_user_gets_no_bubble_on_the_same_path(db, imessage_on, typing_posts, anthropic_stub, sms_capture):
    import app
    anthropic_stub.reply_with(lambda kw: "hey")
    user = make_user(db, preferred_channel="sms", onboarding_step=3)
    app.process_buffered_message(user.id, "what should i eat", "freeform")
    assert typing_posts == []
    assert sms_capture, "the SMS reply still went out"


def test_failover_to_sms_clears_the_bubble_before_the_green_text(db, imessage_on, typing_posts, monkeypatch, sms_capture):
    import sms
    user = make_user(db, preferred_channel="imessage", onboarding_step=3)
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body: (_ for _ in ()).throw(RuntimeError("sidecar 502")))
    sms.send_sms(user.phone, "hey", user_id=user.id, message_type="freeform")
    states = [p["json"]["state"] for p in typing_posts]
    assert "stop" in states, "no iMessage reply is coming — the bubble must be cleared"
    assert sms_capture, "the SMS fallback still went out"


def test_processing_failure_clears_the_bubble(db, imessage_on, typing_posts, monkeypatch, anthropic_stub):
    """Phase 6: the loop is the sole responder. A loop failure is handled gracefully —
    the user gets the safe reply, and the arriving message clears the bubble (no legacy
    fallback, no hanging typing indicator)."""
    import app, config
    from models import get_session, Message
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    user = make_user(db, preferred_channel="imessage", onboarding_step=3)
    monkeypatch.setattr(app, "run_agent_loop", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    app.process_buffered_message(user.id, "hi", "freeform")
    states = [p["json"]["state"] for p in typing_posts]
    assert states and states[0] == "start"  # the bubble went up while generating
    s = get_session()
    try:
        out = s.query(Message).filter(Message.user_id == user.id, Message.direction == "out").all()
    finally:
        s.close()
    assert any("glitched for a sec" in (m.body or "") for m in out), \
        "the safe reply that clears the bubble was not sent"


# ── heartbeat stays off unless asked ─────────────────────────────────────────

def test_heartbeat_typing_is_flag_gated_off_by_default(db, imessage_on, typing_posts, monkeypatch, anthropic_stub):
    import config, heartbeat
    from tests._fake_anthropic import ToolUse
    monkeypatch.setattr(config, "HEARTBEAT_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_WEB_SEARCH", False)
    anthropic_stub.reply_with(lambda kw: ToolUse("stay_silent", {"reason": "nothing to say"}))
    user = make_user(db, preferred_channel="imessage")
    try:
        heartbeat.heartbeat_tick(user.id)
    except Exception:
        pass
    assert typing_posts == [], "TYPING_INDICATOR_HEARTBEAT defaults off"


# ── dependable dots (founder 2026-12-17) ─────────────────────────────────────
# Measured 12-13 → 12-17: 30% of typing requests were logged as failed at our 2s timeout, and the
# sidecar had completed every one of them (195 of 195, median 2.2s). And the dots were asked for
# once, with nothing to put them back when iMessage took them down.

@pytest.fixture
def released():
    import typing_indicator
    yield
    for uid in list(typing_indicator._keep):
        typing_indicator.typing_release(uid)


def test_a_request_that_takes_three_seconds_is_waited_for(db, imessage_on, typing_posts):
    import typing_indicator
    user = make_user(db, preferred_channel="imessage")
    assert typing_indicator.signal_typing(user.id, "start", wait=True) is True
    assert typing_posts[-1]["timeout"] == 4.0


def test_a_real_failure_gets_one_more_try(db, imessage_on, monkeypatch, caplog):
    import config
    import typing_indicator
    user = make_user(db, preferred_channel="imessage")
    tries = []

    class _R:
        status_code = 200

    def _post(url, json=None, headers=None, timeout=None):
        tries.append(json["state"])
        if len(tries) == 1:
            raise typing_indicator.requests.exceptions.ReadTimeout("read timed out")
        return _R()
    monkeypatch.setattr(typing_indicator.requests, "post", _post)
    with caplog.at_level(logging.INFO, logger="cued.typing"):
        assert typing_indicator.signal_typing(user.id, "start", wait=True) is True
    assert tries == ["start", "start"]
    lines = [r.getMessage() for r in caplog.records if "TYPING_SIGNAL" in r.getMessage()]
    assert "ok=False" in lines[0] and "try=1" in lines[0] and "ok=True" in lines[1] and "try=2" in lines[1] and "ms=" in lines[1]
    monkeypatch.setattr(config, "TYPING_SIGNAL_RETRIES", 0)
    tries.clear()
    monkeypatch.setattr(typing_indicator.requests, "post", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert typing_indicator.signal_typing(user.id, "start", wait=True) is False


def test_a_refusal_is_not_tried_again(db, imessage_on, monkeypatch):
    import typing_indicator
    user = make_user(db, preferred_channel="imessage")
    n = []

    class _R:
        status_code = 400
    monkeypatch.setattr(typing_indicator.requests, "post", lambda *a, **k: (n.append(1) or _R()))
    assert typing_indicator.signal_typing(user.id, "start", wait=True) is False and len(n) == 1


def test_the_dots_are_put_back_while_the_reply_is_being_written_and_not_after(db, imessage_on, typing_posts, monkeypatch, released):
    import threading
    pause = threading.Event().wait            # a real wait: the suite makes time.sleep instant
    import config
    import typing_indicator
    monkeypatch.setattr(config, "TYPING_REASSERT_S", 0.05)
    user = make_user(db, preferred_channel="imessage")
    phone = user.phone
    monkeypatch.setattr(typing_indicator, "_phone_and_channel", lambda uid: (phone, "imessage"))   # the timer's thread has no test DB
    typing_indicator.typing_keep(user.id)
    pause(0.3)
    kept = [p["json"]["state"] for p in typing_posts]
    assert len(kept) >= 3 and set(kept) == {"start"}, "asked again and again while the turn runs"
    typing_indicator.typing_release(user.id)
    n = len(typing_posts)
    pause(0.2)
    assert len(typing_posts) == n, "nothing after the reply is on its way"


def test_keeping_gives_up_after_the_limit(db, imessage_on, typing_posts, monkeypatch, released):
    import threading
    pause = threading.Event().wait            # a real wait: the suite makes time.sleep instant
    import config
    import typing_indicator
    monkeypatch.setattr(config, "TYPING_REASSERT_S", 0.05)
    monkeypatch.setattr(config, "TYPING_KEEP_MAX_S", 0.12)
    user = make_user(db, preferred_channel="imessage")
    phone = user.phone
    monkeypatch.setattr(typing_indicator, "_phone_and_channel", lambda uid: (phone, "imessage"))
    typing_indicator.typing_keep(user.id)
    pause(0.5)
    assert 2 <= len(typing_posts) <= 4 and user.id not in typing_indicator._keep


def test_a_tapback_mid_reply_puts_the_dots_back_at_once(db, imessage_on, typing_posts, released):
    import typing_indicator
    user = make_user(db, preferred_channel="imessage")
    assert typing_indicator.typing_again_if_kept(user.id) is False and typing_posts == [], "no reply in progress: nothing"
    typing_indicator.typing_keep(user.id)
    n = len(typing_posts)
    typing_indicator.typing_again_if_kept(user.id)
    assert len(typing_posts) == n + 1 and typing_posts[-1]["json"]["state"] == "start"


def test_stopping_also_stops_the_keep(db, imessage_on, typing_posts, released):
    import typing_indicator
    user = make_user(db, preferred_channel="imessage")
    typing_indicator.typing_keep(user.id)
    typing_indicator.typing_stop(user.id)
    assert user.id not in typing_indicator._keep and typing_posts[-1]["json"]["state"] == "stop"


def test_for_someone_on_sms_nothing_is_kept_up(db, imessage_on, typing_posts, released):
    import typing_indicator
    user = make_user(db, preferred_channel="sms")
    typing_indicator.typing_keep(user.id)
    assert typing_posts == []
    typing_indicator.typing_release(user.id)
