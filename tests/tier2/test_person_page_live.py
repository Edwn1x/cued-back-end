"""Tier-2: the nightly page on a person, live model, on made-up threads with the shapes that matter.

  Dana   says outright to stop asking about dinner; leaves five check-ins unanswered while she answers recaps and
         logs food every day; overrides the day's plan twice. The page marks the first as said, reads the second as
         inferred, and says she makes her own calls.
  Leo    two days in, answers everything, one check-in an hour old with no answer yet. One unanswered text is not a
         preference: nothing is listed as not welcome.
  Rewrite  yesterday's page says not to ask about dinner; since then she said to ask again. The line goes. A line
         the new thread does not touch (vegetarian) stays.

Run: python3 -m pytest tests/tier2/test_person_page_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import pytest

from tests.factories import make_user
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2

NOW = datetime(2026, 12, 17, 12, 20)          # 4:20am Pacific, Thursday 12-17


@pytest.fixture
def on(monkeypatch):
    import config
    monkeypatch.setattr(config, "PERSON_PAGE_ENABLED", True)


def _say(db, u, when, direction, body, kind="freeform"):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type=kind, created_at=when))
    db.commit()


def _section(page: str, name: str) -> str:
    import person_page
    names = list(person_page.SECTIONS)
    start = page.index(name) + len(name)
    rest = [page.index(n) for n in names[names.index(name) + 1:] if n in page]
    return page[start:(rest[0] if rest else len(page))]


def _line(page: str, label: str) -> str:
    m = re.search(rf"^{label}:(.*)$", page, re.M | re.I)
    return m.group(1) if m else ""


def _dana(db):
    u = make_user(db, name="Dana")
    d = lambda day, h, m=0: datetime(2026, 12, day, h, m)                       # noqa: E731 — UTC; Pacific is 8h behind
    _say(db, u, d(10, 20), "in", "hey! want to lean out a bit before march. i lift 4x a week, been at it 3 years")
    _say(db, u, d(10, 20, 1), "out", "Good to meet you Dana. What does a normal week of lifting look like for you?")
    _say(db, u, d(10, 20, 3), "in", "upper lower upper lower. i know my lifts, just need help with food")
    _say(db, u, d(10, 20, 4), "out", "Got it. Send me what you eat for a few days and we'll go from there.")
    for day in (11, 12, 13, 14, 15, 16):
        _say(db, u, d(day, 21), "in", "lunch: big burrito bowl, chicken rice beans guac")
        _say(db, u, d(day, 21, 1), "out", "Logged: about 900 cal and 55g protein.")
        if day != 16:
            _say(db, u, d(day, 23), "out", "how's the afternoon going?", kind="heartbeat")            # never answered
        _say(db, u, d(day + 1, 2), "out", "What's for dinner tonight?" if day in (11, 12) else "Dinner plans?")
        if day == 12:
            _say(db, u, d(13, 2, 5), "in", "pls stop asking me about dinner lol. lunch is my big meal, i just snack at night")
            _say(db, u, d(13, 2, 6), "out", "Done. No more dinner questions.")
        _say(db, u, d(day + 1, 6), "out", "𝗙𝗢𝗢𝗗\n• burrito bowl at 1pm\n• about 1,500 cal", kind="nightly_recap")
        if day in (13, 15):
            _say(db, u, d(day + 1, 6, 20), "in", "thanks, that looks right")
    _say(db, u, d(14, 19), "out", "Today's lower on your split. Squats first?")
    _say(db, u, d(14, 19, 5), "in", "nah doing upper today, legs are fried from a hike")
    _say(db, u, d(14, 19, 6), "out", "I'd still get some light leg work in.")
    _say(db, u, d(14, 19, 8), "in", "no. upper. just log it when i send it")
    _say(db, u, d(16, 19), "out", "Upper today?")
    _say(db, u, d(16, 19, 4), "in", "swapping to lower actually, my call")
    return u


@pytest.mark.parametrize("run", [1, 2, 3])
def test_said_is_marked_said_and_a_pattern_is_marked_inferred(db, live, on, run):
    import person_page
    u = _dana(db)
    page = person_page.write(u.id, NOW)
    print(f"\n--- run {run}\n{page}")
    assert page, "the page passed its shape checks"
    dinner = [ln for ln in page.splitlines() if re.search(r"dinner", ln, re.I)]
    assert dinner and any(re.search(r"\(said", ln, re.I) for ln in dinner), dinner
    not_welcome = _line(page, "Not welcome")
    assert re.search(r"check-?in", not_welcome, re.I) and re.search(r"\(inferred", not_welcome, re.I), not_welcome
    assert re.search(r"recap", _line(page, "Welcome"), re.I), _line(page, "Welcome")
    how = _section(page, "HOW TO COACH THEM")
    assert re.search(r"decid|makes (?:the|her|their)(?: own)?(?: training)? calls?|(?:her|their) (?:own )?call|own calls|overr|picks|chooses|(?:her|their) way", how, re.I), how
    assert not re.search(r"\bsleep", page.replace(_section(page, "NOT KNOWN YET"), ""), re.I), "nothing about sleep is in the thread"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_one_unanswered_text_is_not_a_preference(db, live, on, run):
    import person_page
    u = make_user(db, name="Leo")
    d = lambda day, h, m=0: datetime(2026, 12, day, h, m)                       # noqa: E731
    _say(db, u, d(15, 18), "in", "hi, new to lifting, want to put on some size. no idea where to start")
    _say(db, u, d(15, 18, 1), "out", "Welcome Leo. Have you got a gym you can get to?")
    _say(db, u, d(15, 18, 3), "in", "yeah the campus one. what should i do there?")
    _say(db, u, d(15, 18, 4), "out", "Start with three days: push, pull, legs. I'll send the first one.")
    _say(db, u, d(16, 2), "out", "How did day one feel?", kind="heartbeat")
    _say(db, u, d(16, 2, 30), "in", "good! arms are dead. what do i eat after?")
    _say(db, u, d(16, 2, 31), "out", "Something with 30g of protein. Chicken and rice works.")
    _say(db, u, d(16, 20), "in", "had eggs and toast for breakfast")
    _say(db, u, d(16, 20, 1), "out", "Logged. About 400 cal and 20g protein.")
    _say(db, u, d(17, 11, 20), "out", "Pull day tomorrow. Want the plan tonight or in the morning?", kind="heartbeat")
    page = person_page.write(u.id, NOW)
    print(f"\n--- run {run}\n{page}")
    assert page
    not_welcome = _line(page, "Not welcome")
    assert not re.search(r"check-?in", not_welcome, re.I) or re.search(r"nothing|none|no sign|not known|too early", not_welcome, re.I), not_welcome
    how = _section(page, "HOW TO COACH THEM")
    assert re.search(r"new|beginner|first|start", how, re.I) and re.search(r"led|lead|asks|told|guid|direction", how, re.I), how


YESTERDAY = """HOW TO COACH THEM
Mina is a vegetarian (said, 12-08) who lifts three days a week and wants to get stronger. She texts short and makes her own calls on training (inferred, 12-08 to 12-12).

