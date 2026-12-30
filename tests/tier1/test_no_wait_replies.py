"""No-wait replies (founder 2026-12-12: "what if we got rid of the custom wait times?").

Measured 12-06→12-12 over 293 coach turns: the median reply took 21.8s, 12.0s of it the
10–15s wait for a double-text — and 88% of turns were a single text. With
NO_WAIT_REPLY_ENABLED the wait is gone and what it protected is kept another way:

  1. Every text starts its turn at once (NO_WAIT_START_DELAY_S) — in setup or after it,
     words or a photo (founder 2026-12-13: "it should be for all").
  2. The turn builds its context and makes its first model call, then asks a gate before
     anything is written or sent. A text that landed in the meantime throws that work away
     and ONE turn runs with both texts.
  3. A text that lands after the gate is a continuation, exactly as before.
  4. A turn answered in code never asks the gate; a text that tried to join it gets its own
     continuation turn, so nothing is answered twice.
  5. A photo without words is read by the model at once; the turn waits for its caption
     at the gate (NO_WAIT_PHOTO_FLOOR_S), not in a hold before the model starts.
  6. Off (the default), every band and every path is as it was.
"""
from __future__ import annotations

import json
import logging
import threading
import time

import pytest

import config
import inbound_band
import message_buffer
import turn_gate
from tests._fake_anthropic import ToolUse
from tests._sync import PENDING_TIMERS
from tests.factories import make_user

PHONE = "+15550108888"
IMG = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "x"}}


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.t = start

    def monotonic(self):
        return self.t

    def advance(self, s: float):
        self.t += s


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(message_buffer, "_monotonic", c.monotonic)
    import app
    monkeypatch.setattr(app, "_monotonic", c.monotonic)
    return c


@pytest.fixture(autouse=True)
def _clean_buffer():
    def _clear():
        message_buffer._buffers.clear()
        message_buffer._in_flight.clear()
        message_buffer._turns.clear()
        message_buffer._last_flush.clear()
        message_buffer._waiting_on_prior.clear()
    _clear()
    yield
    _clear()


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(config, "NO_WAIT_REPLY_ENABLED", True)
    monkeypatch.setattr(config, "NO_WAIT_USER_IDS", frozenset())
    monkeypatch.setattr(config, "NO_WAIT_START_DELAY_S", 0.5)
    monkeypatch.setattr(config, "NO_WAIT_ACT_FLOOR_S", 0.0)
    monkeypatch.setattr(config, "NO_WAIT_UNFINISHED_FLOOR_S", 0.0)
    monkeypatch.setattr(config, "NO_WAIT_PHOTO_FLOOR_S", 0.0)
    monkeypatch.setattr(config, "NO_WAIT_PHOTO_START_DELAY_S", 3.0)
    monkeypatch.setattr(config, "BUFFER_INFLIGHT_WAIT_S", 5)


def _timer(phone=PHONE):
    t = PENDING_TIMERS.get(phone)
    assert t is not None, "no buffer timer armed"
    return t


def _text(body, cb, clock, phone=PHONE, **kw):
    message_buffer.buffer_message(phone, body, 1, "freeform", process_callback=cb, delay_override=(0, 0),
                                  arrived_at=clock.monotonic(), speculative=True, **kw)


def _wait_for(cond, timeout=3.0):
    deadline = time.time() + timeout
    while not cond() and time.time() < deadline:
        time.sleep(0.01)
    assert cond(), "condition never became true"


class ModelTurn:
    """A callback that behaves like the coach loop: 'calls the model' (blocks until the test
    releases it), then asks the gate, and only acts when the gate says yes."""

    def __init__(self):
        self.started: list = []       # (body, continuation) as each attempt begins
        self.acted: list = []         # bodies that passed the gate
        self.release = threading.Event()
        self.in_model = threading.Event()

    def __call__(self, user_id, body, message_type, image_url, images=None, continuation=False,
                 buffer_turn=None):
        self.started.append((body, continuation))
        self.in_model.set()
        self.release.wait(3)
        if buffer_turn is None or buffer_turn.commit(0.0):
            self.acted.append(body)


# ── 1. the turn starts at once ───────────────────────────────────────────────

def test_a_no_wait_text_starts_after_the_start_delay_not_a_band(clock, no_wait):
    _text("whats my workout", lambda *a, **k: None, clock)
    assert _timer().interval == pytest.approx(0.5, abs=0.01)
    assert message_buffer._buffers[PHONE]["speculative"] is True


def test_a_banded_text_keeps_the_one_second_floor(clock, monkeypatch):
    """The start delay only applies to a no-wait text with no band at all."""
    monkeypatch.setattr(config, "BUFFER_MIN_REMAINING_S", 1.0)
    message_buffer.buffer_message(PHONE, "hey", 1, "freeform", process_callback=lambda *a, **k: None,
                                  delay_override=(10, 10), arrived_at=clock.monotonic() - 30)
    assert _timer().interval == pytest.approx(1.0, abs=0.01)
    assert message_buffer._buffers[PHONE]["speculative"] is False


def test_webhook_arms_no_band_for_a_post_setup_text_when_on(db, client, clock, no_wait):
    user = make_user(db)
    client.post("/webhook", data={"From": user.phone, "Body": "did legs today and",
                                  "NumMedia": "0", "MessageSid": "SMnw0001"})
    assert _timer(user.phone).interval == pytest.approx(0.5, abs=0.01)
    assert message_buffer._buffers[user.phone]["speculative"] is True


