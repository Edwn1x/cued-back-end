"""A listed set of people get their replies and check-in decisions from an OpenAI model (openai_bridge.py).

Founder, 2026-12-24: his own number goes on OpenAI's gpt-6.2-sol, paid from a key with $1,000 of credits, "instead
of using my own money". What is checked here, with OpenAI itself stubbed (`openai_bridge._post`):

  - the request the loops build for Claude is translated whole: standing instructions stored for 12 hours apart
    from the person's page, tools, the search, photos, the turn so far
  - the answer comes back in the shape the loops read, and goes back to OpenAI exactly as it came
  - search citation marks are taken out of the text; a link the person asked for stays
  - the cost row is written at OpenAI's prices under its own model, and Claude's prices are untouched
  - nobody who is not listed reaches OpenAI, and the list alone (no key) changes nothing
  - if OpenAI cannot answer, Claude does: on the first call of a turn, or part way through one
"""
from __future__ import annotations

import json

import pytest

import config
import openai_bridge as ob
import shared_tools
from tests._fake_anthropic import ToolUse
from tests.factories import make_user

HOUR = {"type": "ephemeral", "ttl": "1h"}
FN = {"name": "log_meal", "description": "save a meal", "input_schema": {"type": "object", "properties": {"description": {"type": "string"}}}}
SEARCH = {"type": "web_search_20260318", "name": "web_search", "max_uses": 2, "blocked_domains": ["bad.example"],
          "user_location": {"type": "approximate", "city": "Berkeley", "region": "California", "country": "US"}}
REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "gAAA-sealed"}


def _say(text, notes=None):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": notes or []}]}


def _call(name, args, call_id="call_1"):
    return {"type": "function_call", "id": "fc_" + call_id, "call_id": call_id, "name": name, "arguments": json.dumps(args)}


def _answer(*items, usage=None, **more):
    return 200, {"id": "resp_1", "model": "gpt-6.2-sol", "status": "completed", "output": list(items),
                 "usage": usage or {"input_tokens": 1000, "output_tokens": 20,
                                    "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}, **more}, {}


def _error(status, code, message="no"):
    return status, {"error": {"code": code, "message": message}}, {}


class _OpenAI:
    """Stands in for OpenAI: answers each request with the next scripted answer (the last one repeats)."""

    def __init__(self, *answers):
        self.answers, self.bodies = list(answers), []

    def __call__(self, body):
        self.bodies.append(body)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(config, "SHARED_TOOL_LIST_ENABLED", True)
    monkeypatch.setattr(config, "WEB_SEARCH_TOOL_ENABLED", True)
    monkeypatch.setattr(shared_tools, "_refused", False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "HEARTBEAT_SCREEN_SHADOW", False)
    monkeypatch.setattr(config, "OPENAI_MAX_RETRIES", 0)
    monkeypatch.setattr(ob, "_wait", lambda headers, attempt: 0.0)


def _listed(monkeypatch, user, *answers, key="sk-test"):
    monkeypatch.setattr(config, "OPENAI_USER_IDS", frozenset({user.id}))
    monkeypatch.setattr(config, "OPENAI_API_KEY", key)
    fake = _OpenAI(*answers)
    monkeypatch.setattr(ob, "_post", fake)
    return fake


def _person(db, **kw):
    return make_user(db, occupation="student at uc berkeley", occupation_kind="student", school="uc berkeley",
                     place_id="berkeley", age=20, **kw)


def _reply(user, stub, text="hey", claude="from claude."):
    from agent_loop import run_agent_loop
    stub.calls.clear()
    stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0 else claude)
    out = run_agent_loop(user, text, "freeform")
    return out, [c for c in stub.calls if c.get("max_tokens") != 0 and c.get("model") == config.AGENT_LOOP_MODEL]


def _cost_rows(db, user, site):
    from models import TokenUsage
    db.expire_all()
    return [(r.model, round(r.cost_usd, 6)) for r in db.query(TokenUsage).filter(
        TokenUsage.user_id == user.id, TokenUsage.site == site).order_by(TokenUsage.id)]


# ─── the request ─────────────────────────────────────────────────────────────

def _request(**more):
    return {**dict(model="claude-opus-5-5", max_tokens=8000, thinking={"type": "adaptive"}, output_config={"effort": "medium"},
                   system=[{"type": "text", "text": "VOICE", "cache_control": HOUR},
                           {"type": "text", "text": "ROUTING", "cache_control": HOUR},
                           {"type": "text", "text": "THEIR PAGE"}],
                   tools=[FN, SEARCH], messages=[{"role": "user", "content": "had eggs"}]), **more}


def test_the_standing_instructions_are_stored_apart_from_the_persons_page():
    body = ob.request_body(_request(cache_control={"type": "ephemeral"}))
    standing, page, theirs = body["input"]
    assert standing == {"role": "developer", "content": [
        {"type": "input_text", "text": "VOICE"},
        {"type": "input_text", "text": "ROUTING", "prompt_cache_breakpoint": {"mode": "explicit", "ttl": "12h"}}]}
    assert page == {"role": "developer", "content": [{"type": "input_text", "text": "THEIR PAGE"}]}
    # the turn's own breakpoint: the last thing sent, kept 30 minutes for the turn's next call
    assert theirs == {"role": "user", "content": [
        {"type": "input_text", "text": "had eggs", "prompt_cache_breakpoint": {"mode": "explicit", "ttl": "30m"}}]}
    # OpenAI's automatic caching would store instructions and page as one piece: it is switched off
    assert body["prompt_cache_options"] == {"mode": "explicit", "ttl": "30m"}
    assert "instructions" not in body, "top-level instructions are billed in full on every request"
    assert body["store"] is False and body["model"] == "gpt-6.2-sol"
    assert body["max_output_tokens"] == 8000 and body["reasoning"] == {"effort": "medium"}


def test_without_the_turns_own_breakpoint_nothing_in_the_conversation_is_marked():
    body = ob.request_body(_request())
    assert body["input"][-1] == {"role": "user", "content": [{"type": "input_text", "text": "had eggs"}]}


def test_tools_and_the_search_are_translated():
    body = ob.request_body(_request())
    assert body["tools"] == [
        {"type": "function", "name": "log_meal", "description": "save a meal", "parameters": FN["input_schema"], "strict": False},
        {"type": "web_search", "filters": {"blocked_domains": ["bad.example"]},
         "user_location": {"type": "approximate", "city": "Berkeley", "region": "California", "country": "US"}}]
    assert body["max_tool_calls"] == 2, "the loop's cap on searches per call"
    assert "max_tool_calls" not in ob.request_body(_request(tools=[FN]))
    assert "tools" not in ob.request_body(_request(tools=None))


def test_a_photo_and_what_they_wrote_go_together():
    photo = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}}
    body = ob.request_body(_request(messages=[{"role": "user", "content": [photo, {"type": "text", "text": "lunch"}]}]))
    assert body["input"][-1] == {"role": "user", "content": [
        {"type": "input_image", "image_url": "data:image/jpeg;base64,QUJD"}, {"type": "input_text", "text": "lunch"}]}


