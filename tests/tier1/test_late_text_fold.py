"""
A text that lands after the coach has started acting is folded into the reply (founder, 2026-12-17:
"if a write already happened, hold the reply and fold the new text in").

No-wait replies (2026-12-13) already cover a text that lands BEFORE the turn acts: the work is thrown
away and one turn runs with both. What was left is a text that lands AFTER, while a tool runs or the
reply is being written. Measured 12-13 to 12-17 over 306 reply turns: 26 follow-ups came before the turn
acted (handled), 18 came after. For those 18 the first reply went out unchanged and the second text got
a turn of its own: 12 times that meant two replies, 6 times the second was left with a tapback.

With LATE_TEXT_FOLD_ENABLED, when the coach has a reply ready it first asks whether another text has
arrived. If one has, the reply it drafted is not sent: the new text goes to the model in the same turn,
next to what was already done (logs stay logged), and ONE reply covers both. The text is taken out of
the buffer, so it does not get a second turn.

Kept as it was: a photo, a poll tap, or anything that is not a plain text still gets its own turn; a
turn is folded into at most LATE_TEXT_FOLD_MAX times; off (the default), nothing changes.
"""
from __future__ import annotations

import threading
import time

import pytest

import config
import message_buffer
from tests._fake_anthropic import ToolUse
from tests._sync import PENDING_TIMERS
from tests.factories import make_user

