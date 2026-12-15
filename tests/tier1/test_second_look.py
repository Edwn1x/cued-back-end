"""A second look before a text goes out (second_look.py, agent_loop tool check).

Founder 2026-12-14: "why is the coach not reviewing it and verifying its correct before it sends it out?"
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user

RECAP = ("𝗙𝗢𝗢𝗗\n• protein pastry and SmartSweets at 6pm\n• protein 90g short of target\n• 380 of 1,850 cal\n\n"
         "𝗧𝗢𝗠𝗢𝗥𝗥𝗢𝗪\n• protein at breakfast, 30g or more")


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "SECOND_LOOK_ENABLED", True)
    monkeypatch.setattr(config, "FOCUS_HONOURED_ENABLED", True)


def _fake_call(monkeypatch, reply, seen):
    import workouts.review as review

    def fake(user_id, site, system, instruction, max_tokens=1500):
        seen.append((site, instruction))
        return reply
    monkeypatch.setattr(review, "_call", fake)


def test_off_sends_the_text_untouched(db, monkeypatch):
    import second_look
    monkeypatch.setattr(config, "SECOND_LOOK_ENABLED", False)
    seen = []
    _fake_call(monkeypatch, "changed", seen)
    u = make_user(db)
    assert second_look.check(u.id, RECAP, "nightly recap") == RECAP and seen == []


def test_the_recap_is_read_against_what_the_coach_knows(db, on, monkeypatch):
    import second_look
    seen = []
    fixed = RECAP.replace("• protein 90g short of target\n• 380 of 1,850 cal\n", "• 380 cal in so far\n")
    _fake_call(monkeypatch, fixed, seen)
    u = make_user(db, workout_days="4", confirmed_training_days="sun",
                  features_introduced={"left_out": {"food": {"words": "just workouts", "at": "2026-12-13T12:00:00"}}})
    out = second_look.check(u.id, RECAP, "nightly recap")
    assert out == fixed
    site, instr = seen[0]
    assert site == "second_look.nightly recap"
    assert RECAP.strip() in instr
    assert "WHAT THEY ASKED YOU TO LEAVE OUT" in instr               # the leave-out
    assert "None named (they said 4 a week)" in instr                # a stray 'sun' is not their week
    assert "## NOW" in instr
    assert "a day judged before it is over for them" in instr


@pytest.mark.parametrize("reply", ["", "   "])
def test_an_empty_look_sends_the_original(db, on, monkeypatch, reply):
    import second_look
    _fake_call(monkeypatch, reply, [])
    u = make_user(db)
    assert second_look.check(u.id, RECAP, "nightly recap") == RECAP


def test_a_look_that_loses_the_layout_or_grows_is_refused(db, on, monkeypatch):
    import second_look
    u = make_user(db)
    _fake_call(monkeypatch, "Nice day, keep it up.", [])
    assert second_look.check(u.id, RECAP, "nightly recap") == RECAP          # turned into prose
    one = "𝗙𝗢𝗢𝗗\n• protein pastry and SmartSweets at 6pm"
    _fake_call(monkeypatch, one, [])
    assert second_look.check(u.id, RECAP, "nightly recap") == one            # a section taken out is a fix
    _fake_call(monkeypatch, RECAP + "\n" + "x" * 400, [])
    assert second_look.check(u.id, RECAP, "nightly recap") == RECAP


def test_a_failed_look_sends_the_original(db, on, monkeypatch):
    import second_look
    import workouts.review as review

    def boom(*a, **k):
        raise RuntimeError("api down")
    monkeypatch.setattr(review, "_call", boom)
    u = make_user(db)
    assert second_look.check(u.id, RECAP, "nightly recap") == RECAP


def test_tool_results_that_say_not_done_are_found():
    from agent_loop import _tool_results_not_done
    msgs = [{"role": "user", "content": "hi"},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "a", "content": "ok: saved squat 60×10, leg press 160×10. NOT saved: hip abduction machine, cable kickback."},
                {"type": "tool_result", "tool_use_id": "b", "content": "ok: logged 2 eggs"},
                {"type": "tool_result", "tool_use_id": "c", "content": "error: user not found"}]}]
    found = _tool_results_not_done(msgs)
    assert len(found) == 2
    assert "NOT saved: hip abduction machine" in found[0] and found[1].startswith("error")
    assert _tool_results_not_done([{"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "b", "content": "ok: logged 2 eggs, nothing is not done"}]}]) == []


def _last_user_text(kw) -> str:
    last = kw["messages"][-1]
    return last["content"] if last["role"] == "user" and isinstance(last["content"], str) else ""


def test_a_reply_that_claims_what_a_tool_did_not_do_gets_one_look(db, anthropic_stub, monkeypatch):
    """The live shape (user 108, 12-13): the lift tool saved two of four, the draft claimed four."""
    from tests._fake_anthropic import ToolUse
    from agent_loop import run_agent_loop
    monkeypatch.setattr(config, "SECOND_LOOK_ENABLED", True)
    user = make_user(db)
    calls = []

    def handler(kw):
        calls.append(_last_user_text(kw))
        last = kw["messages"][-1]
        if "code check — NOT from the user" in _last_user_text(kw):
            return "Saved squat 60 and leg press 160. Abduction and kickbacks aren't on your card yet."
        if last["role"] == "user" and isinstance(last["content"], list) and last["content"] \
                and last["content"][0].get("type") == "tool_result":
            return "I've saved those: squat 60, leg press 160, abduction 100 and cable kickbacks 20."
        return ToolUse("set_lift_anchors", {"lifts": [{"exercise": "squat", "weight": 60, "reps": 10},
                                                      {"exercise": "leg press", "weight": 160, "reps": 10},
                                                      {"exercise": "hip abduction machine", "weight": 100},
                                                      {"exercise": "cable kickback", "weight": 20}]})

    anthropic_stub.reply_with(handler)
    out = run_agent_loop(user, "squats with 60lbs 100lb leg opening 20lb cable kick backs 160lb leg press", "freeform")
    nudge = [t for t in calls if "code check — NOT from the user" in t]
    assert len(nudge) == 1
    assert "NOT saved: hip abduction machine, cable kickback" in nudge[0]
    assert "abduction 100" not in out.lower() and "aren't on your card yet" in out


def test_a_clean_turn_gets_no_extra_call(db, anthropic_stub, monkeypatch):
    from tests._fake_anthropic import ToolUse
    from agent_loop import run_agent_loop
    monkeypatch.setattr(config, "SECOND_LOOK_ENABLED", True)
    user = make_user(db)
    calls = []

    def handler(kw):
        calls.append(_last_user_text(kw))
        last = kw["messages"][-1]
        if last["role"] == "user" and isinstance(last["content"], list) and last["content"] \
                and last["content"][0].get("type") == "tool_result":
            return "Saved, your squat starts at 60."
        return ToolUse("set_lift_anchors", {"lifts": [{"exercise": "squat", "weight": 60, "reps": 10}]})

    anthropic_stub.reply_with(handler)
    run_agent_loop(user, "i squat 60 for 10", "freeform")
    assert not any("code check — NOT from the user" in t for t in calls)
