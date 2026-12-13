"""Google Calendar: only the calendars they keep switched on are read (integrations/gcal_sync.py, calendar_use.py).

Production 2026-12-13 (user 133), eight minutes after sign-up: 1,247 events imported, 12 of them his. The other
1,235 were on two calendars he owns and keeps unticked in his own Google Calendar: a fraternity's class schedule
and commitments, each entry titled with another member's name.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

MAIN = "aadish@school.test"
FRAT = "c_classes@group.calendar.google.com"
CLUB = "c_club@group.calendar.google.com"
CALS = [{"id": MAIN, "summary": MAIN, "primary": True, "selected": True, "accessRole": "owner"},
        {"id": FRAT, "summary": "Alpha Upsilon Classes", "accessRole": "owner"},                       # owned, switched off
        {"id": CLUB, "summary": "WAB Calendar (Board-Wide Events)", "selected": True, "accessRole": "writer"}]


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def google(db, monkeypatch):
    from integrations import base, gcal
    from models import get_session, Integration
    monkeypatch.setattr(config, "GCAL_ENABLED", True)
    monkeypatch.setattr(config, "GCAL_SHOWN_CALENDARS_ONLY_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    s = get_session()
    try:
        s.add(Integration(user_id=u.id, provider="gcal", status="connected", meta={}, external_id=MAIN))
        s.commit()
    finally:
        s.close()
    soon = datetime.now(timezone.utc) + timedelta(days=2)
    pulled = []

    def _events(tok, cid, sync_token=None, time_min=None, time_max=None):
        pulled.append(cid)
        title = {MAIN: "Dental appointment", FRAT: "[SASHA BAUHS] BEPP 2500", CLUB: "Board meeting"}[cid]
        return ([{"id": "e1", "status": "confirmed", "summary": title, "start": {"dateTime": _iso(soon)},
                  "end": {"dateTime": _iso(soon + timedelta(hours=1))}}], None)
    monkeypatch.setattr(base, "get_valid_access_token", lambda uid, prov, **kw: "AT")
    monkeypatch.setattr(gcal, "list_calendars", lambda tok: [dict(c) for c in CALS])
    monkeypatch.setattr(gcal, "list_events", _events)
    return u, pulled, soon


def _titles(user_id):
    from models import get_session, Event
    s = get_session()
    try:
        return sorted(e.title for e in s.query(Event).filter(Event.user_id == user_id, Event.deleted_at.is_(None)))
    finally:
        s.close()


def test_a_calendar_they_keep_switched_off_is_not_read_and_what_it_brought_in_is_removed(google):
    from events import upsert_external_event
    from integrations import gcal_sync
    u, pulled, soon = google
    start = soon.astimezone(timezone.utc).replace(tzinfo=None)
    for i in range(3):                                              # what the first sync had already imported
        upsert_external_event(u.id, source="gcal", external_id=f"{FRAT}:old{i}", title=f"[OWEN LUDWIG] class {i}",
                              occurred_at=start + timedelta(hours=i), ends_at=start + timedelta(hours=i + 1))
    res = gcal_sync.sync_user(u.id)
    assert pulled == [MAIN, CLUB]                                   # the switched-off one is not even asked for
    assert _titles(u.id) == ["Board meeting", "Dental appointment"]
    assert res["pruned"] == 3


def test_owning_a_calendar_is_not_the_test_and_their_main_one_is_always_read():
    from integrations.gcal_sync import uses
    assert uses({"id": "x", "primary": True}) and uses({"id": "primary"})
    assert not uses({"id": FRAT, "accessRole": "owner"})
    assert not uses({"id": FRAT, "accessRole": "owner", "selected": False})
    assert uses({"id": CLUB, "accessRole": "reader", "selected": True})
    assert uses({"id": FRAT}, {FRAT: True}) and not uses({"id": CLUB, "selected": True}, {CLUB: False})


def test_the_coach_is_told_which_it_is_not_reading_and_can_change_that_when_they_ask(google, db, monkeypatch):
    import calendar_use
    from agent_loop import build_loop_context
    from integrations import gcal_sync
    from models import User
    u, pulled, soon = google
    gcal_sync.sync_user(u.id)
    ctx = build_loop_context(db.get(User, u.id), db)
    assert "## WHICH OF THEIR GOOGLE CALENDARS YOU ARE READING" in ctx
    assert "NOT reading: 'Alpha Upsilon Classes'" in ctx and "reading: their main calendar, 'WAB Calendar (Board-Wide Events)'" in ctx
    monkeypatch.setattr(calendar_use.threading, "Thread", lambda target, daemon=None: type("T", (), {"start": lambda self: target()})())
    out = calendar_use.handle_set_calendar_use(u.id, {"calendar": "alpha upsilon", "use": True, "their_words": "use my frat calendar too"})
    assert out.startswith("ok: reading 'Alpha Upsilon Classes' from now on")
    assert "[SASHA BAUHS] BEPP 2500" in _titles(u.id)                  # saved, and the sync that followed read it
    out = calendar_use.handle_set_calendar_use(u.id, {"calendar": "WAB", "use": False, "their_words": "ignore the board one"})
    assert out.startswith("ok: no longer reading")
    assert _titles(u.id) == ["Dental appointment", "[SASHA BAUHS] BEPP 2500"]
    assert calendar_use.handle_set_calendar_use(u.id, {"calendar": MAIN, "use": False, "their_words": "x y"}).startswith("error: that is their main calendar")
    assert calendar_use.handle_set_calendar_use(u.id, {"calendar": "sports", "use": True, "their_words": "x y"}).startswith("error: no calendar by that name")


def test_nothing_is_said_when_every_calendar_is_read(db, monkeypatch):
    import calendar_use
    from integrations import base, gcal, gcal_sync
    from models import get_session, Integration, User
    monkeypatch.setattr(config, "GCAL_ENABLED", True)
    monkeypatch.setattr(config, "GCAL_SHOWN_CALENDARS_ONLY_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    s = get_session()
    try:
        s.add(Integration(user_id=u.id, provider="gcal", status="connected", meta={}, external_id=MAIN))
        s.commit()
    finally:
        s.close()
    monkeypatch.setattr(base, "get_valid_access_token", lambda uid, prov, **kw: "AT")
    monkeypatch.setattr(gcal, "list_calendars", lambda tok: [dict(CALS[0])])
    monkeypatch.setattr(gcal, "list_events", lambda tok, cid, **kw: ([], None))
    gcal_sync.sync_user(u.id)
    assert calendar_use.context_block(db.get(User, u.id), db) is None


def test_switched_off_every_calendar_is_read_as_before(google, monkeypatch):
    import calendar_use
    from integrations import gcal_sync
    u, pulled, soon = google
    monkeypatch.setattr(config, "GCAL_SHOWN_CALENDARS_ONLY_ENABLED", False)
    gcal_sync.sync_user(u.id)
    assert pulled == [MAIN, FRAT, CLUB] and "[SASHA BAUHS] BEPP 2500" in _titles(u.id)
    assert calendar_use.tools() == []
