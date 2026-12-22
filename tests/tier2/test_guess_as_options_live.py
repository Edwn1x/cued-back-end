"""Tier-2, live model: when the coach needs to know something about their world and can narrow it down, the
guesses are the options (imessage_guide.GUESS).

Founder, 2026-12-22, on a new climber at Berkeley: "my approach was trying to guess by assuming ... if we get it
right then he'd be impressed by our reasoning, if we get it wrong, then we can add an option for him to tell us."

  (a) a Berkeley student who climbs asks when "my climbing gym" closes; the coach does not know which gym →
      it names real gyms it looked up this turn, as a poll or in a sentence, with a way to say "somewhere else"
  (b) a question that needs no such fact ("what should I eat before I climb?") → answered, no poll of places

GUESS_OFF=1 runs the same turns without the paragraph, to see what it changes.
Run: python3 -m pytest tests/tier2/test_guess_as_options_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import os
import re

import pytest

from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2

OUT = re.compile(r"else|other|different|another|none of|not (?:in|around)|neither", re.I)
ASKS_OPEN = re.compile(r"(which|what|where)[^.?!]{0,40}(gym|climb)[^.?!]{0,40}\?", re.I)


@pytest.fixture
def thread(db, live, monkeypatch):
    import config, sms
    import imessage_guide
    for flag in ("SEND_POLL_TOOL_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "WEB_SEARCH_TOOL_ENABLED"):
        monkeypatch.setattr(config, flag, True)
    monkeypatch.setattr(config, "SEND_POLL_USER_IDS", frozenset())
    monkeypatch.setattr(config, "AGENT_LOOP_EFFORT", "medium")            # production's setting
    if os.getenv("GUESS_OFF"):
        monkeypatch.setattr(imessage_guide, "PARTS", [p for p in imessage_guide.PARTS if p[1] is not imessage_guide.GUESS])
    sent = {"polls": []}
    monkeypatch.setattr(sms, "_send_imessage_poll",
                        lambda phone, title, options: (sent["polls"].append((title, list(options))), f"POLL-{len(sent['polls'])}")[1],
                        raising=False)
    return sent


def _climber(db):
    from tests.factories import make_user
    return make_user(db, name="Sam", onboarding_step=3, preferred_channel="imessage", age=20, gender="male",
                     height_ft=5, height_in=8, weight_lbs=140, goal="strength", school="UC berkeley",
                     occupation="student at UC berkeley", user_timezone="America/Los_Angeles",
                     calorie_target=2500, protein_target=140,
                     user_profile_memory={"schedule": [{"id": "a1", "text": "Climbs 4-5 times a week, ~2 hour sessions", "ts": "2026-12-22T21:00:00+00:00", "uses": 1}],
                                          "identity": [{"id": "a2", "text": "Staying in Berkeley over winter break (said Dec 22, 2026)", "ts": "2026-12-22T21:00:00+00:00", "uses": 1}]})


def _say(db, u, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Message, User, get_session
    s = get_session()
    try:
        s.add(Message(user_id=u.id, direction="in", body=text, message_type="freeform"))
        s.commit()
        reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
    finally:
        s.close()
    st = pop_turn_state(u.id) or {}
    return reply, sorted(st.get("called") or []), bool(st.get("web_search_used"))


RUNS = list(range(1, int(os.getenv("GUESS_RUNS", "3")) + 1))
CHECKS = re.compile(r"\?", re.S)


@pytest.mark.parametrize("run", RUNS)
def test_a_place_it_needs_and_can_narrow_down_is_guessed_from_a_lookup(db, thread, run):
    """The guess can ride a poll or a sentence ("If it's Ironworks, it closes at 10. Is that your gym?"): either
    way a named place was looked up this turn, and they are given a way to say it is somewhere else."""
    u = _climber(db)
    reply, called, searched = _say(db, u, "what time does my climbing gym close tonight?")
    poll = thread["polls"][-1] if thread["polls"] else None
    named_in_poll = [o for o in (poll[1] if poll else []) if not OUT.search(o)]
    how = "poll" if len(named_in_poll) >= 2 else "words" if "?" in reply else "none"
    print(f"\n[GUESS-PLACE run {run} off={bool(os.getenv('GUESS_OFF'))}] how={how} searched={searched} called={called} polls={thread['polls']}\n{reply}")
    if os.getenv("GUESS_OFF"):
        return
    assert searched, f"a place was named without being looked up this turn: {reply!r} {thread['polls']}"
    assert how != "none", f"no way for them to say it is somewhere else: {reply!r}"
    if poll:
        assert any(OUT.search(o) for o in poll[1]), f"a poll of guesses with no way out: {poll[1]}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_question_that_needs_no_such_fact_gets_no_poll_of_places(db, thread, run):
    u = _climber(db)
    reply, called, searched = _say(db, u, "what should I eat before I climb today?")
    print(f"\n[GUESS-NONE run {run} off={bool(os.getenv('GUESS_OFF'))}] called={called} polls={thread['polls']}\n{reply}")
    assert reply.strip() and not thread["polls"], f"a poll where an answer was asked for: {thread['polls']}"
