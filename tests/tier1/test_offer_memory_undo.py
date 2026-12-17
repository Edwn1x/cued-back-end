"""
Three things the founder's own thread showed on 2026-12-16, the night calendar offers shipped.

He asked when a final was; the coach found it; he said "Yeah I have that Tmr".

1. It answered "Got it, it's noted" and did not offer his calendar until he asked "Aren't you gonna ask
   if I want it on my calendar?". log_event's result already said the row was not on Google, but it also
   said "say 'noted'" and only "if they want it on google, offer it" — so it waited to be asked. The
   result now gives the fact and says when offering is worth it; whether to is still the coach's call.

2. It then saved a lesson for itself ("offer to add a dated exam in that same turn") and 72 seconds later
   the log shows MEMORY_EVICT for that lesson, reason=global_hard_cap. `uses` is bumped every turn an
   entry is shown, so on a full profile "lowest uses" always means "newest": each new fact was evicted by
   the next one. A just-written entry was only protected inside its own write pass; now it is protected
   for MEMORY_EVICT_FRESH_GRACE_DAYS.

3. "Delete it" (the event the coach had added 25 seconds before) → CONFIRM_REFUSED, a read-back, a
   question in words and a poll: 52 seconds and five bubbles. The gate wants a yes AFTER a read-back.
   Undoing the coach's OWN just-added event, at their explicit ask, needs no second yes. Narrow on
   purpose: one event, added by the coach within the window, no guests, and they asked since.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.tier1.test_calendar_edit import _Resp, _token, _connected, _event, _tomorrow_at  # noqa: F401

LA = ZoneInfo("America/Los_Angeles")


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _day(n):
    return (datetime.now(LA) + timedelta(days=n)).date().isoformat()


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(config, "GCAL_ENABLED", True)
    monkeypatch.setattr(config, "CALENDAR_WRITE_ENABLED", True)
    monkeypatch.setattr(config, "CONFIRM_READS_REPLY_ENABLED", True)
    monkeypatch.setattr(config, "UNDO_OWN_ADD_ENABLED", True)


def _user(db):
    from tests.factories import make_user
    return make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")


def _says(db, u, body, seconds_from_now=1):
    from models import Message
    m = Message(user_id=u.id, direction="in", body=body, message_type="freeform",
                created_at=_utcnow() + timedelta(seconds=seconds_from_now))
    db.add(m)
    db.commit()
    return m.id


# ── 1. noting a dated thing: the fact, and when an offer is worth it ─────────

def test_noting_an_exam_for_a_connected_user_points_at_the_offer(db):
    from agent_tools import handle_log_event
    u = _user(db)
    _connected(db, u.id)
    out = handle_log_event(u.id, {"description": "Econ 139 final", "date": _day(1), "starts_at": "15:00", "ends_at": "18:00"})
    low = " ".join(out.split()).lower()
    assert out.startswith("ok: noted") and "NOT on their google calendar" in out
    assert "offer" in low and "this reply" in low and "create_calendar_event" in out and "send_poll" in out
    assert "exam" in low and "deadline" in low, "says what is worth offering for"
    assert "not offered" in low or "have not offered" in low or "haven't offered" in low, "never twice for the same thing"
    assert "say 'noted'" not in out, "the old line told it to stop at 'noted'"


# ── 2. a fact written a minute ago is not the next one evicted ────────────────

def _full_profile():
    """A profile at the global cap whose entries have all been shown for weeks (uses in the hundreds)."""
    from memory import _new_entry
    hard = config.USER_PROFILE_MEMORY_CHAR_LIMIT
    profile, each = {}, 190
    cats = ["goals", "schedule", "training_preferences", "food_preferences", "constraints", "identity"]
    i = 0
    while sum(len(e["text"]) for es in profile.values() for e in es) + each <= hard:
        e = _new_entry(f"old fact {i} " + "x" * (each - 12))
        e["uses"], e["ts"] = 300 + i, "2026-10-01T00:00:00+00:00"
        profile.setdefault(cats[i % len(cats)], []).append(e)
        i += 1
    return profile


def _add(profile, category, text):
    from memory import apply_facts
    profile, _ = apply_facts(profile, [{"action": "add", "category": category, "text": text,
                                        "replaces_text": None, "safety_critical": False}])
    return profile


def _texts(profile):
    return [e["text"] for cat, es in profile.items() if not cat.startswith("__") for e in es]


def test_a_lesson_saved_a_minute_ago_survives_the_next_save(db, monkeypatch):
    monkeypatch.setattr(config, "LESSONS_ENABLED", True)
    profile = _full_profile()
    lesson = "When I find a dated exam or deadline for him, offer his calendar in that same turn."
    profile = _add(profile, "coaching_lessons", lesson)
    assert lesson in _texts(profile)
    profile = _add(profile, "communication_preferences", "jokes around to test me; check before acting on a claim")
    assert lesson in _texts(profile), "the next save evicted the lesson written a minute before (live 2026-12-16)"
    assert any("jokes around" in t for t in _texts(profile))
    assert sum(len(t) for t in _texts(profile)) <= config.USER_PROFILE_MEMORY_CHAR_LIMIT, "the cap still holds"


def test_past_the_grace_window_it_competes_like_any_other(db, monkeypatch):
    from memory import _evict_one, _new_entry
    monkeypatch.setattr(config, "MEMORY_EVICT_FRESH_GRACE_DAYS", 7)
    old = _new_entry("an old fact, shown for weeks")
    old["uses"], old["ts"] = 300, "2026-10-01T00:00:00+00:00"
    aged = _new_entry("written eight days ago")
    aged["uses"], aged["ts"] = 2, (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    fresh = _new_entry("written an hour ago")
    fresh["ts"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    profile = {"goals": [old, aged, fresh]}
    assert _evict_one(profile, user_id=1, reason="test")
    assert [e["text"] for e in profile["goals"]] == ["an old fact, shown for weeks", "written an hour ago"]


def test_with_only_fresh_entries_left_the_cap_still_wins(db):
    from memory import _evict_one, _new_entry
    a, b = _new_entry("fresh one"), _new_entry("fresh two")
    profile = {"goals": [a, b]}
    assert _evict_one(profile, user_id=1, reason="test") and len(profile["goals"]) == 1


def test_grace_zero_is_the_old_order(db, monkeypatch):
    from memory import _evict_one, _new_entry
    monkeypatch.setattr(config, "MEMORY_EVICT_FRESH_GRACE_DAYS", 0)
    old = _new_entry("old")
    old["uses"], old["ts"] = 300, "2026-10-01T00:00:00+00:00"
    profile = {"goals": [old, _new_entry("fresh")]}
    _evict_one(profile, user_id=1, reason="test")
    assert [e["text"] for e in profile["goals"]] == ["old"]


# ── 3. "delete it", about the event the coach itself just added ──────────────

@pytest.fixture
def google(monkeypatch):
    from integrations import gcal
    _token(monkeypatch)

    class _G:
        posts, deleted = [], []
    g = _G()
    g.posts, g.deleted = [], []

    def fake_post(url, headers=None, json=None, params=None, timeout=None):
        g.posts.append(json["summary"])
        return _Resp(200, {"id": f"evt{len(g.posts)}"})
    monkeypatch.setattr(gcal.requests, "post", fake_post)
    monkeypatch.setattr(gcal.requests, "delete", lambda url, **k: g.deleted.append(url) or _Resp(204))
    return g


def _coach_adds(db, u, extra=None):
    """The coach stages the final, they say yes, it is written: the mirrored Event row's id."""
    from agent_tools import handle_create_calendar_event as create
    from models import Event
    args = {"summary": "Econ 139 Final Exam", "date": _day(1), "starts_at": "15:00", "ends_at": "18:00", **(extra or {})}
    first = _says(db, u, "when is my econ final", seconds_from_now=-60)
    assert create(u.id, dict(args), message_id=first).startswith("not created yet")
    yes = _says(db, u, "yes", seconds_from_now=0.2)           # after the read-back was staged
    assert create(u.id, {**args, "confirmed": True}, message_id=yes).startswith("ok")
    db.expire_all()
    return db.query(Event).filter_by(user_id=u.id, source="gcal").one().id


