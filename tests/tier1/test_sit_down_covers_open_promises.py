"""The Sunday sit-down covers what the coach said it would come back to, and closes it.

Production, 2026-12-27 (4:00 pm in Asia/Bangkok): the coach had said, days before, that it would "review the
1,400–1,500 cal week: weight trend and intake" on Sunday at 7:00 pm. The Sunday sit-down began at 4:00 pm and went
over that same week: the days she hit 1,400–1,500, the days she did not, her waist. The promise was still open and
set to go off three hours later as a second review of the week she had just been through. Nothing told the coach
the two were the same thing: the sit-down block said how to run a review, and the promise sat in another block.

Founder, 2026-12-27: "that should be folded into this current sit down session and removed from later".

Code cannot tell which promise a sit-down covers. So the sit-down block names the coach's own open promises, and
the coach closes the ones it covers.

  - a promise of the coach's that is still open is named in the sit-down block, with its id and when it is due
  - what THEY said they'd do is not: the sit-down does not close their plans for them
  - the sit-down's own "later" is not: it is the sit-down
  - nothing open of the coach's: the block is what it was
  - the coach closing it in the sit-down means nothing goes out when its time comes
  - once closed it is off the open list, so the sit-down keeps naming what it promised until the sit-down is done
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TZ = ZoneInfo("Asia/Bangkok")
ASKED = datetime(2026, 12, 27, 16, 0, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)      # Sunday 4:00 pm
DUE = datetime(2026, 12, 27, 19, 0, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)        # Sunday 7:00 pm
NOW = ASKED + timedelta(minutes=2)
PROMISE = "review the 1,400–1,500 cal week: weight trend and intake"


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name in ("GOAL_RECORD_ENABLED", "SUNDAY_REVIEW_ENABLED", "COMMITMENTS_ENABLED", "SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED"):
        monkeypatch.setattr(config, name, True)
    import sunday_review as sr
    monkeypatch.setattr(sr, "_utcnow", lambda: NOW)


def _user(db):
    import sunday_review as sr
    u = make_user(db, onboarding_step=3, name="Sam", user_timezone="Asia/Bangkok", preferred_channel="imessage",
                  calorie_target=1450, protein_target=118)
    u.goal_record = {"destination": "49 to 50 kg", "by": "2027-03-31", "status": "active", "focus": ["food"], "history": [],
                     "week": {"text": "eat 1,400 or more on 6 days", "by": "2026-12-27"},
                     "set_at": (ASKED - timedelta(days=9)).isoformat(), "reviewed_at": (ASKED - timedelta(days=9)).isoformat()}
    db.commit()
    sr._save(u.id, {"asked_at": ASKED.isoformat(), "status": "asked"})
    return u


def _block(db, u):
    import sunday_review as sr
    from models import User
    db.expire_all()
    return sr.for_reply_turn(db.get(User, u.id), db)


def test_the_sit_down_names_the_review_the_coach_promised_for_later_that_day(db):
    import commitments
    u = _user(db)
    row = commitments.open_(u.id, "coach", PROMISE, due_at=DUE)
    block = _block(db, u)
    assert block.startswith("## SUNDAY SIT-DOWN")
    assert f"[c{row['id']}] {PROMISE} (due today 7 pm)" in block
    assert "close_commitment" in block and "second review of the same week" in block


def test_a_promise_whose_time_has_passed_is_named_as_past(db):
    import commitments
    u = _user(db)
    row = commitments.open_(u.id, "coach", "look at how the protein went", due_at=NOW - timedelta(hours=20))
    assert f"[c{row['id']}] look at how the protein went (was due yesterday" in _block(db, u)


def test_what_they_said_they_would_do_is_not_the_sit_downs_to_close(db):
    import commitments
    u = _user(db)
    commitments.open_(u.id, "user", "book the next InBody for around Jan 20", due_at=DUE + timedelta(days=3))
    block = _block(db, u)
    assert block.startswith("## SUNDAY SIT-DOWN")
    assert "InBody" not in block and "Still open from before" not in block


def test_the_sit_downs_own_later_is_not_listed_as_something_to_cover(db):
    import commitments
    import sunday_review as sr
    u = _user(db)
    commitments.promise(u.id, sr.LEDGER_SOURCE, "go over the week with them", NOW - timedelta(minutes=1))
    assert "Still open from before" not in _block(db, u)


def test_with_nothing_open_of_the_coachs_the_block_is_what_it_was(db, monkeypatch):
    import commitments
    u = _user(db)
    plain = _block(db, u)
    assert "Still open from before" not in plain
    commitments.open_(u.id, "coach", PROMISE, due_at=DUE)
    assert _block(db, u) != plain
    monkeypatch.setattr(config, "SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED", False)
    assert _block(db, u) == plain                                    # switched off: as before
    monkeypatch.setattr(config, "SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED", True)
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", False)
    assert _block(db, u) == plain                                    # no ledger: nothing to name


def test_no_sit_down_open_means_no_block_at_all(db):
    import commitments
    import sunday_review as sr
    u = _user(db)
    commitments.open_(u.id, "coach", PROMISE, due_at=DUE)
    sr._save(u.id, {"asked_at": ASKED.isoformat(), "status": "done"})
    assert _block(db, u) is None


def test_closed_in_the_sit_down_it_does_not_come_back_at_its_time(db, monkeypatch):
    """The coach closes it with the tool it already has; when 7:00 pm comes there is nothing to send."""
    import commitments
    from models import Commitment, Message
    u = _user(db)
    row = commitments.open_(u.id, "coach", PROMISE, due_at=DUE)
    wrote = []
    monkeypatch.setattr(commitments, "_blocked", lambda user, session, now, **kw: None)
    monkeypatch.setattr(commitments, "write_followup", lambda user, items, *, light: wrote.append(items) or "Here's your week.")
    result = commitments.handle_close_commitment(u.id, {"id": f"c{row['id']}", "outcome": "went over it in the Sunday sit-down"})
    assert "error" not in result.lower()
    db.expire_all()
    r = db.get(Commitment, row["id"])
    assert r.status == "done" and r.next_check_at is None
    assert commitments.fire_due(DUE + timedelta(minutes=5)) == 0
    assert wrote == []
    assert db.query(Message).filter(Message.user_id == u.id, Message.direction == "out").count() == 0
    block = _block(db, u)
    assert "Still open from before" not in block                     # it is not open any more
    assert f"Closed since this sit-down began, so it will not come back on its own: {PROMISE}." in block


def test_a_promise_closed_before_the_sit_down_began_is_not_brought_back(db):
    import commitments
    from models import Commitment
    u = _user(db)
    row = commitments.open_(u.id, "coach", "send the snack list", due_at=ASKED - timedelta(days=1))
    commitments.close(u.id, row["id"], "sent it")
    r = db.get(Commitment, row["id"])
    r.closed_at = ASKED - timedelta(hours=5)
    db.commit()
    assert "Closed since this sit-down began" not in _block(db, u)


def test_one_dropped_as_moot_is_not_named_as_folded_in(db):
    import commitments
    u = _user(db)
    row = commitments.open_(u.id, "coach", "check how the trip went", due_at=DUE)
    commitments.close(u.id, row["id"], "the trip was cancelled", status="dropped")
    assert "Closed since this sit-down began" not in _block(db, u)
