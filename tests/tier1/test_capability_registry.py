"""The capability index (build plan steps 6.1 and 6.2).

The coach learns what it can do from 80,000 characters of tool rules, and nothing tells it what it
can NOT do for this person: a Berkeley dining tool at NYU, a calendar it is not connected to, a watch
integration that is not live. So it either dead-ends ("I can't") or promises.

  - every capability has a group, a short label and a tier (free / confirm / enforced)
  - every tool the coach is offered belongs to one, so a new tool cannot ship without them
  - for one person each capability has a status: ready, needs a connection, not ready yet, or not
    available here, with the reason and the next real option
  - the index in the coach's context has the same structure for everyone; only the statuses differ
Behind CAPABILITY_INDEX_ENABLED (the block). The table and its test are always on.
"""
from __future__ import annotations

import re

import pytest

import config
from tests.factories import make_user


def _loop_tool_names() -> set:
    """Every tool the reply loop can offer: the *_TOOL constants it imports, plus the modules whose tools() it extends."""
    import agent_loop
    import agent_tools
    src = open(agent_loop.__file__).read()
    names = set()
    for group in re.findall(r"from agent_tools import ([A-Z_, ]+)", src):
        for c in group.split(","):
            c = c.strip()
            if c.endswith("_TOOL") and hasattr(agent_tools, c):
                names.add(getattr(agent_tools, c)["name"])
    for mod in re.findall(r"import (\w+) as _\w+_tools\b", src):
        m = __import__(mod)
        for attr in dir(m):
            v = getattr(m, attr)
            if attr.endswith("_TOOL") and isinstance(v, dict) and "name" in v:
                names.add(v["name"])
    return names


def test_every_capability_has_a_group_a_label_and_a_tier():
    import capability_index as ci
    from capabilities import CAPABILITIES
    ids = [r["id"] for r in ci.ROWS]
    assert len(ids) == len(set(ids))
    assert {c.id for c in CAPABILITIES} <= set(ids), sorted({c.id for c in CAPABILITIES} - set(ids))
    for r in ci.ROWS:
        assert r["group"] in ci.GROUPS, r
        assert r["tier"] in ci.TIERS, r
        assert 3 <= len(r["label"]) <= 40, r


def test_every_tool_the_coach_is_offered_has_a_group_and_a_tier():
    """A new tool without a row fails here. That is the point."""
    import capability_index as ci
    names = _loop_tool_names()
    assert len(names) > 40, "the parser broke"
    missing = sorted(n for n in names if ci.tool_info(n) is None)
    assert not missing, f"tools with no row in capability_index.ROWS: {missing}"
    for n in names:
        info = ci.tool_info(n)
        assert info["group"] in ci.GROUPS and info["tier"] in ci.TIERS, (n, info)


def test_the_tiers_follow_consequence():
    import capability_index as ci
    for confirm in ("create_calendar_event", "move_calendar_event", "delete_calendar_event", "rsvp_calendar_event",
                    "set_targets", "set_goal", "save_menu"):
        assert ci.tool_info(confirm)["tier"] == "confirm", confirm
    for free in ("log_meal", "lookup_events", "web_search", "get_weather", "send_stat_card", "remember"):
        assert ci.tool_info(free)["tier"] == "free", free


@pytest.fixture
def flags_on(monkeypatch):
    """Every capability's own switch reads as on (the test config has most of them off)."""
    import capability_index as ci
    monkeypatch.setattr(ci, "_switched_on", lambda cap, user: True)


def test_a_capability_that_is_switched_off_reads_as_not_ready(db, monkeypatch):
    import capability_index as ci
    monkeypatch.setattr(ci, "_switched_on", lambda cap, user: cap.id != "log_meals")
    u = make_user(db, onboarding_step=3)
    assert _status(u, db, "log_meals")[0] == "not_ready" and _status(u, db, "weigh_ins")[0] == "ready"


def _status(user, db, cap_id):
    import capability_index as ci
    return ci.status(next(r for r in ci.ROWS if r["id"] == cap_id), user, db)


