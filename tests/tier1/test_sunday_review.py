"""The Sunday sit-down (build plan step 4.3).

Founder, 2026-12-04: "the sunday recap, since its a bigger recap, should be like a sit-down
session with a real coach, so it should ask something like 'hey got 10 minutes to talk about
this'" ... "on the 'no' response, the coach shouldnt just dry send the card but also be like 'ok
well heres your week at a glance for whenever you feel like reviewing it' ... something small,
clear, brief, and direct".

  - Sunday afternoon, once a week, to someone with a goal on file: a poll asking for ten minutes
    (in words on SMS or when the poll cannot be sent)
  - yes   → a review conversation that ends with next week's target on the goal
  - later → it comes back at the time they picked
  - no    → one small line that fits what they said, and the week card. Never the card alone.
  - no answer in four hours → the same, from code: a line and the card, or nothing
  - it asks again next Sunday
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TZ = ZoneInfo("America/Los_Angeles")
# The coming Sunday, not a fixed date: answer(..., when_utc=...) refuses a time that has passed, so a hard-coded
# 2026-12-13 started failing on 2026-12-14.
_today = datetime.now(timezone.utc).date()
SUN = _today + timedelta(days=(6 - _today.weekday()) % 7 or 7)


def _at(day: date, hour, minute=0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


ASK_TIME = _at(SUN, 16, 20)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name in ("GOAL_RECORD_ENABLED", "SUNDAY_REVIEW_ENABLED", "NIGHTLY_RECAP_ENABLED"):
        monkeypatch.setattr(config, name, True)


@pytest.fixture
def out(monkeypatch):
    import heartbeat
    import polls
    import stat_cards
    import sunday_review as sr
    box = {"polls": [], "poll_result": "ok: sent", "cards": [], "line": "here's ur week at a glance for whenever u feel like looking.", "why": None}
    monkeypatch.setattr(polls, "send_poll_to_user",
                        lambda uid, title, options, topic=None, source=None: box["polls"].append((uid, title, list(options))) or box["poll_result"])
    monkeypatch.setattr(stat_cards, "send_stat_card", lambda uid, kind, **kw: box["cards"].append((uid, kind)) or {"mode": "image"})
    monkeypatch.setattr(sr, "write_line", lambda user, p: box["line"])
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda u, session, now=None: box["why"])
    return box


def _user(db, set_days_ago=9, **over):
    kw = dict(onboarding_step=3, name="Jordan", user_timezone="America/Los_Angeles", preferred_channel="imessage",
              sleep_time="00:30", calorie_target=2400, protein_target=140)
    kw.update(over)
    u = make_user(db, **kw)
    u.goal_record = {"destination": "bench 225", "by": "2027-05-14", "month": {"text": "3 a week", "by": "2027-01-03"},
                     "week": {"text": "3 sessions, log dinner 4 days", "by": SUN.isoformat(), "sessions": 3, "food_days": 4},
                     "status": "active", "focus": ["training"], "history": [],
                     "set_at": (ASK_TIME - timedelta(days=set_days_ago)).isoformat(),
                     "reviewed_at": (ASK_TIME - timedelta(days=set_days_ago)).isoformat()}
    db.commit()
    return u


def _row(db, u):
    from models import User
    db.expire_all()
    return db.get(User, u.id)


def _state(db, u):
    import sunday_review as sr
    return sr.state(_row(db, u))


def _texts(db, u, kind):
    from models import Message
    db.expire_all()
    return [m.body for m in db.query(Message).filter(Message.user_id == u.id, Message.direction == "out",
                                                     Message.message_type == kind).order_by(Message.id)]


def _sweep(now):
    import sunday_review as sr
    return sr.sweep(now=now)


def test_sunday_afternoon_a_poll_asks_for_ten_minutes_once(db, out):
    u = _user(db)
    assert _sweep(ASK_TIME) == 1
    assert out["polls"] == [(u.id, "Got 10 min to go over your week?", ["Yeah", "Later today", "Not this week"])]
    assert _state(db, u)["status"] == "asked" and _state(db, u)["week"] == SUN.isoformat()
    assert _sweep(ASK_TIME + timedelta(minutes=30)) == 0 and len(out["polls"]) == 1


@pytest.mark.parametrize("when", [_at(SUN - timedelta(days=1), 16, 20), _at(SUN, 11, 0), _at(SUN, 21, 0)])
def test_not_on_other_days_or_outside_the_afternoon(db, out, when):
    _user(db)
    assert _sweep(when) == 0 and out["polls"] == []


def test_not_for_a_goal_set_a_couple_of_days_ago_or_with_no_goal_or_switched_off(db, out, monkeypatch):
    _user(db, set_days_ago=2)                           # set on friday: there is no week to review yet
    make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    assert _sweep(ASK_TIME) == 0
    _user(db)
    monkeypatch.setattr(config, "SUNDAY_REVIEW_ENABLED", False)
    assert _sweep(ASK_TIME) == 0


def test_when_the_poll_cannot_go_it_is_asked_in_words(db, out):
    u = _user(db, preferred_channel="sms")
    out["poll_result"] = "error: sending polls is not enabled — ask in words"
    assert _sweep(ASK_TIME) == 1
    words = _texts(db, u, "sunday_review")
    assert len(words) == 1 and words[0].startswith("Got 10 min to go over your week?") and "later" in words[0] and "not this week" in words[0]


def test_the_coach_is_told_how_to_take_each_answer(db, out):
    import sunday_review as sr
    u = _user(db)
    _sweep(ASK_TIME)
    block = sr.context_block(_row(db, u), now=ASK_TIME + timedelta(minutes=5))
    assert block.startswith("## SUNDAY SIT-DOWN")
    assert "update_goal_milestones" in block and "sunday_review_answer" in block
    assert "send_stat_card" in block and "progress" in block and "never the card without the line" in block.lower()
    assert sr.context_block(_row(db, u), now=ASK_TIME + timedelta(days=2)) is None      # the ask has lapsed


def test_yes_ends_with_next_weeks_target_and_the_review_date(db, out):
    import goals
    import sunday_review as sr
    u = _user(db)
    _sweep(ASK_TIME)
    r = goals.update_milestones(u.id, week_target="3 sessions again, dinner logged 5 days", week_sessions=3, week_food_days=5,
                                note="hit 2 of 3, friday was the miss", today=SUN)
    assert r["ok"]
    g = goals.get(_row(db, u))
    assert g["week"]["by"] == (SUN + timedelta(days=7)).isoformat() and g["week"]["text"].startswith("3 sessions again")     # NEXT week's target
    assert g["reviewed_at"]
    # the test's Sunday is not today: stamp the review at the time it would have happened
    row = _row(db, u)
    row.goal_record = {**row.goal_record, "reviewed_at": (ASK_TIME + timedelta(minutes=15)).isoformat()}
    db.commit()
    sr.settle(u.id, now=ASK_TIME + timedelta(minutes=20))
    assert _state(db, u)["status"] == "done"
    assert sr.context_block(_row(db, u), now=ASK_TIME + timedelta(minutes=21)) is None


def test_later_comes_back_at_the_time_they_picked(db, out):
    import sunday_review as sr
    u = _user(db)
    _sweep(ASK_TIME)
    when = _at(SUN, 20, 0)
    assert sr.answer(u.id, "later", when_utc=when)["ok"]
    assert sr.context_block(_row(db, u), now=when - timedelta(minutes=30)) is None
    assert sr.heartbeat_signal(_row(db, u), when - timedelta(minutes=30)) is None
    assert "come back" in sr.heartbeat_signal(_row(db, u), when + timedelta(minutes=5)).lower()
    assert sr.context_block(_row(db, u), now=when + timedelta(minutes=5)).startswith("## SUNDAY SIT-DOWN")
    assert _sweep(when + timedelta(hours=1)) == 0 and out["cards"] == []        # "later" is not "no answer": no card from code


def test_no_is_recorded_and_the_coach_sends_the_line_and_the_card(db, out):
    from agent_tools import dispatch_tool
    import sunday_review as sr
    u = _user(db)
    _sweep(ASK_TIME)
    res = dispatch_tool("sunday_review_answer", {"answer": "no"}, u.id)
    assert res.startswith("noted") and "send_stat_card" in res and "one small line" in res.lower()
    assert _state(db, u)["status"] == "no"
    assert sr.context_block(_row(db, u), now=ASK_TIME + timedelta(minutes=10)) is None
    assert _sweep(ASK_TIME + timedelta(hours=5)) == 0 and out["cards"] == []    # the coach handled it; code adds nothing


def test_no_answer_for_four_hours_gets_a_line_and_the_card_from_code(db, out):
    u = _user(db)
    _sweep(ASK_TIME)
    assert _sweep(ASK_TIME + timedelta(hours=3)) == 0
    assert _sweep(ASK_TIME + timedelta(hours=4, minutes=5)) == 1
    assert _texts(db, u, "sunday_review") == [out["line"]] and out["cards"] == [(u.id, "progress")]
    assert _state(db, u)["status"] == "no_answer"
    assert _sweep(ASK_TIME + timedelta(hours=5)) == 0


def test_an_answer_in_the_thread_means_code_does_not_step_in(db, out):
    from models import Message
    u = _user(db)
    _sweep(ASK_TIME)
    db.add(Message(user_id=u.id, direction="in", body="yeah", message_type="freeform", created_at=ASK_TIME + timedelta(minutes=3)))
    db.commit()
    assert _sweep(ASK_TIME + timedelta(hours=4, minutes=5)) == 0 and out["cards"] == []


def test_never_the_card_without_a_line(db, out):
    u = _user(db)
    _sweep(ASK_TIME)
    out["line"] = None
    assert _sweep(ASK_TIME + timedelta(hours=4, minutes=5)) == 0
    assert out["cards"] == [] and _texts(db, u, "sunday_review") == []


def test_no_nightly_recap_on_top_of_the_sunday_card(db, out, monkeypatch):
    import nightly_recap as nr
    from models import Meal
    u = _user(db)
    db.add(Meal(user_id=u.id, eaten_at=_at(SUN, 13), logged_at=_at(SUN, 13), description="lunch", calories=700, protein_g=40))
    db.commit()
    monkeypatch.setattr(nr, "write_line", lambda user, p, note: "solid sunday.")
    _sweep(ASK_TIME)
    ok, why = nr.due(db, _row(db, u), _at(SUN, 22, 30))
    assert ok is False and why == "sunday_review_today"


def test_it_asks_again_next_sunday(db, out):
    u = _user(db)
    _sweep(ASK_TIME)
    _sweep(ASK_TIME + timedelta(hours=4, minutes=5))
    assert _sweep(ASK_TIME + timedelta(days=7)) == 1 and len(out["polls"]) == 2


def test_the_coach_can_send_the_week_card_itself():
    from agent_tools import SEND_STAT_CARD_TOOL
    assert "progress" in SEND_STAT_CARD_TOOL["input_schema"]["properties"]["kind"]["enum"]
    assert "progress" in SEND_STAT_CARD_TOOL["description"]


@pytest.mark.parametrize("raw,want", [
    ("all good, finals first. here's ur week at a glance for whenever u feel like looking", None),
    ("i didn't save anything, since you didn't give a date for finals and i don't want to make one up.\n---\nwhen r ur finals", "FALLBACK"),
    ("no stress, finals come first. here's ur week for later. when r ur finals?", "no stress, finals come first. here's ur week for later."),
    ("", "FALLBACK"), (None, "FALLBACK"),
])
def test_the_reply_to_no_is_held_to_one_small_line(raw, want):
    """Live check 2026-12-04: "not this week, got finals" got "i didn't save anything, since you didn't
    give a date for finals…" and "when r ur finals"."""
    import sunday_review as sr
    out_line = sr.shape_no_reply(raw)
    assert out_line == (sr.NO_FALLBACK_LINE if want == "FALLBACK" else (want or raw))
    assert "?" not in out_line and "---" not in out_line