def test_a_note_placed_mid_conversation_is_sent_as_words_and_tool_changes_are_not_sent():
    """The shared tool list's message is Claude's alone; a listed person's request never carries one, and if one
    were there it has no words to send."""
    msgs = [{"role": "user", "content": "hi"},
            {"role": "system", "content": [{"type": "tool_removal", "tool": {"type": "tool_reference", "name": "x"}}]},
            {"role": "system", "content": [{"type": "text", "text": "a newer text arrived"}]}]
    body = ob.request_body(_request(messages=msgs))
    assert body["input"][3:] == [{"role": "developer", "content": [{"type": "input_text", "text": "a newer text arrived"}]}]


# ─── the answer, and the turn going round ────────────────────────────────────

def test_the_answer_reads_as_the_loops_read_claudes():
    _status, data, _h = _answer(REASONING, _call("log_meal", {"description": "eggs"}), usage={
        "input_tokens": 60_000, "output_tokens": 90,
        "input_tokens_details": {"cached_tokens": 54_000, "cache_write_tokens": 5_000,
                                 "cache_write_tokens_details": {"ttl_12h_tokens": 4_000, "ttl_30m_tokens": 1_000}}})
    resp = ob.reply_from(data)
    assert [b.type for b in resp.content] == ["thinking", "tool_use"] and resp.stop_reason == "tool_use"
    call = resp.content[1]
    assert (call.id, call.name, call.input) == ("call_1", "log_meal", {"description": "eggs"})
    u = resp.usage
    # OpenAI counts everything sent as input; ours is what was neither read from a stored copy nor stored
    assert (u.input_tokens, u.cache_read_input_tokens, u.cache_creation_input_tokens, u.output_tokens) == (1_000, 54_000, 5_000, 90)
    assert (u.cache_creation.ephemeral_1h_input_tokens, u.cache_creation.ephemeral_5m_input_tokens) == (4_000, 1_000)
    assert ob.model_of(resp, "claude-opus-5-5") == "gpt-6.2-sol" and ob.model_of(object(), "claude-opus-5-5") == "claude-opus-5-5"


