"""A stay carries its clock, and a trip can be saved before it starts (where.py, PLACE_CLOCK_ENABLED).

Production 2026-12-10 (user 110): "i am! on the plane for that trip", six weeks in Vietnam until Jan 26. The coach
saved the place. Her account stayed on New York time, so a lunch reminder would have fired at midnight and the
morning briefing at 8 pm for six weeks; the timezone and three reminders were moved by hand.
Same day (user 128): "I have a trip jan 11 - jan 20th" was saved as a one-day calendar entry on Jan 11.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TODAY = [date(2026, 12, 10)]


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for f in ("CURRENT_PLACE_ENABLED", "ROLE_PLACE_FIELDS_ENABLED", "PLACE_CLOCK_ENABLED", "REMINDERS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    import where
    TODAY[0] = date(2026, 12, 10)
    monkeypatch.setattr(where, "_today", lambda user: TODAY[0])
    monkeypatch.setattr(where, "_geocode_for", lambda user_id, city: GEOCODED.append((user_id, city)))
    GEOCODED.clear()


GEOCODED: list = []


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Sue", user_timezone="America/New_York", occupation_kind="student",
              place_id="other", school="brown university", age=25)
    kw.update(over)
    return make_user(db, **kw)


def _row(db, u):
    from models import User
    db.expire_all()
    return db.get(User, u.id)


def _call(u, args, turn):
    from agent_tools import dispatch_tool
    return dispatch_tool("set_current_place", args, u.id, message_id=turn)


def _lunch(db, u):
    import reminders
    r = reminders.create_reminder(u.id, "Lunch time", "12:00", days="mon,tue,wed,thu,fri,sat,sun")
    assert "error" not in r, r
    return r["id"]


def _local_hour(db, rid, tz):
    from models import Reminder
    db.expire_all()
    at = db.get(Reminder, rid).fire_at.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz))
    return at.hour, at.minute


VIETNAM = {"name": "in Vietnam", "until_date": "2027-01-26", "timezone": "Asia/Ho_Chi_Minh"}


def test_the_live_case_her_clock_and_her_lunch_reminder_move_with_her(db):
    u = _user(db)
    rid = _lunch(db, u)
    assert _local_hour(db, rid, "America/New_York") == (12, 0)
    first = _call(u, dict(VIETNAM), turn=1)
    assert first.startswith("not saved yet") and "their clock is Asia/Ho_Chi_Minh there (12 hours ahead of their usual clock)" in first
    assert _row(db, u).user_timezone == "America/New_York"                      # nothing moves before her yes
    out = _call(u, {**VIETNAM, "confirmed": True}, turn=2)
    assert out.startswith("ok: saved") and "same local hours there" in out
    row = _row(db, u)
    assert row.user_timezone == "Asia/Ho_Chi_Minh"
    assert row.current_place["timezone"] == "Asia/Ho_Chi_Minh" and row.current_place["usual_timezone"] == "America/New_York"
    assert _local_hour(db, rid, "Asia/Ho_Chi_Minh") == (12, 0)                  # lunch is still at noon, her noon


def test_when_the_stay_ends_the_clock_and_the_reminder_go_back_and_the_stay_is_cleared(db):
    import where
    u = _user(db)
    rid = _lunch(db, u)
    _call(u, dict(VIETNAM), turn=1)
    _call(u, {**VIETNAM, "confirmed": True}, turn=2)
    TODAY[0] = date(2027, 1, 26)
    assert where.sweep_clocks() == 0 and _row(db, u).user_timezone == "Asia/Ho_Chi_Minh"     # the last day is still there
    TODAY[0] = date(2027, 1, 27)
    assert where.sweep_clocks() == 1
    row = _row(db, u)
    assert row.user_timezone == "America/New_York" and row.current_place is None
    assert _local_hour(db, rid, "America/New_York") == (12, 0)


def test_im_back_early_puts_the_clock_back_at_once(db):
    u = _user(db)
    _call(u, dict(VIETNAM), turn=1)
    _call(u, {**VIETNAM, "confirmed": True}, turn=2)
    _call(u, {"name": ""}, turn=3)
    assert _call(u, {"name": "", "confirmed": True}, turn=4).startswith("ok: saved")
    row = _row(db, u)
    assert row.current_place is None and row.user_timezone == "America/New_York"


TRIP = {"name": "on a trip to Tokyo", "city": "Tokyo", "from_date": "2027-01-11", "until_date": "2027-01-20", "timezone": "Asia/Tokyo"}


def test_a_trip_coming_up_is_on_file_and_changes_nothing_until_the_day_it_starts(db):
    import person
    import where
    u = _user(db, name="Kate", user_timezone="America/Los_Angeles")
    rid = _lunch(db, u)
    first = _call(u, dict(TRIP), turn=1)
    assert "they will be at: on a trip to Tokyo from Mon Jan 11 until Wed Jan 20" in first and "will be Asia/Tokyo" in first
    assert _call(u, {**TRIP, "confirmed": True}, turn=2).startswith("ok: saved")
    row = _row(db, u)
    assert row.user_timezone == "America/Los_Angeles" and where.current(row) is None and not person.away(row)
    assert where.upcoming(row)["name"] == "on a trip to Tokyo" and GEOCODED == []           # the weather has not moved
    block = where.context_block(row)
    assert "- coming up: on a trip to Tokyo, from Mon Jan 11 to Wed Jan 20 (their clock moves to Asia/Tokyo that day)" in block
    assert where.sweep_clocks() == 0

    TODAY[0] = date(2027, 1, 11)                                                             # the day it starts
    assert where.sweep_clocks() == 1
    row = _row(db, u)
    assert row.user_timezone == "Asia/Tokyo" and where.current(row)["name"] == "on a trip to Tokyo" and person.away(row)
    assert row.current_place["usual_timezone"] == "America/Los_Angeles"
    assert _local_hour(db, rid, "Asia/Tokyo") == (12, 0) and GEOCODED == [(u.id, "Tokyo")]
    assert "- their clock: Asia/Tokyo while they are there" in where.context_block(row)
    where.sweep_clocks()
    assert GEOCODED == [(u.id, "Tokyo")]                                                     # geocoded once

    TODAY[0] = date(2027, 1, 21)
    where.sweep_clocks()
    assert _row(db, u).user_timezone == "America/Los_Angeles" and _row(db, u).current_place is None


def test_a_stay_with_no_zone_keeps_the_clock_and_says_so(db):
    import where
    u = _user(db)
    args = {"name": "home in Providence", "until_date": "2027-01-05"}
    _call(u, dict(args), turn=1)
    out = _call(u, {**args, "confirmed": True}, turn=2)
    assert "No time zone was given" in out and _row(db, u).user_timezone == "America/New_York"
    assert "still their usual time zone" in where.context_block(_row(db, u))


def test_a_made_up_zone_is_refused_and_one_off_reminders_are_left_alone(db, monkeypatch):
    import reminders
    from models import Reminder
    # The reminder's own clock is pinned to the day the rest of this file runs on. Left on the real clock, the
    # one-off below was in the past from 2026-12-26 and this test failed on every pull request.
    monkeypatch.setattr(reminders, "_naive_utcnow", lambda: datetime(2026, 12, 10, 17, 0))
    u = _user(db)
    assert _call(u, {**VIETNAM, "timezone": "Vietnam time"}, turn=1).startswith("error: timezone must be an IANA name")
    once = reminders.create_reminder(u.id, "call mom", "15:00", date_str="2026-12-25")
    assert "error" not in once, once
    before = db.get(Reminder, once["id"]).fire_at
    _call(u, dict(VIETNAM), turn=2)
    _call(u, {**VIETNAM, "confirmed": True}, turn=3)
    db.expire_all()
    assert db.get(Reminder, once["id"]).fire_at == before                        # an instant, not a daily local time


def test_switch_off_is_exactly_the_old_tool(db, monkeypatch):
    import where
    monkeypatch.setattr(config, "PLACE_CLOCK_ENABLED", False)
    u = _user(db)
    assert _call(u, dict(TRIP), turn=1).startswith("error: from_date is in the future")
    _call(u, dict(VIETNAM), turn=2)
    out = _call(u, {**VIETNAM, "confirmed": True}, turn=3)
    row = _row(db, u)
    assert out.startswith("ok: saved") and row.user_timezone == "America/New_York" and "timezone" not in row.current_place
    assert "their clock" not in where.context_block(row) and where.sweep_clocks() == 0