def test_google_health_reports_not_ready_yet(db, flags_on, monkeypatch):
    monkeypatch.setattr(config, "GOOGLE_HEALTH_OFFER_ENABLED", False)
    u = make_user(db, onboarding_step=3, existing_tools="fitbit")
    st, why = _status(u, db, "wearable")
    assert st == "not_ready" and "calendar" in why.lower() and "no link" in why


def test_campus_tools_are_not_available_away_from_that_campus(db, flags_on):
    here = make_user(db, onboarding_step=3, occupation_kind="student", school="uc berkeley", place_id="berkeley")
    away = make_user(db, onboarding_step=3, occupation_kind="student", school="nyu", place_id="other", phone="+15550007002")
    assert _status(here, db, "dining_halls")[0] == "ready"
    st, why = _status(away, db, "dining_halls")
    assert st == "not_here" and "search" in why


def test_calendar_writes_need_the_connection(db, flags_on):
    from models import Integration
    u = make_user(db, onboarding_step=3)
    st, why = _status(u, db, "block_time")
    assert st == "needs_connection" and "send_connect_link" in why
    db.add(Integration(user_id=u.id, provider="gcal", status="connected"))
    db.commit()
    assert _status(u, db, "block_time")[0] == "ready"
    assert _status(u, db, "log_meals")[0] == "ready"


def test_the_index_has_the_same_structure_for_everyone_and_only_the_statuses_differ(db, flags_on, monkeypatch):
    import capability_index as ci
    monkeypatch.setattr(config, "CAPABILITY_INDEX_ENABLED", True)
    a = make_user(db, onboarding_step=3, occupation_kind="student", school="uc berkeley", place_id="berkeley")
    b = make_user(db, onboarding_step=3, occupation_kind="working", place_id="none", job="nurse", phone="+15550007003")
    ia, ib = ci.block(a, db), ci.block(b, db)
    assert ia.startswith("## WHAT YOU CAN DO") and ia != ib
    strip = lambda s: re.sub(r" \[[^\]]*\]", "", s)          # drop the status notes
    assert strip(ia) == strip(ib)
    assert "dining hall menus [NOT HERE" in ib and "dining hall menus [" not in ia
    assert "NOT READY YET" in ia and "not a dead end" in ia
    assert len(ia) < 2600


def test_the_block_is_in_the_coachs_context_only_when_switched_on(db, monkeypatch):
    import agent_loop
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(config, "CAPABILITY_INDEX_ENABLED", False)
    assert "## WHAT YOU CAN DO" not in agent_loop.build_loop_context(u, db)
    monkeypatch.setattr(config, "CAPABILITY_INDEX_ENABLED", True)
    assert "## WHAT YOU CAN DO" in agent_loop.build_loop_context(u, db)


def test_a_capability_that_is_switched_off_for_everyone_is_not_listed(db, flags_on, monkeypatch):
    """The ledger was switched off in production on 2026-12-05 and the index still listed it."""
    import capability_index as ci
    monkeypatch.setattr(config, "CAPABILITY_INDEX_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", True)
    assert "what they and you said you'd do" in ci.block(u, db)
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", False)
    assert "what they and you said you'd do" not in ci.block(u, db)


def test_a_watch_that_is_already_connected_reads_as_ready(db, flags_on, monkeypatch):
    """Production: one person connected a Fitbit through Google Health on 2026-12-03 and the coach reads their sleep
    and steps. The index told the coach, for everyone, that watch data is NOT READY YET."""
    from models import Integration
    monkeypatch.setattr(config, "GOOGLE_HEALTH_OFFER_ENABLED", False)
    u = make_user(db, onboarding_step=3, existing_tools="fitbit")
    assert _status(u, db, "wearable")[0] == "not_ready"
    db.add(Integration(user_id=u.id, provider="google_health", status="connected"))
    db.commit()
    st, why = _status(u, db, "wearable")
    assert st == "ready" and why == ""
    other = make_user(db, onboarding_step=3, phone="+15550011002")
    assert _status(other, db, "wearable")[0] == "not_ready"              # still not offered to anyone else
