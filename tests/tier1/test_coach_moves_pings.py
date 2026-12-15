"""The coach can move, skip or hold any text that goes out on a clock (ping_control.py).

Production 2026-12-08 (user 110): "i also sign up for barre class which is 45 min long from 6:30 to 7:30" →
"Have dinner right after barre, since the 7pm reminder lands in the middle of class." And it did. The coach could
see the reminder and had no way to move one occurrence of it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

NY = ZoneInfo("America/New_York")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def on(monkeypatch):
    for f in ("COACH_MOVES_PINGS_ENABLED", "REMINDERS_ENABLED", "UPDATE_REMINDER_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])


def _user(db, **kw):
    return make_user(db, **dict(dict(onboarding_step=3, user_timezone="America/New_York", wake_time="07:30",
                                     sleep_time="23:00"), **kw))


def _daily(db, u, text="Dinner time", hhmm="19:00", **kw):
    """A daily reminder whose next occurrence is 30 minutes from now, whatever the clock says."""
    from models import Reminder
    row = Reminder(user_id=u.id, text=text, local_time=hhmm, recur_days="mon,tue,wed,thu,fri,sat,sun",
                   source=kw.pop("source", "model"), fire_at=_now() + timedelta(minutes=30), active=True, **kw)
    db.add(row)
    db.commit()
    return row


def _local(dt):
    return dt.replace(tzinfo=timezone.utc).astimezone(NY)


# ── one occurrence ────────────────────────────────────────────────────────────

def test_moving_the_next_one_leaves_the_standing_reminder_alone(db, on):
    from agent_tools import dispatch_tool
    from models import Reminder
    u = _user(db)
    row = _daily(db, u)
    due = _local(row.fire_at)
    later = (due + timedelta(minutes=45)).strftime("%H:%M")
    out = dispatch_tool("update_reminder", {"reminder_id": row.id, "once": {"time": later}}, u.id)
    assert out.startswith("ok: moved this one from") and "back at its usual time" in out
    db.expire_all()
    got = db.get(Reminder, row.id)
    assert _local(got.fire_at).strftime("%H:%M") == later and _local(got.fire_at).date() == (due + timedelta(minutes=45)).date()
    assert got.local_time == "19:00" and got.recur_days.count(",") == 6 and got.text == "Dinner time"


def test_skipping_the_next_one_goes_to_the_one_after(db, on):
    from agent_tools import dispatch_tool
    from models import Reminder
    u = _user(db)
    row = _daily(db, u)
    first = row.fire_at
    out = dispatch_tool("update_reminder", {"reminder_id": row.id, "once": {"skip": True}}, u.id)
    assert "is skipped; the next is" in out
    db.expire_all()
    got = db.get(Reminder, row.id)
    assert got.active and got.fire_at > first and _local(got.fire_at).strftime("%H:%M") == "19:00"


def test_a_time_already_gone_and_a_one_off_skip_are_refused_in_words(db, on):
    from agent_tools import dispatch_tool
    from models import Reminder
    u = _user(db)
    row = _daily(db, u)
    gone = (_local(_now()) - timedelta(minutes=20)).strftime("%H:%M")
    # Meaningful only when "20 minutes ago" and the reminder's due time (30 minutes from now) fall on the same local
    # day: not in the first minutes of a day, and not in the last half hour, when the reminder is due after
    # midnight and that clock time on ITS day is still ahead (the run at 11:40 pm Eastern on 2026-12-12 failed here).
    if _local(_now()).hour >= 1 and _local(row.fire_at).date() == _local(_now()).date():
        assert "has already passed" in dispatch_tool("update_reminder", {"reminder_id": row.id, "once": {"time": gone}}, u.id)
    once = Reminder(user_id=u.id, text="call mom", local_time="20:00", fire_at=_now() + timedelta(hours=1), active=True)
    db.add(once)
    db.commit()
    assert "one-off" in dispatch_tool("update_reminder", {"reminder_id": once.id, "once": {"skip": True}}, u.id)
    assert dispatch_tool("update_reminder", {"reminder_id": row.id}, u.id).startswith("error: nothing to change")


def test_the_standing_time_changes_in_place(db, on):
    from agent_tools import dispatch_tool
    from models import Reminder
    u = _user(db)
    row = _daily(db, u)
    out = dispatch_tool("update_reminder", {"reminder_id": row.id, "time": "19:30", "days": ["mon", "wed"]}, u.id)
    assert "standing schedule changed" in out
    db.expire_all()
    got = db.get(Reminder, row.id)
    assert (got.local_time, got.recur_days, got.text, got.id) == ("19:30", "mon,wed", "Dinner time", row.id)


def test_the_programs_gym_ping_can_be_moved_once_but_its_schedule_is_the_programs(db, on):
    from agent_tools import dispatch_tool
    u = _user(db)
    row = _daily(db, u, text="gym", hhmm="13:00", source="program")
    later = (_local(row.fire_at) + timedelta(hours=2)).strftime("%H:%M")
    if (_local(row.fire_at) + timedelta(hours=2)).date() == _local(row.fire_at).date():
        assert dispatch_tool("update_reminder", {"reminder_id": row.id, "once": {"time": later}}, u.id).startswith("ok: moved")
    assert "adjust_program" in dispatch_tool("update_reminder", {"reminder_id": row.id, "time": "16:00"}, u.id)


def test_changing_only_the_words_still_works_as_before(db, on):
    from agent_tools import dispatch_tool
    u = _user(db)
    row = _daily(db, u)
    assert dispatch_tool("update_reminder", {"reminder_id": row.id, "text": "Dinner: protein first"}, u.id).startswith("ok: reminder updated")


# ── a hold ────────────────────────────────────────────────────────────────────

def _hhmm_in(minutes):
    return (_local(_now()) + timedelta(minutes=minutes)).strftime("%H:%M")


def test_a_hold_stops_everything_on_a_clock_and_their_texts_do_not_lift_it(db, on, driver, sms_capture):
    import heartbeat
    import ping_control
    from agent_tools import dispatch_tool
    from models import User
    u = _user(db)
    out = dispatch_tool("hold_texts", {"until": _hhmm_in(90), "why": "barre class"}, u.id)
    assert out.startswith("ok: nothing on a clock goes out before")
    db.expire_all()
    row = db.get(User, u.id)
    assert ping_control.active_hold(row)["why"] == "barre class"
    assert heartbeat.guardrail_reason(row, db) == "texts_on_hold"
    driver.send(row, "ok heading in")
    db.expire_all()
    assert ping_control.active_hold(db.get(User, u.id)) is not None            # not lifted by her own text


def test_a_reminder_due_inside_the_hold_arrives_when_it_ends(db, on, sms_capture):
    import ping_control
    import reminders
    from models import Reminder, User
    u = _user(db)
    row = _daily(db, u)
    r = ping_control.set_hold(u.id, _hhmm_in(90), why="barre class")
    row.fire_at = _now() - timedelta(seconds=30)                               # it comes due now, mid-hold
    db.commit()
    assert reminders._fire_one(row.id, _now()) is False and sms_capture == []
    db.expire_all()
    got = db.get(Reminder, row.id)
    assert got.active and timedelta(0) < got.fire_at - r["until"] <= timedelta(minutes=2)
    assert got.local_time == "19:00"


def test_a_long_hold_skips_that_days_reminder_instead_of_sending_it_hours_late(db, on, sms_capture):
    import ping_control
    import reminders
    from models import Reminder
    u = _user(db)
    row = _daily(db, u)
    r = ping_control.set_hold(u.id, _hhmm_in(60 * 10), why="flight")
    row.fire_at = _now() - timedelta(seconds=30)
    db.commit()
    reminders._fire_one(row.id, _now())
    db.expire_all()
    got = db.get(Reminder, row.id)
    assert got.fire_at > r["until"] and _local(got.fire_at).strftime("%H:%M") == "19:00"       # the next real slot


def test_only_my_own_texts_can_be_held_and_a_hold_can_be_lifted(db, on, sms_capture):
    import ping_control
    import reminders
    from agent_tools import dispatch_tool
    from models import User
    u = _user(db)
    row = _daily(db, u)
    dispatch_tool("hold_texts", {"until": _hhmm_in(90), "include_reminders": False}, u.id)
    row.fire_at = _now() - timedelta(seconds=30)
    db.commit()
    assert reminders._fire_one(row.id, _now()) is True and len(sms_capture) == 1        # their reminder still goes
    assert "lifted" in dispatch_tool("hold_texts", {"until": "now"}, u.id)
    db.expire_all()
    assert ping_control.active_hold(db.get(User, u.id)) is None


def test_bad_input_is_refused_in_words(db, on):
    from agent_tools import dispatch_tool
    u = _user(db)
    assert "not understood" in dispatch_tool("hold_texts", {"until": "after class"}, u.id)


def test_the_coach_is_shown_the_hold_and_told_reminders_are_its_to_adjust(db, on):
    import agent_loop
    import ping_control
    from models import User
    u = _user(db)
    _daily(db, u)
    ping_control.set_hold(u.id, _hhmm_in(90), why="barre class")
    db.expire_all()
    ctx = agent_loop.build_loop_context(db.get(User, u.id), db)
    assert "## TEXTS ON HOLD until" in ctx and "(barre class)" in ctx and "Your replies to their texts are not held" in ctx
    assert "These are yours to adjust: update_reminder moves or skips the NEXT one" in ctx


def test_switch_off_nothing_changes(db, monkeypatch, sms_capture):
    import agent_tools
    import heartbeat
    import ping_control
    import reminders
    monkeypatch.setattr(config, "COACH_MOVES_PINGS_ENABLED", False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    u = _user(db, features_introduced={"texts_on_hold": {"until": (_now() + timedelta(hours=2)).isoformat(), "reminders": True}})
    row = _daily(db, u)
    assert ping_control.tools() == [] and ping_control.active_hold(u) is None
    assert heartbeat.guardrail_reason(u, db) != "texts_on_hold"
    assert agent_tools.dispatch_tool("update_reminder", {"reminder_id": row.id, "once": {"skip": True}}, u.id).startswith("error: text required")
    row.fire_at = _now() - timedelta(seconds=30)
    db.commit()
    assert reminders._fire_one(row.id, _now()) is True


def test_a_late_reminder_moved_past_midnight_goes_to_the_next_morning_not_an_error(db, on):
    """A reminder due at 11:50 pm moved 45 minutes later is 12:35 am the NEXT day. It used to answer "12:35am has
    already passed" (and the test above failed whenever the suite ran between 11:15 pm and midnight New York)."""
    import ping_control
    from models import Reminder
    u = _user(db)
    row = _daily(db, u)
    due_local = datetime(2026, 12, 11, 23, 50, tzinfo=NY)
    now = due_local.astimezone(timezone.utc).replace(tzinfo=None) - timedelta(minutes=30)        # 11:20 pm
    r = db.get(Reminder, row.id)
    r.fire_at = due_local.astimezone(timezone.utc).replace(tzinfo=None)
    db.commit()
    out = ping_control.move_next(u.id, row.id, "00:35", now=now)
    assert "error" not in out, out
    db.expire_all()
    got = _local(db.get(Reminder, row.id).fire_at)
    assert (got.year, got.month, got.day, got.hour, got.minute) == (2026, 12, 12, 0, 35)
    # a clock time that is hours gone, not just past midnight, is still refused
    r = db.get(Reminder, row.id)
    r.fire_at = due_local.astimezone(timezone.utc).replace(tzinfo=None)
    db.commit()
    assert "has already passed" in ping_control.move_next(u.id, row.id, "09:00", now=now)["error"]
