"""
Two caching changes that alter the bill and nothing the coach sees (cost read, 2026-12-16/17).

One week of token_usage: $205, 46% uncached input. Two places paid full price for text the model had
just read:

1a. A reply is ~3 model calls (292 replies, 832 calls). Each call re-sent the person's ~11k-token
    context, and everything the turn had added so far, at full price: nothing after the stable prefix
    carried a breakpoint. Replaying the week with one moving breakpoint on the turn's tail takes that
    line from $38 to $19. So: the request asks for automatic caching (top-level cache_control), which puts
    ONE 5-minute breakpoint on the last cacheable block and moves it each call. Nothing in the conversation
    is touched; never more than four breakpoints in a request; the stable 1-hour blocks keep theirs.

1b. Every check-in decision (916 a week) re-sent the heartbeat's fixed instructions, ~3k tokens, at full
    price: they were concatenated into the same uncached block as the person's context. Now they are
    their own 1-hour block right after the voice prompt, identical for everyone; what varies per person
    (the poll guidance, the context) follows it, in the same order as before.
"""
from __future__ import annotations

import pytest

import config
from tests._fake_anthropic import ToolUse
from tests.factories import make_user


def _marks(kw):
    """Every cache_control inside messages, at call time (there should be none: the breakpoint is automatic)."""
    out = []
    for i, m in enumerate(kw.get("messages") or []):
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, list):
            out += [(i, j) for j, b in enumerate(c) if isinstance(b, dict) and b.get("cache_control")]
    return out


def _system_marks(kw):
    s = kw.get("system")
    return [b["cache_control"] for b in s if isinstance(b, dict) and b.get("cache_control")] if isinstance(s, list) else []


def _run_reply(user, anthropic_stub, *, tool_rounds=1):
    """One reply that takes `tool_rounds` tool calls, then answers. → a snapshot per model call."""
    snaps, n = [], {"i": 0}

    def reply(kw):
        if kw.get("max_tokens") == 0:
            return None
        snaps.append({"auto": kw.get("cache_control"), "marks": _marks(kw), "n_messages": len(kw["messages"]),
                      "system_marks": _system_marks(kw), "first_content": kw["messages"][0]["content"]})
        n["i"] += 1
        return ToolUse("get_referral_code", {}, id=f"tu{n['i']}") if n["i"] <= tool_rounds else "hey"
    anthropic_stub.reply_with(reply)
    from agent_loop import run_agent_loop
    run_agent_loop(user, "whats my referral code", "freeform")
    return snaps


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    import agent_loop
    monkeypatch.setattr(agent_loop, "_tail_cache_refused", False)
    monkeypatch.setattr(config, "PROMPT_CACHING_ENABLED", True)
    monkeypatch.setattr(config, "TURN_TAIL_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "REFERRALS_ENABLED", True)


# ── 1a. one automatic breakpoint on the turn's tail ──────────────────────────

def test_every_call_of_a_reply_asks_for_the_automatic_tail_breakpoint(db, anthropic_stub):
    user = make_user(db, onboarding_step=3)
    snaps = _run_reply(user, anthropic_stub, tool_rounds=2)
    assert [s["n_messages"] for s in snaps] == [1, 3, 5]
    for s in snaps:
        assert s["auto"] == {"type": "ephemeral"}, "the 5-minute kind: it only has to outlive the reply"
        assert len(s["system_marks"]) + 1 <= 4, "the API takes at most four breakpoints, the automatic one included"
        assert s["marks"] == [], "nothing in the conversation is marked or rewritten"
        assert isinstance(s["first_content"], str), "their message goes out exactly as it did before"


def test_the_stable_prefix_keeps_its_own_one_hour_breakpoints(db, anthropic_stub, monkeypatch):
    monkeypatch.setattr(config, "PROMPT_CACHE_TTL", "1h")
    user = make_user(db, onboarding_step=3)
    (first, *_rest) = _run_reply(user, anthropic_stub)
    marks = first["system_marks"]
    if config.RESTART_REUSES_CONTEXT_ENABLED:
        # The person's context ends on a 5-minute breakpoint after them (test_restart_reuses_context_cache.py).
        assert marks[-1] == {"type": "ephemeral"}
        marks = marks[:-1]
    assert marks and all(m == {"type": "ephemeral", "ttl": "1h"} for m in marks)


def test_a_request_already_at_four_breakpoints_gets_no_fifth():
    import agent_loop
    block = lambda i: {"type": "text", "text": f"block {i}", "cache_control": {"type": "ephemeral", "ttl": "1h"}}
    assert agent_loop.turn_tail_cache([block(i) for i in range(3)] + [{"type": "text", "text": "ctx"}]) == {"type": "ephemeral"}
    assert agent_loop.turn_tail_cache([block(i) for i in range(4)] + [{"type": "text", "text": "ctx"}]) is None
    assert agent_loop.turn_tail_cache("a plain string system") is None


def test_the_switch_turns_it_off(db, anthropic_stub, monkeypatch):
    monkeypatch.setattr(config, "TURN_TAIL_CACHE_ENABLED", False)
    user = make_user(db, onboarding_step=3)
    snaps = _run_reply(user, anthropic_stub, tool_rounds=1)
    assert all(s["auto"] is None and s["marks"] == [] for s in snaps)


def test_a_refusal_of_the_breakpoint_never_costs_them_the_reply(db, anthropic_stub, monkeypatch):
    import agent_loop

    class Refused(Exception):
        status_code = 400

    seen = []

    def reply(kw):
        if kw.get("max_tokens") == 0:
            return None
        seen.append(bool(kw.get("cache_control")))
        if kw.get("cache_control"):
            raise Refused("cache_control: unsupported here")
        return "hey"
    monkeypatch.setattr(agent_loop, "_tail_cache_refused", False)
    anthropic_stub.reply_with(reply)
    user = make_user(db, onboarding_step=3)
    out = agent_loop.run_agent_loop(user, "yo", "freeform")
    assert "hey" in str(out), "they still get their reply"
    assert seen == [True, False], "one retry, without it"
    agent_loop.run_agent_loop(user, "yo again", "freeform")
    assert seen == [True, False, False], "and it is not asked for again in this process"
    assert agent_loop._tail_cache_refused is True


# ── 1b. the heartbeat's fixed instructions are their own cached block ────────

def _heartbeat_system(db, monkeypatch, anthropic_stub, *, polls: bool):
    import heartbeat
    import polls as polls_mod
    user = make_user(db, onboarding_step=3)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [user.phone])
    monkeypatch.setattr(polls_mod, "proactive_ok", lambda uid: polls)
    seen = {}
    anthropic_stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0
                              else (seen.update(system=kw["system"]) or ToolUse("stay_silent", {"reason": "x"})))
    heartbeat.decide(user.id, allow_skip=False)
    return seen["system"]


