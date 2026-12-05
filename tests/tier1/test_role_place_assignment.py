"""Role and place are declared at sign-up and stored (coach rework, handoff update 6, change 2).

The form has posted `occupation_kind` (student | working | both | other) and `job` since
2026-11-14 and the backend dropped both; `school` was stored and, until two hand fixes on
2026-12-03/04, read by nothing. Student status was a substring match on the occupation text, and
any student with no school named was treated as a Berkeley student. Live 2026-12-03/04: of five
sign-ups, four were at other schools (UCSB, Harvey Mudd, UCSD, NYU); two of them got Berkeley's
"gym's quiet" text and one was offered bCourses.

Now the sign-up stores the kind, the job and a place (berkeley | other | none; NULL = not known),
and the student / campus gates read those for a row that has them. A row from before this (no
kind on file) behaves exactly as it did. ROLE_PLACE_FIELDS_ENABLED=false sends every row down the
old path.
"""
from __future__ import annotations

import json

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _mode(monkeypatch):
    monkeypatch.setattr(config, "LIVE_SIGNUPS_ENABLED", False)        # a pending row, no first text: this file is about the row
    monkeypatch.setattr(config, "ROLE_PLACE_FIELDS_ENABLED", True)
    import photon
    monkeypatch.setattr(photon, "provision_user", lambda uid: False)


_n = iter(range(1000, 9999))


def _signup(client, db, **over):
    from models import User
    phone = f"510555{next(_n):04d}"
    body = {"name": "Nate", "full_name": "Nate Ruiz", "phone": phone, "email": None, "source": "hero",
            "ts": "2026-12-04T18:00:00.000Z", "timezone": "America/Los_Angeles", "age": 20, "gender": "male",
            "goal": ["strength"], "sms_consent": True}
    body.update(over)
    r = client.post("/waitlist", data=json.dumps(body), content_type="application/json")
    assert r.status_code in (200, 201), r.get_data(as_text=True)
    db.expire_all()
    return db.query(User).filter(User.phone == "+1" + phone).one()


# ─── what the sign-up stores ─────────────────────────────────────────────────

def test_a_berkeley_student_is_stored_as_one(client, db):
    import person
    u = _signup(client, db, occupation="student at UC Berkeley", occupation_kind="student", school="UC Berkeley", job=None)
    assert (u.occupation_kind, u.place_id, u.job, u.school) == ("student", "berkeley", None, "UC Berkeley")
    assert person.roles(u) == {"student"} and person.place(u) == "berkeley"


def test_a_student_somewhere_else_keeps_their_school_and_is_not_berkeley(client, db):
    import person
    u = _signup(client, db, occupation="student at ucsb", occupation_kind="student", school="ucsb")
    assert (u.occupation_kind, u.place_id, u.school) == ("student", "other", "ucsb")
    assert person.place(u) == "other"


def test_student_and_working_holds_both_roles_and_the_job(client, db):
    import person
    u = _signup(client, db, occupation="student at harvey mudd college, works as barista", occupation_kind="both",
                school="harvey mudd college", job="barista")
    assert person.roles(u) == {"student", "working"} and u.job == "barista" and u.place_id == "other"


def test_working_and_other_have_no_campus(client, db):
    import person
    w = _signup(client, db, age=28, occupation="nurse", occupation_kind="working", job="nurse")
    o = _signup(client, db, age=31, occupation="between things", occupation_kind="other", job="between things")
    assert person.roles(w) == {"working"} and w.place_id == "none"
    assert person.roles(o) == frozenset() and o.place_id == "none"


def test_a_student_who_names_no_school_has_an_unknown_place(client, db):
    import person
    u = _signup(client, db, occupation="student", occupation_kind="student", school=None)
    assert u.occupation_kind == "student" and u.place_id is None and person.place(u) is None


@pytest.mark.parametrize("school,place", [
    ("UC Berkeley", "berkeley"), ("uc berkeley", "berkeley"), ("Berkeley", "berkeley"), ("UCB", "berkeley"),
    ("Cal", "berkeley"), ("University of California, Berkeley", "berkeley"), ("berkeley haas", "berkeley"),
    ("Berkeley City College", "other"), ("Berkeley High School", "other"), ("Cal Poly", "other"),
    ("Cal State East Bay", "other"), ("ucsb", "other"), ("nyu", "other"), ("Harvey Mudd College", "other"),
])
def test_which_schools_are_berkeley(school, place):
    import person
    assert person.place_for("student", school) == place


def test_a_kind_the_form_never_sends_is_ignored_and_an_over_long_job_is_refused(client, db):
    u = _signup(client, db, occupation="student", occupation_kind="wizard")
    assert u.occupation_kind is None and u.place_id is None
    r = client.post("/waitlist", data=json.dumps({"name": "Nate", "phone": "5105550999", "sms_consent": True,
                                                  "occupation_kind": "working", "job": "x" * 201}),
                    content_type="application/json")
    assert r.status_code == 400


# ─── what reads it ───────────────────────────────────────────────────────────

