"""'Later' is a promise, so it goes on the ledger (build plan steps 2.3 and 3.5).

When someone puts off the goal talk or the Sunday sit-down, the coach says it will come back at a time.
Until now that time was a note the 45-minute check-in MIGHT act on. With the commitments ledger on, it is
a row like any other promise of the coach's: followed up once when due, never at night or into a live
conversation, and dropped when the thing it was for has happened anyway.

Ledger off: both keep their own timers, exactly as before.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    for name in ("COMMITMENTS_ENABLED", "GOAL_RECORD_ENABLED", "GOAL_INVITE_ENABLED", "SUNDAY_REVIEW_ENABLED"):
        monkeypatch.setattr(config, name, True)


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Riley", user_timezone="America/Los_Angeles", goal="muscle_building")
    kw.update(over)
    return make_user(db, **kw)


def _rows(db, u):
    from models import Commitment
    db.expire_all()
    return db.query(Commitment).filter(Commitment.user_id == u.id).order_by(Commitment.id).all()


def _row(db, u):
    from models import User
    db.expire_all()
    return db.get(User, u.id)


def test_putting_off_the_goal_talk_opens_the_coachs_promise_at_that_time(db):
    import goal_invite
    u = _user(db)
    when = _utcnow() + timedelta(hours=5)
    assert goal_invite.answer(u.id, "later", when_utc=when)["ok"]
    (r,) = _rows(db, u)
    assert (r.who, r.status, r.source) == ("coach", "open", "goal_invite") and "goal" in r.what
    assert abs((r.due_at - when).total_seconds()) < 2
    # the check-in no longer carries it as well: one way back, not two
    assert goal_invite.heartbeat_signal(_row(db, u), now=when + timedelta(minutes=5)) is None


def test_a_new_time_moves_the_same_row_and_a_no_drops_it(db):
    import goal_invite
    u = _user(db)
    goal_invite.answer(u.id, "later", when_utc=_utcnow() + timedelta(hours=5))
    goal_invite.answer(u.id, "later", when_utc=_utcnow() + timedelta(hours=30))
    (r,) = _rows(db, u)
    assert r.due_at > _utcnow() + timedelta(hours=29)
    goal_invite.answer(u.id, "no")
    (r,) = _rows(db, u)
    assert r.status == "dropped" and "said no" in r.outcome


def test_setting_the_goal_before_then_drops_the_promise(db):
    import goal_invite
    import goals
    from models import Message
    u = _user(db)
    goal_invite.answer(u.id, "later", when_utc=_utcnow() + timedelta(hours=5))
    db.add(Message(user_id=u.id, direction="in", body="honestly i want to bench 185 by spring", message_type="freeform"))
    db.commit()
    by = (_utcnow() + timedelta(days=120)).date().isoformat()
    r = goals.set_goal(u.id, destination="bench 185", by_date=by, by_label="spring", week_target="3 sessions",
                       week_sessions=3, their_words="i want to bench 185 by spring", goal_kind="muscle_building")
    assert r["ok"], r
    (row,) = _rows(db, u)
    assert row.status == "dropped" and "goal" in row.outcome


def test_putting_off_the_sunday_sit_down_does_the_same(db):
    import sunday_review
    u = _user(db)
    when = _utcnow() + timedelta(hours=3)
    assert sunday_review.answer(u.id, "later", when_utc=when)["ok"]
    (r,) = _rows(db, u)
    assert (r.who, r.source) == ("coach", "sunday_review") and "week" in r.what
    assert "ONE line asking if now works" in r.what and "unknown" in r.what and len(r.what) <= 200
    assert sunday_review.heartbeat_signal(_row(db, u), now=when + timedelta(minutes=5)) is None
    sunday_review.answer(u.id, "no")
    assert _rows(db, u)[0].status == "dropped"


def test_with_the_ledger_off_both_keep_their_own_timers(db, monkeypatch):
    import goal_invite
    import sunday_review
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", False)
    u = _user(db)
    when = _utcnow() + timedelta(hours=1)
    goal_invite.answer(u.id, "later", when_utc=when)
    sunday_review.answer(u.id, "later", when_utc=when)
    assert _rows(db, u) == []
    assert goal_invite.heartbeat_signal(_row(db, u), now=when + timedelta(minutes=5)) is not None
