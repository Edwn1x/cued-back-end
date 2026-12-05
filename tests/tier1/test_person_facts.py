"""Facts the coach worked out are marked unconfirmed until it has checked once (build plan step 5.4).

"Saw 61B on your calendar, that right?" A fact about one person is worth more than a guess about a
group, and unexplained personal knowledge reads as surveillance. So a fact the coach inferred (from a
calendar, a photo, a pattern, a passing remark) is stored as worked out, shown that way in its context,
checked ONCE in passing, and then either confirmed, dropped, or used lightly without asking again.

Behind UNCONFIRMED_FACTS_ENABLED. Off: the memory tool and its block are exactly as today.
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "UNCONFIRMED_FACTS_ENABLED", True)
    monkeypatch.setattr(config, "REMEMBER_TOOL_ENABLED", True)


def _remember(u, **args):
    from agent_tools import dispatch_tool
    return dispatch_tool("remember", args, u.id)


def _entry(db, u, category="identity"):
    from models import User
    db.expire_all()
    entries = (db.get(User, u.id).user_profile_memory or {}).get(category) or []
    return entries[-1] if entries else None


def _block(db, u):
    import memory
    from models import User
    db.expire_all()
    text, _ids = memory.render_categories(db.get(User, u.id).user_profile_memory, ["identity", "schedule"], show_ids=True)
    return text


def test_a_worked_out_fact_is_stored_and_shown_as_unconfirmed(db):
    u = make_user(db, onboarding_step=3)
    out = _remember(u, action="add", category="identity", text="Takes CS 61B this term", worked_out=True)
    assert out.startswith("ok") and "confirm" in out
    e = _entry(db, u)
    assert e["unconfirmed"] is True and "asked" not in e
    line = _block(db, u)
    assert "Takes CS 61B this term" in line and "worked out, not confirmed" in line and "once" in line


def test_a_fact_they_said_themselves_carries_no_label(db):
    u = make_user(db, onboarding_step=3)
    _remember(u, action="add", category="identity", text="Is a junior studying economics")
    assert "unconfirmed" not in _entry(db, u) and "worked out" not in _block(db, u)


def test_one_confirm_question_then_no_more(db):
    u = make_user(db, onboarding_step=3)
    _remember(u, action="add", category="identity", text="Takes CS 61B this term", worked_out=True)
    eid = _entry(db, u)["id"]
    assert _remember(u, action="asked", entry_id=eid).startswith("ok")
    line = _block(db, u)
    assert "asked once" in line and "do not ask again" in line and "not confirmed: check" not in line
    assert _remember(u, action="confirm", entry_id=eid).startswith("ok")
    e = _entry(db, u)
    assert e["id"] == eid and "unconfirmed" not in e and "asked" not in e
    assert "worked out" not in _block(db, u)


def test_a_wrong_guess_is_dropped_the_usual_way(db):
    u = make_user(db, onboarding_step=3)
    _remember(u, action="add", category="identity", text="Takes CS 61B this term", worked_out=True)
    eid = _entry(db, u)["id"]
    assert _remember(u, action="invalidate", entry_id=eid).startswith("ok")
    assert "61B" not in _block(db, u)


def test_it_stops_prompting_to_ask_after_it_has_been_shown_many_times(db):
    """The backstop when the coach never reports having asked: the ask does not hang over every turn forever."""
    import person_facts
    u = make_user(db, onboarding_step=3)
    _remember(u, action="add", category="identity", text="Takes CS 61B this term", worked_out=True)
    e = dict(_entry(db, u), uses=person_facts.ASK_WINDOW_USES)
    assert "do not ask" in person_facts.label(e) and "check it" not in person_facts.label(e)


def test_confirming_something_that_is_not_there_is_an_error(db):
    u = make_user(db, onboarding_step=3)
    assert _remember(u, action="confirm", entry_id="nope").startswith("error:")
    assert _remember(u, action="asked").startswith("error:")


def test_the_tool_only_offers_this_when_switched_on(db, monkeypatch):
    import person_facts
    from agent_tools import REMEMBER_TOOL
    on = person_facts.remember_tool()
    assert "worked_out" in on["input_schema"]["properties"] and "confirm" in on["input_schema"]["properties"]["action"]["enum"]
    assert "worked_out" not in REMEMBER_TOOL["input_schema"]["properties"]              # the shared constant is untouched
    monkeypatch.setattr(config, "UNCONFIRMED_FACTS_ENABLED", False)
    assert person_facts.remember_tool() is REMEMBER_TOOL
    u = make_user(db, onboarding_step=3)
    assert _remember(u, action="add", category="identity", text="Takes CS 61B this term", worked_out=True).startswith("ok")
    assert "unconfirmed" not in _entry(db, u) and "worked out" not in _block(db, u)
    assert _remember(u, action="confirm", entry_id=_entry(db, u)["id"]).startswith("error:")