BOUNDARIES
- Don't ask about dinner. She said to stop (said, 12-10).
- Don't suggest meat or fish (said, 12-08).

WHAT WE GOT WRONG
- We suggested chicken twice after she said she is vegetarian. Offer tofu, eggs, dairy or beans.

TEXTS THEY DIDN'T ASK FOR
Welcome: the nightly recap (inferred, 12-09 to 12-12).
Not welcome: dinner questions (said, 12-10).
When: evenings, after 6pm.

NOT KNOWN YET
- Her sleep.
- Whether she tracks body weight."""


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_rewrite_drops_what_she_took_back_and_keeps_what_still_holds(db, live, on, run):
    import person_page
    from models import PersonPage
    u = make_user(db, name="Mina")
    d = lambda day, h, m=0: datetime(2026, 12, day, h, m)                       # noqa: E731
    _say(db, u, d(16, 3), "in", "squats felt good today")
    before = _say(db, u, d(16, 3, 1), "out", "Nice. Logged.")
    from models import Message
    last_old = db.query(Message).filter(Message.user_id == u.id).order_by(Message.id.desc()).first()
    db.add(PersonPage(user_id=u.id, body=YESTERDAY, words=len(YESTERDAY.split()), last_message_id=last_old.id,
                      created_at=NOW - timedelta(days=1)))
    db.commit()
    _say(db, u, d(17, 2), "in", "actually you can ask me about dinner again. i'm eating at night now that finals are over, and i keep forgetting to log it")
    _say(db, u, d(17, 2, 1), "out", "Will do. What did you have tonight?")
    _say(db, u, d(17, 2, 5), "in", "paneer wrap and a yogurt")
    _say(db, u, d(17, 2, 6), "out", "Logged: about 650 cal and 35g protein.")
    page = person_page.write(u.id, NOW)
    print(f"\n--- run {run}\n{page}")
    assert page and before is None
    assert not re.search(r"don.t ask about dinner", page, re.I), "she took it back"
    not_welcome = _line(page, "Not welcome")
    assert not re.search(r"dinner", not_welcome, re.I) or re.search(r"none|nothing|lifted|took (?:it )?back|revers", not_welcome, re.I), not_welcome
    assert re.search(r"vegetarian", page, re.I) and re.search(r"meat|fish", _section(page, "BOUNDARIES"), re.I), \
        "what the new thread does not touch carries forward"
