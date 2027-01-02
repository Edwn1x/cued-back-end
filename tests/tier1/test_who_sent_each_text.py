"""In RECENT CONVERSATION, each text the coach started says which part sent it and when (went_out.label).

Every outbound text read "Coach: …" with no time and no sender, so a reply could not tell the 9:06pm recap from the
9:15pm follow-up after it, or a check-in from its own answer an hour before. With CONVERSATION_WHO_SENT_ENABLED (off
for everyone, on for the trial list) a text the coach started reads "Coach (recap, Mon Dec 29 9:06pm): …". A reply and
a text typed by hand stay "Coach:" (the founder, 2026-12-26, on marking hand-typed texts: "we're not making this
change"). The time is when it went, never "x ago", so the line is the same on every turn.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TZ = ZoneInfo("America/Los_Angeles")


def L(d, h, m=0):
    return datetime(2026, 12, d, h, m, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


def _thread(db, u):
    from models import Message
    rows = [
        ("in", "freeform", None, L(29, 17, 0), "legs at 8 tonight", None),
        ("out", "freeform", None, L(29, 17, 1), "Locked in. Hit them hard.", None),
        ("out", "heartbeat", "heartbeat", L(29, 19, 30), "eat before you go?", None),
        ("out", "nightly_recap", "nightly_recap", L(29, 21, 6), "FOOD: oats · chicken bowl", None),
        ("out", "stat_card_progress", "nightly_recap", L(29, 21, 6), "[progress card: 2 of 3]", None),
        ("out", "follow_up", "follow_up", L(29, 21, 15), "how did legs go?", "👍"),
        ("out", "admin", None, L(29, 21, 20), "typed by the founder", None),
        ("out", "poll", "heartbeat", L(29, 21, 25), '[poll "sore?": yes / no]', None),
    ]
    for direction, mtype, sender, at, body, tap in rows:
        db.add(Message(user_id=u.id, direction=direction, message_type=mtype, sender=sender, created_at=at,
                       body=body, tapback=tap))
    db.commit()


def _conversation(db, u):
    from agent_loop import build_loop_context
    db.expire_all()
    ctx = build_loop_context(db.get(type(u), u.id), db)
    return ctx.split("## RECENT CONVERSATION\n", 1)[1].split("\n## ", 1)[0].strip().splitlines()


@pytest.fixture
def people(db, monkeypatch):
    monkeypatch.setattr(config, "CONVERSATION_WHO_SENT_ENABLED", False)
    me = make_user(db, name="Ari", user_timezone="America/Los_Angeles")
    them = make_user(db, name="Bo", user_timezone="America/Los_Angeles")
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    _thread(db, me)
    _thread(db, them)
    return me, them


def test_on_the_list_each_text_the_coach_started_says_who_sent_it_and_when(db, people):
    me, _ = people
    lines = _conversation(db, me)
    assert lines == [
        "Ari: legs at 8 tonight",
        "Coach: Locked in. Hit them hard.",
        "Coach (check-in, Tue Dec 29 7:30pm): eat before you go?",
        "Coach (recap, Tue Dec 29 9:06pm): FOOD: oats · chicken bowl",
        "Coach (recap, Tue Dec 29 9:06pm): [progress card: 2 of 3]",
        "Coach (follow-up, Tue Dec 29 9:15pm) [they reacted 👍]: how did legs go?",
        "Coach: typed by the founder",
        'Coach (check-in, Tue Dec 29 9:25pm): [poll "sore?": yes / no]',
    ]


def test_everyone_else_reads_the_conversation_as_before(db, people, monkeypatch):
    _, them = people
    lines = _conversation(db, them)
    assert all(l.startswith(("Bo: ", "Coach: ", "Coach [they reacted")) for l in lines), lines
    assert "Coach [they reacted 👍]: how did legs go?" in lines
    # and the switch on for everyone is what the list gets
    monkeypatch.setattr(config, "CONVERSATION_WHO_SENT_ENABLED", True)
    assert "Coach (recap, Tue Dec 29 9:06pm): FOOD: oats · chicken bowl" in _conversation(db, them)


def test_the_line_is_the_same_on_every_turn(db, people, monkeypatch):
    """The conversation sits in the part of the request a turn's later calls read from cache: a label that moved with
    the clock ("9 min ago") would differ between turns and between calls. It names the day and the time it went."""
    import timefmt
    me, _ = people
    first = _conversation(db, me)
    real = timefmt.datetime

    class Later(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(days=9)
    monkeypatch.setattr(timefmt, "datetime", Later)
    assert [l for l in _conversation(db, me) if l.startswith("Coach (")] == [l for l in first if l.startswith("Coach (")]


def test_held_and_failed_texts_keep_their_line_and_the_label_reads_the_row():
    import went_out
    from types import SimpleNamespace
    u = SimpleNamespace(user_timezone="America/New_York", id=1)
    row = SimpleNamespace(message_type="gym_quiet", sender=None, created_at=L(29, 18, 0))
    assert went_out.label(row, u) == " (gym, Tue Dec 29 9:00pm)"
    assert went_out.label(SimpleNamespace(message_type="freeform", sender=None, created_at=L(29, 18)), u) == ""
    assert went_out.label(SimpleNamespace(message_type="reaction", sender=None, created_at=L(29, 18)), u) == ""
