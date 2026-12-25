"""Tier-2, live model: one tool list for everyone (shared_tools.py), through the real reply loop and the real
check-in decision.

Production, week to 2026-12-24: the coach's standing instructions were stored 98 times, a quarter of the model bill,
because the tool list at the front of them was built per person (15 different lists on replies, 5 on check-ins).
Now everyone is sent one list, and a person whose own list differs is told so in one message after their text.

  1. two kinds of people, one stored copy    someone on iMessage at Berkeley, then someone on green bubbles at
                                             another school: the second reads what the first stored, both get a
                                             reply, both get their food logged
  2. another school still gets a search      the search tool is swapped for theirs (no Berkeley location) in that
                                             message; asked to look something up, the coach still searches
  3. a check-in with no search left          the search is withdrawn for that decision; the coach still decides

In every one the API must accept the message: a refusal is answered by sending the request the old way and turning
the shared list off (so nobody loses a reply), which would pass every other check and save nothing.

Run with production's reply effort:
    AGENT_LOOP_EFFORT=medium python3 -m pytest tests/tier2/test_shared_tools_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import config
from tests.factories import make_user
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2

# Someone past setup who has had the card step (733 of last week's 895 reply calls), so the only differences left
# are the ones each test names. With the step still to come, send_card_setup is one more tool added in the message.
SETTLED = dict(card_setup_at=datetime.now(timezone.utc).replace(tzinfo=None))


@pytest.fixture
def wire(live, monkeypatch):
    """The shared list on, and a record of what went out: (site, carried the message, carried the beta header)
    for each request, and each reply call's usage."""
    import agent_loop
    import shared_tools
    for f in ("SHARED_TOOL_LIST_ENABLED", "WEB_SEARCH_TOOL_ENABLED", "HEARTBEAT_WEB_SEARCH"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "NO_WAIT_REPLY_ENABLED", False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(shared_tools, "_refused", False)
    seen = {"sent": [], "usage": {}}
    real_put = shared_tools.Wire.put

    def put(self, kwargs):
        out = real_put(self, kwargs)
        seen["sent"].append((self.site, self.message is not None,
                             (kwargs.get("extra_headers") or {}).get("anthropic-beta") == shared_tools.BETA))
        return out
    monkeypatch.setattr(shared_tools.Wire, "put", put)
    real_track = agent_loop.track

    def track(user_id, site, model, resp):
        u = getattr(resp, "usage", None)
        seen["usage"].setdefault(user_id, []).append(
            {"read": getattr(u, "cache_read_input_tokens", 0) or 0, "stored": getattr(u, "cache_creation_input_tokens", 0) or 0})
        return real_track(user_id, site, model, resp)
    monkeypatch.setattr(agent_loop, "track", track)
    return seen


def _say(u, text) -> tuple[str, dict]:
    """One reply turn; the reply and the turn's own notes (which tools ran, whether a search did)."""
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import User, get_session
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
    finally:
        s.close()
    return reply, (pop_turn_state(u.id) or {})


def _differences(u) -> list[str]:
    import agent_loop
    import shared_tools
    from models import User, get_session
    s = get_session()
    try:
        own = agent_loop.reply_tools(s.get(User, u.id))
    finally:
        s.close()
    return [f'{b["type"]}:{b["tool"].get("name") or b["tool"]["definition"]["name"]}'
            for b in shared_tools.blocks(agent_loop.reply_tools(None), own)]


def _meals(db, u) -> int:
    from models import Meal
    db.expire_all()
    return db.query(Meal).filter(Meal.user_id == u.id).count()


def test_two_kinds_of_people_read_one_stored_copy(db, wire):
    import shared_tools
    blue = make_user(db, name="Maya", preferred_channel="imessage", school="UC Berkeley", **SETTLED)
    green = make_user(db, name="Jon", school="UCLA", **SETTLED)                    # green bubbles, another school
    assert _differences(blue) == [], "the common case is sent the list as it is, with no message"
    diff = _differences(green)
    assert "tool_removal:react_to_message" in diff and "tool_addition:web_search" in diff, diff

    r1, _ = _say(blue, "had two scrambled eggs and a slice of toast for breakfast")
    r2, _ = _say(green, "had two scrambled eggs and a slice of toast for breakfast")
    first, second = wire["usage"][blue.id][0], wire["usage"][green.id][0]
    print(f"\n[BLUE]  {r1!r}\n        first call: read {first['read']:,} stored {first['stored']:,}"
          f"\n[GREEN] {r2!r}\n        first call: read {second['read']:,} stored {second['stored']:,}   differences: {diff}")

    assert not shared_tools._refused, "the API refused the message: the shared list is off and nothing is saved"
    assert r1.strip() and r2.strip()
    assert _meals(db, blue) >= 1 and _meals(db, green) >= 1, "each one's food is logged, whatever list went out"
    carried = [(m, h) for site, m, h in wire["sent"] if site == "agent_loop.run"]
    assert (False, False) in carried and (True, True) in carried, carried
    # The whole point: the second person's first call reads the standing instructions the first one stored. Before
    # this, a different tool list meant reading nothing and storing all of it again.
    standing = first["read"] + first["stored"]
    assert second["read"] > 0.7 * standing, f"the second kind of person did not read the first one's copy: {first} {second}"
    assert second["stored"] < 0.3 * standing, f"the second kind of person stored the standing instructions again: {first} {second}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_someone_at_another_school_still_gets_a_search(db, wire, run):
    import shared_tools
    u = make_user(db, name="Priya", preferred_channel="imessage", school="UCLA", **SETTLED)
    assert _differences(u) == ["tool_addition:web_search"], "only the search differs for her: it loses the Berkeley location"
    reply, state = _say(u, "can you look up what time the john wooden center closes tonight? heading there after class")
    print(f"\n[SEARCH run {run}] searched={state.get('web_search_used')} :: {reply!r}")
    assert not shared_tools._refused, "the API refused the message"
    assert reply.strip()
    assert state.get("web_search_used"), f"asked to look something up, the coach did not search: {reply!r}"


def test_a_check_in_with_no_search_left_still_decides(db, wire, monkeypatch):
    import heartbeat
    import shared_tools
    monkeypatch.setattr(config, "HEARTBEAT_SEARCH_MAX_PER_DAY", 0)          # today's searches are spent
    u = make_user(db, name="Sam", preferred_channel="imessage", school="UC Berkeley", **SETTLED)
    spoke, payload, search = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[CHECK-IN] spoke={spoke} :: {payload!r}")
    assert not shared_tools._refused, "the API refused the message"
    assert search.get("available") is False and search.get("used") in (False, None)
    assert isinstance(spoke, bool) and (payload or "").strip(), "a decision came back: a text, or a reason for silence"
    carried = [(m, h) for site, m, h in wire["sent"] if site == "heartbeat.decide"]
    assert carried and all(m and h for m, h in carried), f"the decision did not carry the withdrawal: {carried}"