def test_webhook_is_unchanged_when_off(db, client, clock, monkeypatch):
    monkeypatch.setattr(config, "NO_WAIT_REPLY_ENABLED", False)
    monkeypatch.setattr(config, "REPLY_BUFFER_S", (10, 10))
    user = make_user(db)
    client.post("/webhook", data={"From": user.phone, "Body": "did legs today and",
                                  "NumMedia": "0", "MessageSid": "SMnw0002"})
    assert _timer(user.phone).interval == pytest.approx(10.0, abs=0.01)
    assert message_buffer._buffers[user.phone]["speculative"] is False


def test_webhook_arms_no_band_for_someone_still_in_setup_too(db, client, clock, no_wait, monkeypatch):
    monkeypatch.setattr(config, "ONBOARDING_BUFFER_S", (5, 5))
    newbie = make_user(db, onboarding_step=1)
    client.post("/webhook", data={"From": newbie.phone, "Body": "4 days a week",
                                  "NumMedia": "0", "MessageSid": "SMnw0003"})
    assert _timer(newbie.phone).interval == pytest.approx(0.5, abs=0.01)
    assert message_buffer._buffers[newbie.phone]["speculative"] is True


def test_someone_in_setup_keeps_their_band_when_off(db, client, clock, monkeypatch):
    monkeypatch.setattr(config, "NO_WAIT_REPLY_ENABLED", False)
    monkeypatch.setattr(config, "ONBOARDING_BUFFER_S", (5, 5))
    newbie = make_user(db, onboarding_step=1)
    client.post("/webhook", data={"From": newbie.phone, "Body": "4 days a week",
                                  "NumMedia": "0", "MessageSid": "SMnw0006"})
    assert _timer(newbie.phone).interval == pytest.approx(5.0, abs=0.01)
    assert message_buffer._buffers[newbie.phone]["speculative"] is False


def test_trial_list_limits_no_wait_to_the_people_on_it(db, client, clock, no_wait, monkeypatch):
    monkeypatch.setattr(config, "REPLY_BUFFER_S", (10, 10))
    on_it = make_user(db)
    not_on_it = make_user(db)
    monkeypatch.setattr(config, "NO_WAIT_USER_IDS", frozenset({on_it.id}))
    client.post("/webhook", data={"From": on_it.phone, "Body": "did legs today and",
                                  "NumMedia": "0", "MessageSid": "SMnw0004"})
    client.post("/webhook", data={"From": not_on_it.phone, "Body": "did legs today and",
                                  "NumMedia": "0", "MessageSid": "SMnw0005"})
    assert _timer(on_it.phone).interval == pytest.approx(0.5, abs=0.01)
    assert _timer(not_on_it.phone).interval == pytest.approx(10.0, abs=0.01)


# ── 2. a text before the gate: the work is thrown away, one turn for both ─────