def test_the_student_and_campus_gates_read_the_stored_fields(client, db):
    from connect_offers import is_student, other_school, uses_canvas, _known_non_student
    from onboarding_agent import _is_berkeley_student, _assume_student
    cal = _signup(client, db, occupation="student at uc berkeley", occupation_kind="student", school="uc berkeley")
    ucsb = _signup(client, db, occupation="student at ucsb", occupation_kind="student", school="ucsb")
    unnamed = _signup(client, db, occupation="student", occupation_kind="student")
    nurse = _signup(client, db, age=28, occupation="nurse", occupation_kind="working", job="nurse")

    assert is_student(cal) and other_school(cal) is None and not uses_canvas(cal) and _is_berkeley_student(cal)
    assert is_student(ucsb) and other_school(ucsb) == "ucsb" and uses_canvas(ucsb) and not _is_berkeley_student(ucsb)
    # no school named: a student, and NOT assumed to be at Berkeley (the old default)
    assert is_student(unnamed) and other_school(unnamed) and not _is_berkeley_student(unnamed)
    assert not is_student(nurse) and other_school(nurse) is None and _known_non_student(nurse) and not _assume_student(nurse)


def test_the_gym_text_goes_only_to_a_known_berkeley_student(client, db):
    import gym_beats
    cal = _signup(client, db, occupation="student at uc berkeley", occupation_kind="student", school="uc berkeley")
    unnamed = _signup(client, db, occupation="student", occupation_kind="student")
    assert "school" not in (gym_beats.audience_skip_reason(cal, db) or "")
    assert "school" in (gym_beats.audience_skip_reason(unnamed, db) or "")


def test_under_18_is_a_student_but_not_a_college_one(client, db):
    import person
    from connect_offers import is_student
    u = _signup(client, db, age=17, occupation="student at lincoln high", occupation_kind="student", school="lincoln high")
    assert person.roles(u) == {"student"} and not is_student(u)          # the campus and LMS gates are for college students


def test_a_wording_that_says_not_a_student_cannot_override_the_declared_kind(client, db):
    from connect_offers import is_student
    u = _signup(client, db, age=28, occupation="works full time, not a student", occupation_kind="working", job="works full time, not a student")
    v = _signup(client, db, age=22, occupation="student at ucsd, works as a tutor for high school students", occupation_kind="both",
                school="ucsd", job="a tutor for high school students")
    assert not is_student(u)
    assert is_student(v)                      # the old text check read "high school" and said no


# ─── rows from before this, and the way back ─────────────────────────────────

def test_a_row_with_no_kind_on_file_behaves_exactly_as_before(db):
    from connect_offers import is_student, other_school
    from onboarding_agent import _is_berkeley_student
    import person
    old = make_user(db, occupation="student", school=None)
    hs = make_user(db, occupation="high school student", age=17)
    named = make_user(db, occupation="student at ucsb", school="ucsb")
    assert person.declared(old) is False
    assert is_student(old) and other_school(old) is None                 # the Berkeley default is untouched for them
    assert not is_student(hs)
    assert other_school(named) == "ucsb" and not _is_berkeley_student(named)


def test_flag_off_sends_a_declared_row_down_the_old_path(client, db, monkeypatch):
    from connect_offers import other_school
    u = _signup(client, db, occupation="student", occupation_kind="student")
    assert other_school(u)                                               # declared: not assumed Berkeley
    monkeypatch.setattr(config, "ROLE_PLACE_FIELDS_ENABLED", False)
    assert other_school(u) is None                                       # old path: the Berkeley default


# ─── the setup prompt states what they declared, it does not assume ──────────

def test_the_setup_prompt_never_assumes_berkeley_for_a_declared_row(client, db):
    import onboarding_agent as oa
    cal = _signup(client, db, occupation="student at uc berkeley", occupation_kind="student", school="uc berkeley")
    ucsb = _signup(client, db, occupation="student at ucsb", occupation_kind="student", school="ucsb")
    unnamed = _signup(client, db, occupation="student", occupation_kind="student")
    nurse = _signup(client, db, age=28, occupation="nurse", occupation_kind="working", job="nurse")
    ASSUME = "im assuming ur a berkeley student"

    p = oa._build_system_prompt(cal)
    assert "a student at Berkeley" in p and ASSUME not in p

    p = oa._build_system_prompt(ucsb)
    assert "a student at ucsb" in p and "NOT at Berkeley" in p and ASSUME not in p

    p = oa._build_system_prompt(unnamed)
    assert "do not know which school" in p and "Never assume Berkeley" in p and ASSUME not in p

    p = oa._build_system_prompt(nurse)
    assert ASSUME not in p.replace('no "im assuming ur a berkeley student"', "") and "NOT that they're a student" in p


def test_a_row_with_no_kind_keeps_the_old_assumption_line(db):
    import onboarding_agent as oa
    old = make_user(db, onboarding_step=1, occupation=None, age=20)
    assert "im assuming ur a berkeley student" in oa._build_system_prompt(old)
