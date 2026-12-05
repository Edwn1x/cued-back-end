"""How the coach coaches, taken from how one-on-one online coaches work.

Founder, 2026-12-04, with his notes on a one-on-one online coach's method: "lets take what we can
and use it for our ai coach". What carried over is in prompts/coaching.md: the plan fits the person,
habits over a number, nobody "locks in", the scale lies daily, logging is the daily win, be straight
with them, know what they have tried, a week is the unit, start small. It rides at the end of the
identity every surface loads, behind COACHING_PRINCIPLES_ENABLED.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


@pytest.fixture
def fresh_prompts(monkeypatch):
    """The prompt files are read once per process; these tests read them again under each setting."""
    import agent_loop
    monkeypatch.setattr(agent_loop, "_identity_cache", None)
    monkeypatch.setattr(agent_loop, "_voice_cache", None)
    yield agent_loop
    agent_loop._identity_cache = None
    agent_loop._voice_cache = None


def _file(name):
    import agent_loop, os
    with open(os.path.join(os.path.dirname(agent_loop._IDENTITY_PATH), name), encoding="utf-8") as f:
        return f.read()


def test_switched_off_the_identity_is_the_file_byte_for_byte(fresh_prompts, monkeypatch):
    monkeypatch.setattr(config, "COACHING_PRINCIPLES_ENABLED", False)
    assert fresh_prompts.identity_prompt() == _file("identity.md")


def test_switched_on_it_rides_at_the_end_of_the_identity_on_every_surface(fresh_prompts, monkeypatch, db):
    monkeypatch.setattr(config, "COACHING_PRINCIPLES_ENABLED", True)
    ident = fresh_prompts.identity_prompt()
    assert ident.startswith(_file("identity.md").rstrip("\n")) and ident.endswith(_file("coaching.md"))
    assert fresh_prompts._voice_prompt().startswith(ident)                 # the coach loop and the heartbeat
    import onboarding_agent as oa
    user = make_user(db, onboarding_step=2)
    assert "## How you coach" in oa._build_system_prompt(user)              # setup


@pytest.mark.parametrize("phrase", [
    "You are their coach", "The plan fits them", "Habits over a number", 'Nobody "locks in"',
    "The scale lies every day", "Logging is the daily win", "someone in their corner", "Be straight with them",
    "Know what they have tried", "They place the bricks", "A week is the unit", "Start small",
])
def test_what_carried_over(phrase):
    assert phrase in _file("coaching.md")


def test_it_is_written_in_the_standard_voice_and_makes_no_claims_of_lived_experience():
    text = _file("coaching.md")
    assert not re.search(r"(?<![\w'])(u|ur|rn|ngl|tmrw|alr|ima)(?![\w'])", text)
    assert "never that you lived it" in text


def test_what_they_tried_before_is_kept_with_the_goal(db, monkeypatch):
    import goals
    from models import Message, User
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    db.add(Message(user_id=u.id, direction="in", body="i wanna lose 20 lbs. did keto twice, quit when school got busy",
                   message_type="freeform", created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=20)))
    db.commit()
    r = goals.set_goal(u.id, destination="lose 20 lbs", by_date=(date.today() + timedelta(days=140)).isoformat(),
                       week_target="log dinner 4 days", their_words="i wanna lose 20 lbs", focus=["food"],
                       goal_kind=["fat_loss"], tried_before="keto twice, quit when school got busy")
    assert r["ok"] and r["goal"]["tried_before"].startswith("keto twice")
    db.expire_all()
    assert "- tried before: keto twice, quit when school got busy" in goals.context_block(db.get(User, u.id))


def test_the_first_conversation_uses_what_they_have_tried_without_stacking_questions(db, monkeypatch):
    import goal_first
    opening, how = goal_first.setup_rules(None, goal_on_file=False, assume_rule="x", card="their stats")
    assert "What they have tried before and why it stopped working" in how and "tried_before" in how
    assert "Never stack it on another question" in how