def test_how_it_stopped():
    assert ob.reply_from(_answer(_say("hi"))[1]).stop_reason == "end_turn"
    cut = _answer(_say("half a sen"), status="incomplete", incomplete_details={"reason": "max_output_tokens"})[1]
    cut["status"] = "incomplete"
    assert ob.reply_from(cut).stop_reason == "max_tokens"
    no = _answer({"type": "message", "id": "m", "role": "assistant", "content": [{"type": "refusal", "refusal": "I can't help with that."}]})[1]
    assert ob.reply_from(no).stop_reason == "refusal"
    assert ob.reply_from(_answer(_say("ok"), _call("log_meal", {}))[1]).stop_reason == "tool_use"
    garbled = _answer({"type": "function_call", "id": "f", "call_id": "c", "name": "log_meal", "arguments": "{not json"})[1]
    assert ob.reply_from(garbled).content[0].input == {}


def test_tools_are_marked_not_strict_so_only_meant_fields_are_written():
    """Unmarked, OpenAI makes every field of a tool required. Live, 2026-12-24: log_meal arrived with "items": []
    on every meal, which the handler read as a plate with nothing on it and refused; a climber was saved as
    experienced=false. What the model writes is handed to the tool as written, nothing taken out."""
    assert all(t["strict"] is False for t in ob.request_body(_request())["tools"] if t["type"] == "function")
    wrote = {"description": "eggs", "items": [], "from_app": "", "portion_guessed": False}
    assert ob.reply_from(_answer(_call("log_meal", wrote))[1]).content[0].input == wrote


def test_what_it_said_and_did_goes_back_exactly_as_it_came():
    first = ob.reply_from(_answer(REASONING, _call("log_meal", {"description": "eggs"}))[1])
    msgs = [{"role": "user", "content": "had eggs"},
            {"role": "assistant", "content": first.content},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "ok: logged"}]}]
    body = ob.request_body(_request(messages=msgs, cache_control={"type": "ephemeral"}))
    theirs, reasoning, call, result = body["input"][2:]
    assert reasoning is first.content[0].raw and reasoning["encrypted_content"] == "gAAA-sealed", "its reasoning, untouched"
    assert call is first.content[1].raw
    # the turn's new end is the last tool result, and where the call before ended is marked again beside it
    assert result == {"type": "function_call_output", "call_id": "call_1", "output": [
        {"type": "input_text", "text": "ok: logged", "prompt_cache_breakpoint": {"mode": "explicit", "ttl": "30m"}}]}
    assert theirs["content"] == [{"type": "input_text", "text": "had eggs", "prompt_cache_breakpoint": {"mode": "explicit", "ttl": "30m"}}]


def _marks(body) -> list[int]:
    """Where in the request the turn's 30-minute breakpoints sit."""
    out = []
    for at, item in enumerate(body["input"]):
        parts = item.get("content") if isinstance(item.get("content"), list) else item.get("output")
        if isinstance(parts, list) and any(isinstance(p, dict) and (p.get("prompt_cache_breakpoint") or {}).get("ttl") == "30m" for p in parts):
            out.append(at)
    return out


def test_every_call_of_a_turn_marks_where_the_calls_before_it_ended():
    """OpenAI reads a stored copy only where the request carries a breakpoint. Live, 2026-12-25, the founder's first
    texts on Sol: with a breakpoint at the new end alone, each call of a turn stored his page and the turn so far
    again (about 12,000 tokens at the storing price) and read only the standing instructions. A request has to
    carry the earlier ends too, written exactly as the earlier calls sent them."""
    said = {"role": "user", "content": "1.5 pomegranates"}
    one = ob.reply_from(_answer(REASONING, _call("usda_food_lookup", {"query": "pomegranate"}))[1])
    two = ob.reply_from(_answer(_call("manage_log", {"action": "edit"}, call_id="call_2"), _call("remember", {"action": "add"}, call_id="call_3"))[1])
    turn = [said]
    first = ob.request_body(_request(messages=list(turn), cache_control={"type": "ephemeral"}))
    turn += [{"role": "assistant", "content": one.content},
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "per 100 g: 83 cal"}]}]
    second = ob.request_body(_request(messages=list(turn), cache_control={"type": "ephemeral"}))
    turn += [{"role": "assistant", "content": two.content},
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_2", "content": "ok: edited"},
                                          {"type": "tool_result", "tool_use_id": "call_3", "content": "ok: saved"}]}]
    third = ob.request_body(_request(messages=list(turn), cache_control={"type": "ephemeral"}))
    turn += [{"role": "assistant", "content": "Updated: 351 cal."},
             {"role": "user", "content": "[code check — NOT from the user: send the reply as it was]"}]
    fourth = ob.request_body(_request(messages=list(turn), cache_control={"type": "ephemeral"}))

    assert _marks(first) == [2]                              # what they said
    assert _marks(second) == [2, 5]                          # + the lookup's result
    assert _marks(third) == [2, 5, 9], "the last of two results that went back together, not both"
    assert _marks(fourth) == [2, 5, 9, 11]                   # + the note the reply loop added after a written reply
    # each request begins with the one before it, item for item, so what that one stored is there to be read
    for earlier, later in ((first, second), (second, third), (third, fourth)):
        assert later["input"][:len(earlier["input"])] == earlier["input"]
    # and nothing the model wrote is touched
    assert second["input"][3] is one.content[0].raw and second["input"][4] is one.content[1].raw


