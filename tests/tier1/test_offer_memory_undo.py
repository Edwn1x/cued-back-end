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
   question in words and a poll: 52 seconds and five bubbles. The gate wants a yes AFTER a read-back; an
   explicit ask is already a yes. Founder, same night ("not all of those need to hold"):
     - the coach's OWN events (one-off or repeating, however long ago it added them): gone on their ask
     - their own events: gone on their ask only when they NAME the event and exactly one matches
     - still asks first: anything with guests (a cancellation reaches someone else), bulk deletes,
       their own repeating events, and anything ambiguous ("delete it" about something the coach
       did not add)
   The ask has to be in what they just sent, not somewhere earlier in the thread.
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
    monkeypatch.setattr(config, "DELETE_ON_ASK_ENABLED", True)
    monkeypatch.setattr(config, "CALENDAR_GUESTS_NOTICE_ENABLED", True)


def _user(db):
    from tests.factories import make_user
    return make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")


def _says(db, u, body, seconds_from_now=1, direction="in"):
    from models import Message
    m = Message(user_id=u.id, direction=direction, body=body, message_type="freeform",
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


def test_an_add_from_last_week_is_still_the_coachs_own(db, google):
    from agent_tools import handle_delete_calendar_event as delete, _COACH_ADDED
    from models import Event
    u = _user(db)
    _connected(db, u.id)
    ev = _coach_adds(db, u)
    row = db.get(Event, ev)
    row.edits = [{"at": (_utcnow() - timedelta(days=8)).isoformat(), "field": _COACH_ADDED}]
    db.commit()
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, "delete it"))
    assert out.startswith("ok: deleted") and len(google.deleted) == 1


def test_a_repeating_event_the_coach_added_goes_on_their_ask(db, google, monkeypatch):
    from agent_tools import handle_create_calendar_event as create, handle_delete_calendar_event as delete
    from integrations import gcal
    from models import Event
    u = _user(db)
    _connected(db, u.id)
    start = datetime.now(LA).replace(hour=14, minute=0, second=0, microsecond=0) + timedelta(days=1)

    def instances(user_id, cal_id, master_id, **kw):
        return [{"id": f"{master_id}_{k}", "recurringEventId": master_id, "summary": "Office hours", "status": "confirmed",
                 "start": {"dateTime": (start + timedelta(days=7 * k)).isoformat()},
                 "end": {"dateTime": (start + timedelta(days=7 * k, hours=1)).isoformat()}} for k in range(3)]
    monkeypatch.setattr(gcal, "list_instances", instances)
    args = {"summary": "Office hours", "date": start.date().isoformat(), "starts_at": "14:00", "ends_at": "15:00",
            "repeat": "weekly", "repeat_count": 3}
    assert create(u.id, dict(args), message_id=_says(db, u, "add office hours weekly", -60)).startswith("not created yet")
    out = create(u.id, {**args, "confirmed": True}, message_id=_says(db, u, "yes", 0.2))
    assert out.startswith("ok"), out
    db.expire_all()
    first = db.query(Event).filter_by(user_id=u.id, source="gcal").order_by(Event.occurred_at).first()
    out = delete(u.id, {"event_id": first.id, "scope": "series"}, message_id=_says(db, u, "actually delete all of those", 2))
    assert out.startswith("ok: deleted every occurrence of 'Office hours'"), out
    assert len(google.deleted) == 1


def test_an_ask_from_an_earlier_exchange_does_not_count(db, google):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    ev = _coach_adds(db, u)
    _says(db, u, "delete the gym block", seconds_from_now=1)      # about something else…
    _says(db, u, "took the gym block off.", seconds_from_now=2, direction="out")   # …which the coach answered
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, "ok cool", seconds_from_now=3))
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
    monkeypatch.setattr(config, "DELETE_ON_ASK_ENABLED", False)
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, "delete it"))
    assert out.startswith("not deleted yet") and google.deleted == []


# ── their own events: only when they name it and one event matches ───────────

def _theirs(db, u, title, hour=15, *, guests=0, external_id=None):
    from models import Event
    ev = _event(u.id, title, _tomorrow_at(hour), external_id=external_id or f"nau@gmail.com:{title}")
    row = db.get(Event, ev)
    row.guests = guests
    db.commit()
    return ev


@pytest.mark.parametrize("ask", ["delete my dentist appointment", "can you take the dentist thing off my calendar",
                                 "cancel dentist tmrw"])
def test_their_own_event_goes_when_they_name_it(db, google, ask):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    ev = _theirs(db, u, "Dentist appointment")
    _theirs(db, u, "Advising appointment", hour=17)
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, ask))
    assert out.startswith("ok: deleted 'Dentist appointment'"), out
    assert len(google.deleted) == 1


@pytest.mark.parametrize("why, ask", [
    ("a bare 'it' about something the coach did not add", "delete it"),
    ("the name fits two events", "delete the appointment"),
    ("named, but not asked to remove", "ugh the dentist tomorrow"),
])
def test_their_own_event_still_gets_a_read_back_when_it_is_not_clear(db, google, why, ask):
    from agent_tools import handle_delete_calendar_event as delete
    u = _user(db)
    _connected(db, u.id)
    ev = _theirs(db, u, "Dentist appointment")
    _theirs(db, u, "Advising appointment", hour=17)
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, ask))
    assert out.startswith("not deleted yet") and google.deleted == [], why


@pytest.mark.parametrize("why, guests", [("two guests", 2), ("guests not known", None)])
def test_their_own_event_with_guests_still_waits(db, google, monkeypatch, why, guests):
    from agent_tools import handle_delete_calendar_event as delete
    import agent_tools
    monkeypatch.setattr(agent_tools, "_guests_of", lambda user_id, ev: guests)
    u = _user(db)
    _connected(db, u.id)
    ev = _theirs(db, u, "Team dinner", guests=guests)
    out = delete(u.id, {"event_id": ev}, message_id=_says(db, u, "delete the team dinner"))
    assert out.startswith("not deleted yet") and google.deleted == [], why


def test_their_own_repeating_event_still_waits(db, google):
    from agent_tools import handle_delete_calendar_event as delete
    from models import Event
    u = _user(db)
    _connected(db, u.id)
    ev = _theirs(db, u, "ELENG 105 discussion", external_id="nau@gmail.com:series1_20261218")
    row = db.get(Event, ev)
    row.series_id = "series1"
    db.commit()
    out = delete(u.id, {"event_id": ev, "scope": "series"}, message_id=_says(db, u, "delete all my eleng discussions"))
    assert out.startswith("not deleted yet") and google.deleted == []


def test_the_delete_tool_tells_the_coach_about_the_undo():
    from agent_tools import DELETE_CALENDAR_EVENT_TOOL
    d = " ".join(DELETE_CALENDAR_EVENT_TOOL["description"].split())
    assert "you added yourself" in d and "name" in d and "the result says" in d
