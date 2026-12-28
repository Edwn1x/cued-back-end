"""The first setup follow-up is light (founder, 2026-12-04: "replace with lighter follow up").

Live 2026-12-04 10:25 PT, users 102 and 103, each quiet for a day after one or two setup
answers: "u signed up to get in shape, so i know u want this. getting started is always the
hard part — i'm here, u just gotta lock in." A push, sent before either had committed to
anything. Across every real user, 6 of 39 answered that first nudge within a day.

Now: one bubble, no reminder of why they signed up, no "lock in", nothing owed; the one small
ask (today's food) stays, because the path a reply takes is built on it. The second and last
follow-up is unchanged. ONBOARDING_REENGAGE_LIGHT_ENABLED=false restores the old copy.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

import config
from tests.tier1.test_onboarding_reengage import PT_NOON_UTC, _msg, _pin_nudge, _sent, _stalled

PUSH = ("lock in", "u want this", "you want this", "signed up", "hard part", "if ur serious", "if you're serious")
SETUP_WORDS = ("height", "weight", "major", "steps", "split")


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "ONBOARDING_REENGAGE_ENABLED", True)
    monkeypatch.setattr(config, "ONBOARDING_REENGAGE_FIRST_HOURS", 20)
    monkeypatch.setattr(config, "ONBOARDING_REENGAGE_SECOND_HOURS", 72)
    monkeypatch.setattr(config, "ONBOARDING_REENGAGE_LIGHT_ENABLED", True)
    monkeypatch.setattr(config, "ONBOARDING_REENGAGE_MODEL_COPY_ENABLED", False)


def _light(text: str) -> None:
    low = text.lower()
    assert not any(p in low for p in PUSH), text
    assert not any(w in low for w in SETUP_WORDS), text
    assert text.count("?") == 1 and "!" not in text, text


def test_light_is_the_default():
    import importlib
    import os
    if os.getenv("ONBOARDING_REENGAGE_LIGHT_ENABLED") is None:
        assert importlib.import_module("config").ONBOARDING_REENGAGE_LIGHT_ENABLED in (True, False)
        src = open(os.path.join(os.path.dirname(config.__file__), "config.py")).read()
        assert 'os.getenv("ONBOARDING_REENGAGE_LIGHT_ENABLED", "true")' in src


def test_first_follow_up_is_one_bubble_one_small_ask_and_no_push(db, sms_capture):
    import onboarding_reengage as r
    _stalled(db, ago_h=24)
    assert r.sweep(now=PT_NOON_UTC) == 1
    out = _sent(sms_capture)
    assert len(out) == 1, out
    assert out[0].startswith("Hey Test, no rush") and "eaten so far today?" in out[0]
    _light(out[0])


def test_someone_who_never_replied_gets_the_same_tone(db, sms_capture):
    import onboarding_reengage as r
    _stalled(db, replied=False, ago_h=30)
    assert r.sweep(now=PT_NOON_UTC) == 1
    out = _sent(sms_capture)
    assert len(out) == 1 and out[0].startswith("Hey Test, it's cued") and "eaten" in out[0]
    _light(out[0])


def test_the_second_and_last_follow_up_is_unchanged(db, sms_capture):
    import onboarding_reengage as r
    u = _stalled(db, ago_h=24)
    assert r.sweep(now=PT_NOON_UTC) == 1
    _pin_nudge(u.id, PT_NOON_UTC)
    sms_capture.clear()
    assert r.sweep(now=PT_NOON_UTC + timedelta(hours=73)) == 1
    out = _sent(sms_capture)
    assert len(out) == 1 and "last one from me" in out[0] and "No stress if not" in out[0]
    assert r.sweep(now=PT_NOON_UTC + timedelta(hours=200)) == 0          # and never a third


def test_model_copy_must_be_light_or_the_template_goes_out(db, sms_capture, anthropic_stub, monkeypatch):
    import onboarding_reengage as r
    monkeypatch.setattr(config, "ONBOARDING_REENGAGE_MODEL_COPY_ENABLED", True)
    u = _stalled(db, ago_h=24)
    _msg(u.id, "in", "good, but busy and tired", 23.9, mtype="freeform")
    good = "hey Test, busy and tired is real, no rush on any of this. easiest thing: what have u eaten so far today? pic or text works"
    anthropic_stub.reply_with(lambda kw: good)
    assert r.sweep(now=PT_NOON_UTC) == 1
    assert _sent(sms_capture) == [good]
    brief = str(anthropic_stub.calls[-1]["messages"][0]["content"])
    assert "busy and tired" in brief and "ONE short bubble" in brief and "what have you eaten so far today?" in brief
    assert "u just gotta lock in" not in brief and "'u signed up so u want this' energy" not in brief

    # the old push, written by the model, is refused: the light template goes out instead
    for i, pushy in enumerate((
            "hey Test, u signed up to get in shape so u want this. what have u eaten so far today?",
            "hey Test, getting started is the hard part, u just gotta lock in. what have u eaten so far today?",
            "hey Test, no rush\n---\nwhat have u eaten so far today?",                       # two bubbles
            "hey Test, no rush. u free later? what have u eaten so far today?")):            # two questions
        v = _stalled(db, ago_h=24, phone=f"+1555044{i:04d}")
        sms_capture.clear()
        anthropic_stub.reply_with(lambda kw, t=pushy: t)
        assert r.sweep(now=PT_NOON_UTC) == 1, pushy
        out = _sent(sms_capture)
        assert len(out) == 1 and out[0].startswith("Hey Test, no rush on the setup stuff"), (pushy, out)
        _light(out[0])


def test_valid_first_nudge_light_rules():
    from onboarding_reengage import valid_first_nudge
    assert valid_first_nudge("hey Ben, no rush on any of this. what have u eaten so far today?")
    assert not valid_first_nudge("hey Ben, u signed up to build muscle. what have u eaten so far today?")
    assert not valid_first_nudge("hey Ben, u just gotta lock in. what have u eaten so far today?")
    assert not valid_first_nudge("hey Ben, no rush. what's ur height and weight?")                    # a setup question
    assert not valid_first_nudge("hey Ben, no rush, start whenever")                                   # no ask
    assert not valid_first_nudge("hey Ben, no rush. ready to start?")                                  # not the food ask
    assert not valid_first_nudge("hey Ben, no rush! what have u eaten today?")                         # exclamation
    assert not valid_first_nudge("hey Ben, " + "x" * 260 + " what did u eat?")                         # too long


def test_flag_off_is_the_old_copy(db, sms_capture, monkeypatch):
    import onboarding_reengage as r
    monkeypatch.setattr(config, "ONBOARDING_REENGAGE_LIGHT_ENABLED", False)
    _stalled(db, ago_h=24)
    assert r.sweep(now=PT_NOON_UTC) == 1
    out = _sent(sms_capture)
    assert out[0].startswith("Hey Test, you signed up to") and "lock in" in out[0]