def test_a_message_in_two_parts_goes_back_once():
    two = _say("part one")
    two["content"].append({"type": "output_text", "text": "part two", "annotations": []})
    resp = ob.reply_from(_answer(two)[1])
    assert [b.text for b in resp.content] == ["part one", "part two"]
    body = ob.request_body(_request(messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": resp.content},
                                              {"role": "user", "content": "and?"}]))
    assert [i for i in body["input"] if i.get("type") == "message"] == [two]


def test_a_tool_that_hands_back_a_picture_or_a_pdf():
    shown = [{"type": "text", "text": "the page:"},
             {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "UE5H"}},
             {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "UERG"}}]
    msgs = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_9", "content": shown}]}]
    out = ob.request_body(_request(messages=msgs))["input"][-1]
    assert out == {"type": "function_call_output", "call_id": "call_9", "output": [
        {"type": "input_text", "text": "the page:"},
        {"type": "input_image", "image_url": "data:image/png;base64,UE5H"},
        {"type": "input_file", "filename": "page.pdf", "file_data": "data:application/pdf;base64,UERG"}]}
    words = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}]}]
    assert ob.request_body(_request(messages=words))["input"][-1]["output"] == "a\nb"


def test_a_turn_from_another_model_is_sent_in_plain_form():
    msgs = [{"role": "user", "content": "had eggs"},
            {"role": "assistant", "content": [{"type": "text", "text": "one sec"},
                                              {"type": "tool_use", "id": "toolu_1", "name": "log_meal", "input": {"description": "eggs"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}]}]
    assert ob.request_body(_request(messages=msgs))["input"][3:] == [
        {"role": "assistant", "content": [{"type": "output_text", "text": "one sec"}]},
        {"type": "function_call", "call_id": "toolu_1", "name": "log_meal", "arguments": '{"description": "eggs"}'},
        {"type": "function_call_output", "call_id": "toolu_1", "output": "ok"}]


# ─── searches ────────────────────────────────────────────────────────────────

def test_a_search_is_read_by_the_loops_as_claudes_is():
    from agent_tools import web_search_queries
    looked = {"type": "web_search_call", "id": "ws_1", "status": "completed",
              "action": {"type": "search", "query": "chipotle bowl calories", "queries": ["chipotle bowl calories"]}}
    opened = {"type": "web_search_call", "id": "ws_2", "status": "completed", "action": {"type": "open_page", "url": "https://c.example"}}
    resp = ob.reply_from(_answer(looked, opened, _say("565 cal."))[1])
    assert web_search_queries(resp.content) == ["chipotle bowl calories"]
    assert resp.usage.server_tool_use.web_search_requests == 1, "opening a page it found is not a second search"
    assert resp.stop_reason == "end_turn"


def test_citation_marks_come_out_of_the_text_and_a_link_they_asked_for_stays():
    """OpenAI writes each source into the sentence; the coach texts what the text says (seen live 2026-12-24)."""
    text = "bowl total: 565 cal with standard portions. ([chipotle.com](https://c.example/n?utm_source=openai))  \nbreakdown: chicken 180"
    start, end = text.index("(["), text.index("))") + 2
    note = {"type": "url_citation", "start_index": start, "end_index": end, "url": "https://c.example/n", "title": "N"}
    block = ob.reply_from(_answer(_say(text, [note]))[1]).content[0]
    assert block.text == "bowl total: 565 cal with standard portions.\nbreakdown: chicken 180"
    assert block.citations == [note], "the sources stay beside the text"
    assert block.raw["content"][0]["text"] == text, "what goes back to OpenAI is what it wrote"

    asked = "the calculator: ([chipotle.com](https://c.example/calc))\n---\nhttps://c.example/calc"
    note = {"type": "url_citation", "start_index": asked.index("(["), "end_index": asked.index("))") + 2}
    assert ob._without_citations(asked, [note]) == "the calculator:\n---\nhttps://c.example/calc"

    two = "closes at 11pm ([rec](https://r.example)) and opens at 7am ([rec](https://r.example))."
    a = two.index("(["); b = two.index("))") + 2; c = two.index("([", b); d = two.index("))", b) + 2
    notes = [{"type": "url_citation", "start_index": a, "end_index": b}, {"type": "url_citation", "start_index": c, "end_index": d}]
    assert ob._without_citations(two, notes) == "closes at 11pm and opens at 7am."
    assert ob._without_citations("plain", [{"type": "url_citation", "start_index": 3, "end_index": 99}]) == "plain"


def test_the_models_own_raw_source_mark_never_reaches_a_person():
    """2026-12-26, the founder's number: "...so his birthday timing works. citeturn615224search1turn615224search3"
    was texted. The search had run in the turn's first call; in the second the model wrote its own source mark and
    the API, with no source in that call to put there, left it in the text and listed no `url_citation` for it."""
    mark = "\ue200cite\ue202turn615224search1\ue202turn615224search3\ue201"
    sent = f"The driver has to be 21 with a valid license, so his birthday timing works. {mark}\n\nI’m checking slots for Tuesday."
    block = ob.reply_from(_answer(_say(sent, None))[1]).content[0]
    assert block.text == "The driver has to be 21 with a valid license, so his birthday timing works.\n\nI’m checking slots for Tuesday."
    assert block.raw["content"][0]["text"] == sent, "what goes back to OpenAI is what it wrote"

    assert ob._without_raw_marks(f"open till 9 {mark} and again at 7 {mark}.") == "open till 9 and again at 7."
    # Cut off before its close (the reply hit its length): the mark goes, the words after it stay.
    assert ob._without_raw_marks("closes at 4pm \ue200cite\ue202turn0search2 today") == "closes at 4pm today"
    # A list of sources with a title in it, and a stray one of these characters on its own.
    assert ob._without_raw_marks("hours below \ue200navlist\ue202RSF hours, winter\ue202turn0news1,turn0news2\ue201") == "hours below"
    assert ob._without_raw_marks("fine\ue202 then") == "fine then"
    # Everything else is left exactly as written: other alphabets, emoji, a real address.
    for plain in ("ok 👍 café 日本語", "https://c.example/calc?turn0search1=1", "cite your source: turn 1, search 2"):
        assert ob._without_raw_marks(plain) == plain

    # The same mark inside what a tool call was given (a logged food's name, a computer brief) comes out too.
    call = {"type": "function_call", "call_id": "c1", "name": "use_computer",
            "arguments": json.dumps({"job": f"find GoCar slots {mark}", "notes": [f"dec 29 {mark}", 3]})}
    data = _answer(_say("on it", None))[1]
    data["output"].insert(0, call)
    tool = next(b for b in ob.reply_from(data).content if b.type == "tool_use")
    assert tool.input == {"job": "find GoCar slots", "notes": ["dec 29", 3]}
    assert tool.raw["arguments"] == call["arguments"], "what goes back to OpenAI is what it wrote"


# ─── what it costs ───────────────────────────────────────────────────────────

def test_sol_is_priced_as_its_page_says_and_claudes_prices_are_untouched():
    from types import SimpleNamespace as NS
    from cost_tracking import _model_key, compute_cost
    assert _model_key("gpt-6.2-sol") == "sol" and _model_key("gpt-9-unknown") is None
    assert compute_cost("sol", NS(input_tokens=1_000_000, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=0)) == pytest.approx(2.00)
    assert compute_cost("sol", NS(input_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=1_000_000)) == pytest.approx(10.00)
    assert compute_cost("sol", NS(input_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=1_000_000, output_tokens=0)) == pytest.approx(0.10)
    kept_12h = NS(input_tokens=0, cache_creation_input_tokens=1_000_000, cache_read_input_tokens=0, output_tokens=0,
                  cache_creation=NS(ephemeral_1h_input_tokens=1_000_000, ephemeral_5m_input_tokens=0))
    kept_30m = NS(input_tokens=0, cache_creation_input_tokens=1_000_000, cache_read_input_tokens=0, output_tokens=0,
                  cache_creation=NS(ephemeral_1h_input_tokens=0, ephemeral_5m_input_tokens=1_000_000))
    assert compute_cost("sol", kept_12h) == pytest.approx(5.00) and compute_cost("sol", kept_30m) == pytest.approx(2.50)
    assert compute_cost("opus55", kept_12h) == pytest.approx(8.00) and compute_cost("opus55", kept_30m) == pytest.approx(5.00)
    assert len("sol") <= 10 and set(config.MODEL_PRICING) == set(config.MODEL_LABELS), "every priced model has a name for the admin console"
    assert config.MODEL_LABELS["sol"] == ("GPT-6.2 Sol", "OpenAI")


# ─── asking OpenAI ───────────────────────────────────────────────────────────

def test_a_busy_answer_is_asked_again_and_spent_credits_are_not(monkeypatch):
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(config, "OPENAI_MAX_RETRIES", 2)
    busy = _OpenAI(_error(503, "server_is_overloaded"), ConnectionError("dropped"), _answer(_say("hi")))
    monkeypatch.setattr(ob, "_post", busy)
    assert ob.create(**_request()).content[0].text == "hi" and len(busy.bodies) == 3

    spent = _OpenAI(_error(429, "credit_balance_exhausted", "You have used all your credits."))
    monkeypatch.setattr(ob, "_post", spent)
    with pytest.raises(ob.BridgeError) as e:
        ob.create(**_request())
    assert (e.value.status_code, e.value.code) == (429, "credit_balance_exhausted") and len(spent.bodies) == 1

    told_not_to = _OpenAI((503, {"error": {"code": "server_is_overloaded", "message": "x"}}, {"x-should-retry": "false"}))
    monkeypatch.setattr(ob, "_post", told_not_to)
    with pytest.raises(ob.BridgeError):
        ob.create(**_request())
    assert len(told_not_to.bodies) == 1


def test_no_part_of_a_key_reaches_a_log(monkeypatch):
    err = ob.BridgeError(401, "invalid_api_key", "Incorrect API key provided: sk-proj-ab*****-wxyz. You can find")
    assert "sk-proj" not in str(err) and "wxyz" not in str(err)
    monkeypatch.setattr(config, "OPENAI_API_KEY", None)
    with pytest.raises(ob.BridgeError):
        ob.create(**_request())


def test_the_list_alone_changes_nothing(db, monkeypatch):
    user = _person(db)
    monkeypatch.setattr(config, "OPENAI_USER_IDS", frozenset({user.id}))
    monkeypatch.setattr(config, "OPENAI_API_KEY", None)
    assert ob.listed(user.id) and not ob.on_for(user.id)
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-test")
    assert ob.on_for(user.id) and not ob.on_for(user.id + 1) and not ob.on_for(None)


# ─── replies ─────────────────────────────────────────────────────────────────

def test_a_listed_persons_reply_comes_from_openai(db, anthropic_stub, monkeypatch):
    import agent_loop
    import agent_tools
    user = _person(db)
    openai = _listed(monkeypatch, user, _answer(REASONING, _say("noted, from sol.")))
    out, claude = _reply(user, anthropic_stub)
    assert out == "noted, from sol." and claude == [], "Claude was not asked for this reply"
    body = openai.bodies[-1]
    assert body["model"] == "gpt-6.2-sol" and body["reasoning"] == {"effort": config.AGENT_LOOP_EFFORT}
    # their own tools, as functions: the shared list and its message are Claude's
    own = shared_tools.names(agent_loop.reply_tools(user))
    assert [t.get("name", "web_search") for t in body["tools"]] == own
    assert [i.get("role") for i in body["input"]][-1] == "user"
    assert body["input"][0]["content"][-1]["prompt_cache_breakpoint"] == {"mode": "explicit", "ttl": "12h"}
    assert [m for m, _c in _cost_rows(db, user, "agent_loop.run")] == ["sol"]
    assert agent_tools.peek_turn_state(user.id)["model"] == "gpt-6.2-sol", "the saved turn says who wrote it"


def test_a_listed_persons_tools_run_and_the_turn_goes_on(db, anthropic_stub, monkeypatch):
    import agent_tools
    user = _person(db)
    ran = []
    monkeypatch.setattr(agent_tools, "dispatch_tool", lambda name, inp, uid, **kw: ran.append((name, inp)) or "ok: saved")
    openai = _listed(monkeypatch, user, _answer(REASONING, _call("remember", {"fact": "trains at 6am"})), _answer(_say("got it.")))
    out, claude = _reply(user, anthropic_stub, text="i train at 6am")
    assert out == "got it." and ran == [("remember", {"fact": "trains at 6am"})] and claude == []
    second = openai.bodies[1]["input"]
    assert [i.get("type") for i in second[-3:]] == ["reasoning", "function_call", "function_call_output"]
    assert second[-1]["call_id"] == "call_1"
    assert [m for m, _c in _cost_rows(db, user, "agent_loop.run")] == ["sol", "sol"]


def test_nobody_else_reaches_openai(db, anthropic_stub, monkeypatch):
    """The stand-in for OpenAI in conftest raises if it is reached; someone not listed is sent what they were."""
    from agent_loop import reply_tools
    listed, other = _person(db), _person(db)
    openai = _listed(monkeypatch, listed, _answer(_say("sol.")))
    out, claude = _reply(other, anthropic_stub)
    assert out == "from claude." and openai.bodies == []
    assert claude[-1]["tools"] == reply_tools(None) and claude[-1]["model"] == config.AGENT_LOOP_MODEL
    assert [m for m, _c in _cost_rows(db, other, "agent_loop.run")] == ["opus55"]


def test_if_openai_cannot_answer_claude_does_and_a_dead_key_is_not_tried_each_turn(db, anthropic_stub, monkeypatch, caplog):
    from agent_loop import reply_tools
    user = _person(db)
    openai = _listed(monkeypatch, user, _error(401, "invalid_api_key", "Incorrect API key provided: sk-te*****st."))
    with caplog.at_level("WARNING"):
        out, claude = _reply(user, anthropic_stub)
    assert out == "from claude." and len(openai.bodies) == 1
    assert claude[-1]["tools"] == reply_tools(None), "Claude is sent what everyone is sent"
    said = [r.getMessage() for r in caplog.records if "OPENAI_FALLBACK" in r.getMessage()]
    assert said and "sk-te" not in said[0]
    assert [m for m, _c in _cost_rows(db, user, "agent_loop.run")] == ["opus55"]
    # a refused key will not mend in a minute: the next turn goes straight to Claude
    assert not ob.on_for(user.id)
    out, _claude = _reply(user, anthropic_stub)
    assert out == "from claude." and len(openai.bodies) == 1


def test_an_outage_is_tried_again_next_turn(db, anthropic_stub, monkeypatch):
    user = _person(db)
    openai = _listed(monkeypatch, user, _error(503, "server_is_overloaded"), _answer(_say("back.")))
    assert _reply(user, anthropic_stub)[0] == "from claude."
    assert ob.on_for(user.id)
    assert _reply(user, anthropic_stub)[0] == "back." and len(openai.bodies) == 2


def test_claude_finishes_a_turn_openai_began(db, anthropic_stub, monkeypatch):
    """OpenAI ran a tool, then went away. What it did is handed to Claude in Claude's own form, and the person
    still gets their reply."""
    import agent_tools
    user = _person(db)
    monkeypatch.setattr(agent_tools, "dispatch_tool", lambda name, inp, uid, **kw: "ok: saved")
    _listed(monkeypatch, user, _answer(REASONING, _say("one sec"), _call("remember", {"fact": "trains at 6am"})),
            _error(503, "server_is_overloaded"))
    out, claude = _reply(user, anthropic_stub, text="i train at 6am", claude="saved it.")
    assert out == "saved it." and len(claude) == 1
    said, did, result = [m for m in claude[0]["messages"] if m.get("role") != "system"]
    assert said["role"] == "user"
    assert did == {"role": "assistant", "content": [
        {"type": "text", "text": "one sec"},
        {"type": "tool_use", "id": "call_1", "name": "remember", "input": {"fact": "trains at 6am"}}]}
    assert result["content"] == [{"type": "tool_result", "tool_use_id": "call_1", "content": "ok: saved"}]
    assert [m for m, _c in _cost_rows(db, user, "agent_loop.run")] == ["sol", "opus55"]


# ─── check-ins ───────────────────────────────────────────────────────────────

def _decide(stub, user, claude):
    import heartbeat
    stub.calls.clear()
    stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0 else claude)
    spoke, payload, _search = heartbeat.decide(user.id, allow_skip=False)
    return spoke, payload, [c for c in stub.calls if c.get("max_tokens") != 0 and c.get("model") == config.AGENT_LOOP_MODEL]