def test_a_no_turn_is_marked_so_the_card_cannot_be_forgotten(db, out):
    from agent_tools import dispatch_tool, begin_turn, pop_turn_state
    u = _user(db)
    _sweep(ASK_TIME)
    begin_turn(u.id)
    dispatch_tool("sunday_review_answer", {"answer": "no"}, u.id)
    assert pop_turn_state(u.id).get("sunday_no") is True


def test_a_note_to_itself_about_them_is_never_the_line():
    """Live check 2026-12-04 (after the first fix): "he only said 'finals coming up,' and putting them on my
    radar with a made-up date would be worse … better to ask him for the date"."""
    import sunday_review as sr
    leak = "he only said \"finals coming up,\" and putting them on my radar with a made-up date would be worse than leaving them off. better to ask him for the date, in a bubble like: when's ur first final"
    assert sr.shape_no_reply(leak) == sr.NO_FALLBACK_LINE
    assert sr.shape_no_reply("all good, finals first. here's ur week for whenever") == "all good, finals first. here's ur week for whenever"


def test_the_no_line_comes_from_its_own_call_and_always_returns_something(db, monkeypatch):
    import sunday_review as sr
    import workouts.review as review
    u = _user(db)
    seen = {}

    def _call(user_id, site, system, instruction, max_tokens=0):
        seen["instruction"] = instruction
        return "all good, finals first. here's ur week at a glance for whenever u feel like looking"
    monkeypatch.setattr(review, "_call", _call)
    assert sr.no_line(_row(db, u), "not this week, got finals coming up").startswith("all good, finals first.")
    assert "got finals coming up" in seen["instruction"] and "never about them" in seen["instruction"]
    monkeypatch.setattr(review, "_call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert sr.no_line(_row(db, u), "nah") == sr.NO_FALLBACK_LINE


def test_the_two_line_writers_are_shown_standard_english(db, monkeypatch):
    """Nothing re-spells a text on its way out any more (2026-12-27), so what a writer is shown is what it writes.
    Live check that day, production's settings: told to "Speak TO them (u / ur)" under a lowercase example, the
    "not this week" line came back as "All good, ur kid comes first. Here's ur week at a glance for whenever u get
    a minute." once in 6; with the example and the direction in standard English, 0 in 18 (and 0 in 12 for the
    line that goes with the card when they never answered)."""
    import re
    import sunday_review as sr
    import week_progress
    import workouts.review as review
    u = _user(db)
    seen = {}

    def _call(user_id, site, system, instruction, max_tokens=0):
        seen[site] = instruction
        return "All good. Here's your week at a glance for whenever you feel like looking."
    monkeypatch.setattr(review, "_call", _call)
    sr.no_line(_row(db, u), "not this week, got finals coming up")
    sr.write_line(_row(db, u), week_progress.progress(_row(db, u), db, now=ASK_TIME))
    assert set(seen) == {"sunday.no_line", "sunday.line"}
    for site, instruction in seen.items():
        assert not re.search(r"\b(u|ur|rn|tmrw|gonna|wanna)\b", instruction), (site, instruction)
        assert "here's your week at a glance" in instruction.lower(), (site, instruction)
    assert "(you / your)" in seen["sunday.no_line"]


def test_the_review_is_told_where_the_week_stands_to_open_on(db, out):
    import sunday_review as sr
    u = _user(db)
    _sweep(ASK_TIME)
    block = sr.context_block(_row(db, u), now=ASK_TIME + timedelta(minutes=5), standing="1 of 3 sessions (mon); food logged 1 of 4 days (mon)")
    assert "FIRST reply is about the week itself" in block and "1 of 3 sessions (mon)" in block
