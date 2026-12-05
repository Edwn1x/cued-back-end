"""Term dates for schools other than Berkeley (build plan step 6.5).

Berkeley's terms, finals and breaks are data in its place profile, so "end of spring semester" is a
date the coach can aim a goal at. A student anywhere else gets "about three and a half months out"
and a question ("when does your semester end?"), every time.

With SCHOOL_CALENDAR_ENABLED the coach looks the dates up ONCE on the school's own calendar page,
tells the person what it found, and stores them only after they say yes. From then on the goal date
helper reads them like Berkeley's.
"""
from __future__ import annotations

from datetime import date

import pytest

import config
from tests.factories import make_user

NYU = {"terms": [{"name": "fall semester", "starts": "2026-09-02", "ends": "2026-12-18", "finals_start": "2026-12-14", "finals_end": "2026-12-18"},
                 {"name": "spring semester", "starts": "2027-01-25", "ends": "2027-05-11", "finals_start": "2027-05-05", "finals_end": "2027-05-11"}],
       "breaks": [{"name": "spring break", "from": "2027-03-15", "to": "2027-03-21"}],
       "source_url": "https://www.nyu.edu/registrar/calendars/university-academic-calendar.html"}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "SCHOOL_CALENDAR_ENABLED", True)
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)


def _student(db, **over):
    kw = dict(onboarding_step=3, name="Sam", occupation_kind="student", school="nyu", place_id="other",
              user_timezone="America/New_York")
    kw.update(over)
    return make_user(db, **kw)


def _row(db, u):
    from models import User
    db.expire_all()
    return db.get(User, u.id)


def _call(u, args, turn):
    from agent_tools import dispatch_tool
    return dispatch_tool("save_term_dates", args, u.id, message_id=turn)


def test_a_lookup_is_stored_only_after_the_person_confirms(db):
    u = _student(db)
    first = _call(u, dict(NYU), turn=1)
    assert first.startswith("not saved yet") and "fall semester Sep 2 to Dec 18" in first and "spring semester Jan 25 to May 11" in first
    assert _row(db, u).school_calendar is None
    assert _call(u, {**NYU, "confirmed": True}, turn=1).startswith("not saved")          # same turn: they have not seen it
    assert _row(db, u).school_calendar is None
    assert _call(u, {**NYU, "confirmed": True}, turn=2).startswith("ok")
    cal = _row(db, u).school_calendar
    assert [t["ends"] for t in cal["terms"]] == ["2026-12-18", "2027-05-11"]
    assert cal["terms"][1]["finals"] == ["2027-05-05", "2027-05-11"]
    assert cal["source"] == NYU["source_url"] and cal["confirmed_at"] and cal["breaks"][0]["name"] == "spring break"


def test_changed_dates_have_to_be_read_back_again(db):
    u = _student(db)
    _call(u, dict(NYU), turn=1)
    other = {**NYU, "terms": [NYU["terms"][0], {**NYU["terms"][1], "ends": "2027-05-18"}]}
    assert _call(u, {**other, "confirmed": True}, turn=2).startswith("not saved")
    assert _row(db, u).school_calendar is None


def test_the_date_helper_reads_it_like_berkeleys(db):
    import goal_horizon
    u = _student(db)
    before = goal_horizon.suggest(_row(db, u), date(2026, 12, 5))
    assert before["ask"] and "term dates" in goal_horizon.describe(before) and "save_term_dates" in goal_horizon.describe(before)
    _call(u, dict(NYU), turn=1)
    _call(u, {**NYU, "confirmed": True}, turn=2)
    h = goal_horizon.suggest(_row(db, u), date(2026, 12, 5))
    assert h["by"] == "2027-05-11" and h["label"] == "end of spring semester" and h["ask"] is None
    assert any("finals" in x for x in h["before_the_date"]) and any("spring break" in x for x in h["before_the_date"])
    assert "save_term_dates" not in goal_horizon.describe(h)


