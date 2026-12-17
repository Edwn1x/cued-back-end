"""Someone who went quiet and did not answer "still want these?" has their repeating pings stopped, and is told
(quiet_pings.py).

Production 2026-12-11: 60% of the texts sent on a clock in seven days went to people who had not texted in two days
or more. One person, silent since 11-30, got 80 in a week: 53 water stickers, 20 reminders. He had been asked "still
want the water pings?" twice and never answered either. The 11-04 rule was "ask, and keep sending". The founder,
12-12: "it should stop them and tell them that".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _msg(db, uid, direction, mtype, days_ago, body="hey"):
    from models import Message
    db.add(Message(user_id=uid, direction=direction, body=body, message_type=mtype,
                   created_at=_now() - timedelta(days=days_ago)))
    db.commit()


def _asked(db, uid, days_ago):
    from reminders import QUIET_CHECKIN_TYPE
    _msg(db, uid, "out", QUIET_CHECKIN_TYPE, days_ago, "been a min. still want the water pings? …")


def _due(db, rid):
    from models import Reminder
    row = db.get(Reminder, rid)
    row.fire_at = _now() - timedelta(minutes=1)
    db.commit()


def _row(db, rid):
    from models import Reminder
    db.expire_all()
    return db.get(Reminder, rid)


def _user(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


@pytest.fixture
def sent(monkeypatch):
    calls = []
    import quiet_pings
    import reminders
    import sms
    monkeypatch.setattr(sms, "send_sms", lambda phone, text, **k: calls.append((text, k.get("message_type"))) or {"ok": True})
    monkeypatch.setattr(reminders, "_compose", lambda user, row: f"reminder: {row.text}")
    monkeypatch.setattr(quiet_pings, "write", lambda user, names, days, rows=None, session=None: f"stopping {quiet_pings.said(names)}")
    monkeypatch.setattr(config, "QUIET_PINGS_STOP_ENABLED", True)
    monkeypatch.setattr(config, "WATER_GIF_ENABLED", False)
    monkeypatch.setattr(config, "INTERVAL_GATE_V2_ENABLED", False)
    monkeypatch.setattr(config, "PROGRAM_REMINDER_YIELDS_TO_BRIEFING_ENABLED", False)
    monkeypatch.setattr(config, "PROGRAM_REMINDER_QUIET_GATE_ENABLED", False)
    return calls


def _person(db, *, last_text_days_ago, asked_days_ago=None):
    """Water every 2h, a posture break twice a day, the program's gym ping."""
    from reminders import create_reminder
    u = make_user(db, user_timezone="America/Los_Angeles", onboarding_step=3, wake_time="07:00", sleep_time="23:00")
    _msg(db, u.id, "in", "freeform", last_text_days_ago)
    if asked_days_ago is not None:
        _asked(db, u.id, asked_days_ago)
    water = create_reminder(u.id, "drink water", "09:00", every_hours=2, source="offer")["id"]
    posture = create_reminder(u.id, "posture break: chin tucks x10, doorway stretch", "14:00",
                              days="mon,tue,wed,thu,fri,sat,sun", source="model")["id"]
    gym = create_reminder(u.id, "gym", "08:00", days="mon,tue,wed,thu,fri,sat", source="program")["id"]
    return u, water, posture, gym


def test_asked_and_still_silent_the_pings_stop_and_they_are_told_once(db, sent, caplog):
    """The founder's timing, 12-12: asked at 3 quiet days, stopped 1 day after an unanswered ask."""
    import logging
    import quiet_pings
    from reminders import _fire_one
    caplog.set_level(logging.INFO)
    assert (config.REMINDER_MAX_QUIET_DAYS, config.QUIET_PINGS_STOP_AFTER_ASK_DAYS) == (3, 1)
    u, water, posture, gym = _person(db, last_text_days_ago=4.2, asked_days_ago=1.1)
    _due(db, posture)
    assert _fire_one(posture, _now()) is True
    assert sent == [("stopping the water, posture break and gym pings", quiet_pings.MESSAGE_TYPE)]
    assert "QUIET_PINGS_STOPPED" in caplog.text
    assert quiet_pings.is_stopped(_user(db, u.id))
    # nothing is lost: every row is still there, armed for its next time
    for rid in (water, posture, gym):
        _due(db, rid)
        assert _fire_one(rid, _now()) is False
        row = _row(db, rid)
        assert row.active and row.cancelled_at is None and row.fire_at > _now()
    assert len(sent) == 1                                            # told once, then quiet


