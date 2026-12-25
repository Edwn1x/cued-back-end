"""A full list of lessons gives up its oldest, and never the one just saved (memory._evict_one).

Production, user 51: the list has been full since 2026-12-22 with nothing older than 14 days on it. Each of the 16
lessons written since was archived at the next write of anything; on 12-24 the coach saved "search past texts before
asking where home is" and it was gone three seconds later. User 110: her three oldest lessons, each shown over 220
times, were the only ones past the 14-day window and went one a day from 12-22.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config

NOW = datetime.now(timezone.utc)


def _lesson(text, *, days_old, uses):
    from memory import _new_entry
    e = _new_entry(text)
    e["uses"], e["ts"] = uses, (NOW - timedelta(days=days_old)).isoformat()
    return e


def _held(profile):
    return [e["text"] for e in profile["coaching_lessons"]]


def _add(profile, category, text):
    from memory import apply_facts
    return apply_facts(profile, [{"action": "add", "category": category, "replaces_text": None, "text": text,
                                  "safety_critical": False}], user_id=1)


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(config, "LESSONS_SOFT_CAP", 300)
    monkeypatch.setattr(config, "LESSONS_FROM_CORRECTIONS_ENABLED", True)


def _full_list_all_recent():
    """Three lessons of 90 characters, all written within the last week: 270 of 300."""
    return {"coaching_lessons": [_lesson("a" * 90, days_old=7, uses=200), _lesson("b" * 90, days_old=5, uses=150),
                                 _lesson("c" * 90, days_old=3, uses=90)]}


def test_a_new_lesson_on_a_full_list_is_still_there_after_the_next_write(db, small):
    new = "search past texts before asking where home is; he said Stockton in November"
    profile, stats = _add(_full_list_all_recent(), "coaching_lessons", new)
    assert new in _held(profile) and "a" * 90 not in _held(profile), "the oldest gives way to the new one"
    profile, _ = _add(profile, "identity", "Home (family) is in Stockton, CA")            # the write three seconds later
    profile, _ = _add(profile, "food_preferences", "likes the strawberry one")
    assert new in _held(profile)
    assert _held(profile) == ["b" * 90, "c" * 90, new]


def test_a_second_new_lesson_pushes_out_the_oldest_not_the_first_new_one(db, small):
    profile, _ = _add(_full_list_all_recent(), "coaching_lessons", "first new lesson, about asking where home is, long enough to need room")
    profile, _ = _add(profile, "coaching_lessons", "second new lesson, about a different miss entirely, also long enough to need room")
    held = _held(profile)
    assert any(t.startswith("first new") for t in held) and any(t.startswith("second new") for t in held)
    assert "a" * 90 not in held and "b" * 90 not in held


def test_what_is_pushed_out_is_archived_and_can_come_back(db, small):
    from memory import HISTORY_KEY
    profile, stats = _add(_full_list_all_recent(), "coaching_lessons", "n" * 80)
    (gone,) = [e for e in profile[HISTORY_KEY] if e["category"] == "coaching_lessons"]
    assert gone["text"] == "a" * 90 and gone["invalidated_by"] == "cap"


def test_a_lesson_brought_back_is_not_the_next_one_out(db, small):
    """User 110's 12-08 lesson, restored: its date is still 12-08, and by date alone it would leave at the next write."""
    from memory import HISTORY_KEY, _enforce_caps, restore_entry
    old = _lesson("she often eats vegetarian; don't assume the meat in a dish", days_old=16, uses=224)
    profile = {"coaching_lessons": [_lesson("b" * 90, days_old=5, uses=150), _lesson("c" * 90, days_old=3, uses=90)],
               HISTORY_KEY: [{**old, "category": "coaching_lessons", "invalidated_by": "cap", "invalidated_at": NOW.isoformat()}]}
    assert restore_entry(profile, old["id"]) == "coaching_lessons"
    profile, _ = _add(profile, "coaching_lessons", "n" * 100)
    held = _held(profile)
    assert old["text"] in held and "n" * 100 in held and "b" * 90 not in held


def test_with_the_writer_as_it_was_the_room_rule_is_as_it_was(db, small, monkeypatch):
    """Off for someone, the list behaves as before: nothing past the grace window here, so the lowest `uses` goes."""
    monkeypatch.setattr(config, "LESSONS_FROM_CORRECTIONS_ENABLED", False)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", ())
    profile, _ = _add(_full_list_all_recent(), "coaching_lessons", "n" * 80)
    assert "c" * 90 not in _held(profile) and "a" * 90 in _held(profile)


def test_other_lists_still_give_up_the_least_shown(db, small, monkeypatch):
    monkeypatch.setattr(config, "USER_PROFILE_MEMORY_CATEGORY_SOFT_CAP", 200)
    profile = {"goals": [_lesson("g" * 90, days_old=40, uses=900), _lesson("h" * 90, days_old=30, uses=5)]}
    profile, _ = _add(profile, "goals", "wants to break a six minute mile by spring")
    kept = [e["text"] for e in profile["goals"]]
    assert "g" * 90 in kept and "h" * 90 not in kept
