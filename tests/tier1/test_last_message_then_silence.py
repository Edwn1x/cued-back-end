"""One last message, then silence (gone_quiet.py).

Production 2026-12-08: six people who had not texted in three to eight weeks were still being checked in on. One had
texted last on the day she signed up, October 13, and had had 13 check-ins since; another had 25 in four weeks. The
coach slowed down but never stopped. The founder: "one last message and then silence".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def on(monkeypatch):
    import gone_quiet
    monkeypatch.setattr(config, "LAST_MESSAGE_THEN_SILENCE_ENABLED", True)
    # This file pins the rule on its own: six unanswered texts first. With the check-in reading the person
    # (checkin_person.py) one is enough, since at most one goes per stretch of silence; that is tested there.
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(gone_quiet, "write", lambda user, f: "I'll stop texting so I'm not noise. Text me anytime.")


def _quiet_person(db, *, days=30, checkins=8, reminders=0, **kw):
    from models import Message
    u = make_user(db, **dict(dict(onboarding_step=3, wake_time="08:00", sleep_time="23:00"), **kw))
    t0 = _now() - timedelta(days=days)
    db.add(Message(user_id=u.id, direction="in", body="ok", message_type="freeform", created_at=t0))
    for i in range(checkins):
        db.add(Message(user_id=u.id, direction="out", body=f"hey {i}", message_type="heartbeat",
                       created_at=t0 + timedelta(days=1 + i * 2)))
    for i in range(reminders):
        db.add(Message(user_id=u.id, direction="out", body="gym", message_type="reminder",
                       created_at=t0 + timedelta(days=1 + i)))
    db.commit()
    return u


def test_it_is_due_after_weeks_of_silence_and_a_pile_of_unanswered_check_ins(db, on):
    import gone_quiet
    u = _quiet_person(db, days=30, checkins=8)
    f = gone_quiet.due(db, u)
    assert f and f["unanswered"] == 8 and 29 < f["days"] < 31


@pytest.mark.parametrize("days,checkins", [(10, 12), (40, 3)])
def test_not_due_when_it_has_not_been_long_or_the_coach_has_barely_texted(db, on, days, checkins):
    import gone_quiet
    assert gone_quiet.due(db, _quiet_person(db, days=days, checkins=checkins)) is None


def test_reminders_they_set_up_are_not_the_coach_reaching_out(db, on):
    import gone_quiet
    u = _quiet_person(db, days=40, checkins=2, reminders=30)
    assert gone_quiet.facts(db, u)["unanswered"] == 2 and gone_quiet.due(db, u) is None


def test_not_for_someone_still_in_setup_opted_out_or_who_never_texted(db, on):
    import gone_quiet
    assert gone_quiet.due(db, _quiet_person(db, onboarding_step=2)) is None
    assert gone_quiet.due(db, _quiet_person(db, opted_out=True)) is None
    assert gone_quiet.due(db, make_user(db, onboarding_step=3)) is None


def test_the_last_message_goes_once_and_then_the_coach_is_silent(db, on, sms_capture):
    import gone_quiet
    import heartbeat
    from models import Message, User
    u = _quiet_person(db)
    said = gone_quiet.say_it(u.id)
    assert said and [b for _, b in sms_capture] == [said]
    db.expire_all()
    row = db.get(User, u.id)
    st = row.features_introduced["gone_quiet"]
    assert st["unanswered"] == 8 and gone_quiet.is_silent(row)
    assert db.query(Message).filter_by(user_id=u.id, message_type="last_message").count() == 1
    assert heartbeat.guardrail_reason(row, db) == "gone_quiet"            # recap, Sunday, follow-ups, gym beats all read this
    assert gone_quiet.say_it(u.id) is None and len(sms_capture) == 1      # never a second "last" message


def test_the_tick_sends_it_instead_of_another_check_in(db, on, sms_capture, monkeypatch):
    import heartbeat
    from models import HeartbeatTick
    u = _quiet_person(db)
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda user, session, now=None: None)
    monkeypatch.setattr(heartbeat, "decide", lambda uid, **k: (_ for _ in ()).throw(AssertionError("no check-in tonight")))
    heartbeat.heartbeat_tick(u.id)
    assert len(sms_capture) == 1
    tick = db.query(HeartbeatTick).filter_by(user_id=u.id).order_by(HeartbeatTick.id.desc()).first()
    assert tick.spoke and tick.reason == "last_message"


def test_any_text_from_them_brings_the_coach_back(db, on, sms_capture):
    import gone_quiet
    import heartbeat
    from models import User
    u = _quiet_person(db)
    gone_quiet.say_it(u.id)
    db.expire_all()
    row = db.get(User, u.id)
    assert gone_quiet.lift(row, db) is True
    db.expire_all()
    row = db.get(User, u.id)
    assert not gone_quiet.is_silent(row) and row.features_introduced.get("came_back_at")
    assert heartbeat.guardrail_reason(row, db) != "gone_quiet"
    assert gone_quiet.lift(row, db) is False                               # nothing to lift for anyone else


def test_an_inbound_text_lifts_it_before_the_turn(db, on, sms_capture, driver):
    import gone_quiet
    from models import User
    u = _quiet_person(db)
    gone_quiet.say_it(u.id)
    driver.send(db.get(User, u.id), "hey im back")
    db.expire_all()
    assert not gone_quiet.is_silent(db.get(User, u.id))


def test_the_programs_gym_ping_and_their_own_reminders_stop_too(db, on, sms_capture):
    import gone_quiet
    import reminders
    from models import Reminder
    u = _quiet_person(db)
    gone_quiet.say_it(u.id)
    n = len(sms_capture)
    past = _now() - timedelta(minutes=1)
    mine = Reminder(user_id=u.id, text="gym", local_time="13:00", recur_days="mon,tue,wed,thu,fri,sat,sun",
                    source="program", fire_at=past, active=True)
    theirs = Reminder(user_id=u.id, text="take creatine", local_time="13:00", recur_days="mon,tue,wed,thu,fri,sat,sun",
                      source="user", fire_at=past, active=True)
    db.add_all([mine, theirs])
    db.commit()
    assert reminders._fire_one(mine.id, _now()) is False and len(sms_capture) == n
    db.expire_all()
    assert db.get(Reminder, mine.id).active and db.get(Reminder, mine.id).fire_at > _now()      # re-armed, not lost
    assert reminders._fire_one(theirs.id, _now()) is False and len(sms_capture) == n            # theirs too (founder 12-09)
    db.expire_all()
    assert db.get(Reminder, theirs.id).active and db.get(Reminder, theirs.id).fire_at > _now()  # re-armed for when they're back


def test_their_water_pings_stop_too_and_come_back_when_they_text(db, on, sms_capture):
    import gone_quiet
    import reminders
    from models import Reminder, User
    u = _quiet_person(db)
    gone_quiet.say_it(u.id)
    n = len(sms_capture)
    water = Reminder(user_id=u.id, text="drink water", local_time="06:30", every_hours=3, source="model",
                     fire_at=_now() - timedelta(minutes=1), active=True)
    db.add(water)
    db.commit()
    assert reminders._fire_one(water.id, _now()) is False and len(sms_capture) == n
    db.expire_all()
    gone_quiet.lift(db.get(User, u.id), db)
    db.expire_all()
    row = db.get(Reminder, water.id)
    assert row.active and not gone_quiet.is_silent(db.get(User, u.id))


def test_a_line_the_coach_writes_badly_falls_back_to_plain_words(db, monkeypatch):
    import gone_quiet
    import workouts.review as review
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(review, "_system", lambda *a, **k: "sys")
    for bad in ("Are you still there?", "", None, "x" * 400):
        monkeypatch.setattr(review, "_call", lambda *a, _b=bad, **k: _b)
        assert gone_quiet.write(u, {"days": 30, "unanswered": 9}) == gone_quiet.FALLBACK
    monkeypatch.setattr(review, "_call", lambda *a, **k: "I'll go quiet so I'm not noise. --- Text me anytime and we pick it back up.")
    assert gone_quiet.write(u, {"days": 30, "unanswered": 9}) == "I'll go quiet so I'm not noise. Text me anytime and we pick it back up."


def test_switch_off_nothing_changes(db, monkeypatch, sms_capture):
    import gone_quiet
    import heartbeat
    monkeypatch.setattr(config, "LAST_MESSAGE_THEN_SILENCE_ENABLED", False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    u = _quiet_person(db, features_introduced={"gone_quiet": {"at": "2026-12-01T00:00:00"}})
    assert gone_quiet.due(db, u) is None and gone_quiet.say_it(u.id) is None and not gone_quiet.is_silent(u)
    assert heartbeat.guardrail_reason(u, db) != "gone_quiet" and sms_capture == []
