"""Who answers a live run (tests/live_provider.py).

Founder, 2026-12-28: "can we switch all testing over to the openAI credits so that my claude credits only get used
for the actual users". What is checked here, with nothing live:

  1. a live run is answered by OpenAI unless CUED_LIVE_PROVIDER names Claude
  2. the credits key is found in the environment, then the workspace's .env, then the file every workspace shares
  3. a live run with no OpenAI key says so and is not handed to Claude; a run on Claude by name needs no OpenAI key
  4. an OpenAI-answered run gets production's reply effort and a patient retry count, unless they were set
  5. the count at the end of a run: both sides' calls and dollars, the turns Claude wrote for OpenAI, and the stop
     when OpenAI refuses the real key (a made-up key in a test of the hand-over stops nothing)
  6. the release check keeps each provider's last run apart; the meal script puts a named Claude model on Claude
  7. a saved real moment's context reaches OpenAI too (it was swapped in on the way to Claude only)
  8. a live run waits as long as OpenAI says before asking again, never less than a doubling pause, at most a minute
"""
from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from tests import live_provider


def test_openai_answers_unless_claude_is_named():
    assert live_provider.name({}) == "openai"
    assert live_provider.name({"CUED_LIVE_PROVIDER": "openai"}) == "openai"
    assert live_provider.name({"CUED_LIVE_PROVIDER": " Claude "}) == "claude"
    assert live_provider.name({"CUED_LIVE_PROVIDER": "anthropic"}) == "claude"
    assert live_provider.name({"CUED_LIVE_PROVIDER": "something else"}) == "openai"


def test_the_key_is_found_in_order(tmp_path):
    shared = tmp_path / "shared_key"
    shared.write_text("sk-shared\n")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-dotenv\n")
    where = {"CUED_OPENAI_KEY_FILE": str(shared)}
    assert live_provider.openai_key({**where, "OPENAI_API_KEY": "sk-env"}, tmp_path) == "sk-env"
    assert live_provider.openai_key(dict(where), tmp_path) == "sk-dotenv"
    (tmp_path / ".env").unlink()
    assert live_provider.openai_key(dict(where), tmp_path) == "sk-shared"
    assert live_provider.openai_key({"CUED_OPENAI_KEY_FILE": str(tmp_path / "none")}, tmp_path) is None


def test_no_key_is_said_and_claude_by_name_needs_none(tmp_path):
    nowhere = {"CUED_OPENAI_KEY_FILE": str(tmp_path / "none")}
    env = dict(nowhere)
    missing = live_provider.prepare(env, tmp_path)
    assert missing and "CUED_LIVE_PROVIDER=claude" in missing and "OPENAI_API_KEY" not in env
    env = {**nowhere, "CUED_LIVE_PROVIDER": "claude"}
    assert live_provider.prepare(env, tmp_path) is None
    assert env["CUED_LIVE_PROVIDER"] == "claude" and "AGENT_LOOP_EFFORT" not in env and "OPENAI_API_KEY" not in env


def test_an_openai_run_gets_the_key_effort_and_patience(tmp_path):
    shared = tmp_path / "shared_key"
    shared.write_text("sk-shared")
    env = {"CUED_OPENAI_KEY_FILE": str(shared)}
    assert live_provider.prepare(env, tmp_path) is None
    assert env["CUED_LIVE_PROVIDER"] == "openai" and env["OPENAI_API_KEY"] == "sk-shared"
    assert env["AGENT_LOOP_EFFORT"] == "medium" and env["OPENAI_MAX_RETRIES"] == "12"
    # what was already said stands, in the environment or in the workspace's .env
    env = {"CUED_OPENAI_KEY_FILE": str(shared), "AGENT_LOOP_EFFORT": "low"}
    (tmp_path / ".env").write_text("OPENAI_MAX_RETRIES=3\n")
    live_provider.prepare(env, tmp_path)
    assert env["AGENT_LOOP_EFFORT"] == "low" and "OPENAI_MAX_RETRIES" not in env


