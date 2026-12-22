"""A school's term dates, read once on its own site and shared by every student there (school_terms.py).

Founder, 2026-12-21: study pings kept going after the semester ended for two students outside Berkeley, and only
Berkeley had dates on file. "cant we search it up and have it under the info for the school profile? that way
other students from the same school dont run into the same problem." Live preview the same night: seven of eight
schools' dates read off their own registrar pages (two of them only through the real browser); an ambiguous
name came back not found.
"""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace as NS

import pytest

import config
from tests.factories import make_user

TODAY = date.today()


def _iso(days):
    return (TODAY + timedelta(days=days)).isoformat()


# A term that ended four days ago and one that starts in three weeks: "between terms" whenever the suite runs.
DATES = {"terms": [{"name": "fall semester", "starts": _iso(-120), "ends": _iso(-4), "finals_start": _iso(-10), "finals_end": _iso(-4)},
                   {"name": "spring semester", "starts": _iso(21), "ends": _iso(140)}],
         "breaks": [{"name": "winter break", "from": _iso(-3), "to": _iso(20)}]}
PAGE = "https://registrar.example.edu/academic-calendar"


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "SCHOOL_TERMS_ENABLED", True)


def _student(db, school, **over):
    kw = dict(name="Stu", occupation_kind="student", school=school, user_timezone="America/Los_Angeles")
    kw.update(over)
    return make_user(db, **kw)


def _use(name, i, **inp):
    return NS(type="tool_use", name=name, id=f"t{i}", input=inp)


class _Model:
    """Plays a list of turns; each turn is a list of tool calls. Keeps what it was sent back."""
    def __init__(self, turns):
        self.turns, self.sent = list(turns), []
        self.messages = self

    def create(self, **kw):
        self.sent.append(kw["messages"][-1])
        return NS(stop_reason="tool_use", content=self.turns.pop(0), usage=None)


def _run(monkeypatch, turns, pages):
    import llm_client
    import webfetch
    import school_terms
    model = _Model(turns)
    monkeypatch.setattr(llm_client, "make_client", lambda **k: model)
    monkeypatch.setattr(webfetch, "fetch_page", lambda url, **k: pages.get(url) or NS(
        ok=False, url=url, final_url=url, error="that page needs a login or blocks automated access"))
    monkeypatch.setattr(webfetch, "render_for_model", lambda res: res.text if res.ok else f"error: {res.error}")
    return school_terms.lookup("UC Example"), model


def _page(url=PAGE):
    return NS(ok=True, url=url, final_url=url, text="Fall semester ... Spring semester ...")


def test_names_hosts_and_domains():
    import school_terms as st
    assert st.name_key("The University of California, Merced") == "university of california merced"
    assert st.name_key("UC  Merced!") == "uc merced"
    assert st.official_host("https://registrar.ucmerced.edu/x") == "registrar.ucmerced.edu"
    assert st.official_host("https://www.collegeconfidential.com/ucmerced") is None
    assert st.official_host("https://www.ox.ac.uk/dates") == "www.ox.ac.uk"
    assert st.school_domain("registrar.ucmerced.edu") == "ucmerced.edu"
    assert st.school_domain("www.ox.ac.uk") == "ox.ac.uk"


def test_dates_are_kept_only_when_read_on_the_schools_own_site_in_this_run(monkeypatch):
    save = dict(official_name="University of California, Example", **DATES)
    turns = [[_use("save_dates", 1, source_url=PAGE, **save)],                             # never opened it
             [_use("save_dates", 2, source_url="https://www.unisearch.com/uce", **save)],  # a third-party site
             [_use("read_page", 3, url=PAGE)],
             [_use("save_dates", 4, source_url=PAGE, **save)]]
    found, model = _run(monkeypatch, turns, {PAGE: _page()})
    assert "read that page with read_page first" in model.sent[1]["content"][0]["content"]
    assert "not on the school's own site" in model.sent[2]["content"][0]["content"]
    assert found["ok"] and found["domain"] == "example.edu" and found["official_name"] == "University of California, Example"
    assert [t["name"] for t in found["calendar"]["terms"]] == ["fall semester", "spring semester"]
    assert found["calendar"]["source"] == PAGE


def test_bad_dates_go_back_to_the_model_and_not_found_is_an_answer(monkeypatch):
    bad = {"terms": [{"name": "fall", "starts": _iso(10), "ends": _iso(5)}]}
    turns = [[_use("read_page", 1, url=PAGE)],
             [_use("save_dates", 2, official_name="X", source_url=PAGE, **bad)],
             [_use("not_found", 3, reason="the name could be two schools")]]
    found, model = _run(monkeypatch, turns, {PAGE: _page()})
    assert "ends is before starts" in model.sent[2]["content"][0]["content"]
    assert found == {"ok": False, "reason": "the name could be two schools"}


