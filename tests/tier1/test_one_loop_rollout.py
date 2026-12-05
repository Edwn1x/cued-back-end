"""One loop from the first text: who gets it, and what it says about their school.

Founder, 2026-12-04: "we also need to get rid of this whole setup agent vs regular agent loop
thing ... a lot of [previous problems] happened because of this fragmentation and the ai not
being able to do certain things during the 'setup process'."

intake.py (2026-11-21) already runs a mid-setup turn through the agent loop behind
INTAKE_IN_LOOP_ENABLED, narrowed by a list of user ids. A list of ids cannot be written for
someone who signs up and finishes setup three minutes later, so the rollout needs a second
door: everyone who signs up from a given moment on (INTAKE_IN_LOOP_SINCE). People already
part-way through the old setup stay on it unless they are named.

And the SETUP block carried its own copy of "a number texting cued is a Berkeley student".
For a row with a declared kind it now says what the form said (#359).
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_ENABLED", True)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_USER_IDS", frozenset())
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", None)
    monkeypatch.setattr(config, "ROLE_PLACE_FIELDS_ENABLED", True)


NOW = datetime(2026, 12, 5, 2, 0, 0)


def _mid(db, **kw):
    kw.setdefault("onboarding_step", 2)
    return make_user(db, **kw)


def test_since_opens_the_loop_to_new_sign_ups_only(db, monkeypatch):
    import intake
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", NOW)
    old = _mid(db, created_at=NOW - timedelta(days=3))          # part-way through the old setup
    new = _mid(db, created_at=NOW + timedelta(minutes=5))
    assert intake.enabled_for(new) and not intake.enabled_for(old)
    # a named user gets it whenever they signed up
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_USER_IDS", frozenset({old.id}))
    assert intake.enabled_for(old) and intake.enabled_for(new)


def test_ids_alone_and_neither_keep_their_meaning(db, monkeypatch):
    import intake
    a, b = _mid(db), _mid(db)
    assert intake.enabled_for(a) and intake.enabled_for(b)        # flag on, no ids, no since: everyone mid-setup (as before)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_USER_IDS", frozenset({a.id}))
    assert intake.enabled_for(a) and not intake.enabled_for(b)    # ids only: the named ones (as before)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_ENABLED", False)
    assert not intake.enabled_for(a)                              # the flag is still the way back


def test_since_never_reaches_someone_past_setup_or_on_the_waitlist(db, monkeypatch):
    import intake
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", NOW)
    done = make_user(db, onboarding_step=3, created_at=NOW + timedelta(minutes=5))
    waiting = _mid(db, created_at=NOW + timedelta(minutes=5), waitlist_status="pending")
    assert not intake.enabled_for(done) and not intake.enabled_for(waiting)


def test_since_is_read_from_the_environment_as_a_utc_time():
    import config as c
    assert c.parse_since("2026-12-05T02:00:00Z") == datetime(2026, 12, 5, 2, 0, 0)
    assert c.parse_since("2026-12-04 18:00:00-08:00") == datetime(2026, 12, 5, 2, 0, 0)
    assert c.parse_since("") is None and c.parse_since("soon") is None


def test_the_setup_block_states_the_declared_school(db):
    import intake
    ASSUME = "A number texting cued is a Berkeley student"
    ucsb = _mid(db, occupation="student at ucsb", occupation_kind="student", school="ucsb", place_id="other", age=20)
    cal = _mid(db, occupation="student at uc berkeley", occupation_kind="student", school="uc berkeley", place_id="berkeley", age=20)
    unnamed = _mid(db, occupation="student", occupation_kind="student", age=20)
    old = _mid(db, occupation=None, age=20)
    assert "a student at ucsb" in intake._assume_rule(ucsb) and "NOT at Berkeley" in intake._assume_rule(ucsb)
    assert ASSUME not in intake._assume_rule(ucsb)
    assert "a student at Berkeley" in intake._assume_rule(cal) and ASSUME not in intake._assume_rule(cal)
    assert "do not know which school" in intake._assume_rule(unnamed) and ASSUME not in intake._assume_rule(unnamed)
    assert ASSUME in intake._assume_rule(old)                     # nothing declared: the old line


def test_both_setup_surfaces_say_the_same_thing_about_the_school(db):
    import intake
    import onboarding_agent as oa
    ucsb = _mid(db, occupation="student at ucsb", occupation_kind="student", school="ucsb", place_id="other", age=20)
    where = oa.declared_student_rule(ucsb)
    assert where and where in oa._build_system_prompt(ucsb) and where in intake._assume_rule(ucsb)
    assert oa.declared_student_rule(_mid(db, occupation="nurse", occupation_kind="working", place_id="none", age=28)) is None
