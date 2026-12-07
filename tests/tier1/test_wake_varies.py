"""Someone whose wake time varies: the coach reasons about when to text (founder, 2026-12-05, on PR #397).

"Wake up at 7 or 3pm depending on how late I stayed up." One fixed wake time is wrong for this person half
the time: a 7:15 "morning" text lands four hours into their sleep after a 3 am night. Founder: "the coach
should also use reasoning here to determine when to text."

  - the range they gave is kept, in their words, with both ends
  - on every path the coach is told the range, when they were last up, and whether they have shown up today,
    and is told to work out whether they are likely awake before it starts their day
  - once they have texted today, they are up, and it says so
  - the code floor stays the EARLY time, so the coach can text early on a day it has reason to
Behind WAKE_VARIES_ENABLED.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

PT = ZoneInfo("America/Los_Angeles")


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "WAKE_VARIES_ENABLED", True)


@pytest.mark.parametrize("text,want", [
    ("Wake up at 7 or 3pm depending on how late I stayed up", ("07:00", "15:00")),
    ("usually up at 8 but sometimes like 1pm", ("08:00", "13:00")),
    ("i get up at 6:30 on work days and noon on my days off", ("06:30", "12:00")),
    ("up at 7, down by 11pm", None),                       # one wake time
    ("wake up at 9 or 10", None),                          # an hour apart is not "it varies"
    ("my sleep is cooked", None),
    ("gym at 7 or 3pm works", None),                       # not about waking
    # Production 2026-12-05 (user 108): read as waking between 6 and 9, wake stored as 6:00 am.
    ("I do omad I ate all my cals at night I go to bed very late 3-4 wake up at 9 go to gym 6-9pm depending on the day "
     "and I get at least 20k steps", None),
    ("wake up at 9 and gym at 6", None),                   # the second time is the gym's
    ("up at 8 then class to 3", None),
    ("up at 8 and class to 3", None),
    ("wake up at 7 and eat at 1", None),
    ("up at 7 on weekdays and like 11 on weekends", ("07:00", "11:00")),
    ("i wake up at 6 some days, other days noon", None),   # no connector the pattern knows: left alone, not guessed
])
def test_reading_a_wake_time_that_varies(text, want):
    import wake_varies
    got = wake_varies.parse(text)
    assert (None if got is None else (got["early"], got["late"])) == want


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Jordan", user_timezone="America/Los_Angeles")
    kw.update(over)
    return make_user(db, **kw)


def _row(db, u):
    from models import User
    db.expire_all()
    return db.get(User, u.id)


def _local(day, h, m=0):
    return datetime(2026, 12, day, h, m, tzinfo=PT).astimezone(timezone.utc).replace(tzinfo=None)


def _said(db, u, body, at):
    from models import Message
    db.add(Message(user_id=u.id, direction="in", body=body, message_type="freeform", created_at=at))
    db.commit()


def test_their_answer_is_kept_with_both_ends_and_the_early_one_is_the_profile_time(db):
    import wake_varies
    u = _user(db, wake_time=None)
    assert wake_varies.note(u.id, "Wake up at 7 or 3pm depending on how late I stayed up") is True
    row = _row(db, u)
    wv = row.features_introduced["wake_varies"]
    assert (wv["early"], wv["late"]) == ("07:00", "15:00") and "depending on how late" in wv["words"]
    assert row.wake_time == "07:00"                        # the floor: the coach CAN text early when it has reason to
    assert wake_varies.note(u.id, "ok sounds good") is False


def test_before_they_show_up_the_coach_is_told_to_work_out_whether_they_are_awake(db):
    import wake_varies
    u = _user(db)
    wake_varies.note(u.id, "Wake up at 7 or 3pm depending on how late I stayed up")
    _said(db, u, "ok gn", _local(5, 2, 40))                # last heard from them at 2:40 am
    block = wake_varies.context_block(_row(db, u), db, now=_local(5, 7, 30))
    assert block.startswith("## WHEN THEY ARE UP (it varies)")
    assert "7 am" in block and "3 pm" in block and "depending on how late" in block
    assert "2:40 am" in block and "not heard from them yet today" in block
    assert "work out" in block.lower() and "MORNING OPEN" in block
    assert "about 10" in block or "around 10" in block     # 2:40 am plus a night's sleep, as a starting point


def test_once_they_have_texted_today_they_are_up(db):
    import wake_varies
    u = _user(db)
    wake_varies.note(u.id, "Wake up at 7 or 3pm depending on how late I stayed up")
    _said(db, u, "ok gn", _local(5, 2, 40))
    _said(db, u, "morning", _local(5, 11, 5))
    block = wake_varies.context_block(_row(db, u), db, now=_local(5, 11, 30))
    assert "They are up" in block and "11:05 am" in block and "work out" not in block.lower()


def test_an_early_night_points_at_the_early_time(db):
    import wake_varies
    u = _user(db)
    wake_varies.note(u.id, "Wake up at 7 or 3pm depending on how late I stayed up")
    _said(db, u, "heading to bed", _local(4, 22, 50))      # 10:50 pm the night before
    block = wake_varies.context_block(_row(db, u), db, now=_local(5, 7, 30))
    assert "10:50 pm" in block and "the early end" in block


def test_it_is_in_the_coachs_context_on_every_path_and_only_for_them(db):
    import agent_loop
    import wake_varies
    u = _user(db)
    other = _user(db, phone="+15550010002")
    wake_varies.note(u.id, "Wake up at 7 or 3pm depending on how late I stayed up")
    assert "## WHEN THEY ARE UP (it varies)" in agent_loop.build_loop_context(_row(db, u), db)
    assert "## WHEN THEY ARE UP" not in agent_loop.build_loop_context(_row(db, other), db)


def test_setup_keeps_it_when_they_answer_the_sleep_question():
    import inspect
    import onboarding_agent as oa
    assert "wake_varies.note(" in inspect.getsource(oa.absorb_turn)


def test_switched_off_nothing_is_kept_or_shown(db, monkeypatch):
    import wake_varies
    monkeypatch.setattr(config, "WAKE_VARIES_ENABLED", False)
    u = _user(db)
    assert wake_varies.note(u.id, "Wake up at 7 or 3pm depending on how late I stayed up") is False
    assert wake_varies.context_block(_row(db, u), db) is None