def test_a_page_that_turns_away_downloads_is_read_in_the_real_browser(monkeypatch):
    import school_terms
    asked = []
    monkeypatch.setattr(school_terms, "_read_in_browser", lambda url, **k: asked.append(url) or "Fall 2026: Aug 19 to Dec 18 ...")
    turns = [[_use("read_page", 1, url=PAGE)],
             [_use("save_dates", 2, official_name="UC Example", source_url=PAGE, **DATES)]]
    found, model = _run(monkeypatch, turns, {})
    assert asked == [PAGE] and "read in a real browser" in model.sent[1]["content"][0]["content"]
    assert found["ok"]
    # never for a site that is not the school's own
    asked.clear()
    found, _ = _run(monkeypatch, [[_use("read_page", 1, url="https://blog.example.com/x")], [_use("not_found", 2, reason="no")]], {})
    assert asked == []


def _found(domain="example.edu", name="University of California, Example"):
    import school_calendar
    return {"ok": True, "domain": domain, "official_name": name,
            "calendar": school_calendar._clean({**DATES, "source_url": PAGE}, TODAY)}


def test_every_student_there_shares_the_dates_and_other_spellings_join(db):
    import goal_horizon
    import reminder_season
    import school_terms
    school_terms.remember("UC Example", _found())
    a = _student(db, "uc example")
    assert goal_horizon._calendar(a)["terms"][1]["name"] == "spring semester"
    line = reminder_season.season_line(a, TODAY)
    assert "Classes start again" in line and "winter break" in line
    # a later lookup by another spelling lands on the same site: one school, two names
    school_terms.remember("Univ. of California - Example", _found())
    b = _student(db, "Univ of California Example")
    assert goal_horizon._calendar(b) == goal_horizon._calendar(a)
    from models import School
    assert db.query(School).count() == 1
    # someone at another school, and a Berkeley student (dates in the place profile), are untouched
    assert school_terms.calendar_for(_student(db, "Somewhere Else")) is None
    berk = _student(db, "uc berkeley", place_id="berkeley")
    assert any(t["id"] == "fall-2026" for t in goal_horizon._calendar(berk)["terms"])


def test_a_name_not_found_before_merges_into_the_school_once_found(db):
    import school_terms
    from models import School
    school_terms.remember("UCE", {"ok": False, "reason": "unclear"})
    school_terms.remember("UC Example", _found())
    school_terms.remember("UCE", _found())                 # the second try finds the same site
    rows = db.query(School).all()
    assert len(rows) == 1 and {"uce", "uc example"} <= set(rows[0].aliases) and rows[0].status == "ok"
    assert school_terms.calendar_for(_student(db, "UCE"))


def test_a_failed_refresh_never_replaces_good_dates_and_the_switch_turns_it_off(db, monkeypatch):
    import school_terms
    school_terms.remember("UC Example", _found())
    school_terms.remember("UC Example", {"ok": False, "reason": "site down"})
    u = _student(db, "UC Example")
    assert school_terms.calendar_for(u)
    monkeypatch.setattr(config, "SCHOOL_TERMS_ENABLED", False)
    assert school_terms.calendar_for(u) is None and school_terms.refresh_due() == 0


def test_the_daily_sweep_looks_up_schools_without_dates_a_few_at_a_time(db, monkeypatch):
    import school_terms
    looked = []
    monkeypatch.setattr(school_terms, "lookup", lambda name, **k: looked.append(name) or _found(f"{len(looked)}.edu", name))
    old = school_terms._utcnow() - timedelta(days=60)
    for s in ["UC Example", "uc example", "North College", "South College", "East College", "West College"]:
        _student(db, s)
    _student(db, "Gone College", last_active_at=old)                       # quiet for two months
    _student(db, "Worker U", occupation_kind="working", occupation="nurse")  # not a student
    _student(db, "uc berkeley", place_id="berkeley")                       # dates in the place profile
    assert school_terms.refresh_due() == school_terms.LOOKUPS_PER_RUN == 3
    assert len(set(map(school_terms.name_key, looked))) == 3 and "Gone College" not in looked
    school_terms.refresh_due()
    assert school_terms.refresh_due() == 0                                 # all five have dates now
    assert {school_terms.name_key(n) for n in looked} == {"uc example", "north college", "south college", "east college", "west college"}


def test_dates_running_out_are_looked_up_again():
    import school_terms
    from models import School
    soon = School(domain="x.edu", status="ok", checked_at=school_terms._utcnow(),
                  academic_calendar={"terms": [{"name": "fall", "starts": _iso(-90), "ends": _iso(20)}]})
    later = School(domain="y.edu", status="ok", checked_at=school_terms._utcnow(),
                   academic_calendar={"terms": [{"name": "spring", "starts": _iso(20), "ends": _iso(140)}]})
    missed = School(domain="unknown:z", status="not_found", checked_at=school_terms._utcnow() - timedelta(days=3))
    assert school_terms._needs_lookup(soon, TODAY) and not school_terms._needs_lookup(later, TODAY)
    assert not school_terms._needs_lookup(missed, TODAY) and school_terms._needs_lookup(None, TODAY)
