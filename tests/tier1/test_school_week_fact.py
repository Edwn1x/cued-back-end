"""The school calendar's word on this week sits beside the day's events (school_week.py).

Founder's thread, 2026-12-10: a morning briefing listed three classes and a quiz during Berkeley's
Reading/Review/Recitation week. The calendar rows were real (a synced lecture repeats until the last day of
instruction); nothing told the coach formal classes had ended on Dec 4. Dates checked against the registrar's
2026-27 calendar: formal classes end Dec 4, RRR Dec 7-11, finals Dec 14-18; spring Apr 30, May 3-7, May 10-14.
"""
from __future__ import annotations

from datetime import date

import pytest

import config
from tests.factories import make_user

NYU = {"terms": [{"name": "fall semester", "starts": "2026-09-02", "ends": "2026-12-18", "finals": ["2026-12-14", "2026-12-18"]},
                 {"name": "spring semester", "starts": "2027-01-25", "ends": "2027-05-11", "finals": ["2027-05-05", "2027-05-11"]}],
       "breaks": [{"name": "spring break", "from": "2027-03-15", "to": "2027-03-21"}]}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "SCHOOL_WEEK_FACT_ENABLED", True)


def _berkeley(db, **over):
    kw = dict(onboarding_step=3, name="Ed", occupation_kind="student", school="uc berkeley", place_id="berkeley",
              user_timezone="America/Los_Angeles")
    kw.update(over)
    return make_user(db, **kw)


def test_berkeleys_dates_on_file_match_the_registrar():
    import place_profiles
    terms = {t["id"]: t for t in place_profiles.all_places()["berkeley"]["academic_calendar"]["terms"]}
    assert terms["fall-2026"]["formal_classes_end"] == "2026-12-04" and terms["fall-2026"]["reading_week"] == ["2026-12-07", "2026-12-11"]
    assert terms["fall-2026"]["finals"] == ["2026-12-14", "2026-12-18"]
    assert terms["spring-2027"]["formal_classes_end"] == "2027-04-30" and terms["spring-2027"]["reading_week"] == ["2027-05-03", "2027-05-07"]
    assert place_profiles.validate_place(place_profiles.all_places()["berkeley"]) == []


def test_reading_week_says_repeating_classes_are_most_likely_not_meeting(db):
    import school_week
    u = _berkeley(db)
    note = school_week.note(u, date(2026, 12, 10))                     # the Thursday of RRR week
    assert note.startswith("## THEIR SCHOOL'S CALENDAR THIS WEEK")
    now_line = next(l for l in note.split("\n") if l.startswith("- NOW"))
    assert "reading/review week" in now_line and "RRR" in now_line and "Mon Dec 7 to Fri Dec 11" in now_line
    assert "formal classes ended Fri Dec 4" in now_line and "most likely not meeting" in now_line
    coming = next(l for l in note.split("\n") if l.startswith("- COMING"))
    assert "finals week, Mon Dec 14 to Fri Dec 18" in coming                 # inside the 7 days the events block shows
    assert "an exam, a due date or a one-off event still stands" in note      # nothing is hidden; the coach decides


def test_a_normal_week_gets_no_note_and_the_week_before_sees_it_coming(db):
    import school_week
    u = _berkeley(db)
    assert school_week.note(u, date(2026, 10, 14)) is None                    # mid-semester: nothing to say
    ahead = school_week.note(u, date(2026, 12, 2))                            # Wed of the last week of classes
    assert "- COMING, reading/review week" in ahead and "- NOW" not in ahead


def test_finals_then_the_break_between_terms(db):
    import school_week
    u = _berkeley(db)
    finals = school_week.note(u, date(2026, 12, 15))
    assert "- NOW, finals week" in finals and "regular classes do not meet" in finals
    assert "- COMING, the break before spring semester, Sat Dec 19 to Mon Jan 18" in finals
    brk = school_week.note(u, date(2026, 12, 28))
    assert "- NOW, the break before spring semester" in brk and "shorter hours" in brk
    assert school_week.note(u, date(2027, 1, 19)) is None                     # instruction begins: back to normal


def test_only_the_berkeley_profile_gets_the_note_not_another_schools_confirmed_dates(db, monkeypatch):
    """Founder, 2026-12-10: "this fact should only apply to the people with the uc berkeley profile"."""
    import goal_horizon
    import school_week
    monkeypatch.setattr(config, "SCHOOL_CALENDAR_ENABLED", True)
    nyu = make_user(db, onboarding_step=3, name="Sam", occupation_kind="student", school="nyu", place_id="other",
                    user_timezone="America/New_York", school_calendar=NYU)
    assert goal_horizon._calendar(nyu) is not None                            # their term dates still aim goal dates
    assert school_week.note(nyu, date(2026, 12, 15)) is None                  # but no school-week note, even in finals
    assert school_week.note(nyu, date(2026, 12, 10)) is None
    assert school_week.note(_berkeley(db), date(2026, 12, 15)) is not None
    # the pure reader still understands the other shape, for when another place's weeks are entered in a profile
    assert [p["name"] for p in school_week.periods(NYU)][0] == "finals week"


def test_no_note_for_a_non_student_or_with_the_switch_off(db, monkeypatch):
    import school_week
    worker = make_user(db, onboarding_step=3, name="Wes", occupation_kind="working", place_id="none")
    assert school_week.note(worker, date(2026, 12, 10)) is None
    monkeypatch.setattr(config, "SCHOOL_WEEK_FACT_ENABLED", False)
    assert school_week.note(_berkeley(db), date(2026, 12, 10)) is None


def test_the_note_sits_just_above_the_days_events_in_the_coachs_context(db, monkeypatch):
    import school_week
    from agent_loop import build_loop_context
    from datetime import datetime, timedelta, timezone
    from models import Event, get_session, User
    u = _berkeley(db)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(Event(user_id=u.id, event_type="calendar", raw_text="CS 70 Lecture", title="CS 70 Lecture", source="gcal",
                 occurred_at=now + timedelta(minutes=5), ends_at=now + timedelta(minutes=65)))
    db.commit()
    seen = {}
    monkeypatch.setattr(school_week, "note", lambda user, today: seen.setdefault("today", today) and "## THEIR SCHOOL'S CALENDAR THIS WEEK\n- NOW, test week")
    s = get_session()
    try:
        ctx = build_loop_context(s.get(User, u.id), s)
    finally:
        s.close()
    assert isinstance(seen["today"], date)                                    # the person's local date
    assert "## THEIR SCHOOL'S CALENDAR THIS WEEK" in ctx
    if "CS 70 Lecture" in ctx:                                                # the event renders today or as upcoming
        assert ctx.index("## THEIR SCHOOL'S CALENDAR THIS WEEK") < ctx.index("CS 70 Lecture")
