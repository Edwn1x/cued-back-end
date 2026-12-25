"""One tool list for everyone (shared_tools.py), and each check-in decision saved (heartbeat._save_seen).

The cost read of 2026-12-24: $210 a week, and a quarter of it ($52) was storing the coach's standing instructions
again, 98 times. The tool list is the front of that stored copy and it was built per person (iMessage or not,
Berkeley or not, in setup or done): 15 different lists on replies in one week, each its own stored copy.

Now every reply carries the same list and every check-in the same list. Where a person's own list differs, one
message after their text withdraws, adds or swaps tools for them. What is checked here:

  - the shared list is the same whoever the reply is for, and reads no row
  - someone on the common case is sent exactly what they were sent before
  - anyone else is left with exactly their own tools once the message is applied
  - a tool withdrawn for someone never runs
  - a refusal by the API costs nobody a reply: the request goes again as it was, and the shared list goes off
  - two different people now hold ONE stored copy between them (the saving itself)

And the second build of the same day: a check-in decision keeps what it saw and what it chose, so a cheaper way
to decide (claude-sonnet-5-6 first) can be judged on a week of real decisions without a week of live shadow.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

import config
import shared_tools
from tests._fake_anthropic import ToolUse
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(config, "SHARED_TOOL_LIST_ENABLED", True)
    monkeypatch.setattr(config, "WEB_SEARCH_TOOL_ENABLED", True)          # as in production: the tool that differs by place
    monkeypatch.setattr(shared_tools, "_refused", False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])


def _berkeley(db, **kw):
    return make_user(db, occupation="student at uc berkeley", occupation_kind="student", school="uc berkeley",
                     place_id="berkeley", age=20, **kw)


def _elsewhere(db, **kw):
    return make_user(db, occupation="student at ucsb", occupation_kind="student", school="ucsb", place_id="other",
                     age=20, **kw)


def _reply(user, stub, text="hey", answer="noted."):
    """One reply turn; the request(s) the model was sent."""
    from agent_loop import run_agent_loop
    stub.calls.clear()
    if answer is not None:
        stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0 else answer)
    out = run_agent_loop(user, text, "freeform")
    return out, [c for c in stub.calls if c.get("max_tokens") != 0 and c.get("model") == config.AGENT_LOOP_MODEL]


def _tool_message(kwargs):
    return next((m for m in kwargs["messages"] if isinstance(m, dict) and m.get("role") == "system"), None)


# ─── the blocks ──────────────────────────────────────────────────────────────

def test_the_blocks_withdraw_add_and_swap():
    a, b, c = ({"name": n, "description": n, "input_schema": {"type": "object", "properties": {}}} for n in "abc")
    search = {"type": "web_search_20250305", "name": "web_search", "user_location": {"city": "Berkeley"}}
    plain = {"type": "web_search_20250305", "name": "web_search"}
    assert shared_tools.blocks([a, b, search], [a, b, search]) == []
    got = shared_tools.blocks([a, b, search], [a, c, plain])
    assert got == [
        {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "b"}},
        {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": c}},
        {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": plain}},
    ]
    kwargs = {"tools": [a, b, search], "messages": [{"role": "user", "content": "hi"}, {"role": "system", "content": got}]}
    assert shared_tools.offered(kwargs) == ["a", "web_search", "c"]
    assert {t["name"]: t for t in shared_tools.definitions(kwargs)} == {"a": a, "c": c, "web_search": plain}


# ─── replies ─────────────────────────────────────────────────────────────────

def test_the_shared_list_is_the_same_whoever_asks_and_reads_no_row(db, monkeypatch):
    from agent_loop import reply_tools
    import sms
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: (_ for _ in ()).throw(AssertionError("read a row")))
    first, again = reply_tools(None), reply_tools(None)
    assert first == again and len(first) > 10
    names = shared_tools.names(first)
    assert len(names) == len(set(names)), "a name twice could not be withdrawn or swapped by name"
    search = next(t for t in first if t["name"] == "web_search")
    assert search["user_location"]["city"] == "Berkeley"
    assert not {"finish_setup", "send_card_setup", "move_to_imessage"} & set(names), "the stage tools are added per person"


def test_the_common_case_is_sent_what_it_was_sent_before(db, anthropic_stub):
    from agent_loop import reply_tools
    user = _berkeley(db)
    _out, calls = _reply(user, anthropic_stub)
    kw = calls[-1]
    assert kw["tools"] == reply_tools(user) == reply_tools(None)
    assert _tool_message(kw) is None and "extra_headers" not in kw
    assert [m["role"] for m in kw["messages"]] == ["user"]


def test_someone_elsewhere_has_the_search_swapped_after_their_text(db, anthropic_stub):
    from agent_loop import reply_tools
    user = _elsewhere(db)
    own = reply_tools(user)
    assert "user_location" not in next(t for t in own if t["name"] == "web_search")
    _out, calls = _reply(user, anthropic_stub)
    kw = calls[-1]
    assert kw["tools"] == reply_tools(None), "the request carries the list everyone is sent"
    msg = _tool_message(kw)
    assert kw["messages"].index(msg) == 1 and kw["messages"][0]["role"] == "user"
    assert kw["extra_headers"] == {"anthropic-beta": shared_tools.BETA}
    swaps = [b for b in msg["content"] if b["type"] == "tool_addition" and b["tool"]["definition"]["name"] == "web_search"]
    assert len(swaps) == 1 and "user_location" not in swaps[0]["tool"]["definition"]
    assert {t["name"]: t for t in shared_tools.definitions(kw)} == {t["name"]: t for t in own}, \
        "once the message is applied the coach holds exactly their own tools"


def test_whoever_it_is_the_coach_is_left_with_exactly_their_own_tools(db, anthropic_stub, monkeypatch):
    from agent_loop import reply_tools
    import sms
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test")
    monkeypatch.setattr(sms, "send_sms", lambda *a, **k: "SMstub", raising=False)
    people = [
        _berkeley(db, preferred_channel="imessage"),                                 # the common case
        _berkeley(db),                                                               # green bubbles
        _elsewhere(db, preferred_channel="imessage"),                                # another campus
        _berkeley(db, preferred_channel="imessage", channel_failed_over=True),       # their iMessage is failing over
        _elsewhere(db, onboarding_step=1),                                           # still in setup
    ]
    shared = reply_tools(None)
    assert "react_to_message" in shared_tools.names(shared)
    differing = 0
    for user in people:
        own = reply_tools(user)
        _out, calls = _reply(user, anthropic_stub)
        kw = calls[-1]
        assert kw["tools"] == shared
        left = {t["name"]: t for t in shared_tools.definitions(kw)}
        asked = [c for c in anthropic_stub.calls if c is kw][0]
        # an intake turn drops some of their list after reply_tools: what is left must be a subset, never more
        assert set(left) <= set(shared_tools.names(own))
        assert all(left[n] == next(t for t in own if t["name"] == n) for n in left)
        differing += _tool_message(asked) is not None
    assert differing == 4, "only the common case goes out with no message"
    assert _tool_message(_reply(people[1], anthropic_stub)[1][-1])["content"][0] == {
        "type": "tool_removal", "tool": {"type": "tool_reference", "name": "react_to_message"}}


def test_two_different_people_hold_one_stored_copy_between_them(db, anthropic_stub, monkeypatch):
    """The saving itself: the keep-alive registers one prefix per distinct (tools, stable system). Someone at
    another campus used to be a second one because their search tool differed."""
    import cache_keepalive
    monkeypatch.setattr(config, "CACHE_KEEPALIVE_ENABLED", True)
    monkeypatch.setattr(config, "PLACE_PROMPTS_ENABLED", False)           # one system prefix: only the tools can differ
    a, b = _berkeley(db), _elsewhere(db)

    def copies():
        cache_keepalive._entries.clear()
        _reply(a, anthropic_stub)
        _reply(b, anthropic_stub)
        return len([e for e in cache_keepalive._entries.values() if e["site"] == "agent_loop.run"])

    assert copies() == 1
    monkeypatch.setattr(config, "SHARED_TOOL_LIST_ENABLED", False)
    assert copies() == 2, "before: one copy each"
    cache_keepalive._entries.clear()


def test_a_tool_withdrawn_for_them_never_runs(db, anthropic_stub, monkeypatch):
    import agent_tools
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test")
    ran = []
    real = agent_tools.dispatch_tool
    monkeypatch.setattr(agent_tools, "dispatch_tool", lambda name, *a, **k: (ran.append(name), real(name, *a, **k))[1])
    user = _berkeley(db)                                    # on green bubbles: no reactions in their thread
    answers = [ToolUse("react_to_message", {"reaction": "love"}, id="toolu_1"), "ok"]
    anthropic_stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0 else answers.pop(0))
    out, calls = _reply(user, anthropic_stub, answer=None)
    assert out == "ok" and ran == []
    results = [b for m in calls[-1]["messages"] if m["role"] == "user" and isinstance(m["content"], list)
               for b in m["content"] if b.get("type") == "tool_result"]
    assert [r["content"] for r in results] == [shared_tools.NOT_OFFERED]
    assert [m["role"] for m in calls[-1]["messages"]] == ["user", "system", "assistant", "user"]


def test_a_refusal_costs_nobody_a_reply_and_the_shared_list_goes_off(db, anthropic_stub, caplog):
    from agent_loop import reply_tools
    user = _elsewhere(db)
    seen = []

    class Refused(Exception):
        status_code = 400

    def answer(kw):
        if kw.get("max_tokens") == 0:
            return None
        seen.append(("extra_headers" in kw, [m["role"] for m in kw["messages"]], kw["tools"] == reply_tools(user)))
        if "extra_headers" in kw:
            raise Refused("messages.1.content.0: `tool_addition` blocks require anthropic-beta")
        return "still here."
    anthropic_stub.reply_with(answer)
    out, _calls = _reply(user, anthropic_stub, answer=None)
    assert out == "still here."
    assert seen == [(True, ["user", "system"], False), (False, ["user"], True)]
    assert "SHARED_TOOLS_REFUSED" in caplog.text and not shared_tools.enabled()
    seen.clear()
    assert _reply(user, anthropic_stub, answer=None)[0] == "still here."
    assert seen == [(False, ["user"], True)], "not asked for again in this process"


def test_any_other_error_is_still_raised(db, anthropic_stub):
    user = _elsewhere(db)

    class Down(Exception):
        status_code = 529

    def answer(kw):
        if kw.get("max_tokens") == 0:
            return None
        raise Down("overloaded")
    anthropic_stub.reply_with(answer)
    with pytest.raises(Down):
        _reply(user, anthropic_stub, answer=None)
    assert shared_tools.enabled()


def test_switched_off_each_request_carries_their_own_list(db, anthropic_stub, monkeypatch):
    from agent_loop import reply_tools
    monkeypatch.setattr(config, "SHARED_TOOL_LIST_ENABLED", False)
    user = _elsewhere(db)
    _out, calls = _reply(user, anthropic_stub)
    assert calls[-1]["tools"] == reply_tools(user) and _tool_message(calls[-1]) is None and "extra_headers" not in calls[-1]


# ─── check-ins ───────────────────────────────────────────────────────────────

def _decide(db, stub, user, answer):
    import heartbeat
    stub.calls.clear()
    stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0 else answer)
    spoke, payload, search = heartbeat.decide(user.id, allow_skip=False)
    real = [c for c in stub.calls if c.get("max_tokens") != 0 and c.get("model") == config.AGENT_LOOP_MODEL]
    return spoke, payload, search, real


def test_every_check_in_carries_one_list(db, anthropic_stub, monkeypatch):
    import heartbeat
    monkeypatch.setattr(config, "HEARTBEAT_WEB_SEARCH", True)
    monkeypatch.setattr(config, "HEARTBEAT_SCREEN_SHADOW", False)
    shared = heartbeat.checkin_tools(None)
    assert shared_tools.names(shared) == ["send_text", "stay_silent", "web_search"]

    _s, _p, _search, calls = _decide(db, anthropic_stub, _berkeley(db), ToolUse("stay_silent", {"reason": "quiet day"}))
    assert calls[-1]["tools"] == shared and _tool_message(calls[-1]) is None and "extra_headers" not in calls[-1]

    _s, _p, _search, calls = _decide(db, anthropic_stub, _elsewhere(db), ToolUse("stay_silent", {"reason": "quiet day"}))
    assert calls[-1]["tools"] == shared
    left = {t["name"]: t for t in shared_tools.definitions(calls[-1])}
    assert set(left) == {"send_text", "stay_silent", "web_search"} and "user_location" not in left["web_search"]

    monkeypatch.setattr(config, "HEARTBEAT_SEARCH_MAX_PER_DAY", 0)        # today's search budget is spent
    _s, _p, _search, calls = _decide(db, anthropic_stub, _berkeley(db), ToolUse("stay_silent", {"reason": "quiet day"}))
    assert calls[-1]["tools"] == shared and shared_tools.offered(calls[-1]) == ["send_text", "stay_silent"]
    assert _tool_message(calls[-1])["content"] == [
        {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "web_search"}}]


def test_a_check_in_keeps_what_it_saw_and_what_it_chose(db, anthropic_stub, monkeypatch):
    import turn_context
    from models import TurnContext
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    monkeypatch.setattr(config, "CHECKIN_CONTEXT_SAVE_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_SCREEN_SHADOW", False)
    user = _elsewhere(db)

    spoke, payload, search, calls = _decide(db, anthropic_stub, user, ToolUse("send_text", {"message": "legs still on for 4?"}))
    assert spoke and payload == "legs still on for 4?" and "_seen" not in search
    row = db.query(TurnContext).filter(TurnContext.user_id == user.id).order_by(TurnContext.id.desc()).first()
    assert row.kind == "checkin" and turn_context.text(row) == calls[-1]["system"][-1]["text"]
    did = turn_context.actions(row)
    assert did["reply"] == "legs still on for 4?" and did["effort"] == "low" and did["model"] == config.AGENT_LOOP_MODEL
    assert did["calls"] == [[{"name": "send_text", "input": {"message": "legs still on for 4?"}}]]
    assert did["extra"]["spoke"] is True and did["extra"]["reason"] is None
    assert did["extra"]["tools"] == ["send_text", "stay_silent", "web_search"] and did["extra"]["search_localized"] is False

    spoke, payload, _search, _calls = _decide(db, anthropic_stub, user, ToolUse("stay_silent", {"reason": "texted an hour ago"}))
    row = db.query(TurnContext).filter(TurnContext.user_id == user.id).order_by(TurnContext.id.desc()).first()
    did = turn_context.actions(row)
    assert not spoke and did["reply"] == "" and did["extra"]["spoke"] is False and did["extra"]["reason"] == "texted an hour ago"

    monkeypatch.setattr(config, "CHECKIN_CONTEXT_SAVE_ENABLED", False)
    before = db.query(TurnContext).count()
    _decide(db, anthropic_stub, user, ToolUse("stay_silent", {"reason": "x"}))
    assert db.query(TurnContext).count() == before


def test_a_saved_check_in_is_asked_again_the_way_it_was_asked(db, anthropic_stub, monkeypatch):
    """scripts/checkin_replay.py rebuilds the request from the saved row: the same standing instructions (the
    fingerprint saved with the row matches), the same per-person block, the same tools, on the candidate model."""
    import turn_context
    from models import TurnContext
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    monkeypatch.setattr(config, "CHECKIN_CONTEXT_SAVE_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_SCREEN_SHADOW", False)
    user = _elsewhere(db)
    _s, _p, _search, calls = _decide(db, anthropic_stub, user, ToolUse("stay_silent", {"reason": "quiet day"}))
    live = calls[-1]
    row = db.query(TurnContext).filter(TurnContext.user_id == user.id).order_by(TurnContext.id.desc()).first()
    did = turn_context.actions(row)

    spec = importlib.util.spec_from_file_location(
        "checkin_replay", Path(__file__).resolve().parents[2] / "scripts" / "checkin_replay.py")
    replay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(replay)
    saved = {"id": row.id, "user": user.id, "context": turn_context.text(row), "extra": did["extra"]}
    req = replay.request(saved, "claude-sonnet-5-6", "low")
    assert replay.standing_matches(saved, req)
    assert req["model"] == "claude-sonnet-5-6" and req["output_config"] == {"effort": "low"}
    assert req["system"] == live["system"] and req["messages"] == [live["messages"][0]]
    assert {t["name"]: t for t in req["tools"]} == {t["name"]: t for t in shared_tools.definitions(live)}
    assert replay.dollars({"in": 1_000_000, "w5": 0, "w1h": 0, "r": 1_000_000, "out": 0, "search": 0}, "claude-sonnet-5-6") \
        == pytest.approx(2.10)


def test_sonnet_5_6_is_priced_as_its_page_says():
    from cost_tracking import _model_key, compute_cost

    class U:
        input_tokens = 1_000_000
        output_tokens = 1_000_000
        cache_creation_input_tokens = 0
        cache_read_input_tokens = 1_000_000
    assert _model_key("claude-sonnet-5-6") == _model_key("claude-sonnet-5-5") == "sonnet55"
    assert _model_key("claude-sonnet-5") == "sonnet", "the extractors' model keeps its own row"
    assert compute_cost("sonnet55", U()) == pytest.approx(2.00 + 10.00 + 0.10)
