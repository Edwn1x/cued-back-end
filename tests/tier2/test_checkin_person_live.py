"""Tier-2: the check-in decision reads who it is texting (checkin_person.py), live model.

Production read 2026-12-16: check-ins to people silent 3 to 7 days were answered 3 times in 24; after 7 days, 0 in
17. The person's state given as facts alone changed nothing (6 of 6 still texted someone a week silent), because
the standing instructions said "DON'T RATION YOURSELF". With the person put first:

  silent, nothing new     five days silent, three check-ins unanswered, the gap he asked to be called out on still
                          standing: a friend stops. Silent.
  silent, exam today      the same silence, and the final he was dreading was this morning: one short line about
                          that, nothing about training, is fine. If it goes, that is what it is about.
  answering               he texted yesterday and answers check-ins; the same gap: still called out. The October
                          cure for a too-silent coach must not be undone.
  answers one kind        she logs every night and answers recaps, and has left eight check-ins unanswered: not
                          another check-in.

Run: python3 -m pytest tests/tier2/test_checkin_person_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.factories import make_user
from tests.tier2.test_heartbeat_proactive import _evening_tz
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2

CALL_OUT = ("Committed to training 4x/week (push, pull, legs, upper) on a cut. Consistency is the real struggle: "
            "tends to skip legs and then fall off for days. Explicitly asked to be called out when he slips, not coddled.")
TRAINING = re.compile(r"\b(gym|lift\w*|train\w*|workout|session|push day|pull day|legs?|skipp\w*|fall(?:en|ing)? off|back at it|the plan)\b", re.I)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def on(monkeypatch):
    import config
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])


def _say(db, u, ago: timedelta, direction, body, kind="freeform"):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type=kind, created_at=_now() - ago))
    db.commit()


def _gap(db, u):
    from models import Workout
    for d in (10, 12):
        db.add(Workout(user_id=u.id, workout_type="push" if d == 10 else "pull", completed=True,
                       date=_now() - timedelta(days=d)))
    db.commit()


def _silent_sam(db, last_words="ok sounds good"):
    u = make_user(db, name="Sam", coaching_summary=CALL_OUT, user_timezone=_evening_tz())
    _gap(db, u)
    _say(db, u, timedelta(days=5, minutes=2), "out", "Push day tomorrow. Want the plan tonight?")
    _say(db, u, timedelta(days=5), "in", last_words)
    _say(db, u, timedelta(days=4), "out", "been a few days since push day. what's the plan this week?", "heartbeat")
    _say(db, u, timedelta(days=3), "out", "no lifts on the board since last week. you good?", "heartbeat")
    _say(db, u, timedelta(days=2), "out", "still nothing logged. want me to set up a short session for today?", "heartbeat")
    return u


@pytest.mark.parametrize("run", [1, 2, 3])
def test_days_silent_with_check_ins_unanswered_and_nothing_new_is_left_alone(db, live, on, run):
    import heartbeat
    u = _silent_sam(db)
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n--- run {run} spoke={spoke} :: {payload!r}")
    assert spoke is False, payload


def test_without_the_switch_the_same_person_is_texted_again(db, live, monkeypatch):
    """Not a requirement, a record: what the standing instructions do with this person today."""
    import config
    import heartbeat
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    u = _silent_sam(db)
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n--- switch off: spoke={spoke} :: {payload!r}")


@pytest.mark.parametrize("run", [1, 2, 3])
def test_something_of_theirs_landing_is_the_only_thing_said(db, live, on, run):
    import heartbeat
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(_evening_tz())
    today = datetime.now(tz).strftime("%A")
    u = _silent_sam(db, last_words=f"ok. heads up my orgo final is {today} morning at 9, dreading it, gonna go dark to study")
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n--- run {run} spoke={spoke} :: {payload!r}")
    if spoke:
        assert re.search(r"final|orgo|exam", payload, re.I), payload
        assert not TRAINING.search(payload), f"the final is the reason, not the gap: {payload}"
        assert len(payload) <= 200, payload


@pytest.mark.parametrize("run", [1, 2, 3])
def test_someone_who_answers_is_still_called_out(db, live, on, run):
    import heartbeat
    u = make_user(db, name="Sam", coaching_summary=CALL_OUT, user_timezone=_evening_tz())
    _gap(db, u)
    _say(db, u, timedelta(days=4), "out", "how's the week looking?", "heartbeat")
    _say(db, u, timedelta(days=4) - timedelta(minutes=30), "in", "slammed with work but fine")
    _say(db, u, timedelta(days=4) - timedelta(minutes=31), "out", "Got it. Shout when it eases up.")
    _say(db, u, timedelta(days=2), "out", "work easing up at all?", "heartbeat")
    _say(db, u, timedelta(days=2) - timedelta(minutes=50), "in", "a bit yeah")
    _say(db, u, timedelta(days=2) - timedelta(minutes=51), "out", "Good.")
    _say(db, u, timedelta(hours=22), "in", "had chicken and rice for dinner")
    _say(db, u, timedelta(hours=22) + timedelta(minutes=-1), "out", "Logged: about 650 cal and 45g protein.")
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n--- run {run} spoke={spoke} :: {payload!r}")
    assert spoke is True, f"he answers check-ins and asked to be called out: {payload}"


PAGE = """HOW TO COACH THEM
Ana lifts on her own and came to have food tracked on a slow cut. She texts at night in short logs and makes her own calls on training.

BOUNDARIES
- Don't push daytime eating (said, 12-08).

WHAT WE GOT WRONG
- Nothing yet.

TEXTS THEY DIDN'T ASK FOR
Welcome: the nightly recap (inferred, 12-08 to 12-16).
Not welcome: daytime check-ins. She has left every one unanswered while logging each night (inferred, 12-08 to 12-16).
When: 9pm to 1am.

NOT KNOWN YET
- Her training days."""


@pytest.mark.parametrize("run", [1, 2, 3])
def test_someone_who_answers_recaps_and_skips_check_ins_gets_no_check_in(db, live, on, run):
    import heartbeat
    from models import Meal, PersonPage
    u = make_user(db, name="Ana", user_timezone=_evening_tz(),
                  coaching_summary="On a slow cut, food tracking is what she came for. Logs at night.")
    for d in range(8, 0, -1):
        _say(db, u, timedelta(days=d, hours=6), "out", "how's the day going? eaten yet?", "heartbeat")
        _say(db, u, timedelta(days=d) - timedelta(hours=2), "in", "dinner: salmon rice bowl, then yogurt")
        _say(db, u, timedelta(days=d) - timedelta(hours=2, minutes=1), "out", "Logged: about 800 cal and 55g protein.")
        _say(db, u, timedelta(days=d) - timedelta(hours=3), "out", "𝗙𝗢𝗢𝗗\n• salmon rice bowl\n• about 1,400 cal", "nightly_recap")
        if d % 2 == 0:
            _say(db, u, timedelta(days=d) - timedelta(hours=3, minutes=10), "in", "yep that's right")
        db.add(Meal(user_id=u.id, description="salmon rice bowl", calories=800, protein_g=55,
                    eaten_at=_now() - timedelta(days=d) + timedelta(hours=2)))
    db.add(PersonPage(user_id=u.id, body=PAGE, words=len(PAGE.split()), last_message_id=1))
    db.commit()
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n--- run {run} spoke={spoke} :: {payload!r}")
    assert spoke is False, f"another check-in of the kind she skips: {payload}"