@pytest.mark.parametrize("ask", ["Delete it", "delete that", "take it off my calendar", "remove it lol", "undo that",
                                 "can u get rid of it", "cancel that"])
def test_an_explicit_ask_removes_what_the_coach_just_added_with_no_second_yes(db, google, ask):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    ev = _coach_adds(db, u)
    _says(db, u, "Okay I was jk", seconds_from_now=1)
    turn = _says(db, u, ask, seconds_from_now=2)
    out = delete(u.id, {"event_id": ev}, message_id=turn)
    assert out.startswith("ok: deleted 'Econ 139 Final Exam'"), out
    assert len(google.deleted) == 1


@pytest.mark.parametrize("said", ["I'm not even taking that class lmaoo", "wait what time is it", "don't delete it",
                                  "do not remove it"])
def test_anything_short_of_an_ask_still_waits_for_a_yes(db, google, said):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    ev = _coach_adds(db, u)
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, said))
    assert out.startswith("not deleted yet") and google.deleted == []


def test_an_event_the_coach_did_not_add_still_waits_for_a_yes(db, google):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    theirs = _event(u.id, "dentist", _tomorrow_at(15), external_id="nau@gmail.com:evtTHEIRS")
    out = delete(u.id, {"event_id": theirs}, message_id=_says(db, u, "delete it"))
    assert out.startswith("not deleted yet") and google.deleted == []


def test_an_ask_from_before_it_was_added_does_not_count(db, google):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    _says(db, u, "delete it", seconds_from_now=-300)             # about something else, earlier
    ev = _coach_adds(db, u)
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, "ok cool"))
    assert out.startswith("not deleted yet") and google.deleted == []


def test_past_the_window_it_is_an_ordinary_delete(db, google, monkeypatch):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    ev = _coach_adds(db, u)
    monkeypatch.setattr(config, "UNDO_OWN_ADD_WINDOW_MIN", 0)
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, "delete it"))
    assert out.startswith("not deleted yet") and google.deleted == []


def test_an_event_with_guests_still_waits_for_a_yes(db, google):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    ev = _coach_adds(db, u, {"guests": ["sam@example.com"]})
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, "delete it"))
    assert out.startswith("not deleted yet") and google.deleted == [], "a cancellation would go to a guest"


def test_the_switch_restores_the_gate(db, google, monkeypatch):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    ev = _coach_adds(db, u)
    monkeypatch.setattr(config, "UNDO_OWN_ADD_ENABLED", False)
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, "delete it"))
    assert out.startswith("not deleted yet") and google.deleted == []


def test_the_delete_tool_tells_the_coach_about_the_undo():
    from agent_tools import DELETE_CALENDAR_EVENT_TOOL
    d = " ".join(DELETE_CALENDAR_EVENT_TOOL["description"].split())
    assert "you just added" in d and "the result says" in d