PHONE = "+15550107777"
IMG = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "x"}}


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.t = start

    def monotonic(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(message_buffer, "_monotonic", c.monotonic)
    return c


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    def _clear():
        for d in (message_buffer._buffers, message_buffer._in_flight, message_buffer._turns,
                  message_buffer._last_flush):
            d.clear()
        message_buffer._waiting_on_prior.clear()
    _clear()
    monkeypatch.setattr(config, "NO_WAIT_REPLY_ENABLED", True)
    monkeypatch.setattr(config, "NO_WAIT_USER_IDS", frozenset())
    monkeypatch.setattr(config, "BUFFER_INFLIGHT_WAIT_S", 5)
    monkeypatch.setattr(config, "LATE_TEXT_FOLD_ENABLED", True)
    monkeypatch.setattr(config, "LATE_TEXT_FOLD_USER_IDS", frozenset())
    monkeypatch.setattr(config, "LATE_TEXT_FOLD_MAX", 2)
    yield
    _clear()


def _timer(phone=PHONE):
    t = PENDING_TIMERS.get(phone)
    assert t is not None, "no buffer timer armed"
    return t


def _text(body, cb, clock, **kw):
    message_buffer.buffer_message(PHONE, body, 1, kw.pop("message_type", "freeform"), process_callback=cb,
                                  delay_override=(0, 0), arrived_at=clock.monotonic(), speculative=True, **kw)


def _wait_for(cond, timeout=3.0):
    deadline = time.time() + timeout
    while not cond() and time.time() < deadline:
        time.sleep(0.01)
    assert cond(), "condition never became true"


class ActingTurn:
    """A callback that behaves like a reply turn that has ACTED (passed its gate, ran a tool) and, when its
    reply is ready, asks the buffer for anything that arrived meanwhile."""

    def __init__(self):
        self.started: list = []
        self.late: list = []
        self.acted = threading.Event()
        self.reply_ready = threading.Event()

    def __call__(self, user_id, body, message_type, image_url, images=None, continuation=False, buffer_turn=None):
        self.started.append((body, continuation))
        if len(self.started) > 1:
            return
        assert buffer_turn.commit(0.0)
        self.acted.set()
        self.reply_ready.wait(3)
        self.late = message_buffer.take_late_texts(buffer_turn)


def _in_flight_turn(cb, clock):
    _text("had a burrito", cb, clock)
    first = threading.Thread(target=_timer().fire, daemon=True)
    first.start()
    _wait_for(cb.acted.is_set)
    return first


# ── the buffer hands a late text to the turn that is still being answered ─────

def test_a_text_that_lands_after_the_turn_acted_is_taken_by_that_turn(clock):
    cb = ActingTurn()
    first = _in_flight_turn(cb, clock)
    _text("and a coke", cb, clock)                          # the turn has already logged the burrito
    assert message_buffer._buffers[PHONE]["continuation"] is True
    second = threading.Thread(target=_timer().fire, daemon=True)
    second.start()
    _wait_for(lambda: PHONE in message_buffer._waiting_on_prior)
    cb.reply_ready.set()
    first.join(timeout=3)
    second.join(timeout=3)
    assert [m["body"] for m in cb.late] == ["and a coke"]
    assert cb.started == [("had a burrito", False)], "the second text does not get a turn of its own"
    assert PHONE not in message_buffer._buffers and PHONE not in message_buffer._turns


def test_two_late_texts_are_taken_together(clock):
    cb = ActingTurn()
    first = _in_flight_turn(cb, clock)
    _text("and a coke", cb, clock)
    _text("large", cb, clock)
    cb.reply_ready.set()
    first.join(timeout=3)
    assert [m["body"] for m in cb.late] == ["and a coke", "large"]


def test_nothing_arrived_nothing_taken(clock):
    cb = ActingTurn()
    first = _in_flight_turn(cb, clock)
    cb.reply_ready.set()
    first.join(timeout=3)
    assert cb.late == [] and cb.started == [("had a burrito", False)]


@pytest.mark.parametrize("kw", [{"images": [IMG]}, {"message_type": "poll_vote"}])
def test_a_late_photo_or_poll_tap_keeps_its_own_turn(clock, kw):
    cb = ActingTurn()
    first = _in_flight_turn(cb, clock)
    _text("this too", cb, clock, **kw)
    second = threading.Thread(target=_timer().fire, daemon=True)
    second.start()
    cb.reply_ready.set()
    first.join(timeout=3)
    second.join(timeout=3)
    assert cb.late == []
    assert len(cb.started) == 2 and cb.started[1][0] == "this too", "it runs as its own turn, as before"


def test_only_the_turn_being_answered_can_take_them(clock):
    cb = ActingTurn()
    first = _in_flight_turn(cb, clock)
    _text("and a coke", cb, clock)
    stranger = message_buffer.Turn([{"body": "x"}], first_arrived=0.0, last_arrived=0.0)
    assert message_buffer.take_late_texts(stranger) == []
    assert PHONE in message_buffer._buffers
    cb.reply_ready.set()
    first.join(timeout=3)


# ── the coach's loop: the draft is not sent, one reply covers both ───────────

def _loop(user, anthropic_stub, answers, late):
    calls = []

    def reply(kw):
        if kw.get("max_tokens") == 0:
            return None
        calls.append([dict(m) for m in kw["messages"]])
        return answers[len(calls) - 1]
    anthropic_stub.reply_with(reply)
    from agent_loop import run_agent_loop
    feed = iter(late or [])
    out = run_agent_loop(user, "had a burrito", "freeform",
                         late_texts=(lambda: next(feed, [])) if late is not None else None)
    return out, calls


def _flat(content) -> str:
    if isinstance(content, str):
        return content
    return " ".join(str(b.get("text", "") if isinstance(b, dict) else getattr(b, "text", "")) for b in content)


def test_the_drafted_reply_is_not_sent_and_one_reply_covers_both(db, anthropic_stub, monkeypatch):
    from agent_tools import peek_turn_state
    monkeypatch.setattr(config, "REFERRALS_ENABLED", True)
    user = make_user(db, onboarding_step=3)
    out, calls = _loop(user, anthropic_stub,
                       [ToolUse("get_referral_code", {}, id="tu1"), "logged the burrito", "logged the burrito and the coke"],
                       late=[[{"body": "and a coke", "message_type": "freeform"}]])
    assert out == "logged the burrito and the coke"
    assert len(calls) == 3, "one more model call, not a second turn"
    third = calls[2]
    assert third[-2]["role"] == "assistant" and "logged the burrito" in _flat(third[-2]["content"]), "it sees its own draft"
    assert third[-1]["role"] == "user" and "and a coke" in _flat(third[-1]["content"])
    assert "did not go out" in _flat(third[-1]["content"]), "and is told, as a fact, that the draft was not sent"
    assert any(isinstance(m["content"], list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
               for m in third), "what the turn already did is still in front of it"
    assert peek_turn_state(user.id).get("folded_texts") == ["and a coke"]


def test_no_late_text_no_extra_call(db, anthropic_stub):
    user = make_user(db, onboarding_step=3)
    out, calls = _loop(user, anthropic_stub, ["nice"], late=[[]])
    assert out == "nice" and len(calls) == 1


def test_without_the_hook_the_loop_is_as_it_was(db, anthropic_stub):
    user = make_user(db, onboarding_step=3)
    out, calls = _loop(user, anthropic_stub, ["nice"], late=None)
    assert out == "nice" and len(calls) == 1


def test_someone_who_keeps_texting_still_gets_a_reply(db, anthropic_stub):
    """At most LATE_TEXT_FOLD_MAX folds; after that the reply goes and the next text is a turn of its own."""
    user = make_user(db, onboarding_step=3)
    asked = []
    one_more = [{"body": "and another thing", "message_type": "freeform"}]

    def late():
        asked.append(1)
        return one_more
    calls = []
    anthropic_stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0 else (calls.append(1) or f"reply {len(calls)}"))
    from agent_loop import run_agent_loop
    out = run_agent_loop(user, "hey", "freeform", late_texts=late)
    assert out == "reply 3" and len(calls) == 3 and len(asked) == 2


# ── the switch, and who it applies to ────────────────────────────────────────

def _run_turn(db, monkeypatch, sms_capture, *, folded=None):
    import app
    import agent_tools
    user = make_user(db, onboarding_step=3)
    seen = {}

    def fake_loop(u, body, message_type, **kw):
        seen["late_texts"] = kw.get("late_texts")
        agent_tools.begin_turn(u.id)
        if folded:
            agent_tools.peek_turn_state(u.id)["folded_texts"] = list(folded)
        return "ok"
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(app, "run_agent_loop", fake_loop)
    monkeypatch.setattr(app, "extract_and_store_memory", lambda uid, body, reply: seen.__setitem__("memory_body", body))
    turn = message_buffer.Turn([{"body": "had a burrito"}], first_arrived=0.0, last_arrived=0.0, speculative=True)
    return user, seen, (lambda: app.process_buffered_message(user.id, "had a burrito", "freeform", buffer_turn=turn))


def test_off_by_default_the_turn_is_not_given_the_hook(db, monkeypatch, sms_capture):
    assert config.LATE_TEXT_FOLD_ENABLED is True          # the fixture; the shipped default is checked below
    monkeypatch.setattr(config, "LATE_TEXT_FOLD_ENABLED", False)
    _user, seen, run = _run_turn(db, monkeypatch, sms_capture)
    run()
    assert seen["late_texts"] is None


def test_on_the_turn_is_given_the_hook(db, monkeypatch, sms_capture):
    _user, seen, run = _run_turn(db, monkeypatch, sms_capture)
    run()
    assert callable(seen["late_texts"])


def test_a_trial_list_limits_it_to_the_people_on_it(db, monkeypatch, sms_capture):
    user, seen, run = _run_turn(db, monkeypatch, sms_capture)
    monkeypatch.setattr(config, "LATE_TEXT_FOLD_USER_IDS", frozenset({user.id + 999}))
    run()
    assert seen["late_texts"] is None
    monkeypatch.setattr(config, "LATE_TEXT_FOLD_USER_IDS", frozenset({user.id}))
    run()
    assert callable(seen["late_texts"])


def test_what_was_folded_in_reaches_the_memory_pass_with_the_first_text(db, monkeypatch, sms_capture):
    _user, seen, run = _run_turn(db, monkeypatch, sms_capture, folded=["and a coke"])
    run()
    assert seen["memory_body"] == "had a burrito\nand a coke"


def test_it_is_on_for_everyone_and_the_old_trial_variable_no_longer_limits_it(monkeypatch):
    """2026-12-18: on by default. The server still carries LATE_TEXT_FOLD_USER_IDS=51 from the one-number
    trial; it must not keep everyone else out."""
    import importlib
    monkeypatch.delenv("LATE_TEXT_FOLD_ENABLED", raising=False)
    monkeypatch.setenv("LATE_TEXT_FOLD_USER_IDS", "51")
    fresh = importlib.reload(config)
    try:
        assert fresh.LATE_TEXT_FOLD_ENABLED is True and fresh.LATE_TEXT_FOLD_USER_IDS == frozenset()
        monkeypatch.setenv("LATE_TEXT_FOLD_ENABLED", "false")
        assert importlib.reload(config).LATE_TEXT_FOLD_ENABLED is False, "the kill switch still works"
    finally:
        monkeypatch.undo()
        importlib.reload(config)
