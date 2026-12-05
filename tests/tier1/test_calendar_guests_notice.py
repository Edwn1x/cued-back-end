"""The read-back says when other people will be emailed (build plan step 6.3; check 23, item 1).

Moving, renaming or deleting a Google Calendar event that has guests sends each of them an update or a
cancellation. The person confirms the change, but the read-back never mentioned that others are notified.

The sync now keeps how many OTHER people are on each event, and with CALENDAR_GUESTS_NOTICE_ENABLED the
read-back for a delete or a move of such an event says so.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "CALENDAR_GUESTS_NOTICE_ENABLED", True)


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_the_sync_keeps_how_many_other_people_are_on_an_event():
    from integrations import gcal_sync
    tz = ZoneInfo("America/Los_Angeles")
    g = {"id": "abc", "summary": "project sync", "start": {"dateTime": "2026-12-07T10:00:00-08:00"},
         "end": {"dateTime": "2026-12-07T11:00:00-08:00"},
         "attendees": [{"email": "me@x.com", "self": True}, {"email": "a@x.com"}, {"email": "b@x.com"},
                       {"email": "room@resource.calendar.google.com", "resource": True}]}
    assert gcal_sync.event_row("primary", g, tz)["guests"] == 2
    alone = {**g, "attendees": [{"email": "me@x.com", "self": True}]}
    assert gcal_sync.event_row("primary", alone, tz)["guests"] == 0
    assert gcal_sync.event_row("primary", {k: v for k, v in g.items() if k != "attendees"}, tz)["guests"] == 0


def _event(db, u, *, guests, title="project sync"):
    import events
    start = _utcnow() + timedelta(days=2)
    events.upsert_external_events(u.id, source="gcal", rows=[{
        "external_id": f"primary:{title.replace(' ', '')}", "title": title, "occurred_at": start,
        "ends_at": start + timedelta(hours=1), "all_day": False, "series_id": None, "guests": guests}])
    from models import Event
    db.expire_all()
    return db.query(Event).filter(Event.user_id == u.id, Event.title == title).one()


def test_the_count_is_stored_and_updated(db):
    u = make_user(db, onboarding_step=3)
    assert _event(db, u, guests=2).guests == 2
    assert _event(db, u, guests=3).guests == 3


def _stage(u, tool, args):
    from agent_tools import dispatch_tool
    return dispatch_tool(tool, args, u.id, message_id=1)


def test_deleting_an_event_with_guests_says_they_will_be_emailed(db):
    u = make_user(db, onboarding_step=3)
    ev = _event(db, u, guests=2)
    out = _stage(u, "delete_calendar_event", {"event_id": ev.id})
    assert out.startswith("not deleted yet") and "2 other people" in out and "emailed" in out


def test_moving_one_says_so_too(db):
    u = make_user(db, onboarding_step=3)
    ev = _event(db, u, guests=1)
    out = _stage(u, "move_calendar_event", {"event_id": ev.id, "new_start_time": "15:00"})
    assert out.startswith("not moved yet") and "1 other person" in out and "emailed" in out


def test_an_event_with_nobody_else_says_nothing_about_guests(db):
    u = make_user(db, onboarding_step=3)
    ev = _event(db, u, guests=0)
    out = _stage(u, "delete_calendar_event", {"event_id": ev.id})
    assert out.startswith("not deleted yet") and "emailed" not in out


def test_switched_off_the_read_back_is_as_before(db, monkeypatch):
    monkeypatch.setattr(config, "CALENDAR_GUESTS_NOTICE_ENABLED", False)
    u = make_user(db, onboarding_step=3)
    ev = _event(db, u, guests=2)
    assert "emailed" not in _stage(u, "delete_calendar_event", {"event_id": ev.id})