def test_a_listed_persons_check_in_is_decided_by_openai(db, anthropic_stub, monkeypatch):
    import turn_context
    from models import TurnContext
    monkeypatch.setattr(config, "TURN_CONTEXT_SAVE_ENABLED", True)
    monkeypatch.setattr(config, "CHECKIN_CONTEXT_SAVE_ENABLED", True)
    user = _person(db)
    openai = _listed(monkeypatch, user, _answer(REASONING, _call("send_text", {"message": "legs still on for 4?"})))
    spoke, payload, claude = _decide(anthropic_stub, user, ToolUse("stay_silent", {"reason": "claude"}))
    assert spoke and payload == "legs still on for 4?" and claude == []
    body = openai.bodies[-1]
    assert {"send_text", "stay_silent"} <= {t.get("name") for t in body["tools"]} and body["reasoning"] == {"effort": "low"}
    assert [m for m, _c in _cost_rows(db, user, "heartbeat.decide")] == ["sol"]
    row = db.query(TurnContext).filter(TurnContext.user_id == user.id).order_by(TurnContext.id.desc()).first()
    assert turn_context.actions(row)["model"] == "gpt-6.2-sol", "the saved decision says who decided"


def test_a_check_in_openai_cannot_decide_is_decided_by_claude(db, anthropic_stub, monkeypatch):
    import heartbeat
    user = _person(db)
    _listed(monkeypatch, user, _error(429, "credit_balance_exhausted"))
    spoke, payload, claude = _decide(anthropic_stub, user, ToolUse("stay_silent", {"reason": "quiet day"}))
    assert not spoke and "quiet day" in payload and len(claude) == 1
    assert claude[0]["tools"] == heartbeat.checkin_tools(None)
    assert [m for m, _c in _cost_rows(db, user, "heartbeat.decide")] == ["opus55"]
    assert not ob.on_for(user.id), "spent credits are not tried again for a while"


