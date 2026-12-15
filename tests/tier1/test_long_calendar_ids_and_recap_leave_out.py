"""Two misses found watching threads on 2026-12-14.

1. User 133: one Google event's "<calendar_id>:<event_id>" ran to 208 characters against a 200 limit, and every sync
   of his calendar failed (StringDataRightTruncation) from then on.
2. User 119 asked for food to be left out ("I can handle my weight and food. You can have focus on my training").
   The nightly recap, written outside the coach's normal context, ended "Tomorrow, just send me a pic of everything
   you eat". The coach took it back the next morning.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_long_event_id_is_stored_and_one_too_long_for_anything_is_skipped_not_the_calendar(db, monkeypatch):
    from integrations import base, gcal, gcal_sync
    from models import get_session, Event, Integration
    monkeypatch.setattr(config, "GCAL_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    s = get_session()
    try:
        s.add(Integration(user_id=u.id, provider="gcal", status="connected", meta={}, external_id="a@school.test"))
        s.commit()
    finally:
        s.close()
    soon = datetime.now(timezone.utc) + timedelta(days=2)
    cal = "a@school.test"
    long_id = "x" * (208 - len(cal) - 1)                                    # the live one: 208 characters in all
    absurd = "y" * 600
    ev = lambda i, t: {"id": i, "status": "confirmed", "summary": t, "start": {"dateTime": _iso(soon)},
                       "end": {"dateTime": _iso(soon + timedelta(hours=1))}}
    monkeypatch.setattr(base, "get_valid_access_token", lambda uid, prov, **kw: "AT")
    monkeypatch.setattr(gcal, "list_calendars", lambda tok: [{"id": cal, "primary": True, "selected": True}])
    monkeypatch.setattr(gcal, "list_events", lambda tok, cid, **kw: ([ev(long_id, "Zoom with Maddie"), ev(absurd, "never fits"),
                                                                      ev("short1", "Dental appointment")], None))
    gcal_sync.sync_user(u.id)
    s = get_session()
    try:
        titles = sorted(e.title for e in s.query(Event).filter(Event.user_id == u.id, Event.deleted_at.is_(None)))
    finally:
        s.close()
    assert titles == ["Dental appointment", "Zoom with Maddie"]


def test_the_columns_and_the_migration_agree_at_512():
    import migrate
    from models import Event
    assert Event.__table__.c.external_id.type.length == 512 and Event.__table__.c.series_id.type.length == 512
    sql = " ".join(migrate.MIGRATIONS) if hasattr(migrate, "MIGRATIONS") else open(migrate.__file__).read()
    assert "ALTER TABLE events ALTER COLUMN external_id TYPE VARCHAR(512)" in sql
    assert "ALTER TABLE events ALTER COLUMN series_id TYPE VARCHAR(512)" in sql


@pytest.mark.parametrize("which", ["write_recap", "write_line"])
def test_the_nightly_recap_knows_what_they_asked_to_leave_out(db, monkeypatch, which):
    import coaching_scope
    import nightly_recap
    import workouts.review as review
    monkeypatch.setattr(config, "FOCUS_HONOURED_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    coaching_scope.set_scope(u.id, "food", False, "I can handle my weight and food")
    from models import User
    db.expire_all()
    seen = []
    monkeypatch.setattr(review, "_call", lambda uid, site, system, instruction, **kw: seen.append(instruction) or "ok")
    import week_progress
    getattr(nightly_recap, which)(db.get(User, u.id), week_progress.progress(db.get(User, u.id), db), "two sessions")
    assert "## WHAT THEY ASKED YOU TO LEAVE OUT" in seen[0] and 'food: "I can handle my weight and food"' in seen[0]
    v = make_user(db, onboarding_step=3, phone="+15550009101")
    seen.clear()
    getattr(nightly_recap, which)(v, week_progress.progress(v, db), "two sessions")
    assert "LEAVE OUT" not in seen[0]