def test_the_ask_still_comes_first_and_gets_time_to_be_answered(db, sent):
    import quiet_pings
    from reminders import _fire_one, QUIET_CHECKIN_TYPE
    u, water, posture, gym = _person(db, last_text_days_ago=3.2)
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == QUIET_CHECKIN_TYPE      # never asked: ask
    _asked(db, u.id, days_ago=0.5)
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == "reminder"              # asked this morning: wait
    assert not quiet_pings.is_stopped(_user(db, u.id))


def test_a_thumbs_up_on_the_ask_keeps_them(db, sent):
    import quiet_pings
    from reminders import _fire_one
    u, water, posture, gym = _person(db, last_text_days_ago=20, asked_days_ago=3)
    _msg(db, u.id, "in", "reaction", 2.9, "👍")
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == "reminder"
    assert not quiet_pings.is_stopped(_user(db, u.id))


def test_someone_who_texted_after_the_ask_and_went_quiet_again_is_asked_again_not_stopped_cold(db, sent, monkeypatch):
    """The shape in production: asked 11-29, texted 11-30 about something else, silent since. That ask was not
    left unanswered, so nothing stops yet; and the next ask does not wait out the two-week window either."""
    import quiet_pings
    from reminders import _fire_one, QUIET_CHECKIN_TYPE
    u, water, posture, gym = _person(db, last_text_days_ago=12, asked_days_ago=13)
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == QUIET_CHECKIN_TYPE
    assert not quiet_pings.is_stopped(_user(db, u.id))
    _asked(db, u.id, days_ago=2.1)                                   # that new ask, two days on, still nothing
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == quiet_pings.MESSAGE_TYPE
    # switched off, the old window stands: asked 13 days ago means not asked again until 14
    monkeypatch.setattr(config, "QUIET_PINGS_STOP_ENABLED", False)
    u2, w2, p2, g2 = _person(db, last_text_days_ago=12, asked_days_ago=13)
    _due(db, p2)
    assert _fire_one(p2, _now()) is True and sent[-1][1] == "reminder"


def test_a_one_time_reminder_they_asked_for_still_goes(db, sent):
    from reminders import create_reminder, _fire_one
    import quiet_pings
    u, water, posture, gym = _person(db, last_text_days_ago=9, asked_days_ago=3)
    _due(db, posture)
    _fire_one(posture, _now())
    assert quiet_pings.is_stopped(_user(db, u.id))
    once = create_reminder(u.id, "back up ur iMessages", "18:00", date_str="tomorrow", source="model")["id"]
    _due(db, once)
    assert _fire_one(once, _now()) is True and sent[-1] == ("reminder: back up ur iMessages", "reminder")


def test_any_text_brings_them_back_and_the_coach_knows_what_happened(db, sent):
    import quiet_pings
    import reminders
    from reminders import _fire_one
    u, water, posture, gym = _person(db, last_text_days_ago=9, asked_days_ago=3)
    _due(db, posture)
    _fire_one(posture, _now())
    block = reminders.context_block(_user(db, u.id), db)
    assert "STOPPED" in block and "went quiet" in block
    assert quiet_pings.lift(_user(db, u.id), db) is True
    row = _user(db, u.id)
    assert not quiet_pings.is_stopped(row)
    block = reminders.context_block(row, db)
    assert "BACK ON" in block and "STOPPED" not in block.replace("were stopped", "")
    _msg(db, u.id, "in", "freeform", 0)
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == "reminder"
    assert quiet_pings.lift(_user(db, u.id), db) is False            # nothing to lift for anyone else


