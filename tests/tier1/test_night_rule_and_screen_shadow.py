"""
Two check-in changes from the cost read (founder, 2026-12-17).

Check-in decisions are 38% of model spend: 910 a week reach the model, 89 become texts.

1. THE NIGHT RULE. 76 of those decisions ran between midnight and 6am the person's own time with nothing
   from them in the last 90 minutes, and not one became a text (scripts/heartbeat_replay.py: skips 76,
   silences 0 of 89). These are night owls whose own sleep time on file is 3-4am, so quiet hours had not
   started. Now a code guardrail: in that window the model is only asked when they have texted in the last
   90 minutes. It gates the check-in decision only. The recap, promised follow-ups and offers ask the shared
   guardrail_reason, which does not carry it; and the window ends at their own wake time when that is
   before 6 (a 5am riser's morning open is not held to 6).

2. A CHEAPER FIRST PASS, IN SHADOW. No broad code rule is safe (skipping "nothing new" moments would
   silence 23 of 89 texts). The open question is whether a much cheaper model could answer the yes/no
   first and pass only the maybes on. So, in shadow: before the real decision the cheap model is shown the
   same request and its choice is recorded on the tick. The real decision is untouched. Pass mark, agreed
   before the run: it should stay silent on almost none of the ticks where the coach really texted.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests._fake_anthropic import ToolUse
from tests.factories import make_user

LA = ZoneInfo("America/Los_Angeles")


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _at_local(hour, minute=0):
    """Today at this Pacific wall-clock time, as an aware instant."""
    return datetime.now(LA).replace(hour=hour, minute=minute, second=0, microsecond=0)


def _night_owl(db, **over):
    """Someone whose own sleep time is 3:30am: standing quiet hours have not started at 1am."""
    return make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles", sleep_time="03:30", wake_time="12:30", **over)


def _texted(db, user, at):
    from models import Message
    db.add(Message(user_id=user.id, direction="in", body="still up", message_type="freeform",
                   created_at=at.astimezone(timezone.utc).replace(tzinfo=None)))
    db.commit()


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "HEARTBEAT_NIGHT_GUARD_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_ACTIVE_CONVO_MINUTES", 0)      # so a recent text is not "active conversation"


def _reason(db, user, now, *, shared=False):
    """Why the check-in decision is not made at `now` (what heartbeat_tick asks), or None.
    `shared=True`: only the guardrails every proactive sender asks."""
    import heartbeat
    from models import get_session, User
    s = get_session()
    try:
        u = s.get(User, user.id)
        reason = heartbeat.guardrail_reason(u, s, now=now)
        return reason if shared else (reason or heartbeat.night_reason(u, s, now=now))
    finally:
        s.close()


# ── 1. the night rule ────────────────────────────────────────────────────────

@pytest.mark.parametrize("hour", [0, 1, 3, 5])
def test_no_look_in_the_small_hours_when_they_have_not_texted(db, hour):
    u = _night_owl(db)
    assert _reason(db, u, _at_local(hour, 20)) == "night_hours"


def test_someone_who_just_texted_is_still_looked_at(db):
    u = _night_owl(db)
    now = _at_local(1, 20)
    _texted(db, u, now - timedelta(minutes=40))
    assert _reason(db, u, now) != "night_hours"


def test_a_text_from_two_hours_ago_does_not_keep_the_window_open(db):
    u = _night_owl(db)
    now = _at_local(1, 20)
    _texted(db, u, now - timedelta(minutes=120))
    assert _reason(db, u, now) == "night_hours"


@pytest.mark.parametrize("hour", [6, 13, 23])
def test_the_rest_of_the_day_is_untouched(db, hour):
    u = _night_owl(db)
    assert _reason(db, u, _at_local(hour, 20)) != "night_hours"


def test_it_is_their_own_clock_not_ours(db):
    u = make_user(db, onboarding_step=3, user_timezone="America/New_York", sleep_time="03:30", wake_time="12:30")
    assert _reason(db, u, _at_local(22, 30)) == "night_hours", "10:30pm Pacific is 1:30am for them"


def test_the_switch_turns_it_off(db, monkeypatch):
    monkeypatch.setattr(config, "HEARTBEAT_NIGHT_GUARD_ENABLED", False)
    u = _night_owl(db)
    assert _reason(db, u, _at_local(1, 20)) != "night_hours"


def test_an_early_risers_morning_starts_at_their_own_wake_time(db):
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles", sleep_time="21:30", wake_time="05:00")
    assert _reason(db, u, _at_local(5, 20)) != "night_hours", "their day has started"
    assert _reason(db, u, _at_local(3, 0)) in ("night_hours", "quiet_hours_standing"), "and before it, nothing"


def test_the_recap_promises_and_offers_do_not_inherit_it(db):
    """They ask guardrail_reason; the night rule was measured on check-in decisions only."""
    u = _night_owl(db)
    assert _reason(db, u, _at_local(1, 20), shared=True) != "night_hours"


def test_the_tick_itself_never_reaches_the_model(db, anthropic_stub, monkeypatch):
    import heartbeat
    from models import HeartbeatTick
    u = _night_owl(db)
    asked = []
    anthropic_stub.reply_with(lambda kw: asked.append(kw.get("model")) or ToolUse("stay_silent", {"reason": "x"}))
    real_ref = heartbeat._ref
    monkeypatch.setattr(heartbeat, "_ref", lambda now=None: real_ref(now or _at_local(1, 20)))   # the tick's clock
    heartbeat.heartbeat_tick(u.id)
    db.expire_all()
    assert asked == [], "no model call of any kind"
    assert db.query(HeartbeatTick).filter_by(user_id=u.id).one().reason == "guardrail:night_hours"


# ── 2. the cheaper first pass, in shadow ─────────────────────────────────────

SCREEN = "claude-haiku-5-5"


@pytest.fixture
def shadow(monkeypatch):
    monkeypatch.setattr(config, "HEARTBEAT_SCREEN_SHADOW", True)
    monkeypatch.setattr(config, "HEARTBEAT_SCREEN_MODEL", SCREEN)
    monkeypatch.setattr(config, "HEARTBEAT_WEB_SEARCH", True)


def _decide(db, anthropic_stub, *, screen, real):
    """Run one decision. `screen` / `real` are what each model answers (a ToolUse, text, or an Exception)."""
    import heartbeat
    user = make_user(db, onboarding_step=3)
    calls = []

    def reply(kw):
        if kw.get("max_tokens") == 0:
            return None
        which = "screen" if kw.get("model") == SCREEN else "real"
        calls.append({"which": which, "tools": [t.get("name") for t in kw.get("tools") or []],
                      "types": [t.get("type") for t in kw.get("tools") or []], "system": kw.get("system")})
        ans = screen if which == "screen" else real
        if isinstance(ans, Exception):
            raise ans
        return ans
    anthropic_stub.reply_with(reply)
    spoke, payload, search = heartbeat.decide(user.id, allow_skip=False)
    return spoke, payload, search, calls


def test_the_cheap_model_is_asked_first_and_its_choice_is_recorded(db, anthropic_stub, shadow):
    spoke, _payload, search, calls = _decide(db, anthropic_stub, screen=ToolUse("stay_silent", {"reason": "nothing new"}),
                                             real=ToolUse("stay_silent", {"reason": "x"}))
    assert [c["which"] for c in calls] == ["screen", "real"]
    assert search["screen_verdict"] == "silent" and spoke is False


def test_the_real_decision_does_not_depend_on_it(db, anthropic_stub, shadow):
    """The case the shadow exists to count: the cheap model would have stayed quiet, the coach texted."""
    spoke, payload, search, _calls = _decide(db, anthropic_stub, screen=ToolUse("stay_silent", {"reason": "nothing new"}),
                                             real=ToolUse("send_text", {"message": "what did you have for lunch?"}))
    assert spoke is True and "lunch" in payload
    assert search["screen_verdict"] == "silent"


def test_anything_but_a_clear_silence_counts_as_pass_it_on(db, anthropic_stub, shadow):
    for ans in (ToolUse("send_text", {"message": "hey"}), "not sure, maybe check in"):
        _s, _p, search, _c = _decide(db, anthropic_stub, screen=ans, real=ToolUse("stay_silent", {"reason": "x"}))
        assert search["screen_verdict"] == "speak"


def test_the_cheap_model_sees_the_same_request_minus_what_it_cannot_run(db, anthropic_stub, shadow):
    _s, _p, _search, calls = _decide(db, anthropic_stub, screen=ToolUse("stay_silent", {"reason": "x"}),
                                     real=ToolUse("stay_silent", {"reason": "x"}))
    screen, real = calls
    assert [b["text"] for b in screen["system"]] == [b["text"] for b in real["system"]], "the same words"
    assert {"send_text", "stay_silent"} <= set(screen["tools"])
    assert "web_search" not in screen["tools"], "a server tool the cheap model does not have"
    assert "web_search" in real["tools"], "and the real decision keeps it"


def test_a_failed_screen_never_costs_the_tick(db, anthropic_stub, shadow):
    spoke, payload, search, calls = _decide(db, anthropic_stub, screen=RuntimeError("model unavailable"),
                                            real=ToolUse("send_text", {"message": "morning"}))
    assert spoke is True and payload and search["screen_verdict"] == "error"
    assert [c["which"] for c in calls] == ["screen", "real"]


def test_off_means_no_extra_call(db, anthropic_stub, monkeypatch):
    monkeypatch.setattr(config, "HEARTBEAT_SCREEN_SHADOW", False)
    _s, _p, search, calls = _decide(db, anthropic_stub, screen=ToolUse("stay_silent", {"reason": "x"}),
                                    real=ToolUse("stay_silent", {"reason": "x"}))
    assert [c["which"] for c in calls] == ["real"] and "screen_verdict" not in search


def test_the_verdict_is_kept_on_the_tick(db, shadow):
    import heartbeat
    from models import HeartbeatTick
    u = make_user(db, onboarding_step=3)
    heartbeat._log_tick(u.id, False, "nothing new", None, {"screen_verdict": "silent"})
    db.expire_all()
    assert db.query(HeartbeatTick).filter_by(user_id=u.id).one().screen_verdict == "silent"


def test_its_spend_is_priced_as_the_cheap_model(db):
    from cost_tracking import _model_key, compute_cost

    class U:
        input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens = 1_000_000, 0, 0, 0
    assert _model_key(SCREEN) == "haiku55"
    assert compute_cost("haiku55", U()) == pytest.approx(0.10)
    assert _model_key("claude-haiku-4-5-20251001") == "haiku", "the older haiku keeps its own price"