@pytest.mark.parametrize("change,why", [
    (dict(terms=[]), "term"),
    (dict(terms=[{"name": "spring", "starts": "2027-05-11", "ends": "2027-01-25"}]), "before"),
    (dict(terms=[{"name": "spring", "starts": "jan 25", "ends": "2027-05-11"}]), "YYYY-MM-DD"),
    (dict(terms=[{"name": "spring", "starts": "2031-01-25", "ends": "2031-05-11"}]), "too far"),
    (dict(source_url=""), "source_url"),
    (dict(source_url="i remember it"), "source_url"),
])
def test_what_term_dates_must_be(db, change, why):
    u = _student(db)
    out = _call(u, {**NYU, **change}, turn=1)
    assert out.startswith("error:") and why in out, out


def test_not_for_a_school_that_already_has_them_or_someone_who_is_not_a_student(db):
    here = _student(db, school="uc berkeley", place_id="berkeley")
    assert "already on file" in _call(here, dict(NYU), turn=1)
    worker = _student(db, occupation_kind="working", school=None, place_id="none", job="nurse", phone="+15550008002")
    assert _call(worker, dict(NYU), turn=1).startswith("error:")


def test_switched_off_nothing_is_offered_or_read(db, monkeypatch):
    import goal_horizon
    import school_calendar
    u = _student(db)
    _call(u, dict(NYU), turn=1)
    _call(u, {**NYU, "confirmed": True}, turn=2)
    monkeypatch.setattr(config, "SCHOOL_CALENDAR_ENABLED", False)
    assert school_calendar.tools() == []
    assert goal_horizon.suggest(_row(db, u), date(2026, 12, 5))["label"] != "end of spring semester"
    assert "save_term_dates" not in goal_horizon.describe(goal_horizon.suggest(_row(db, u), date(2026, 12, 5)))
    assert _call(u, dict(NYU), turn=3).startswith("error:")


def test_setting_a_goal_reminds_the_coach_to_save_dates_it_looked_up(db):
    """Simulated 2026-12-05: the coach looked NYU's dates up, moved the goal to the end of finals, and saved no dates."""
    from agent_tools import dispatch_tool
    from models import Message
    u = _student(db)
    db.add(Message(user_id=u.id, direction="in", body="i want to bench 185 by the end of finals", message_type="freeform"))
    db.commit()
    args = dict(destination="bench 185", by_date="2027-05-11", by_label="end of spring finals", goal_kind="muscle_building",
                week_target="3 sessions", week_sessions=3, their_words="bench 185 by the end of finals")
    out = dispatch_tool("set_goal", args, u.id)
    assert not out.startswith("error"), out
    assert "save_term_dates" in out
    _call(u, dict(NYU), turn=1)
    _call(u, {**NYU, "confirmed": True}, turn=2)
    assert "save_term_dates" not in dispatch_tool("set_goal", {**args, "week_target": "4 sessions", "week_sessions": 4}, u.id)


def test_a_change_of_date_alone_takes_their_yes_as_the_quote(db):
    """Simulated 2026-12-05: "Yeah do that / May 12", and the coach asked them to type the whole goal again."""
    from agent_tools import dispatch_tool
    from models import Message
    u = _student(db)
    db.add(Message(user_id=u.id, direction="in", body="i want to bench 185 by the end of april", message_type="freeform"))
    db.commit()
    args = dict(destination="bench 185", by_date="2027-04-30", by_label="end of April", goal_kind="muscle_building",
                week_target="3 sessions", week_sessions=3, their_words="bench 185 by the end of april")
    assert not dispatch_tool("set_goal", args, u.id).startswith("error")
    moved = {**args, "by_date": "2027-05-11", "by_label": "end of spring finals", "their_words": "move it to the end of finals"}
    out = dispatch_tool("set_goal", moved, u.id)
    assert out.startswith("error") and "Only the date is changing" in out and "Do NOT ask them to restate" in out
    db.add(Message(user_id=u.id, direction="in", body="Yeah do that", message_type="freeform"))
    db.commit()
    assert not dispatch_tool("set_goal", {**moved, "their_words": "Yeah do that"}, u.id).startswith("error")
