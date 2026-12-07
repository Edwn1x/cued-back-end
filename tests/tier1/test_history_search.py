"""The coach can look back through the whole thread (SEARCH_HISTORY_TOOL_ENABLED).

It sees the last 50 texts, a summary and what it chose to remember. "What was that protein bar you told me about"
three weeks later had no answer but a guess.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "SEARCH_HISTORY_TOOL_ENABLED", True)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _say(db, u, direction, body, days_ago, kind="freeform"):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type=kind,
                   created_at=_now() - timedelta(days=days_ago)))
    db.commit()


def _thread(db, u):
    _say(db, u, "in", "what's a good protein bar that isn't chalky", 22)
    _say(db, u, "out", "David bars. 150 cal and 28g protein, and they don't taste like chalk.", 22)
    _say(db, u, "in", "my bench PR is 185 btw", 40)
    _say(db, u, "out", "Logged it. 185 is your bench to beat.", 40)
    _say(db, u, "out", "[water-break gif]", 3, kind="water_reminder")
    _say(db, u, "in", "had a protein shake after class", 2)


def _tool(u, args):
    from agent_tools import dispatch_tool
    return dispatch_tool("search_history", args, u.id)


def test_it_finds_what_was_said_weeks_ago_dated_from_both_sides(db):
    u = make_user(db, onboarding_step=3, name="Divya", user_timezone="America/Los_Angeles")
    _thread(db, u)
    out = _tool(u, {"query": "protein bar"})
    assert out.startswith("found") and "David bars. 150 cal and 28g protein" in out
    assert "You (coach):" in out and "Divya:" in out and "things that were actually said" in out
    lines = [l for l in out.splitlines() if l.startswith("- ")]
    assert "bar" in lines[0] and "shake" not in lines[0]                    # both words beats one of them
    import re
    assert all(re.match(r"^- [A-Z][a-z]{2} [A-Z][a-z]{2} \d{1,2}, \d{1,2}:\d\d [ap]m · ", l) for l in lines)   # "- Sun Nov 15, 6:12 pm · "


def test_whose_texts_and_how_far_back(db):
    u = make_user(db, onboarding_step=3, name="Divya")
    _thread(db, u)
    theirs = _tool(u, {"query": "bench", "said_by": "them"})
    assert "my bench PR is 185" in theirs and "to beat" not in theirs
    assert _tool(u, {"query": "bench", "days": 30}).startswith("nothing in the last 30 days mentions bench")


def test_when_nothing_matches_the_coach_is_told_not_to_guess(db):
    u = make_user(db, onboarding_step=3)
    _thread(db, u)
    out = _tool(u, {"query": "creatine"})
    assert out.startswith("nothing in the last") and "do not guess what was said" in out


def test_noise_rows_and_other_peoples_threads_are_never_returned(db):
    u = make_user(db, onboarding_step=3, name="Divya")
    other = make_user(db, phone="+15550003331", onboarding_step=3, name="Sam")
    _thread(db, u)
    _say(db, other, "in", "my bench PR is 315 and i love water-break gifs", 5)
    assert "315" not in _tool(u, {"query": "bench PR"})
    assert _tool(u, {"query": "water-break gif"}).startswith("nothing in the last")


def test_a_sentence_is_boiled_down_and_an_empty_ask_is_refused(db):
    import history_search as hs
    assert hs.words("what was that thing you told me about the protein bar last week") == ["protein", "bar"]
    u = make_user(db, onboarding_step=3)
    assert _tool(u, {"query": "what did we say"}).startswith("error: give one to four distinctive words")


def test_a_long_text_comes_back_as_a_snippet_around_the_match(db):
    u = make_user(db, onboarding_step=3)
    _say(db, u, "out", ("filler words " * 40) + "the cheapest groceries near you are at Berkeley Bowl West " + ("more filler " * 40), 10)
    out = _tool(u, {"query": "groceries"})
    line = [l for l in out.splitlines() if l.startswith("- ")][0]
    assert "Berkeley Bowl West" in line and len(line) < 320 and "…" in line


def test_switched_off_it_is_not_offered(db, monkeypatch):
    import capability_index as ci
    import history_search as hs
    monkeypatch.setattr(config, "SEARCH_HISTORY_TOOL_ENABLED", False)
    u = make_user(db, onboarding_step=3)
    assert hs.tools() == [] and _tool(u, {"query": "bench"}).startswith("error:")
    assert {r["id"]: r for r in ci.ROWS}["history_search"]["tools"] == ("search_history",)
