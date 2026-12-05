"""The confirm gate reads what they actually replied (build plan step 6.3, first part).

Today "confirmed" means the coach says so on a later message with matching details. Any later text
is enough: an unrelated question, or one typed before the read-back arrived. Only the prompt stops it.
(Check 23, item 2.)

With CONFIRM_READS_REPLY_ENABLED the gate looks at their texts since the read-back was staged:
  - a yes lets the write through
  - a no, or a yes with a change in it, does not
  - anything else does not ("what time does the gym close")
  - nothing from them since the read-back does not
And when their latest text is a plain yes to something staged, the coach's context says so in so many
words (simulated 2026-12-05: a "yep" got a thumbs-up and the save happened a message late).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

PROPOSAL = {"kind": "save_menu", "slot": "house menu", "name": "house menu"}


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "CONFIRM_READS_REPLY_ENABLED", True)


def _gate(u, *, confirmed, turn):
    from agent_tools import _confirm_gate
    return _confirm_gate(u.id, dict(PROPOSAL), confirmed=confirmed, message_id=turn, verb="saved", tool="save_menu",
                         reflect="save the house menu", match_keys=("name",), reflect_note="")


def _says(db, u, body, seconds_from_now=1, direction="in"):
    from models import Message
    m = Message(user_id=u.id, direction=direction, body=body, message_type="freeform",
                created_at=_utcnow() + timedelta(seconds=seconds_from_now))
    db.add(m)
    db.commit()
    return m.id


def _staged(db):
    u = make_user(db, onboarding_step=3)
    first = _says(db, u, "can u save this menu", seconds_from_now=-30)
    assert _gate(u, confirmed=False, turn=first).startswith("not saved yet")
    return u


@pytest.mark.parametrize("reply", ["yes", "yeah", "Yep!", "ya do it", "sure", "ok", "sounds good", "go ahead", "👍",
                                   "yes please", "correct", "thats right", "Liked “save the house menu?”", "bet", "do it"])
def test_a_yes_lets_it_through(db, reply):
    u = _staged(db)
    assert _gate(u, confirmed=True, turn=_says(db, u, reply)) is None


@pytest.mark.parametrize("reply", ["no", "nah dont", "wait", "actually make it the dinner one", "yes but call it frat menu",
                                   "not yet", "nvm", "hold on", "no thanks"])
def test_a_no_or_a_yes_with_a_change_does_not(db, reply):
    u = _staged(db)
    out = _gate(u, confirmed=True, turn=_says(db, u, reply))
    assert out and out.startswith("not saved") and ("no" in out or "change" in out)


@pytest.mark.parametrize("reply", ["what time does the gym close", "also i had a burrito for lunch", "lol"])
def test_an_unrelated_reply_does_not_confirm(db, reply):
    u = _staged(db)
    out = _gate(u, confirmed=True, turn=_says(db, u, reply))
    assert out and out.startswith("not saved") and "does not say yes" in out


def test_a_text_typed_before_the_read_back_does_not_confirm(db):
    u = make_user(db, onboarding_step=3)
    first = _says(db, u, "can u save this menu", seconds_from_now=-40)
    early = _says(db, u, "yes", seconds_from_now=-20)                      # sent before the coach had asked anything
    assert _gate(u, confirmed=False, turn=first).startswith("not saved yet")
    out = _gate(u, confirmed=True, turn=early)
    assert out and "nothing from them since" in out


def test_a_yes_after_an_aside_still_counts(db):
    u = _staged(db)
    _says(db, u, "oh wait what was on it again", seconds_from_now=1)
    assert _gate(u, confirmed=True, turn=_says(db, u, "ok yeah save it", seconds_from_now=3)) is None


def test_the_coach_is_told_when_their_latest_text_is_a_yes_to_something_staged(db):
    from agent_tools import render_pending_block
    u = _staged(db)
    assert "READS AS A YES" not in render_pending_block(u.id)
    _says(db, u, "yep")
    block = render_pending_block(u.id)
    assert "READS AS A YES" in block and "confirmed=true" in block and "before anything else" in block
    _says(db, u, "what time is it", seconds_from_now=5)
    assert "READS AS A YES" not in render_pending_block(u.id)


def test_switched_off_any_later_turn_confirms_as_today(db, monkeypatch):
    monkeypatch.setattr(config, "CONFIRM_READS_REPLY_ENABLED", False)
    u = _staged(db)
    assert _gate(u, confirmed=True, turn=_says(db, u, "what time does the gym close")) is None
