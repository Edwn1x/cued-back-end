"""
Opus 4.8 → Opus 5.5 (2026-10-26, lever 4 of the cost pass): a model-id change plus
pricing. The request surface was already 5.5-compatible (adaptive thinking, explicit
effort, no forced tool_choice, no thinking replay across turns); these pin what the
migration touched and the pricing the tracker now applies.
"""

from __future__ import annotations

import types


def test_default_models_are_sonnet_5_6():
    """2026-12-25: the coach moved from Opus 5.5 to Sonnet 5.6 (config.py says what was measured)."""
    import config
    assert config.AGENT_LOOP_MODEL == "claude-sonnet-5-6"
    assert config.COACH_MODEL == "claude-sonnet-5-6"


def test_sonnet_5_6_has_its_own_price_and_cache_read_rate():
    import config
    from cost_tracking import _model_key, compute_cost
    assert _model_key("claude-sonnet-5-6") == "sonnet55" and _model_key("claude-sonnet-5-5") == "sonnet55"
    assert _model_key("claude-sonnet-5") == "sonnet", "Sonnet 5 keeps its own cache-read rate"
    assert len("sonnet55") <= 10, "token_usage.model is VARCHAR(10)"
    p = config.MODEL_PRICING["sonnet55"]
    assert (p["input"], p["output"], p["cache_read"]) == (2.00, 10.00, 0.05)
    assert abs(compute_cost("sonnet55", _usage(inp=1_000_000)) - 2.00) < 1e-9
    assert abs(compute_cost("sonnet55", _usage(out=1_000_000)) - 10.00) < 1e-9
    assert abs(compute_cost("sonnet55", _usage(cr=1_000_000)) - 0.10) < 1e-9, "cache reads at $0.10/M"
    assert abs(compute_cost("sonnet55", _usage(cc=1_000_000)) - 2.50) < 1e-9, "5-min write 1.25× of $2"
    assert abs(compute_cost("sonnet", _usage(cr=1_000_000)) - 0.20) < 1e-9


def test_model_key_separates_opus_5_5_from_older_opus():
    from cost_tracking import _model_key
    assert _model_key("claude-opus-5-5") == "opus55"
    assert _model_key("claude-opus-4-8") == "opus"
    assert _model_key("claude-opus-5") == "opus"
    assert _model_key("claude-sonnet-5") == "sonnet"
    assert _model_key("claude-haiku-4-5-20251001") == "haiku"
    assert len("opus55") <= 10, "token_usage.model is VARCHAR(10)"


def _usage(inp=0, cc=0, cr=0, out=0):
    return types.SimpleNamespace(input_tokens=inp, cache_creation_input_tokens=cc,
                                 cache_read_input_tokens=cr, output_tokens=out)


def test_opus_5_5_pricing_and_cache_read_rate():
    import config
    from cost_tracking import compute_cost
    p = config.MODEL_PRICING["opus55"]
    assert (p["input"], p["output"], p["cache_read"]) == (4.00, 20.00, 0.05)
    assert abs(compute_cost("opus55", _usage(inp=1_000_000)) - 4.00) < 1e-9
    assert abs(compute_cost("opus55", _usage(out=1_000_000)) - 20.00) < 1e-9
    assert abs(compute_cost("opus55", _usage(cr=1_000_000)) - 0.20) < 1e-9, "cache reads at $0.20/M"
    assert abs(compute_cost("opus55", _usage(cc=1_000_000)) - 5.00) < 1e-9, "5-min write 1.25× of $4"
    # older Opus rows keep the old rates (as-charged history stays correct)
    assert abs(compute_cost("opus", _usage(cr=1_000_000)) - 0.50) < 1e-9


def test_request_surface_is_5_5_compatible(db, monkeypatch, anthropic_stub):
    """No thinking budgets, no disabled thinking, no forced tool_choice on the hot paths."""
    from tests.factories import make_user
    from agent_loop import run_agent_loop
    import heartbeat, config
    user = make_user(db)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [user.phone])
    seen = []

    def handler(kw):
        seen.append(kw)
        from tests._fake_anthropic import ToolUse
        return ToolUse("stay_silent", {"reason": "x"}) if "stay_silent" in str(kw.get("tools")) else "ok"
    anthropic_stub.reply_with(handler)
    run_agent_loop(user, "hey", "freeform")
    heartbeat.decide(user.id)
    assert len(seen) >= 2
    for kw in seen:
        assert kw.get("model") == config.AGENT_LOOP_MODEL == "claude-sonnet-5-6"
        assert kw.get("thinking") == {"type": "adaptive"}
        assert "budget_tokens" not in str(kw.get("thinking"))
        assert kw.get("output_config", {}).get("effort") in ("low", "medium", "high")
        assert kw.get("tool_choice") in (None, {"type": "auto"})


def test_reply_effort_is_a_setting(db, monkeypatch, anthropic_stub):
    """How hard the coach thinks before a reply comes from config.AGENT_LOOP_EFFORT, on every call of the turn
    (2026-12-17: at low it answered a portion question and never looked up the restaurant named beside it)."""
    from tests.factories import make_user
    from tests._fake_anthropic import ToolUse
    from agent_loop import run_agent_loop
    import config
    assert config.AGENT_LOOP_EFFORT in ("low", "medium", "high")
    for effort in ("low", "medium"):
        monkeypatch.setattr(config, "AGENT_LOOP_EFFORT", effort)
        user = make_user(db)
        seen = []

        def handler(kw):
            seen.append(kw)
            return ToolUse("remember", {"content": "likes fish", "category": "food_preferences"}) if len(seen) == 1 else "ok"
        anthropic_stub.reply_with(handler)
        run_agent_loop(user, "hey", "freeform")
        assert len(seen) >= 2, "a tool call makes a second request in the same turn"
        assert all(kw["output_config"] == {"effort": effort} for kw in seen)


def test_heartbeat_names_a_refusal(db, monkeypatch, anthropic_stub):
    import heartbeat, config
    from tests.factories import make_user
    user = make_user(db)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [user.phone])

    from tests._fake_anthropic import _Response

    def refused(kw):
        r = _Response("")
        r.content = []                     # declined before any output
        r.stop_reason = "refusal"
        r.stop_details = types.SimpleNamespace(type="refusal", category="cyber")
        return r
    anthropic_stub.reply_with(refused)
    spoke, payload, _ = heartbeat.decide(user.id)
    assert spoke is False and payload.startswith("refusal:cyber")
