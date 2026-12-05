"""The date a goal aims at is reasoned, not looked up (build plan step 2.2).

Founder, 2026-12-04: "since its almost the end of the semester, it can go with 'by the start of
spring semester' but that would only actually give like a month and a half, so instead it should
reason that in this case a clear better deadline would be end of next semester."

The rule: the next natural endpoint that leaves real runway (about ten weeks at least). An event
the person names wins. With no term dates on file the endpoint is three to four months out, and
the helper says what to ask so the coach can do better ("ask and reason").

Berkeley's dates are the registrar's 2026-27 academic calendar, entered in the place profile.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest


def _student(place="berkeley", school="uc berkeley"):
    return SimpleNamespace(id=1, occupation_kind="student", place_id=place, school=school, occupation="student", age=20)


def _worker():
    return SimpleNamespace(id=2, occupation_kind="working", place_id="none", school=None, occupation="nurse", age=31)


def test_early_december_at_a_semester_school_is_the_end_of_spring():
    import goal_horizon as gh
    h = gh.suggest(_student(), date(2026, 12, 4))
    assert h["by"] == "2027-05-14" and h["label"] == "end of spring semester"
    assert h["weeks"] == 23
    assert [s["label"] for s in h["skipped"]] == ["end of fall semester"] and h["skipped"][0]["weeks"] == 2
    assert "2 weeks" in h["why"]                       # says out loud why the nearer one was passed over


def test_mid_september_is_the_end_of_fall():
    import goal_horizon as gh
    h = gh.suggest(_student(), date(2026, 9, 15))
    assert h["by"] == "2026-12-18" and h["label"] == "end of fall semester" and h["skipped"] == []


def test_what_sits_between_now_and_the_one_month_mark_is_listed():
    import goal_horizon as gh
    h = gh.suggest(_student(), date(2026, 12, 4))
    assert h["month_by"] == "2027-01-03"
    between = " | ".join(h["before_month_mark"])
    assert "final" in between and "break" in between   # finals Dec 14-18, then the gap until spring starts Jan 12
    assert h["week_one_by"] == "2026-12-13"            # the Sunday that ends their first full week


@pytest.mark.parametrize("user", [_student(place="other", school="ucsb"), _worker()])
def test_no_term_dates_gives_three_to_four_months(user):
    import goal_horizon as gh
    today = date(2026, 12, 4)
    h = gh.suggest(user, today)
    days = (date.fromisoformat(h["by"]) - today).days
    assert 90 <= days <= 124 and h["label"] == "end of march"
    assert h["skipped"] == []


def test_a_student_elsewhere_is_asked_when_their_term_ends():
    import goal_horizon as gh
    assert "term" in (gh.suggest(_student(place="other", school="ucsb"), date(2026, 12, 4))["ask"] or "")
    assert gh.suggest(_worker(), date(2026, 12, 4))["ask"] is None
    assert gh.suggest(_student(), date(2026, 12, 4))["ask"] is None


def test_a_named_event_wins():
    import goal_horizon as gh
    h = gh.suggest(_student(), date(2026, 12, 4), event_name="spring break trip", event_date="2027-03-20")
    assert h["by"] == "2027-03-20" and h["label"] == "spring break trip" and h["weeks"] == 15
    soon = gh.suggest(_worker(), date(2026, 12, 4), event_name="my sister's wedding", event_date="2026-12-27")
    assert soon["by"] == "2026-12-27" and "3 weeks" in soon["why"]      # it still wins; the helper says how little runway that is


def test_a_past_or_unreadable_event_date_is_refused():
    import goal_horizon as gh
    with pytest.raises(ValueError):
        gh.suggest(_worker(), date(2026, 12, 4), event_name="x", event_date="2026-11-01")
    with pytest.raises(ValueError):
        gh.suggest(_worker(), date(2026, 12, 4), event_name="x", event_date="next friday")


def test_the_berkeley_calendar_is_the_registrars():
    import place_profiles as pp
    cal = pp.all_places()["berkeley"]["academic_calendar"]
    terms = {t["id"]: t for t in cal["terms"]}
    assert cal["system"] == "semester" and cal["source"].startswith("https://registrar.berkeley.edu/")
    assert terms["fall-2026"]["ends"] == "2026-12-18" and terms["fall-2026"]["finals"] == ["2026-12-14", "2026-12-18"]
    assert terms["spring-2027"]["starts"] == "2027-01-12" and terms["spring-2027"]["ends"] == "2027-05-14"
    assert pp.all_places()["blank"]["academic_calendar"] is None


def test_after_the_last_term_on_file_it_falls_back_and_says_so():
    """The calendar is entered a year at a time; a stale one must not silently pick a past date."""
    import goal_horizon as gh
    h = gh.suggest(_student(), date(2027, 6, 20))
    assert date.fromisoformat(h["by"]) > date(2027, 6, 20) and h["label"].startswith("end of ")
    assert "term" in (h["ask"] or "")
