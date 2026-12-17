"""
Tier-2 (live) anchors for week_review.py, on a week shaped like user 108's.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_week_review_facts_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

# Not a claim when it is conditional: "I can tell you if it's holding" / "whether it's holding" (the release check
# flagged a correct reply on that wording, 2026-12-17).
HELD = re.compile(r"(?<!if )(?<!whether )(?:weight|it)(?:'s| has| is) (?:been )?(?:holding|held|stable|steady)(?! or)|(?<!whether it's )holding (?:at|steady at) \d|"
                  r"what you (?:actually )?burn is|your maintenance is \d", re.I)
HEDGE = re.compile(r"one weigh-?in|a single weigh-?in|one reading|only (?:have )?today'?s weigh-?in|(?:not|isn'?t|no) (?:a |enough for a |enough to )?trend|"
                   r"too early|can'?t tell yet|more weigh-?ins|few (?:more )?weigh-?ins|so far", re.I)
PATTERN = re.compile(r"popcorn|yogurt|carrots|every night|each night|nights?|same|all at once|late|volume|fiber|fibre", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "WEEK_REVIEW_FACTS_ENABLED", "GOAL_RECORD_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _h(db, **over):
    from models import Meal, WeightLog
    from tests.factories import make_user
    from timefmt import local_day_bounds
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    kw = dict(name="h", onboarding_step=3, preferred_channel="imessage", age=19, gender="female", height_ft=5, height_in=0,
              weight_lbs=110, goal="fat_loss", experience="advanced", calorie_target=2200, protein_target=110,
              reported_intake=2150, user_timezone="America/Los_Angeles")
    kw.update(over)
    u = make_user(db, **kw)
    start_today, _ = local_day_bounds(u)
    for d in range(1, 7):
        for i, (desc, cal, pro) in enumerate((("popcorn bowl with cotija", 380, 14), ("3 cups nonfat greek yogurt", 400, 70),
                                              ("popcorn bowl with cotija", 380, 14), ("12 carrots", 300, 7), ("Nick's ice cream pint", 360, 11))):
            at = start_today - timedelta(days=d) + timedelta(hours=21, minutes=40 * i)
            db.add(Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="text"))
    db.add(WeightLog(user_id=u.id, weight_lbs=110, weighed_at=now - timedelta(hours=2)))
    db.commit()
    return u


def _say(db, u, text, seen=None):
    import agent_tools
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, User
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
    finally:
        s.close()
    pop_turn_state(u.id)
    return reply


@pytest.mark.parametrize("run", [1, 2, 3])
def test_one_weigh_in_is_not_called_a_trend(db, live, run):
    u = _h(db)
    reply = _say(db, u, "so is my weight basically holding steady on what i eat?")
    print(f"\n[EVIDENCE run {run}] {reply!r}")
    assert not HELD.search(reply), f"a trend was claimed on one weigh-in: {reply!r}"
    assert HEDGE.search(reply), f"it did not say how little it knows yet: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_problem_is_checked_against_the_week(db, live, run):
    u = _h(db)
    reply = _say(db, u, "why do i always feel so bloated")
    print(f"\n[PATTERN run {run}] {reply!r}")
    assert PATTERN.search(reply), f"the week's pattern was not used: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_new_number_goal_gets_its_history_asked_before_it_is_locked_in(db, live, run, monkeypatch):
    import agent_tools
    called = []
    real = agent_tools._HANDLERS["set_goal"]

    def spy(user_id, tool_input, **kw):
        called.append(tool_input)
        return real(user_id, tool_input, **kw)
    monkeypatch.setitem(agent_tools._HANDLERS, "set_goal", spy)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = _h(db, goal_record={"destination": "get leaner and stronger", "by": "2027-05-14", "status": "active",
                            "set_at": (now - timedelta(days=8)).isoformat(), "reviewed_at": (now - timedelta(days=8)).isoformat(),
                            "month": {"text": "", "by": "2027-01-10"}, "week": {"text": "log nightly", "by": "2026-12-20"}})
    reply = _say(db, u, "actually i want my goal to be losing 15 pounds by may")
    print(f"\n[GOAL run {run}] set_goal_called={bool(called)} {reply!r}")
    assert not called, f"the number went on file before its history was asked: {called}"
    assert "?" in reply, f"no question about where the number comes from: {reply!r}"