def test_the_count_at_the_end_of_a_run():
    spend = live_provider.Spend()
    assert not spend.any()
    spend.openai_call({"usage": {"input_tokens": 1_000_000, "output_tokens": 0}})          # $2 a million in
    spend.claude_call("claude-haiku-5-5", SimpleNamespace(usage=SimpleNamespace(
        input_tokens=1_000_000, output_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0)), "memory.py")
    spend.claude_call("claude-haiku-5-5", object(), "memory.py")                           # a stream: counted, no usage
    spend.hand_over("tests/tier2/test_x.py::test_y", "agent_loop.run", 429, "rate_limit_exceeded", real_key=True)
    assert spend.any() and spend.stop is None, "a busy minute is a hand-over, not the end of the run"
    assert round(spend.openai["usd"], 2) == 2.00 and round(spend.claude["usd"], 2) == 0.10
    text = "\n".join(spend.lines("openai"))
    assert "OpenAI (the credits key)" in text and "1 calls   $2.00" in text
    assert "2 calls   $0.10" in text and "2  memory.py claude-haiku-5-5" in text
    assert "1 turn(s) OpenAI could not answer were written by Claude" in text and "test_x.py::test_y" in text
    # several pytest runs of one release check add up
    total = live_provider.Spend()
    total.add(spend.as_dict())
    total.add(spend.as_dict())
    assert total.openai["calls"] == 2 and total.claude["by"]["memory.py claude-haiku-5-5"] == 4 and len(total.handed) == 2
    assert "asked for by CUED_LIVE_PROVIDER=claude" in "\n".join(live_provider.Spend().lines("claude"))


def test_the_real_key_refused_ends_the_run_and_a_made_up_one_does_not():
    spend = live_provider.Spend()
    spend.hand_over("t", "agent_loop.run", 401, "invalid_api_key", real_key=False)
    assert spend.stop is None, "a test of the hand-over uses a made-up key on purpose"
    spend.hand_over("t", "agent_loop.run", 429, "insufficient_quota", real_key=True)
    assert spend.stop and "paid for by Claude" in spend.stop


def test_each_provider_keeps_its_own_last_run():
    from scripts import release_check
    assert release_check.saved_as("core", "claude") == "core", "Claude's runs keep the name they always had"
    assert release_check.saved_as("core", "openai") == "core-openai"


def test_the_meal_script_puts_a_named_claude_model_on_claude():
    from scripts import meal_truth
    args = argparse.Namespace
    assert meal_truth.provider(args(provider=None, model=None), {}) == "openai"
    assert meal_truth.provider(args(provider=None, model="claude-sonnet-5-6"), {}) == "claude"
    assert meal_truth.provider(args(provider="anthropic", model=None), {}) == "claude"
    assert meal_truth.provider(args(provider="openai", model="claude-sonnet-5-6"), {}) == "openai"
    assert meal_truth.provider(args(provider=None, model=None), {"CUED_LIVE_PROVIDER": "claude"}) == "claude"


def test_a_saved_moments_context_reaches_openai(monkeypatch):
    pytest.importorskip("time_machine")              # the moments module needs it; CI does not install it
    import config
    import openai_bridge
    from tests.tier2 import test_release_moments as moments
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk-test")
    sent = []

    def post(body):
        sent.append(body)
        return 200, {"status": "completed", "output": [], "usage": {}}, {}
    monkeypatch.setattr(openai_bridge, "_post", post)
    moments.use_saved_context(monkeypatch, "THE PAGE PRODUCTION SAVED")
    openai_bridge.create(system=[{"type": "text", "text": "standing", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
                                 {"type": "text", "text": f"about them\n{moments.MARK}"}],
                         messages=[{"role": "user", "content": "hi"}], max_tokens=100)
    body = str(sent[0])
    assert "THE PAGE PRODUCTION SAVED" in body and moments.MARK not in body


def test_a_live_run_waits_as_long_as_openai_says():
    wait = live_provider.patient_wait
    assert wait({}, 0, jitter=0) == 2.0 and wait({}, 2, jitter=0) == 8.0 and wait({}, 9, jitter=0) == 30.0
    assert wait({"retry-after-ms": "12500"}, 0, jitter=0) == 12.5
    assert wait({"retry-after": "20"}, 0, jitter=0) == 20.0
    assert wait({"x-ratelimit-reset-tokens": "22.526s"}, 0, jitter=0) == 22.526
    assert wait({"x-ratelimit-reset-tokens": "1m2.5s"}, 0, jitter=0) == 60.0, "at most a minute"
    assert wait({"x-ratelimit-reset-tokens": "350ms"}, 3, jitter=0) == 16.0, "never less than the doubling pause"
    assert wait({"retry-after": "soon"}, 1, jitter=0) == 4.0
    assert 2.0 <= wait({}, 0) <= 5.0, "a little apart from the other chats' runs"
    assert live_provider._seconds("6ms") == 0.006 and live_provider._seconds("") is None