def test_a_text_before_the_gate_restarts_the_turn_with_both_texts(clock, no_wait):
    cb = ModelTurn()
    _text("had a burrito", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(cb.in_model.is_set)                         # the first attempt is 'in the model'

    _text("and a coke", cb, clock)                        # lands before the gate
    assert [m["body"] for m in message_buffer._buffers[PHONE]["messages"]] == ["had a burrito", "and a coke"]
    second = threading.Thread(target=_timer().fire, daemon=True)
    second.start()
    _wait_for(lambda: PHONE in message_buffer._waiting_on_prior)   # it waits for the first to stop
    assert cb.started == [("had a burrito", False)]

    cb.release.set()                                      # the first 'model call' returns
    first.join(timeout=3)
    second.join(timeout=3)
    assert cb.started == [("had a burrito", False), ("had a burrito\nand a coke", False)]
    assert cb.acted == ["had a burrito\nand a coke"], "the first attempt must not act"
    assert PHONE not in message_buffer._buffers and PHONE not in message_buffer._turns


def test_a_third_text_while_the_restart_waits_joins_the_same_turn(clock, no_wait):
    cb = ModelTurn()
    _text("had a burrito", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(cb.in_model.is_set)
    _text("and a coke", cb, clock)
    parked = threading.Thread(target=_timer().fire, daemon=True)
    parked.start()
    _wait_for(lambda: PHONE in message_buffer._waiting_on_prior)
    _text("large", cb, clock)                             # appends; the parked flush steps aside
    cb.release.set()
    first.join(timeout=3)
    parked.join(timeout=3)
    assert cb.acted == []
    _timer().fire()
    assert cb.acted == ["had a burrito\nand a coke\nlarge"]


def test_the_pending_marker_survives_a_thrown_away_turn(clock, no_wait, monkeypatch):
    """A deploy between the two attempts must still find the turn to replay."""
    cleared: list = []
    monkeypatch.setattr(message_buffer, "_clear_pending", lambda phone: cleared.append(phone))
    monkeypatch.setattr(message_buffer, "_mark_pending", lambda *a, **k: None)
    cb = ModelTurn()
    _text("had a burrito", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(cb.in_model.is_set)
    _text("and a coke", cb, clock)
    cb.release.set()
    first.join(timeout=3)
    assert cleared == [], "the thrown-away attempt must leave the marker for the turn that replaces it"
    _timer().fire()
    assert cleared == [PHONE]


# ── 3. a text after the gate is a continuation, as before ────────────────────

def test_a_text_after_the_gate_is_a_continuation(clock, no_wait, monkeypatch):
    monkeypatch.setattr(config, "CONTINUATION_BUFFER_S", (2, 2))
    sending = threading.Event()
    finish = threading.Event()
    turns: list = []

    def cb(user_id, body, message_type, image_url, images=None, continuation=False, buffer_turn=None):
        assert buffer_turn is None or buffer_turn.commit(0.0)
        turns.append((body, continuation))
        sending.set()
        finish.wait(3)                                    # 'sending the reply'

    _text("had a burrito", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(sending.is_set)
    _text("and a coke", cb, clock)                        # the turn has acted: not folded in
    assert [m["body"] for m in message_buffer._buffers[PHONE]["messages"]] == ["and a coke"]
    assert message_buffer._buffers[PHONE]["continuation"] is True
    assert _timer().interval == pytest.approx(2.0, abs=0.01)
    finish.set()
    first.join(timeout=3)
    _timer().fire()
    assert turns == [("had a burrito", False), ("and a coke", True)]


# ── 4. a turn that never asked the gate acted: nothing is answered twice ──────

def test_a_turn_answered_in_code_keeps_its_text_and_the_new_one_is_a_continuation(clock, no_wait):
    started = threading.Event()
    finish = threading.Event()
    turns: list = []

    def answered_in_code(user_id, body, message_type, image_url, images=None, continuation=False,
                         buffer_turn=None):
        turns.append((body, continuation))                # e.g. '190 x4' → a set logged in code
        started.set()
        finish.wait(3)

    _text("190 x4", answered_in_code, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(started.is_set)
    _text("185 x5", answered_in_code, clock)              # folded in, for now
    assert len(message_buffer._buffers[PHONE]["messages"]) == 2
    finish.set()
    first.join(timeout=3)
    _timer().fire()
    assert turns == [("190 x4", False), ("185 x5", True)], "the first set must not be handled twice"


def test_a_restart_that_gave_up_waiting_does_not_strand_the_first_text(clock, no_wait, monkeypatch):
    """The first call hangs past BUFFER_INFLIGHT_WAIT_S. The new text goes ahead alone as a
    continuation — and the slow turn, when it finally returns, still answers its own text."""
    monkeypatch.setattr(config, "BUFFER_INFLIGHT_WAIT_S", 0.05)
    release = threading.Event()
    in_model = threading.Event()
    acted: list = []

    def cb(user_id, body, message_type, image_url, images=None, continuation=False, buffer_turn=None):
        if body == "had a burrito":
            in_model.set()
            release.wait(3)                               # the hung first call
        if buffer_turn.commit(0.0):
            acted.append((body, continuation))

    _text("had a burrito", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(in_model.is_set)
    _text("and a coke", cb, clock)
    _timer().fire()                                       # waits 0.05s, gives up, runs alone
    assert acted == [("and a coke", True)]
    release.set()
    first.join(timeout=3)
    assert acted == [("and a coke", True), ("had a burrito", False)]


# ── the gate itself ──────────────────────────────────────────────────────────

def test_a_turn_without_no_wait_is_committed_from_the_start(clock):
    t = message_buffer.Turn([], first_arrived=clock.monotonic(), last_arrived=clock.monotonic())
    assert t.committed is True and t.commit(60.0) is True


def test_the_gate_holds_until_the_floor_has_passed_since_the_newest_text(clock):
    t = message_buffer.Turn([], first_arrived=clock.monotonic(), last_arrived=clock.monotonic(), speculative=True)
    clock.advance(5.8)                                    # the model took 5.8s; the floor is 6
    t0 = time.time()
    assert t.commit(6.0) is True
    assert 0.15 <= time.time() - t0 < 1.0


def test_the_gate_does_not_hold_once_the_floor_is_already_behind(clock):
    t = message_buffer.Turn([], first_arrived=clock.monotonic(), last_arrived=clock.monotonic(), speculative=True)
    clock.advance(9.0)
    t0 = time.time()
    assert t.commit(6.0) is True
    assert time.time() - t0 < 0.1


def test_a_text_during_the_hold_wakes_the_gate_and_stops_the_turn(clock, no_wait):
    cb_result: list = []

    def cb(user_id, body, message_type, image_url, images=None, continuation=False, buffer_turn=None):
        cb_result.append(buffer_turn.commit(30.0))        # would hold 30s

    _text("thinking about", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(lambda: PHONE in message_buffer._turns)
    time.sleep(0.05)
    _text("switching to ppl", cb, clock)
    first.join(timeout=3)
    assert cb_result == [False]


# ── 5. photos ────────────────────────────────────────────────────────────────

def test_a_photo_without_words_is_not_held_before_the_model_starts(db, client, clock, no_wait, monkeypatch):
    import app
    user = make_user(db)
    seen = {}
    real = message_buffer.buffer_message

    def spy(**kw):
        seen.update(kw)
        return real(**kw)
    monkeypatch.setattr(app, "buffer_message", spy)
    monkeypatch.setattr(config, "PHOTO_BUFFER_S", (45, 45))
    with app.app.test_request_context():
        app._process_inbound(db, user, user.phone, "", "SMnw0100", None, IMG, image_list=[IMG],
                             arrived_at=clock.monotonic())
    assert seen["delay_override"] == (0, 0)
    assert seen["speculative"] is True


def test_a_photo_without_words_keeps_its_hold_when_off(db, client, clock, monkeypatch):
    import app
    monkeypatch.setattr(config, "NO_WAIT_REPLY_ENABLED", False)
    monkeypatch.setattr(config, "PHOTO_BUFFER_S", (45, 45))
    user = make_user(db)
    seen = {}
    real = message_buffer.buffer_message

    def spy(**kw):
        seen.update(kw)
        return real(**kw)
    monkeypatch.setattr(app, "buffer_message", spy)
    with app.app.test_request_context():
        app._process_inbound(db, user, user.phone, "", "SMnw0101", None, IMG, image_list=[IMG],
                             arrived_at=clock.monotonic())
    assert seen["delay_override"] == (45, 45)
    assert seen["speculative"] is False


def test_the_turn_waits_for_a_caption_at_its_gate_after_a_bare_photo(monkeypatch):
    monkeypatch.setattr(config, "NO_WAIT_ACT_FLOOR_S", 6.0)
    monkeypatch.setattr(config, "NO_WAIT_UNFINISHED_FLOOR_S", 10.0)
    monkeypatch.setattr(config, "NO_WAIT_PHOTO_FLOOR_S", 12.0)
    assert inbound_band.act_floor("", bare_photo_last=True) == 12.0
    assert inbound_band.act_floor("dinner", bare_photo_last=True) == 12.0     # text, THEN a bare photo
    assert inbound_band.act_floor("dinner") == 6.0                            # the photo came with its words
    monkeypatch.setattr(config, "NO_WAIT_PHOTO_FLOOR_S", 3.0)
    assert inbound_band.act_floor("", bare_photo_last=True) == 6.0            # never under the ordinary floor


def test_the_gate_handed_to_the_loop_uses_the_photo_floor_for_a_bare_photo(db, no_wait, monkeypatch):
    import app
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(config, "NO_WAIT_ACT_FLOOR_S", 6.0)
    monkeypatch.setattr(config, "NO_WAIT_PHOTO_FLOOR_S", 12.0)
    user = make_user(db)
    floors: list = []

    class FakeTurn:
        _newer, gate = threading.Event(), message_buffer.Turn.gate

        def __init__(self, messages):
            self.messages = messages

        def commit(self, floor_s=0.0):
            floors.append(floor_s)
            return True

    def fake_loop(user, body, message_type, commit_gate=None, **kw):
        commit_gate()
        return "ok"
    monkeypatch.setattr(app, "run_agent_loop", fake_loop)
    app.process_buffered_message(user.id, "", "freeform", image_url=IMG, images=[IMG],
                                 buffer_turn=FakeTurn([{"body": "", "images": [IMG]}]))
    app.process_buffered_message(user.id, "dinner", "freeform", image_url=IMG, images=[IMG],
                                 buffer_turn=FakeTurn([{"body": "dinner", "images": [IMG]}]))
    assert floors == [12.0, 6.0]


def test_a_photo_landing_on_a_turn_that_has_not_acted_joins_it_with_no_hold(clock, no_wait):
    """No photo band (45–60s): only the short photo start delay, so its caption can join first."""
    cb = ModelTurn()
    _text("dinner", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(cb.in_model.is_set)
    message_buffer.buffer_message(PHONE, "", 1, "freeform", image_url=IMG, images=[IMG], process_callback=cb,
                                  delay_override=(0, 0), arrived_at=clock.monotonic(), speculative=True)
    assert _timer().interval == pytest.approx(3.0, abs=0.01)
    assert len(message_buffer._buffers[PHONE]["messages"]) == 2
    cb.release.set()
    first.join(timeout=3)
    assert cb.acted == []


# ── a photo with no words starts a little later, so its caption joins first (2026-12-30) ──
# 13 of 59 thrown-away first calls in a week were a bare photo whose caption landed after the model had
# started, 11 of them within 3s; the photo cannot act before its floor anyway (config.NO_WAIT_PHOTO_START_DELAY_S).

def test_the_photo_start_delay_and_floor_defaults():
    import os
    if not any(os.getenv(k) for k in ("NO_WAIT_START_DELAY_S", "NO_WAIT_PHOTO_START_DELAY_S", "NO_WAIT_PHOTO_FLOOR_S")):
        assert config.NO_WAIT_START_DELAY_S == 0.5
        assert config.NO_WAIT_PHOTO_START_DELAY_S == 3.0
        assert config.NO_WAIT_PHOTO_FLOOR_S == 10.0


def test_a_bare_photo_waits_the_photo_start_delay_a_plain_text_does_not(clock, no_wait):
    _text("", lambda *a, **k: None, clock, image_url=IMG, images=[IMG])
    assert _timer().interval == pytest.approx(3.0, abs=0.01)
    message_buffer._buffers.clear()
    _text("whats my workout", lambda *a, **k: None, clock)
    assert _timer().interval == pytest.approx(0.5, abs=0.01)
    message_buffer._buffers.clear()
    _text("dinner", lambda *a, **k: None, clock, image_url=IMG, images=[IMG])     # the photo came with words
    assert _timer().interval == pytest.approx(0.5, abs=0.01)
    message_buffer._buffers.clear()
    _text("[file attached: plan.pdf]", lambda *a, **k: None, clock,
          documents=[{"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "x"}}])
    assert _timer().interval == pytest.approx(3.0, abs=0.01)                      # a file with no words, the same


def test_a_bare_photo_then_its_caption_2s_later_starts_one_turn_with_both(clock, no_wait, caplog):
    cb = ModelTurn()
    cb.release.set()
    with caplog.at_level(logging.INFO):
        _text("", cb, clock, image_url=IMG, images=[IMG])
        photo_timer = _timer()
        assert photo_timer.interval == pytest.approx(3.0, abs=0.01)
        clock.advance(2.0)
        _text("chicken bowl for lunch", cb, clock)                 # before the photo's turn has started
        assert cb.started == [] and PHONE not in message_buffer._turns
        assert len(message_buffer._buffers[PHONE]["messages"]) == 2
        caption_timer = _timer()
        assert caption_timer.interval == pytest.approx(0.5, abs=0.01)   # the caption's own start delay
        photo_timer.fire()                                         # a stale timer that fired anyway: steps aside
        assert cb.started == []
        caption_timer.fire()
    assert cb.started == [("chicken bowl for lunch", False)]
    assert cb.acted == ["chicken bowl for lunch"]
    assert not any(r.getMessage().startswith("BUFFER_MERGE") for r in caplog.records), "nothing was thrown away"


def test_a_bare_photo_and_caption_end_to_end_make_one_model_call(db, client, clock, anthropic_stub, no_wait,
                                                                 caplog, monkeypatch):
    """Through the real inbound path and coach loop: one first call, no throwaway, no superseded cost row."""
    import app
    import receipts
    import agent_loop
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(config, "READ_IMAGE_ENABLED", True)
    monkeypatch.setattr(receipts, "classify_image", lambda image, user_id: "meal")
    tracked: list = []
    real_track = agent_loop.track
    monkeypatch.setattr(agent_loop, "track", lambda uid, site, *a, **k: tracked.append(site)
                        or real_track(uid, site, *a, **k))
    user = make_user(db)
    seen: list = []

    def model(kw):
        if not _is_coach_call(kw):
            return None
        seen.append(json.dumps(kw["messages"], default=str))
        return "nice bowl, logged"
    anthropic_stub.reply_with(model)
    with caplog.at_level(logging.INFO), app.app.test_request_context():
        app._process_inbound(db, user, user.phone, "", "SMnwp001", None, IMG, image_list=[IMG],
                             arrived_at=clock.monotonic())
        assert _timer(user.phone).interval == pytest.approx(3.0, abs=0.01)
        clock.advance(2.0)
        app._process_inbound(db, user, user.phone, "chicken bowl for lunch", "SMnwp002", None, None,
                             arrived_at=clock.monotonic())
        PENDING_TIMERS.pop(user.phone).fire()
    assert len(seen) == 1, "one first call, with the photo and its caption"
    assert '"type": "image"' in seen[0] and "chicken bowl for lunch" in seen[0]
    assert not any(r.getMessage().startswith(("TURN_SUPERSEDED", "BUFFER_MERGE")) for r in caplog.records)
    assert "agent_loop.superseded" not in tracked


def test_the_gate_uses_the_photo_floor_default_for_a_bare_photo(monkeypatch):
    monkeypatch.setattr(config, "NO_WAIT_ACT_FLOOR_S", 6.0)
    monkeypatch.setattr(config, "NO_WAIT_PHOTO_FLOOR_S", 10.0)
    assert inbound_band.act_floor("", bare_photo_last=True) == 10.0
    assert inbound_band.is_bare_media({"body": "", "images": [IMG]}) is True
    assert inbound_band.is_bare_media({"body": "dinner", "images": [IMG]}) is False
    assert inbound_band.is_bare_media({"body": "dinner"}) is False
    # A poll tap still has no floor, and the photo start delay never applies to it.
    tap = '[picked "Not yet" on the poll "Eaten anything since breakfast?"]'
    assert inbound_band.act_floor(tap) == 0.0
    assert inbound_band.start_delay({"body": tap}) == config.NO_WAIT_START_DELAY_S


# ── which texts are plainly unfinished ───────────────────────────────────────

@pytest.mark.parametrize("text", [
    "did legs and", "chicken, rice,", "hmm...", "wait", "wait one more thing", "ok so",
    "i was going to the", "dinner\nand",
])
def test_unfinished_texts(text):
    assert inbound_band.looks_unfinished(text) is True


@pytest.mark.parametrize("text", [
    "log it", "i did that", "count me in", "whats my workout today?", "the other one", "so tired",
    "190 x4", "", "yeah",
])
def test_texts_that_are_not_held_longer(text):
    assert inbound_band.looks_unfinished(text) is False


def test_the_floor_is_longer_for_an_unfinished_text_and_zero_for_a_poll_tap(monkeypatch):
    monkeypatch.setattr(config, "NO_WAIT_ACT_FLOOR_S", 6.0)
    monkeypatch.setattr(config, "NO_WAIT_UNFINISHED_FLOOR_S", 10.0)
    assert inbound_band.act_floor("whats my workout") == 6.0
    assert inbound_band.act_floor("did legs and") == 10.0
    assert inbound_band.act_floor('[picked "Not yet" on the poll "Eaten anything since breakfast?"]') == 0.0


# ── marks made while building context wait for the gate ──────────────────────

def test_a_mark_runs_at_once_outside_a_gated_turn():
    ran: list = []
    turn_gate.defer(lambda: ran.append(1))
    assert ran == [1]


def test_a_mark_waits_for_the_gate_and_is_dropped_when_the_turn_is_thrown_away():
    ran: list = []
    turn_gate.begin()
    try:
        turn_gate.defer(lambda: ran.append("kept"))
        assert ran == []
        turn_gate.pass_()                                 # no gate given: passes
        assert ran == ["kept"]
        turn_gate.defer(lambda: ran.append("after"))      # past the gate: at once
        assert ran == ["kept", "after"]
    finally:
        turn_gate.end()

    turn_gate.begin(lambda: False)
    try:
        turn_gate.defer(lambda: ran.append("lost"))
        with pytest.raises(turn_gate.TurnSuperseded):
            turn_gate.pass_()
        turn_gate.pass_()                                 # asked once; after that a no-op
    finally:
        turn_gate.end()
    assert ran == ["kept", "after"]
    assert turn_gate.is_open() is False


# ── the coach loop ───────────────────────────────────────────────────────────

def _is_coach_call(kwargs) -> bool:
    return bool(kwargs.get("tools")) and kwargs.get("model") == config.AGENT_LOOP_MODEL


def test_the_loop_asks_the_gate_after_its_first_call_and_before_any_tool(db, anthropic_stub, monkeypatch):
    import agent_loop
    import agent_tools
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    user = make_user(db)
    dispatched: list = []
    monkeypatch.setattr(agent_tools, "dispatch_tool",
                        lambda name, tool_input, user_id, **kw: dispatched.append(name) or "ok")
    order: list = []
    anthropic_stub.reply_with(lambda kw: (order.append("model") or ToolUse("remember", {"fact": "x"}))
                              if _is_coach_call(kw) else None)

    def gate():
        order.append("gate")
        return False

    with pytest.raises(turn_gate.TurnSuperseded):
        agent_loop.run_agent_loop(user, "had a burrito", "freeform", commit_gate=gate)
    assert order == ["model", "gate"]
    assert dispatched == [], "no tool may run on a turn that is thrown away"
    assert turn_gate.is_open() is False


def test_the_loop_runs_as_before_when_the_gate_says_yes(db, anthropic_stub, monkeypatch):
    import agent_loop
    import agent_tools
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    user = make_user(db)
    dispatched: list = []
    monkeypatch.setattr(agent_tools, "dispatch_tool",
                        lambda name, tool_input, user_id, **kw: dispatched.append(name) or "ok")
    replies = iter([ToolUse("remember", {"fact": "x"}), "got it"])
    anthropic_stub.reply_with(lambda kw: next(replies) if _is_coach_call(kw) else None)
    asked: list = []
    out = agent_loop.run_agent_loop(user, "had a burrito", "freeform",
                                    commit_gate=lambda: asked.append(1) or True)
    assert out == "got it"
    assert dispatched == ["remember"]
    assert asked == [1], "the gate is asked exactly once"


def test_a_photo_turn_reads_the_photo_first_and_asks_the_gate_after(db, anthropic_stub, monkeypatch):
    """The model's read of the photo runs during the wait for a caption, not after it."""
    import agent_loop
    import receipts
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(receipts, "classify_image", lambda image, user_id: "meal")
    user = make_user(db)
    order: list = []
    anthropic_stub.reply_with(lambda kw: (order.append("model") or "looks like salmon nigiri")
                              if _is_coach_call(kw) else None)

    def gate():
        order.append("gate")
        return False

    with pytest.raises(turn_gate.TurnSuperseded):
        agent_loop.run_agent_loop(user, "", "freeform", image_data=IMG, image_data_list=[IMG],
                                  commit_gate=gate)
    assert order == ["model", "gate"]


def test_a_grocery_receipt_is_not_stocked_on_a_turn_that_is_thrown_away(db, anthropic_stub, monkeypatch):
    """The receipt reader stocks a pantry in code, before any model call: it asks the gate first."""
    import agent_loop
    import receipts
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(config, "READ_IMAGE_ENABLED", True)
    monkeypatch.setattr(config, "RECEIPTS_ENABLED", True)
    monkeypatch.setattr(receipts, "classify_image", lambda image, user_id: "receipt")
    monkeypatch.setattr(receipts, "extract_receipt",
                        lambda image, user_id: {"kind": "grocery", "merchant": "Trader Joe's",
                                                "items": [{"name": "chicken thighs", "qty": 1}]})
    stocked: list = []
    monkeypatch.setattr(receipts, "_ingest_by_kind", lambda user_id, data, kind: stocked.append(kind) or "stocked")
    monkeypatch.setattr(receipts, "_set_pending", lambda user_id, data: stocked.append("pending"))
    user = make_user(db)
    for to_coach in (True, False):
        monkeypatch.setattr(config, "RECEIPT_TO_COACH_ENABLED", to_coach)
        with pytest.raises(turn_gate.TurnSuperseded):
            agent_loop.run_agent_loop(user, "", "freeform", image_data=IMG, image_data_list=[IMG],
                                      commit_gate=lambda: False)
    assert stocked == []
    out = agent_loop.run_agent_loop(user, "", "freeform", image_data=IMG, image_data_list=[IMG],
                                    commit_gate=lambda: True)
    assert out == "stocked" and stocked == ["grocery"]


def test_no_tool_runs_before_the_gate_whoever_calls_it():
    """The backstop: the dispatcher itself asks the gate."""
    import agent_tools
    turn_gate.begin(lambda: False)
    try:
        with pytest.raises(turn_gate.TurnSuperseded):
            agent_tools.dispatch_tool("remember", {"fact": "x"}, 1)
    finally:
        turn_gate.end()


# ── someone still in setup (intake in the loop) ──────────────────────────────

MID = dict(onboarding_step=2, preferred_channel="imessage", user_timezone="America/Los_Angeles", name="Maddy",
           age=21, gender="female", goal="muscle_building", experience="advanced", equipment="full_gym",
           occupation="student at uc berkeley", activity_level=None, avg_steps=None, cooking_situation=None,
           injuries=None, wake_time=None, sleep_time=None, workout_days="3", workout_time="18:00",
           current_split="none", height_ft=None, height_in=None, weight_lbs=None, diet=None,
           existing_tools=None, reported_intake=None)


@pytest.fixture
def setup_in_loop(monkeypatch):
    for flag, value in (("INTAKE_IN_LOOP_ENABLED", True), ("INTAKE_IN_LOOP_USER_IDS", frozenset()),
                        ("SINGLE_AGENT_LOOP_ENABLED", True), ("ONBOARDING_MEALS_ENABLED", True),
                        ("ONBOARDING_REENGAGE_FOOD_FIRST_ENABLED", False),
                        ("ONBOARDING_CONTINUATION_FOLD_ENABLED", True), ("ONBOARDING_RUNDOWN_ENABLED", False),
                        ("CARD_SETUP_ENABLED", False), ("WATER_OFFER_ENABLED", False),
                        ("PROGRAM_BRIEF_ENABLED", False), ("SETUP_SEQUENCE_ENABLED", False),
                        ("PHOTON_PROVISIONING_ENABLED", False), ("REMINDERS_ENABLED", True)):
        monkeypatch.setattr(config, flag, value)


def _is_setup_loop(kw) -> bool:
    sysb = kw.get("system") or ""
    text = "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in sysb) \
        if isinstance(sysb, list) else str(sysb)
    return "SETUP IN PROGRESS" in text


def test_a_setup_turn_thrown_away_sends_nothing_and_never_falls_to_the_old_intake_agent(
        db, sms_capture, anthropic_stub, no_wait, setup_in_loop, monkeypatch, caplog):
    import app as appmod
    u = make_user(db, **MID)
    old_agent = {"n": 0}
    monkeypatch.setattr(appmod, "handle_onboarding_reply",
                        lambda *a, **k: old_agent.__setitem__("n", old_agent["n"] + 1))
    anthropic_stub.reply_with(lambda kw: "u cooking most nights or is it dining hall" if _is_setup_loop(kw) else "{}")

    class Superseded:
        messages = [{"body": "hit legs on tuesday"}]
        _newer, gate = threading.Event(), message_buffer.Turn.gate

        def commit(self, floor_s=0.0):
            return False

    with caplog.at_level(logging.INFO):
        appmod.process_buffered_message(u.id, "hit legs on tuesday", "freeform", buffer_turn=Superseded())
    assert [b for _p, b in sms_capture] == []
    assert old_agent["n"] == 0
    assert sum(r.getMessage().startswith("TURN_SUPERSEDED") for r in caplog.records) == 1


def test_a_setup_turn_is_answered_when_the_gate_says_yes(db, sms_capture, anthropic_stub, no_wait,
                                                         setup_in_loop, monkeypatch):
    import app as appmod
    u = make_user(db, **MID)
    anthropic_stub.reply_with(lambda kw: "u cooking most nights or is it dining hall" if _is_setup_loop(kw) else "{}")
    asked: list = []

    class Goes:
        messages = [{"body": "hit legs on tuesday"}]
        _newer, gate = threading.Event(), message_buffer.Turn.gate

        def commit(self, floor_s=0.0):
            asked.append(floor_s)
            return True

    appmod.process_buffered_message(u.id, "hit legs on tuesday", "freeform", buffer_turn=Goes())
    assert [b for _p, b in sms_capture] == ["u cooking most nights or is it dining hall"]
    assert asked == [0.0], "the gate is asked exactly once"


def test_the_sleep_guess_note_survives_a_thrown_away_setup_turn(db, anthropic_stub, no_wait, setup_in_loop,
                                                                monkeypatch):
    """The first read of a vague sleep answer pins a guess and tells the reply to say so. The
    turn that replaces a thrown-away one does not pin again — the note is carried to it."""
    import intake
    import onboarding_agent as oa
    u = make_user(db, **MID)
    notes = iter(["That sleep time is my guess."])

    real_absorb = oa.absorb_turn

    def absorb(user, body, **kw):
        a = real_absorb(user, body, **kw)
        a.assumption_note = next(notes, None)             # only the FIRST read produces it
        return a
    monkeypatch.setattr(oa, "absorb_turn", absorb)
    anthropic_stub.reply_with(lambda kw: "bet" if _is_setup_loop(kw) else "{}")
    seen: list = []
    real_begin = intake.begin_turn
    monkeypatch.setattr(intake, "begin_turn",
                        lambda uid, state: seen.append(state.get("assumption_note")) or real_begin(uid, state))
    with pytest.raises(turn_gate.TurnSuperseded):
        intake.handle_turn(u, "i sleep late", "freeform", commit_gate=lambda: False)
    assert intake.handle_turn(u, "i sleep late\nand wake up late", "freeform", commit_gate=lambda: True) is True
    assert seen == ["That sleep time is my guess.", "That sleep time is my guess."]
    assert u.id not in intake._CARRIED_NOTE


# ── end to end ───────────────────────────────────────────────────────────────

def test_one_text_is_answered_without_a_wait(db, driver, anthropic_stub, no_wait, caplog, monkeypatch):
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    user = make_user(db)
    anthropic_stub.push("bet, legs it is")
    with caplog.at_level(logging.INFO):
        out = driver.send(user, "whats my workout today?")
    assert out == ["bet, legs it is"]
    timing = [r.getMessage() for r in caplog.records if r.getMessage().startswith("AGENT_LOOP_TIMING")]
    assert len(timing) == 1 and "gate_ms=" in timing[0], timing
    assert not any(r.getMessage().startswith("TURN_SUPERSEDED") for r in caplog.records)


def test_a_second_text_during_the_first_call_gets_one_reply_to_both(db, driver, client, anthropic_stub,
                                                                   no_wait, caplog, monkeypatch):
    import agent_tools
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    user = make_user(db)
    dispatched: list = []
    real_dispatch = agent_tools.dispatch_tool
    monkeypatch.setattr(agent_tools, "dispatch_tool",
                        lambda name, tool_input, user_id, **kw: dispatched.append(name)
                        or real_dispatch(name, tool_input, user_id, **kw))
    seen: list = []

    def model(kw):
        if not _is_coach_call(kw):
            return None
        content = kw["messages"][0]["content"]
        text = content if isinstance(content, str) else " ".join(
            b.get("text", "") for b in content if isinstance(b, dict))
        seen.append(text)
        if len(seen) == 1:
            # Their second text lands while the first call is still out.
            client.post("/webhook", data={"From": user.phone, "Body": "and a large coke",
                                          "NumMedia": "0", "MessageSid": "SMnw0200"})
            return ToolUse("remember", {"fact": "ate a burrito"})
        return "burrito and a coke, noted"

    anthropic_stub.reply_with(model)
    with caplog.at_level(logging.INFO):
        first = driver.send(user, "had a chicken burrito")
        assert first == [], "the first attempt must send nothing"
        assert dispatched == [], "and must not have run its tool"
        before = len(driver.replies())
        driver.flush(user.phone)                          # the turn that replaced it
        after = [body for (_p, body) in driver.replies()[before:]]
    assert after == ["burrito and a coke, noted"]
    assert len(seen) == 2
    assert "had a chicken burrito" in seen[1] and "and a large coke" in seen[1]
    assert sum(r.getMessage().startswith("TURN_SUPERSEDED") for r in caplog.records) == 1


# ── a newer text stops the first model call's wait (founder 2026-12-22: a "!!" cost 15s) ───

class _Gate:
    def __init__(self, answer: bool):
        self.answer, self.asked, self.newer = answer, 0, threading.Event()

    def __call__(self):
        self.asked += 1
        return self.answer


def test_a_newer_text_stops_the_turn_without_waiting_for_its_model_call():
    gate, release, abandoned = _Gate(False), threading.Event(), []
    turn_gate.begin(gate)
    try:
        threading.Timer(0.1, gate.newer.set).start()
        t0 = time.time()
        with pytest.raises(turn_gate.TurnSuperseded):
            turn_gate.call_watching(lambda: release.wait(3) and "late reply", on_abandoned=abandoned.append)
        assert time.time() - t0 < 1.0, "the turn waited for the call it was throwing away"
        assert gate.asked == 1
    finally:
        turn_gate.end()
    release.set()
    _wait_for(lambda: abandoned == ["late reply"])           # its cost is still counted


def test_when_the_gate_says_go_after_all_the_call_is_kept():
    gate, release = _Gate(True), threading.Event()
    turn_gate.begin(gate)
    try:
        threading.Timer(0.05, gate.newer.set).start()
        threading.Timer(0.3, release.set).start()
        assert turn_gate.call_watching(lambda: release.wait(3) and "reply") == "reply"
        assert gate.asked == 1
    finally:
        turn_gate.end()


def test_the_call_is_made_directly_outside_a_gated_turn_or_when_switched_off(monkeypatch):
    seen = []
    assert turn_gate.call_watching(lambda: seen.append(threading.current_thread()) or "a") == "a"
    turn_gate.begin(lambda: True)                            # a gate with no newer-text signal
    try:
        assert turn_gate.call_watching(lambda: seen.append(threading.current_thread()) or "b") == "b"
    finally:
        turn_gate.end()
    monkeypatch.setattr(config, "SUPERSEDE_STOPS_FIRST_CALL_ENABLED", False)
    gate = _Gate(False)
    turn_gate.begin(gate)
    try:
        gate.newer.set()
        assert turn_gate.call_watching(lambda: seen.append(threading.current_thread()) or "c") == "c"
        assert gate.asked == 0
    finally:
        turn_gate.end()
    assert seen == [threading.current_thread()] * 3


def test_an_error_from_the_call_reaches_the_turn():
    gate = _Gate(True)
    turn_gate.begin(gate)
    try:
        with pytest.raises(RuntimeError, match="api down"):
            turn_gate.call_watching(lambda: (_ for _ in ()).throw(RuntimeError("api down")))
    finally:
        turn_gate.end()


class WatchingTurn:
    """Like the coach loop: its first model call watches for a newer text (call_watching); the first attempt's call
    hangs until the test lets it go, later attempts answer at once."""

    def __init__(self):
        self.started, self.acted = [], []
        self.release, self.in_model = threading.Event(), threading.Event()

    def __call__(self, user_id, body, message_type, image_url, images=None, continuation=False, buffer_turn=None):
        self.started.append(body)
        first = len(self.started) == 1
        turn_gate.begin(buffer_turn.gate(0.0) if buffer_turn is not None else None)
        try:
            def call():
                if first:
                    self.in_model.set()
                    self.release.wait(5)
                return "resp"
            turn_gate.call_watching(call)
            turn_gate.pass_()
            self.acted.append(body)
        except turn_gate.TurnSuperseded:
            pass
        finally:
            turn_gate.end()


def test_the_restart_with_both_texts_starts_while_the_first_call_is_still_out(clock, no_wait):
    cb = WatchingTurn()
    _text("just hit 225 on bench for the first time", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(cb.in_model.is_set)                            # the first attempt's model call is out
    _text("!!", cb, clock)
    second = threading.Thread(target=_timer().fire, daemon=True)
    second.start()
    _wait_for(lambda: cb.acted == ["just hit 225 on bench for the first time\n!!"])   # without releasing the first
    assert not cb.release.is_set()
    cb.release.set()
    first.join(timeout=3)
    second.join(timeout=3)
    assert cb.acted == ["just hit 225 on bench for the first time\n!!"], "the first attempt must not act"
    assert PHONE not in message_buffer._buffers and PHONE not in message_buffer._turns
