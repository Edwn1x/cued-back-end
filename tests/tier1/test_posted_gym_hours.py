"""The gym's hours as it posts them (integrations/rsf.py), and pages that draw themselves (webfetch.py).

The hours page went blank to our reader on 2026-12-07 because it now fills itself in from the campus events calendar. The
calendar is read directly; the crowd meter and the regular week stand behind it."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

TZ = ZoneInfo("America/Los_Angeles")
CAMPUS = SimpleNamespace(id=1, which_gym="rsf")


def _event(day, a="10:00", b="16:00", title="Building Hours - RSF", **kw):
    return {"title": title, "date_iso": f"{day}T{a}:00-08:00", "date2_iso": f"{day}T{b}:00-08:00", "is_canceled": None, **kw}


def _at(d, h, m=0, month=12):
    return datetime(2026, month, d, h, m, tzinfo=TZ)


@pytest.fixture
def posted(db, monkeypatch):
    from integrations import rsf
    monkeypatch.setitem(rsf._state, "hours", dict(rsf.DEFAULT_HOURS))
    monkeypatch.setitem(rsf._state, "meter", None)
    days = [21, 22, 23, 26, 27, 28]
    monkeypatch.setitem(rsf._state, "posted", rsf.parse_posted([_event(f"2026-12-{d}") for d in days], date(2026, 12, 1)))
    monkeypatch.setitem(rsf._state, "posted_at", datetime.now(TZ))
    return rsf


def test_the_calendar_is_read_by_date():
    from integrations.rsf import parse_posted
    got = parse_posted([
        _event("2026-12-21"), _event("2026-12-22", "10:30", "15:30"), _event("2026-12-23", is_canceled=1),
        _event("2026-12-26", title="Yoga in the RSF"), _event("2026-12-27", "08:00", "12:00"), _event("2026-12-27", "13:00", "18:00"),
        {"title": "Building Hours - RSF", "date_iso": "2026-12-28T10:00:00-08:00", "date2_iso": None}, _event("2026-12-01")],
        date(2026, 12, 20))
    assert got == {date(2026, 12, 21): (10, 16), date(2026, 12, 22): (11, 15), date(2026, 12, 27): (8, 18)}


def test_posted_hours_come_first_and_holidays_are_closed(posted):
    import gym_beats
    assert posted.is_open(_at(21, 11)) and not posted.is_open(_at(21, 9)) and not posted.is_open(_at(21, 17))
    assert posted.open_by_the_book(_at(21, 17)), "the meter is still read on the regular hours"
    line = gym_beats.rsf_hours_line(CAMPUS, _at(23, 12))
    assert "today (wed): 10am–4pm, closes in 4h 00m; tomorrow (thu): closed; after that Fri closed, Sat-Mon 10am–4pm" in line
    assert "the gym's own calendar" in line and "not confirmed" not in line
    assert posted.fit_session_start(_at(24, 12), 90) is None
    assert posted.fit_session_start(_at(26, 18), 90) == _at(26, 14, 30)


def test_a_date_with_nothing_posted_falls_back_and_says_so(posted):
    import gym_beats
    assert posted.hours_source(date(2026, 12, 30)) == "regular" and posted.hours_on(date(2026, 12, 30)) == (7, 23)
    line = gym_beats.rsf_hours_line(CAMPUS, _at(30, 12))
    assert "not confirmed" in line and "look the hours up" in line


def test_an_old_read_stops_counting(posted, monkeypatch):
    monkeypatch.setitem(posted._state, "posted_at", datetime.now(TZ) - timedelta(days=9))
    assert posted.posted_on(date(2026, 12, 21)) is None


def test_the_empty_room_before_opening_does_not_close_the_gym_at_opening(posted, db):
    from models import GymOccupancy
    for m in range(0, 60, 5):
        db.add(GymOccupancy(facility=posted.FACILITY, pct=0, ts=_at(21, 9, m).astimezone(timezone.utc).replace(tzinfo=None)))
    db.add(GymOccupancy(facility=posted.FACILITY, pct=0, ts=_at(21, 10, 3).astimezone(timezone.utc).replace(tzinfo=None)))
    db.commit()
    posted.read_meter(_at(21, 10, 4))
    assert posted.is_open(_at(21, 10, 4))


def test_a_failed_read_keeps_the_last_good_one(posted, monkeypatch):
    class Down:
        def raise_for_status(self):
            raise RuntimeError("503")
    monkeypatch.setattr(posted.requests, "get", lambda *a, **k: Down())
    assert posted.refresh_hours() is False and posted.posted_on(date(2026, 12, 21)) == (10, 16)


# ── any page that draws itself ───────────────────────────────────────────────

SHELL = """<html><head><title>RSF Hours</title></head><body><nav>menu</nav><main><p>Closed Christmas Day.</p>
<div class="lwcw" data-options="id=154&amp;format=html"></div></main></body></html>"""


def test_a_page_with_a_hole_in_it_is_told_from_a_whole_one():
    from webfetch import drawn_in_browser, extract_text
    assert drawn_in_browser(SHELL, extract_text(SHELL)[1])
    whole = SHELL.replace("></div>", ">Monday 10 to 4</div>")
    assert not drawn_in_browser(whole, extract_text(whole)[1])
    assert not drawn_in_browser("<main><div class='spacer'></div><p>Open 7 to 11</p></main>", "Open 7 to 11")
    assert not drawn_in_browser(SHELL, "x" * 5000)
