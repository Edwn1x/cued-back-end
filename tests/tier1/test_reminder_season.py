"""A standing reminder stops when the reason it was set is over, and they are told once (reminder_season.py).

Founder, 2026-12-21: "sarahs and alex's pings that are related to school shouldnt even be going out anymore because
the semester is over". One had ten "time for internship or research applications?" a week and "go study" five days a
week, set in November; the other a "walk away from the desk" every two hours, set for finals.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def midday_tz() -> str:
    n = datetime.now(timezone.utc).hour - 12          # a zone where it is about noon now (Etc/GMT+N is UTC minus N)
    return f"Etc/GMT{n:+d}" if n else "Etc/GMT"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setattr(config, "REMINDER_SEASON_HOLD_ENABLED", True)
    monkeypatch.setattr(config, "REMINDER_SEES_THE_DAY_ENABLED", True)
    monkeypatch.setattr(config, "REMINDERS_ENABLED", True)


def _student(db, **kw):
    base = dict(onboarding_step=3, name="Alex", occupation_kind="student", school="uc berkeley", place_id="berkeley",
                user_timezone=midday_tz())
    return make_user(db, **{**base, **kw})


def _reminder(db, u, text, *, every_hours=None, days="mon,tue,wed,thu,fri,sat,sun", due=True):
    from models import Reminder, Message
    db.add(Message(user_id=u.id, direction="in", body="ok", message_type="freeform", created_at=_now() - timedelta(hours=1)))
    r = Reminder(user_id=u.id, text=text, local_time="12:00", recur_days=None if every_hours else days,
                 every_hours=every_hours, source="model", active=True,
                 fire_at=_now() - timedelta(seconds=30) if due else _now() + timedelta(days=2))
    db.add(r)
    db.commit()
    return r


def _row(db, rid):
    from models import Reminder
    db.expire_all()
    return db.get(Reminder, rid)


# ── where the school year stands ─────────────────────────────────────────────

def test_the_writer_is_told_where_their_school_year_stands(db):
    from reminder_season import season_line
    u = _student(db)
    brk = season_line(u, date(2026, 12, 22))
    assert "the break before spring semester now" in brk and "Classes start again Tue Jan 19" in brk
    assert season_line(u, date(2026, 10, 7)).startswith("Their school's calendar: fall semester is on, until Fri Dec 18")
    other = _student(db, school="nyu", place_id="other", phone="+15550002001")
    assert "not on file" in season_line(other, date(2026, 12, 22))
    assert season_line(make_user(db, occupation_kind="working", place_id="none", phone="+15550002002"), date(2026, 12, 22)) is None


def test_the_writer_may_answer_hold_for_a_repeating_reminder(db, anthropic_stub):
    import reminders
    u = _student(db)
    r = _reminder(db, u, "go study")
    anthropic_stub.push("Study time.")
    reminders._compose(u, r)
    call = anthropic_stub.calls[-1]
    assert "## THEIR SCHOOL YEAR" in " ".join(b["text"] for b in call["system"])
    ask = call["messages"][0]["content"]
    assert "`HOLD: " in ask and "water, the gym, food, medication" in ask


# ── the hold ─────────────────────────────────────────────────────────────────

def test_one_hold_pauses_what_shares_the_reason_and_tells_them_once(db, anthropic_stub, sms_capture):
    import reminders
    u = _student(db)
    study = _reminder(db, u, "go study")
    apps = _reminder(db, u, "hey check if u have time for internship or research applications", due=False)
    water = _reminder(db, u, "drink water", every_hours=3, due=False)
    gym = _reminder(db, u, "go run", days="tue,thu", due=False)
    back = (date.today() + timedelta(days=30)).isoformat()
    anthropic_stub.push("HOLD: the semester is over")
    anthropic_stub.push(json.dumps({"hold": [study.id, apps.id, 999999], "until": back,
                                    "text": "Finals are done, so I'm pausing the study and application pings until "
                                            "classes start. Say the word if you want any kept."}))
    assert reminders._fire_one(study.id, _now()) is True
    assert [b for _p, b in sms_capture] == ["Finals are done, so I'm pausing the study and application pings until "
                                           "classes start. Say the word if you want any kept."]
    review = anthropic_stub.calls[-1]["messages"][0]["content"]
    assert f"id {water.id}: 'drink water'" in review and "the semester is over" in review
    for rid in (study.id, apps.id):
        row = _row(db, rid)
        assert row.held_reason == "the semester is over" and row.held_until and row.fire_at >= row.held_until
    for rid in (water.id, gym.id):
        assert _row(db, rid).held_reason is None, "everyday ones keep going"
    feats = db.get(type(u), u.id).features_introduced
    assert feats["reminders_held"]["ids"] == [study.id, apps.id] and feats["reminders_held"]["until"] == back

    # The coach sees what is on hold, and not as pending.
    import reminders as R
    block = R.context_block(db.get(type(u), u.id), db)
    assert "ON HOLD (the semester is over" in block and "resume=true" in block and "pending: 'go study'" not in block

    # The same stretch, another row: it joins without a second text.
    late = _reminder(db, u, "review flashcards")
    anthropic_stub.push("HOLD: no classes")
    assert reminders._fire_one(late.id, _now()) is True and len(sms_capture) == 1
    assert _row(db, late.id).held_reason == "no classes"


def test_a_held_reminder_waits_then_comes_back_on_its_date(db, anthropic_stub, sms_capture):
    import reminders
    u = _student(db)
    r = _reminder(db, u, "go study")
    row = _row(db, r.id)
    row.held_reason, row.held_until = "the semester is over", _now() + timedelta(days=3)
    db.commit()
    assert reminders._fire_one(r.id, _now()) is False and sms_capture == []
    assert _row(db, r.id).fire_at >= _now() + timedelta(days=3) - timedelta(minutes=1)
    row = _row(db, r.id)
    row.held_until, row.fire_at = _now() - timedelta(minutes=1), _now() - timedelta(seconds=30)
    db.commit()
    anthropic_stub.push("Study time, first day back.")
    assert reminders._fire_one(r.id, _now()) is True
    assert _row(db, r.id).held_reason is None and sms_capture[-1][1] == "Study time, first day back."


def test_they_can_have_one_back_now(db):
    from agent_tools import dispatch_tool
    u = _student(db)
    r = _reminder(db, u, "go study", due=False)
    assert dispatch_tool("update_reminder", {"reminder_id": r.id, "resume": True}, u.id) == "error: that one isn't on hold"
    row = _row(db, r.id)
    row.held_reason, row.held_until = "the semester is over", None
    db.commit()
    out = dispatch_tool("update_reminder", {"reminder_id": r.id, "resume": True}, u.id)
    assert out.startswith("ok: it's back on") and _row(db, r.id).held_reason is None


def test_a_review_that_fails_still_holds_the_one_and_says_so(db, anthropic_stub, sms_capture):
    import reminders
    u = _student(db)
    r = _reminder(db, u, "go study")
    anthropic_stub.push("HOLD: the semester is over")
    anthropic_stub.push("not json at all")
    assert reminders._fire_one(r.id, _now()) is True
    assert _row(db, r.id).held_reason == "the semester is over"
    assert "Pausing the 'go study' reminder" in sms_capture[-1][1]


def test_a_one_off_is_never_held_and_switched_off_nothing_changes(db, anthropic_stub, sms_capture, monkeypatch):
    import reminders
    u = _student(db)
    one = _reminder(db, u, "call mom", days=None)
    anthropic_stub.push("HOLD: whatever")
    assert reminders._fire_one(one.id, _now()) is True and sms_capture[-1][1] == "reminder: call mom"
    monkeypatch.setattr(config, "REMINDER_SEASON_HOLD_ENABLED", False)
    r = _reminder(db, u, "go study")
    anthropic_stub.push("Study time.")
    reminders._compose(u, r)
    call = anthropic_stub.calls[-1]
    assert "HOLD:" not in call["messages"][0]["content"] and "THEIR SCHOOL YEAR" not in " ".join(b["text"] for b in call["system"])
