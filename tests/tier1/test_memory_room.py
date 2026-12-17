"""
Room in memory, and who decides what goes when it runs out (founder, 2026-12-16).

Production that night: 51 people had memory, median 416 characters, and 4 were at 90%+ of the 2,000-character
cap (the heaviest users). For them every save evicted something, and the eviction order ("lowest uses") always
picked the newest entry, because `uses` is bumped every turn an entry is shown. And an evicted entry was
deleted outright, unlike one closed as outdated, which is kept in history.

Three changes, agreed with the founder:
  1. More room: the caps are 3x (and env-configurable).
  2. Nothing evicted for space is deleted: it moves to history, marked as archived for room.
  3. The coach has the say. A save that had to make room still goes through (storage picks, as a fallback),
     and the result tells the coach what was archived and how to swap it for something it would rather give
     up. It can also name what to give up in the save itself (`drop_id`). Safety entries are never given up.
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user


def _entry(text, *, uses=300, ts="2026-10-01T00:00:00+00:00", safety=False):
    from memory import _new_entry
    e = _new_entry(text, safety=safety)
    e["uses"], e["ts"] = uses, ts
    return e


def _texts(profile, cat=None):
    from memory import HISTORY_KEY
    return [e["text"] for c, es in profile.items() if c != HISTORY_KEY and (cat is None or c == cat) for e in es]


def _full_user(db, monkeypatch, *, hard=560, soft=400):
    """A user whose memory is at a (small, for the test) cap, every entry old and shown for weeks."""
    monkeypatch.setattr(config, "USER_PROFILE_MEMORY_CHAR_LIMIT", hard)
    monkeypatch.setattr(config, "USER_PROFILE_MEMORY_CATEGORY_SOFT_CAP", soft)
    u = make_user(db, onboarding_step=3)
    u.user_profile_memory = {
        "goals": [_entry("wants to bench 225 by june " + "a" * 150, uses=500),
                  _entry("ran a 5k once in october and hated the last mile " + "b" * 110, uses=120)],
        "schedule": [_entry("works at the library tue and thu 6 to 10 " + "c" * 140, uses=400)],
        "constraints": [_entry("allergic to peanuts", safety=True)],
    }
    db.commit()
    return u


def _remember(u, **args):
    from agent_tools import handle_remember
    return handle_remember(u.id, {"action": "add", **args})


def _profile(db, u):
    db.expire_all()
    from models import User
    return db.get(User, u.id).user_profile_memory


# ── 1. more room ─────────────────────────────────────────────────────────────

def test_the_caps_are_three_times_what_they_were():
    assert config.USER_PROFILE_MEMORY_CHAR_LIMIT >= 6000
    assert config.USER_PROFILE_MEMORY_CATEGORY_SOFT_CAP >= 1000
    assert config.LESSONS_SOFT_CAP >= 1500


def test_a_profile_that_was_full_at_2000_now_has_room(db):
    from memory import apply_facts
    profile = {"goals": [_entry("g" * 330)], "schedule": [_entry("s" * 380)], "food_preferences": [_entry("f" * 330)],
               "training_preferences": [_entry("t" * 380)], "coaching_lessons": [_entry("l" * 520)]}
    before = set(_texts(profile))
    profile, stats = apply_facts(profile, [{"action": "add", "category": "coaching_lessons", "replaces_text": None,
                                            "text": "offer the calendar when i find a dated exam", "safety_critical": False}])
    assert before <= set(_texts(profile)) and not stats.get("evicted")


# ── 2. evicted for space = archived, not deleted ─────────────────────────────

def test_what_is_evicted_for_room_moves_to_history(db, monkeypatch):
    from memory import HISTORY_KEY, _evict_one
    profile = {"goals": [_entry("old goal", uses=5), _entry("newer goal", uses=900)]}
    assert _evict_one(profile, user_id=1, reason="global_hard_cap")
    assert _texts(profile) == ["newer goal"]
    (gone,) = profile[HISTORY_KEY]
    assert gone["text"] == "old goal" and gone["category"] == "goals"
    assert gone["invalidated_by"] == "cap" and gone["invalidated_trigger"] == "global_hard_cap" and gone["invalidated_at"]


def test_a_safety_entry_is_never_evicted_for_room(db):
    from memory import _evict_one
    profile = {"constraints": [_entry("allergic to peanuts", safety=True)]}
    assert _evict_one(profile, user_id=1, reason="global_hard_cap") is False
    assert _texts(profile) == ["allergic to peanuts"]


# ── 3. the coach has the say ─────────────────────────────────────────────────

def test_a_save_that_made_room_says_what_was_archived_and_how_to_swap(db, monkeypatch):
    from memory import HISTORY_KEY
    u = _full_user(db, monkeypatch)
    out = _remember(u, category="goals", text="wants to cut to 165 before spring break")
    p = _profile(db, u)
    assert out.startswith("ok: add") and "wants to cut to 165" in " ".join(_texts(p)), "the save itself went through"
    archived = [e for e in p[HISTORY_KEY] if e.get("invalidated_by") == "cap"]
    assert len(archived) == 1
    low = out.lower()
    assert "memory is full" in low and archived[0]["id"] in out and archived[0]["text"][:30] in out
    assert "action=restore" in out and "drop_id" in out, "tells the coach how to swap"
    kept = [e for es in (p["goals"], p["schedule"]) for e in es if "165" not in e["text"]]
    assert any(e["id"] in out for e in kept), "and names what else it could give up instead"
    assert "peanuts" not in out, "a safety entry is never offered"


def test_a_save_with_room_says_nothing_about_it(db):
    u = make_user(db, onboarding_step=3)
    out = _remember(u, category="goals", text="wants to bench 225 by june")
    assert out.startswith("ok: add") and "full" not in out.lower()


def test_the_coach_swaps_what_storage_picked_for_what_it_would_rather_give_up(db, monkeypatch):
    from agent_tools import handle_remember
    from memory import HISTORY_KEY
    u = _full_user(db, monkeypatch)
    _remember(u, category="goals", text="wants to cut to 165 before spring break")
    p = _profile(db, u)
    (picked,) = [e for e in p[HISTORY_KEY] if e.get("invalidated_by") == "cap"]
    keep_instead = next(e for es in (p["goals"], p["schedule"]) for e in es
                        if "165" not in e["text"] and e["text"] != picked["text"])
    out = handle_remember(u.id, {"action": "restore", "entry_id": picked["id"], "drop_id": keep_instead["id"]})
    assert out.startswith("ok: restored"), out
    p = _profile(db, u)
    live = _texts(p)
    assert picked["text"] in live and keep_instead["text"] not in live and any("165" in t for t in live)
    dropped = [e for e in p[HISTORY_KEY] if e["id"] == keep_instead["id"]]
    assert dropped and dropped[0]["invalidated_by"] == "remember_tool", "given up by the coach, kept in history"
    assert picked["id"] not in [e["id"] for e in p[HISTORY_KEY]] and "invalidated_at" not in next(
        e for es in p.values() if isinstance(es, list) for e in es if e["id"] == picked["id"])


def test_the_coach_can_name_what_to_give_up_in_the_save_itself(db, monkeypatch):
    from memory import HISTORY_KEY
    u = _full_user(db, monkeypatch)
    fivek = next(e for e in _profile(db, u)["goals"] if "5k" in e["text"])
    out = _remember(u, category="goals", text="wants to cut to 165 before spring break", drop_id=fivek["id"])
    p = _profile(db, u)
    assert out.startswith("ok: add") and "memory is full" not in out.lower()
    assert not any("5k" in t for t in _texts(p)) and any("165" in t for t in _texts(p))
    assert [e["invalidated_by"] for e in p[HISTORY_KEY]] == ["remember_tool"], "nothing else had to go"


@pytest.mark.parametrize("action, args", [
    ("add", {"category": "goals", "text": "wants to cut to 165 before spring break"}),
    ("restore", {}),
])
def test_a_safety_entry_is_never_given_up_for_room(db, monkeypatch, action, args):
    from agent_tools import handle_remember
    from memory import HISTORY_KEY
    u = _full_user(db, monkeypatch)
    peanuts = _profile(db, u)["constraints"][0]
    if action == "restore":
        _remember(u, category="goals", text="wants to cut to 165 before spring break")
        (picked,) = [e for e in _profile(db, u)[HISTORY_KEY] if e.get("invalidated_by") == "cap"]
        args = {"entry_id": picked["id"]}
    out = handle_remember(u.id, {"action": action, **args, "drop_id": peanuts["id"]})
    assert out.startswith("error:") and "safety" in out
    assert "allergic to peanuts" in _texts(_profile(db, u))


def test_restore_refuses_what_was_closed_as_no_longer_true(db):
    from agent_tools import handle_remember
    from memory import HISTORY_KEY
    u = make_user(db, onboarding_step=3)
    _remember(u, category="constraints", text="tweaked left shoulder")
    eid = _profile(db, u)["constraints"][0]["id"]
    assert handle_remember(u.id, {"action": "invalidate", "entry_id": eid}).startswith("ok")
    out = handle_remember(u.id, {"action": "restore", "entry_id": eid})
    assert out.startswith("error:"), "restore is for what was archived for room, not for reviving a closed fact"
    assert _profile(db, u)[HISTORY_KEY][0]["id"] == eid


def test_the_tool_tells_the_coach_about_room():
    from agent_tools import REMEMBER_TOOL
    d = " ".join(REMEMBER_TOOL["description"].split())
    assert "restore" in REMEMBER_TOOL["input_schema"]["properties"]["action"]["enum"]
    assert "drop_id" in REMEMBER_TOOL["input_schema"]["properties"]
    assert "MEMORY IS FULL" in d and "action=restore" in d