def test_the_heartbeats_fixed_instructions_are_one_cached_block_shared_by_everyone(db, monkeypatch, anthropic_stub):
    import heartbeat
    from agent_loop import _voice_prompt, stable_cache_control
    monkeypatch.setattr(config, "HEARTBEAT_STATIC_CACHE_ENABLED", True)
    with_polls = _heartbeat_system(db, monkeypatch, anthropic_stub, polls=True)
    without = _heartbeat_system(db, monkeypatch, anthropic_stub, polls=False)
    for system in (with_polls, without):
        assert [bool(b.get("cache_control")) for b in system] == [True, True, False]
        assert system[0]["text"] == _voice_prompt() and system[1]["cache_control"] == stable_cache_control()
        import checkin_person
        fixed = checkin_person.prompt(heartbeat.HEARTBEAT_PROMPT) if checkin_person.enabled() else heartbeat.HEARTBEAT_PROMPT
        assert system[1]["text"].startswith(fixed), "the person-first paragraph is fixed text, the same for everyone"
        assert "YOUR PAGE ON THEM" not in system[1]["text"].split("Call EXACTLY ONE tool")[1] and "THEIR SILENCE (counted" not in system[1]["text"]
    assert with_polls[1]["text"] == without[1]["text"], "what varies per person is not in the cached block"
    assert with_polls[2]["text"].startswith(heartbeat._POLL_GUIDANCE), "the poll guidance still comes before their context"
    assert heartbeat._POLL_GUIDANCE not in without[2]["text"]


def test_the_text_the_model_reads_is_the_same_as_before(db, monkeypatch, anthropic_stub):
    """Same words in the same order; only where the block boundary sits changed."""
    monkeypatch.setattr(config, "HEARTBEAT_STATIC_CACHE_ENABLED", True)
    new = _heartbeat_system(db, monkeypatch, anthropic_stub, polls=True)
    monkeypatch.setattr(config, "HEARTBEAT_STATIC_CACHE_ENABLED", False)
    old = _heartbeat_system(db, monkeypatch, anthropic_stub, polls=True)
    assert [bool(b.get("cache_control")) for b in old] == [True, False], "off = the old two-block shape"
    head = new[1]["text"] + "\n\n" + new[2]["text"]
    cut = len(new[1]["text"]) + 2 + len(__import__("heartbeat")._POLL_GUIDANCE)
    assert old[1]["text"][:cut] == head[:cut], "instructions, then the poll guidance, exactly as it was"
