"""The coach can change someone's role or place when they say so, and confirms before saving
(build plan step 1.5).

Founder, 2026-12-04, on "place is their campus": "not necessarily true all the time though?" A
student is home for break; someone graduates, transfers, starts a job. So there are two places:
the usual one (the school or job on file) and where they are right now, with dates.

  - nothing is written without a confirmation on record: the tool stages the change, the coach
    reflects it back, and only a later turn can commit it
  - "im home for break till jan 12" → one confirm question, then a current place with an end date
  - while they are away, their campus's gym texts stop and the campus defaults are not theirs
  - it lapses on its own when the date passes; "im back" clears it
  - role changes (graduated, started a job, transferred) go through the same gate
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

TODAY = date(2026, 12, 20)
NOW = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "CURRENT_PLACE_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_PLACE_FIELDS_ENABLED", True)
    import where
    monkeypatch.setattr(where, "_today", lambda user: TODAY)
    monkeypatch.setattr(where, "_geocode_for", lambda user_id, city: None)        # no network in tests


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Jordan", user_timezone="America/Los_Angeles", occupation="student at uc berkeley",
              occupation_kind="student", place_id="berkeley", school="uc berkeley", age=20)
    kw.update(over)
    return make_user(db, **kw)


def _row(db, u):
    from models import User
    db.expire_all()
    return db.get(User, u.id)


def _call(u, name, args, turn):
    from agent_tools import dispatch_tool
    return dispatch_tool(name, args, u.id, message_id=turn)


HOME = {"name": "home in San Diego", "city": "San Diego", "until_date": "2027-01-12"}


def test_nothing_is_saved_until_they_have_said_yes_in_a_later_turn(db):
    import where
    u = _user(db)
    out = _call(u, "set_current_place", dict(HOME), turn=101)
    assert out.startswith("not saved yet") and "home in San Diego until Tue Jan 12" in out
    assert where.current(_row(db, u)) is None
    out = _call(u, "set_current_place", {**HOME, "confirmed": True}, turn=101)       # same turn: they have not seen it
    assert not out.startswith("ok") and where.current(_row(db, u)) is None
    out = _call(u, "set_current_place", {**HOME, "confirmed": True}, turn=102)
    assert out.startswith("ok")
    cur = where.current(_row(db, u))
    assert cur["name"] == "home in San Diego" and cur["until"] == "2027-01-12" and cur["from"] == TODAY.isoformat()


def test_a_confirm_for_something_that_was_never_staged_is_refused(db):
    import where
    u = _user(db)
    out = _call(u, "set_current_place", {**HOME, "confirmed": True}, turn=5)
    assert "nothing was staged" in out and where.current(_row(db, u)) is None


def _away(db, u):
    _call(u, "set_current_place", dict(HOME), turn=1)
    assert _call(u, "set_current_place", {**HOME, "confirmed": True}, turn=2).startswith("ok")


def test_the_coach_is_told_where_they_are_and_where_they_usually_are(db):
    import where
    u = _user(db)
    block = where.context_block(_row(db, u))
    assert block.startswith("## WHERE THEY ARE") and "usual: a student at uc berkeley" in block and "right now" not in block
    _away(db, u)
    block = where.context_block(_row(db, u))
    assert "right now: home in San Diego, until Tue Jan 12" in block
    assert "not at their usual place" in block


def test_while_away_the_campus_is_not_theirs_and_its_gym_texts_stop(db):
    import gym_beats
    import person
    import place_profiles
    u = _user(db)
    assert place_profiles.uses_berkeley(_row(db, u)) is True and not person.away(_row(db, u))
    _away(db, u)
    row = _row(db, u)
    assert person.away(row) and place_profiles.uses_berkeley(row) is False
    assert gym_beats.audience_skip_reason(row, db) == "away"


def test_it_lapses_on_its_own_when_the_date_passes(db, monkeypatch):
    import person
    import where
    u = _user(db)
    _away(db, u)
    monkeypatch.setattr(where, "_today", lambda user: date(2027, 1, 13))
    row = _row(db, u)
    assert where.current(row) is None and not person.away(row)
    assert "right now" not in where.context_block(row)


def test_im_back_clears_it_through_the_same_gate(db):
    import where
    u = _user(db)
    _away(db, u)
    out = _call(u, "set_current_place", {"name": ""}, turn=3)
    assert out.startswith("not saved yet") and "back at their usual place" in out
    assert _call(u, "set_current_place", {"name": "", "confirmed": True}, turn=4).startswith("ok")
    assert where.current(_row(db, u)) is None


@pytest.mark.parametrize("args,why", [
    ({"name": "x" * 200}, "name"),
    ({"name": "home", "until_date": "soon"}, "until_date"),
    ({"name": "home", "until_date": "2026-12-01"}, "past"),
    ({"name": "home", "from_date": "2027-01-05", "until_date": "2027-01-02"}, "before"),
])
def test_what_a_current_place_must_be(db, args, why):
    u = _user(db)
    out = _call(u, "set_current_place", args, turn=1)
    assert out.startswith("error:") and why in out


def test_a_role_change_goes_through_the_gate_and_moves_the_place_with_it(db):
    u = _user(db)
    grad = {"kind": "working", "job": "nurse at kaiser"}
    out = _call(u, "set_role", dict(grad), turn=1)
    assert out.startswith("not saved yet") and "working" in out
    assert _row(db, u).occupation_kind == "student"
    assert _call(u, "set_role", {**grad, "confirmed": True}, turn=2).startswith("ok")
    row = _row(db, u)
    assert row.occupation_kind == "working" and row.job == "nurse at kaiser" and row.place_id == "none"


def test_a_transfer_keeps_them_a_student_somewhere_else(db):
    u = _user(db)
    t = {"kind": "student", "school": "UCLA"}
    _call(u, "set_role", dict(t), turn=1)
    assert _call(u, "set_role", {**t, "confirmed": True}, turn=2).startswith("ok")
    row = _row(db, u)
    assert row.school == "UCLA" and row.place_id == "other" and row.occupation_kind == "student"


def test_a_role_that_is_not_one_is_refused(db):
    u = _user(db)
    assert _call(u, "set_role", {"kind": "astronaut"}, turn=1).startswith("error:")


def test_during_a_break_on_the_school_calendar_the_coach_is_told_to_ask(db):
    import where
    u = _user(db)                                         # Berkeley: fall ends Dec 18, spring starts Jan 12
    block = where.context_block(_row(db, u))
    assert "break between terms" in block and "ask where they are" in block
    _away(db, u)
    assert "ask where they are" not in where.context_block(_row(db, u))


def test_switched_off_there_is_no_block_and_no_tool(db, monkeypatch):
    import where
    monkeypatch.setattr(config, "CURRENT_PLACE_ENABLED", False)
    u = _user(db)
    assert where.context_block(_row(db, u)) is None and where.tools() == []
    assert _call(u, "set_current_place", dict(HOME), turn=1).startswith("error:")


def test_the_confirm_check_is_the_only_question_that_turn(db):
    """Simulated 2026-12-05: 'Want me to save that?' went out beside 'Do you have a gym you can use?'."""
    u = _user(db)
    for name, args in (("set_current_place", dict(HOME)), ("set_role", {"kind": "working", "job": "nurse"})):
        staged = _call(u, name, args, turn=1)
        assert staged.startswith("not saved yet") and "only question" in staged
