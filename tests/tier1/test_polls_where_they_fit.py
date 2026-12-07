"""Polls where they fit (POLLS_WHERE_THEY_FIT_ENABLED; founder, 2026-12-07).

Three weeks of production: 30 polls to six people, 17 tapped (usually within minutes); 19 coach-started questions
in words, 6 answered within six hours. After the 2026-12-05 ship no poll went out at all: "How's the thumb doing?",
"How'd the Aon deliverable go?" and "How'd the final critique go?" went out in words and none was answered, and two
of the six people were in a 14-day poll silence after three untapped polls.

  - a follow-up on something concrete they had on is a pick, and the coach is told so
  - the setup menu (calendar / course site / water reminders) goes out as a poll on iMessage
  - a run of untapped polls silences polls for five days, not fourteen
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_send_poll import _on, poll_ok, imessage_sends, _rows, _old_poll, ASK  # noqa: F401


@pytest.fixture(autouse=True)
def _fit(monkeypatch):
    monkeypatch.setattr(config, "POLLS_WHERE_THEY_FIT_ENABLED", True)


# ── a concrete follow-up is a pick ───────────────────────────────────────────

def test_the_coach_is_told_a_follow_up_on_something_concrete_is_a_pick():
    import heartbeat
    g = heartbeat._POLL_GUIDANCE_FIT
    assert "FOLLOW-UP ON SOMETHING CONCRETE" in g and "done / still on it / went badly" in g
    assert "quiet for weeks" in g                                          # the weekly low-pressure note stays words
    n = heartbeat._POLL_NUDGE_FIT
    assert "HOW SOMETHING CONCRETE WENT" in n and "call send_text again" in n
    assert heartbeat._polls_fit() is True


def test_the_voice_no_longer_reads_as_no_polls():
    import pathlib
    v2 = (pathlib.Path(__file__).resolve().parents[2] / "prompts" / "identity_v2.md").read_text()
    assert "ask it as a poll" in v2 and "it is not a menu" in v2 and "Open-ended is for when you want their words" in v2


def test_switched_off_the_guidance_is_as_before(monkeypatch):
    import heartbeat
    monkeypatch.setattr(config, "POLLS_WHERE_THEY_FIT_ENABLED", False)
    assert heartbeat._polls_fit() is False


# ── the setup menu as a poll ─────────────────────────────────────────────────

@pytest.fixture
def owed(monkeypatch):
    import connect_offers
    import setup_sequence as ss
    monkeypatch.setattr(config, "SETUP_SEQUENCE_ENABLED", True)
    monkeypatch.setattr(connect_offers, "first_offer_candidates",
                        lambda session, user, **kw: [("offer_link", "gcal", "x"), ("offer_text", "bcourses", "y")])
    monkeypatch.setattr(ss, "_water_due", lambda session, user: True)


def _done(db, **over):
    kw = dict(onboarding_step=3, name="Morgan", user_timezone="America/Los_Angeles", preferred_channel="imessage",
              occupation_kind="student", place_id="other", school="nyu",
              onboarding_completed_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5))
    kw.update(over)
    return make_user(db, **kw)


def test_on_imessage_the_menu_is_one_tap(db, owed, poll_ok, imessage_sends):
    import setup_sequence as ss
    from models import User
    u = _done(db)
    assert ss.run_step(u.id, "menu", trigger="inbound") == "menu:3:poll"
    phone, title, options = poll_ok[-1]
    assert options == ["Google calendar", "Canvas", "Water reminders", "Skip for now"] or \
        [o.lower() for o in options] == ["google calendar", "canvas", "water reminders", "skip for now"]
    kinds = [r.message_type for r in _rows(db, u.id, "out")]
    assert "poll" in kinds and "setup_menu" not in kinds
    assert ss._menu_sent(db, db.get(User, u.id)) is True                   # not sent a second time as text


def test_on_sms_it_stays_the_sentence(db, owed, poll_ok, sms_capture):
    import setup_sequence as ss
    u = _done(db, preferred_channel="sms")
    assert ss.run_step(u.id, "menu", trigger="inbound") == "menu:3"
    assert poll_ok == [] and any("connect any of these" in b.lower() for _p, b in sms_capture)


def test_someone_whose_polls_go_untapped_gets_the_sentence(db, owed, poll_ok, imessage_sends):
    import setup_sequence as ss
    u = _done(db)
    for t in ("one?", "two?", "three?"):
        _old_poll(db, u, t)
    n = len(poll_ok)
    assert ss.run_step(u.id, "menu", trigger="inbound") == "menu:3"
    assert len(poll_ok) == n and any("connect any of these" in b.lower() for _p, b in imessage_sends)


def test_switched_off_the_menu_is_the_sentence_as_before(db, owed, poll_ok, imessage_sends, monkeypatch):
    import setup_sequence as ss
    monkeypatch.setattr(config, "POLLS_WHERE_THEY_FIT_ENABLED", False)
    u = _done(db)
    assert ss.run_step(u.id, "menu", trigger="inbound") == "menu:3" and poll_ok == []


# ── the silence is five days, not fourteen ───────────────────────────────────

def test_a_run_of_untapped_polls_keeps_polls_off_for_five_days(db, poll_ok, monkeypatch):
    import agent_tools
    import polls
    assert polls.untapped_retry_days() == 5
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    for t in ("one?", "two?", "three?"):
        _old_poll(db, u, t, days=3)
    assert polls.untapped_streak(db, u.id) is True                          # three days in: still off
    v = make_user(db, preferred_channel="imessage", onboarding_step=3)
    for t in ("one?", "two?", "three?"):
        _old_poll(db, v, t, days=6)
    assert polls.untapped_streak(db, v.id) is False                         # six days in: one more try
    assert agent_tools.dispatch_tool("send_poll", ASK, v.id).startswith("ok:")
    monkeypatch.setattr(config, "POLLS_WHERE_THEY_FIT_ENABLED", False)
    assert polls.untapped_retry_days() == 14
    w = make_user(db, preferred_channel="imessage", onboarding_step=3)
    for t in ("one?", "two?", "three?"):
        _old_poll(db, w, t, days=6)
    assert polls.untapped_streak(db, w.id) is True                          # switched off: fourteen days, as before