def test_a_tapback_or_a_tap_on_a_card_counts_as_coming_back_on_any_path(db, sent):
    """Not every way of showing up runs the inbound-text route. The gate reads the record itself."""
    import quiet_pings
    from reminders import _fire_one
    u, water, posture, gym = _person(db, last_text_days_ago=9, asked_days_ago=3)
    _due(db, posture)
    _fire_one(posture, _now())
    assert quiet_pings.is_stopped(_user(db, u.id))
    from models import Message
    db.add(Message(user_id=u.id, direction="in", body="❤️", message_type="reaction",
                   created_at=_now() + timedelta(seconds=5)))
    db.commit()
    _due(db, posture)
    later = _now() + timedelta(minutes=1)
    assert _fire_one(posture, later) is True and sent[-1][1] == "reminder"
    assert not quiet_pings.is_stopped(_user(db, u.id))


def test_an_inbound_text_lifts_it_before_the_turn(db, sent, sms_capture, driver):
    import quiet_pings
    u, water, posture, gym = _person(db, last_text_days_ago=9, asked_days_ago=3)
    _due(db, posture)
    from reminders import _fire_one
    _fire_one(posture, _now())
    assert quiet_pings.is_stopped(_user(db, u.id))
    driver.send(_user(db, u.id), "hey im back")
    assert not quiet_pings.is_stopped(_user(db, u.id))


def test_with_the_ask_switched_off_they_are_stopped_at_the_limit_and_told(db, sent, monkeypatch):
    import quiet_pings
    from reminders import _fire_one
    monkeypatch.setattr(config, "QUIET_PINGS_ASK_FIRST", False)
    u, water, posture, gym = _person(db, last_text_days_ago=4)
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == quiet_pings.MESSAGE_TYPE
    u2, w2, p2, g2 = _person(db, last_text_days_ago=2)
    _due(db, p2)
    assert _fire_one(p2, _now()) is True and sent[-1][1] == "reminder"


def test_the_names_are_the_ones_a_person_would_use():
    import quiet_pings

    class R:
        def __init__(self, text, every_hours=None, source="model"):
            self.text, self.every_hours, self.source = text, every_hours, source
    names = quiet_pings.names([R("drink water", every_hours=2), R("gym", source="program"),
                               R("posture break: chin tucks x10"), R("posture break: chin tucks x10"),
                               R("take creatine with breakfast every single morning")])
    assert names == ["water", "gym", "posture break", "take creatine with breakfast"]
    assert quiet_pings.said(names) == "the water, gym, posture break and take creatine with breakfast pings"
    assert quiet_pings.said(["water"]) == "the water pings"
    assert quiet_pings.said([]) == "the pings"


def test_a_line_the_coach_writes_badly_falls_back_to_plain_words(db, monkeypatch):
    import quiet_pings
    import workouts.review as review
    u = make_user(db, onboarding_step=3)
    for bad in ("", "ok", "Still want them? " + "x" * 30, "y" * 400):
        monkeypatch.setattr(review, "_call", lambda *a, _b=bad, **k: _b)
        assert quiet_pings.write(u, ["water", "gym"], 9) == quiet_pings.fallback(["water", "gym"])
    monkeypatch.setattr(review, "_call", lambda *a, **k: "I'm stopping the water and gym pings for now. Text me and they're back.")
    assert quiet_pings.write(u, ["water", "gym"], 9).startswith("I'm stopping the water and gym pings")
    assert "water and gym" in quiet_pings.fallback(["water", "gym"]) and "?" not in quiet_pings.fallback(["water"])


def test_switch_off_nothing_changes(db, sent, monkeypatch):
    import quiet_pings
    from reminders import _fire_one
    monkeypatch.setattr(config, "QUIET_PINGS_STOP_ENABLED", False)
    u, water, posture, gym = _person(db, last_text_days_ago=9, asked_days_ago=3)
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == "reminder"
    assert not quiet_pings.is_stopped(_user(db, u.id))
    # a state left from when it was on does not hold anything back once it is off
    from sqlalchemy.orm.attributes import flag_modified
    row = _user(db, u.id)
    row.features_introduced = dict(row.features_introduced or {}, pings_stopped={"at": _now().isoformat()})
    flag_modified(row, "features_introduced")
    db.commit()
    _due(db, posture)
    assert _fire_one(posture, _now()) is True and sent[-1][1] == "reminder"
