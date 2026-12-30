"""A "free" event the coach added was never mirrored (founder's thread, 2026-12-29, a demo for a video): its own
look-up missed it, it told him his yes had not gone through and added three events a second time. Now it is mirrored,
stamped coach_added_free, and the sync keeps it; free events on their own calendar are still left out.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


@pytest.fixture
def gcal_on(monkeypatch):
    monkeypatch.setattr(config, "GCAL_ENABLED", True)
    monkeypatch.setattr(config, "CALENDAR_WRITE_ENABLED", True)
    from integrations import base, gcal
    monkeypatch.setattr(base, "get_valid_access_token", lambda uid, prov, **kw: "AT")
    monkeypatch.setattr(gcal, "list_calendars", lambda token: [{"id": "nau@gmail.com", "summary": "Nau",
                                                                 "accessRole": "owner", "primary": True}])


def _cal_user(db):
    from models import get_session, Integration
    u = make_user(db, user_timezone="America/Los_Angeles")
    s = get_session()
    try:
        s.add(Integration(user_id=u.id, provider="gcal", status="connected", meta={}, external_id="nau@gmail.com"))
        s.commit()
    finally:
        s.close()
    return u


def _rows(uid):
    from models import get_session, Event, active
    s = get_session()
    try:
        return [(e.title, e.external_id, [x.get("field") for x in (e.edits or [])])
                for e in active(s, Event, user_id=uid).all()]
    finally:
        s.close()


def test_a_free_event_the_coach_adds_is_mirrored_stamped_and_kept_by_the_sync(db, gcal_on, monkeypatch):
    from tests.tier1.test_calendar_event_details import _google
    from agent_tools import handle_create_calendar_event
    from integrations import gcal, gcal_sync
    u = _cal_user(db)
    _google(monkeypatch)
    args = {"summary": "Demo: Bio midterm", "starts_at": "12:00", "ends_at": "14:00", "date": "tomorrow",
            "busy": False, "reminders": []}
    handle_create_calendar_event(u.id, args, message_id="m1")
    out = handle_create_calendar_event(u.id, {**args, "confirmed": True}, message_id="m2")
    assert out.startswith("ok: added 'Demo: Bio midterm'") and "marked free on their calendar" in out
    rows = _rows(u.id)
    assert len(rows) == 1 and rows[0][1] == "nau@gmail.com:new1"
    assert "coach_added" in rows[0][2] and "coach_added_free" in rows[0][2]

    start = datetime.now(timezone.utc) + timedelta(days=1)
    mine = {"id": "new1", "summary": "Demo: Bio midterm", "transparency": "transparent",
            "start": {"dateTime": start.isoformat()}, "end": {"dateTime": (start + timedelta(hours=2)).isoformat()}}
    theirs = {"id": "x9", "summary": "focus time", "transparency": "transparent",
              "start": {"dateTime": start.isoformat()}, "end": {"dateTime": (start + timedelta(hours=1)).isoformat()}}
    monkeypatch.setattr(gcal, "list_events", lambda token, cid, **kw: ([mine, theirs], "tok"))
    gcal_sync.sync_user(u.id)
    assert [r[0] for r in _rows(u.id)] == ["Demo: Bio midterm"]     # theirs, free, is still left out

    # Once Google says it is cancelled, it goes.
    monkeypatch.setattr(gcal, "list_events", lambda token, cid, **kw: ([{**mine, "status": "cancelled"}], "tok2"))
    gcal_sync.sync_user(u.id)
    assert _rows(u.id) == []
