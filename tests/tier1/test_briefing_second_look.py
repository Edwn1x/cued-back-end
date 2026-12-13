"""A deadline the coach left out of a briefing gets a second look by the coach (briefing_second_look.py).

Production 2026-12-12 (user 51), Saturday of finals week. The coach's briefing covered Monday's 61C final. Code
found two calendar items missing and appended "Heads up: data c104 final exam due Tuesday by 7:00pm + cs 70
homework due Wednesday by 4:00pm": an exam worded as "due", and a weekly homework entry left over from classes
that ended Dec 4. Founder: "whats the fix for this?"
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user

MSG = ("54° and clear in Berkeley. Big glass of water before anything else.\n---\n"
       "You got 8.5 hours of sleep, so today's a good day for a long 61C block before Monday at 11:30.")


def _parts(**over):
    base = {"weather": "54° and clear", "water": True, "due_today": [], "due_today_times": {},
            "due_soon": [("CS 61C Final Exam", 1.9), ("DATA C104 Final Exam", 3.2), ("CS 70 HW Due", 4.1)],
            "due_soon_when": {"CS 61C Final Exam": "mon by 11:30am", "DATA C104 Final Exam": "tue by 7:00pm",
                              "CS 70 HW Due": "wed by 4:00pm"},
            "due_facts": {"CS 61C Final Exam": "an exam, Monday at 11:30am", "DATA C104 Final Exam": "an exam, Tuesday at 7:00pm",
                          "CS 70 HW Due": "repeats every week on their calendar, Wednesday by 4:00pm"},
            "gym_window": None, "nutrition": None}
    base.update(over)
    return base


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "BRIEFING_SECOND_LOOK_ENABLED", True)
    monkeypatch.setattr(config, "BRIEFING_DUE_SOON_RADAR_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BRIEFING_DUE_SOON_RADAR_DAYS", 5, raising=False)


def _coach_says(monkeypatch, reply, seen=None):
    import workouts.review as review

    def _call(user_id, site, system, instruction, **kw):
        if seen is not None:
            seen.append((site, instruction))
        return reply(instruction) if callable(reply) else reply
    monkeypatch.setattr(review, "_call", _call)


def test_the_coach_is_shown_what_it_left_out_and_what_each_one_is(db, on, monkeypatch):
    import heartbeat
    u = make_user(db, onboarding_step=3)
    seen = []
    _coach_says(monkeypatch, MSG, seen)
    out = heartbeat._enforce_briefing(MSG, _parts(), u.id)
    assert out == MSG                                              # it kept its text: nothing is tacked on
    assert "heads up" not in out.lower() and " due " not in out
    site, instruction = seen[0]
    assert site == "briefing.second_look" and len(seen) == 1
    assert "- DATA C104 Final Exam: an exam, Tuesday at 7:00pm" in instruction
    assert "- CS 70 HW Due: repeats every week on their calendar, Wednesday by 4:00pm" in instruction
    assert "CS 61C Final Exam:" not in instruction                 # the one it did mention is not asked about
    assert MSG in instruction


def test_what_the_coach_works_in_is_what_goes(db, on, monkeypatch):
    import heartbeat
    u = make_user(db, onboarding_step=3)
    better = MSG + " Your C104 final is Tuesday at 7, so save tomorrow night for that."
    _coach_says(monkeypatch, better)
    assert heartbeat._enforce_briefing(MSG, _parts(), u.id) == better


def test_no_model_call_when_nothing_was_left_out(db, on, monkeypatch):
    import heartbeat
    u = make_user(db, onboarding_step=3)
    seen = []
    _coach_says(monkeypatch, "should not be asked", seen)
    full = MSG + " C104 final is Tuesday at 7 and the cs70 hw entry on Wednesday is left over from class."
    assert heartbeat._enforce_briefing(full, _parts(), u.id) == full and seen == []


@pytest.mark.parametrize("bad", ["", "x" * 2000, "You got 8.5 hours of sleep. C104 final Tuesday at 7."])
def test_a_second_look_that_fails_or_loses_the_weather_leaves_a_later_deadline_out(db, on, monkeypatch, bad):
    import heartbeat
    u = make_user(db, onboarding_step=3)
    _coach_says(monkeypatch, bad)
    assert heartbeat._enforce_briefing(MSG, _parts(), u.id) == MSG


def test_due_today_keeps_its_net_when_the_second_look_cannot_be_had_and_an_exam_is_not_due(db, on, monkeypatch):
    import heartbeat
    import workouts.review as review
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(review, "_call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("api down")))
    parts = _parts(due_today=["CS 61C Final Exam", "Lab 9 [CS61C]"], due_today_times={"CS 61C Final Exam": "11:30am"},
                   due_soon=[("DATA C104 Final Exam", 1.2)],
                   due_facts={"CS 61C Final Exam": "an exam, today at 11:30am", "Lab 9 [CS61C]": "one-time, today",
                              "DATA C104 Final Exam": "an exam, Tuesday at 7:00pm"})
    out = heartbeat._enforce_briefing("54° and clear in Berkeley. Big glass of water first.", parts, u.id)
    assert out.endswith("also: cs 61c final exam is today at 11:30am + CS 61C lab 9 due today")
    assert "heads up" not in out and "c104" not in out.lower()


def test_what_each_deadline_is_comes_from_the_calendar(db):
    from datetime import datetime, timedelta, timezone
    import heartbeat
    from models import Event
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(Event(user_id=u.id, event_type="scheduled", source="gcal", title="DATA C104 Final Exam",
                 occurred_at=now + timedelta(days=2), external_id="a1"))
    db.add(Event(user_id=u.id, event_type="scheduled", source="gcal", title="CS 70 HW Due",
                 occurred_at=now + timedelta(days=3), external_id="b1", series_id="weekly-hw"))
    db.commit()
    facts = heartbeat._daily_briefing_parts(u, db)["due_facts"]
    assert facts["DATA C104 Final Exam"].startswith("an exam, ") and " at " in facts["DATA C104 Final Exam"]
    assert facts["CS 70 HW Due"].startswith("repeats every week on their calendar, ") and " by " in facts["CS 70 HW Due"]


def test_switched_off_code_writes_the_line_as_before(db, monkeypatch):
    import heartbeat
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(config, "BRIEFING_SECOND_LOOK_ENABLED", False)
    monkeypatch.setattr(config, "BRIEFING_DUE_SOON_RADAR_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BRIEFING_DUE_SOON_RADAR_DAYS", 5, raising=False)
    out = heartbeat._enforce_briefing(MSG, _parts(), u.id)
    assert "heads up: data c104 final exam due tue by 7:00pm" in out.lower()