# ─── the admin console ───────────────────────────────────────────────────────

def _spend(db, user, model, site, cost, n=1):
    from datetime import datetime, timezone
    from models import TokenUsage
    for _ in range(n):
        db.add(TokenUsage(user_id=user.id, model=model, site=site, cost_usd=cost, input_tokens=100, cache_read_input_tokens=900,
                          created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()


def test_the_costs_page_says_who_we_pay_and_what_is_left_of_the_credits(db, client, monkeypatch):
    founder, other = make_user(db, name="Founder Fay"), make_user(db, name="Other Oz")
    monkeypatch.setattr(config, "OPENAI_USER_IDS", frozenset({founder.id}))
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(config, "OPENAI_CREDITS_USD", 1000.0)
    _spend(db, founder, "sol", "agent_loop.run", 0.50, n=4)          # $2.00 from the credits
    _spend(db, founder, "opus55", "agent_loop.run", 0.25)            # one reply Claude wrote for them
    _spend(db, founder, "opus55", "memory.extract", 0.10)            # the rest is Claude's, and is not counted as a reply
    _spend(db, other, "opus55", "agent_loop.run", 3.00)
    html = client.get("/admin/costs").get_data(as_text=True)
    assert "Who we pay" in html and "OpenAI credits left" in html
    assert "$998.00" in html and "$2.00 used of $1,000" in html
    assert "$2.00 of it from OpenAI credits" in html
    pay = html[html.index("Who we pay"):html.index("Where it goes")]
    assert "Founder Fay" in pay and "Other Oz" not in pay
    assert "4 on GPT-6.2 Sol, 1 on Claude Opus 5.5" in pay, "a reply Claude wrote for a listed person is visible"
    assert "$3.35" in pay, "Anthropic's seven days"
    # models are named, not shown as keys
    assert "GPT-6.2 Sol $2.00" in html and "Claude Opus 5.5 $3.35" in html and "opus55" not in html
    assert "every model call the backend makes (Anthropic and OpenAI)" in html


def test_the_costs_page_with_nobody_on_openai(db, client, monkeypatch):
    _spend(db, make_user(db, name="Only Ann"), "opus55", "agent_loop.run", 1.00)
    html = client.get("/admin/costs").get_data(as_text=True)
    assert "Who we pay" in html and "check-in decisions for: nobody" in html and "OpenAI credits left" not in html


def test_the_costs_page_says_when_a_listed_person_is_being_answered_by_claude(db, client, monkeypatch):
    founder = make_user(db, name="Founder Fay")
    monkeypatch.setattr(config, "OPENAI_USER_IDS", frozenset({founder.id}))
    monkeypatch.setattr(config, "OPENAI_API_KEY", None)
    assert "no OpenAI key on this server, so Claude is answering" in client.get("/admin/costs").get_data(as_text=True)


def test_the_person_page_says_who_writes_their_replies(db, client, monkeypatch):
    founder, other = make_user(db, name="Founder Fay"), make_user(db, name="Other Oz")
    monkeypatch.setattr(config, "OPENAI_USER_IDS", frozenset({founder.id}))
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-test")
    _spend(db, founder, "sol", "agent_loop.run", 0.75, n=2)
    _spend(db, founder, "opus55", "memory.extract", 0.10)
    page = client.get(f"/admin/user/{founder.id}").get_data(as_text=True)
    assert "Replies: GPT-6.2 Sol" in page and "$1.50 of the 30 days from OpenAI credits" in page
    brain = client.get(f"/admin/user/{founder.id}/debug?partial=1").get_data(as_text=True)
    assert "written by GPT-6.2 Sol (OpenAI, paid from credits)" in brain and "If OpenAI cannot answer, Claude does." in brain
    assert "<td>GPT-6.2 Sol</td>" in brain and "<td>Claude Opus 5.5</td>" in brain, "the spend table names the models"

    page = client.get(f"/admin/user/{other.id}").get_data(as_text=True)
    assert "Replies: GPT-6.2 Sol" not in page and "from OpenAI credits" not in page
    brain = client.get(f"/admin/user/{other.id}/debug?partial=1").get_data(as_text=True)
    assert "written by Claude Opus 5.5, like everyone" in brain

    # listed, but the key is gone: the page says Claude is answering
    monkeypatch.setattr(config, "OPENAI_API_KEY", None)
    assert "Listed for GPT-6.2 Sol, no key" in client.get(f"/admin/user/{founder.id}").get_data(as_text=True)


def test_the_people_list_marks_who_is_on_openai(db, client, monkeypatch):
    founder, _other = make_user(db, name="Founder Fay"), make_user(db, name="Other Oz")
    monkeypatch.setattr(config, "OPENAI_USER_IDS", frozenset({founder.id}))
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-test")
    html = client.get("/admin/people").get_data(as_text=True)
    assert html.count("Replies: GPT-6.2 Sol") == 1
