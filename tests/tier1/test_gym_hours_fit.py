"""
Live Sat 2026-10-31 (user 51): the heartbeat asked "6pm still the plan?" for a pull; the RSF
closes at 6pm on Saturdays ("they closed"); the coach then re-armed "pull day, rsf" for Sunday
6pm through create_reminder, with no hours check anywhere. Now: the heartbeat / reactive context carry
today's + tomorrow's hours, and the briefing's suggested gym window is clipped. Reminders fire when they
were asked for (code's own fit of them was deleted 2026-12-28, section 2).
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.factories import make_user

TZ = ZoneInfo("America/Los_Angeles")
CAMPUS = dict(user_timezone="America/Los_Angeles", equipment="full_gym", which_gym="rsf",
              current_split="ppl", split_pointer_day="push")


def _local(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=TZ)


def _naive(dt_aware):
    return dt_aware.astimezone(timezone.utc).replace(tzinfo=None)


def _to_local(naive_utc):
    return naive_utc.replace(tzinfo=timezone.utc).astimezone(TZ)


@pytest.fixture
def default_hours(monkeypatch):
    from integrations import rsf
    monkeypatch.setitem(rsf._state, "hours", dict(rsf.DEFAULT_HOURS))


# ─── 1. the fit itself ───────────────────────────────────────────────────────

def test_fit_session_start_pulls_a_closing_time_back_and_skips_closed_dates(default_hours):
    from integrations import rsf
    sat_6pm = _local(2026, 10, 31, 18)                       # Sat: 8am–6pm
    assert rsf.fit_session_start(sat_6pm, 90) == _local(2026, 10, 31, 16, 30)
    assert rsf.fit_session_start(_local(2026, 10, 31, 15), 90) == _local(2026, 10, 31, 15)   # fine as is
    assert rsf.fit_session_start(_local(2026, 11, 2, 6), 90) == _local(2026, 11, 2, 7)       # Mon opens 7
    assert rsf.fit_session_start(_local(2026, 11, 1, 18), 90) == _local(2026, 11, 1, 18)     # Sun closes 11pm
    assert rsf.fit_session_start(_local(2026, 12, 25, 10), 90) is None                       # closed
    assert rsf.hours_text(5) == "8am–6pm" and rsf.closing_text(5) == "6pm"
    # naive-UTC in, aware-local out
    assert rsf.fit_session_start(_naive(sat_6pm), 90) == _local(2026, 10, 31, 16, 30)


# ─── 2. reminders fire when they were asked for ──────────────────────────────
# Code used to pull a gym reminder inside the RSF's hours for anyone whose gym on file was the RSF. Production
# 2026-12-28: someone home for break at another gym, still on file as the RSF, had 3:19 and 3:22 reminders moved
# to 2:30 and then to the next day. Founder, the same day: "yeah we can delete this." The coach has the hours.

def test_a_saturday_6pm_gym_reminder_stays_at_6pm_for_an_rsf_user(db, default_hours, monkeypatch):
    import reminders
    monkeypatch.setattr(reminders, "_naive_utcnow", lambda: _naive(_local(2026, 10, 30, 17, 30)))
    u = make_user(db, **CAMPUS)
    r = reminders.create_reminder(u.id, "pull day, rsf", "18:00", date_str="saturday")
    assert "error" not in r and "note" not in r
    assert _to_local(r["fire_at"]) == _local(2026, 10, 31, 18)
    from agent_tools import handle_set_reminder
    out = handle_set_reminder(u.id, {"text": "pull day, rsf", "time": "18:00", "date": "saturday"})
    assert out.startswith("ok:") and "rsf closes" not in out


def test_a_date_the_rsf_is_closed_is_not_refused(db, default_hours, monkeypatch):
    import reminders
    monkeypatch.setattr(reminders, "_naive_utcnow", lambda: _naive(_local(2026, 12, 20, 10)))
    u = make_user(db, **CAMPUS)
    r = reminders.create_reminder(u.id, "legs, rsf", "10:00", date_str="2026-12-25")
    assert "error" not in r and _to_local(r["fire_at"]) == _local(2026, 12, 25, 10)


def test_the_programs_weekly_gym_ping_keeps_its_time_every_day(db, default_hours, monkeypatch):
    import reminders
    from models import Reminder, User
    monkeypatch.setattr(reminders, "_naive_utcnow", lambda: _naive(_local(2026, 10, 30, 19)))   # Fri 7pm
    u = make_user(db, **CAMPUS)
    r = reminders.create_reminder(u.id, "gym", "18:00", days="mon,tue,wed,thu,fri,sat", source="program")
    assert _to_local(r["fire_at"]) == _local(2026, 10, 31, 18)
    db.expire_all()
    row, user = db.get(Reminder, r["id"]), db.get(User, u.id)
    assert _to_local(reminders._next_for_row(user, row, TZ, after=_naive(_local(2026, 10, 31, 18, 1)))) == _local(2026, 11, 2, 18)
    import ping_control
    out = ping_control.retime(u.id, r["id"], local_time="18:00", days="sat")
    assert "error" in out          # the program's row is moved through the program, as before


def test_the_mover_is_gone():
    import config, reminders
    assert not hasattr(reminders, "gym_hours_adjuster") and not hasattr(reminders, "gym_hours_note")
    assert not hasattr(config, "GYM_REMINDER_HOURS_GATE_ENABLED")


# ─── 3. the coach's context ──────────────────────────────────────────────────

def test_rsf_hours_line_for_campus_users_only(db, default_hours):
    from gym_beats import rsf_hours_line
    u = make_user(db, **CAMPUS)
    line = rsf_hours_line(u, _local(2026, 10, 31, 15))
    assert line.startswith("## RSF HOURS") and "today (sat): 8am–6pm, closes in 3h 00m" in line
    assert "tomorrow (sun): 8am–11pm" in line and "90 min before close" in line
    late = rsf_hours_line(u, _local(2026, 10, 31, 19))
    assert "closed right now" in late
    nogym = make_user(db, **dict(CAMPUS, which_gym=None), phone="+15550003003")
    assert rsf_hours_line(nogym, _local(2026, 10, 31, 15)) is None


def test_heartbeat_context_carries_the_hours(db, default_hours, monkeypatch):
    import heartbeat
    from models import get_session, User
    monkeypatch.setattr(heartbeat, "_now_aware", lambda: _local(2026, 10, 31, 15).astimezone(timezone.utc))
    u = make_user(db, **CAMPUS)
    s = get_session()
    try:
        ctx = heartbeat._proactive_context(s.get(User, u.id), s)
    finally:
        s.close()
    assert "## RSF HOURS" in ctx and "today (sat): 8am–6pm" in ctx


def test_briefing_gym_window_is_clipped_to_the_hours(db, default_hours):
    from heartbeat import _clip_blocks_to_gym_hours
    from schedule import FreeBlock
    u = make_user(db, **CAMPUS)
    sat = lambda h, mi=0: _naive(_local(2026, 10, 31, h, mi))
    # 2pm–8pm free on a 6pm-close day → 2pm–6pm
    out = _clip_blocks_to_gym_hours(u, [FreeBlock(start=sat(14), end=sat(20))])
    assert [(_to_local(b.start).hour, _to_local(b.end).hour) for b in out] == [(14, 18)]
    # 5pm–8pm: the hour before close isn't a session (latest start 4:30) → dropped, next block wins
    out = _clip_blocks_to_gym_hours(u, [FreeBlock(start=sat(17), end=sat(20)), FreeBlock(start=sat(9), end=sat(11))])
    assert len(out) == 1 and _to_local(out[0].start).hour == 9
    # no gym on file: untouched
    nogym = make_user(db, **dict(CAMPUS, which_gym=None), phone="+15550003004")
    blocks = [FreeBlock(start=sat(17), end=sat(20))]
    assert _clip_blocks_to_gym_hours(nogym, blocks) == blocks


# ─── 4. the one writer of which_gym ──────────────────────────────────────────

@pytest.mark.parametrize("text,names", [
    ("Line at rsf?", True), ("rsf's packed rn", True), ("heading to the RSF after data", True),
    ("i go to the rec sports facility", True),
    ("not the rsf, i lift at my apartment gym", False), ("no rsf for me", False),
    ("hitting the gym now", False), ("rsfs", False),
])
def test_names_the_rsf(text, names):
    from gym_on_file import names_the_rsf
    assert names_the_rsf(text) is names, text


def test_their_own_words_put_the_rsf_on_file_once(db, driver, anthropic_stub, monkeypatch, caplog):
    import config, logging
    from models import User
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", False)
    u = make_user(db, **dict(CAMPUS, which_gym=None))
    anthropic_stub.reply_with(lambda kw: "ok")
    driver.send(u, "Line at rsf?")
    db.expire_all()
    assert db.get(User, u.id).which_gym == "rsf" and "GYM_ON_FILE" in caplog.text
    # never overwritten
    other = make_user(db, **dict(CAMPUS, which_gym="24 hour fitness"), phone="+15550003005")
    driver.send(other, "rsf is closed so im at 24")
    db.expire_all()
    assert db.get(User, other.id).which_gym == "24 hour fitness"
    # and only from their words — the flag off writes nothing
    monkeypatch.setattr(config, "GYM_ON_FILE_FROM_TEXT_ENABLED", False)
    third = make_user(db, **dict(CAMPUS, which_gym=None), phone="+15550003006")
    driver.send(third, "rsf's dead")
    db.expire_all()
    assert db.get(User, third.id).which_gym is None


def test_hours_that_were_not_re_read_say_where_they_come_from(db, default_hours, monkeypatch):
    """Production 2026-12-18 (user 120), the Friday of finals week: "RSF is open till 11 tonight and 8 to 6 tomorrow",
    stated as fact with no lookup. Those were the regular-semester hours read in September; the hours page has not
    parsed since 2026-12-07 and a good read is lost on every restart. The line now says so; hours the
    gym has posted for those dates are given plainly."""
    from gym_beats import rsf_hours_line
    from integrations import rsf
    u = make_user(db, **CAMPUS)
    at = _local(2026, 12, 18, 17)
    line = rsf_hours_line(u, at)
    assert "today (fri): 7am–11pm" in line and "tomorrow (sat): 8am–6pm" in line
    assert "regular-semester hours" in line and "September 14" in line and "not confirmed for today or tomorrow" in line
    assert "look the hours up" in line
    monkeypatch.setitem(rsf._state, "posted", {at.date(): (7, 23), at.date() + timedelta(days=1): (10, 16)})
    monkeypatch.setitem(rsf._state, "posted_at", datetime.now(rsf.TZ))
    fresh = rsf_hours_line(u, at)
    assert "regular-semester hours" not in fresh and "not confirmed" not in fresh
    assert "tomorrow (sat): 10am–4pm" in fresh and "the gym's own calendar" in fresh
    monkeypatch.setitem(rsf._state, "posted_at", datetime.now(rsf.TZ) - timedelta(days=20))
    assert "not confirmed" in rsf_hours_line(u, at), "a read from weeks ago is not a confirmation"
