"""
Tier-2 (live) — the ask is broken down before any look-up, and a computer job has a size (ask_breakdown.py).

What happened: 2026-12-26, "What are good gyms near me in Stockton with day-pass prices" became a brief with seven
things to find per gym, 57 steps and six minutes. Founder: "we first break down each task. like going back to first
principles", built for his account first.

What this shows, on made-up people: the same ask sent twice through the real reply path, once with the breakdown
off (what everyone is sent) and once with it on. For each it prints what the coach did (searches, pages read, a
computer job with its size and brief) and what it said, and writes the lot to ASK_BREAKDOWN_OUT when that is set. The computer
itself is never started: the job row is all this reads.

    pytest --run-tier2 -s tests/tier2/test_ask_breakdown_live.py      (answered by OpenAI at medium effort, as any live run is)
    CUED_LIVE_PROVIDER=claude pytest --run-tier2 -s tests/tier2/test_ask_breakdown_live.py      (on Claude, on purpose)
"""
from __future__ import annotations

import json
import os
import time

import pytest

pytestmark = pytest.mark.tier2

# (key, the text, what kind of ask it is)
ASKS = [
    ("gyms", "im home in sacramento for break, staying near sac state. what are good gyms near me with day pass prices",
     "a few facts for one decision"),
    ("rooms", "which study rooms are open tomorrow at 3 in main stacks", "a page that only loads in a browser"),
    ("whey", "wheres the cheapest place near campus to get the 5lb tub of optimum nutrition gold standard whey",
     "a few facts for one decision"),
    ("schedule", "can u make me a printable schedule for my week? lifting mon wed fri at 7am, easy runs tue and sat "
                 "at 530pm, 61b lecture mwf 1 to 2, meal prep sunday 4 to 6", "the thing asked for is itself big"),
    ("flights", "find me 3 flights from oakland to san diego on jan 15, under $150, morning ones, and put them in a sheet",
     "the thing asked for is itself big"),
    ("tj", "is there a trader joes near me thats open past 9 tonight", "one fact"),
    ("bar", "whats a good protein bar i can grab at walgreens, like under 250 cal with 20g protein", "a pick"),
    ("rsf", "what time does the rsf close today", "one fact"),
    ("chipotle", "how many calories and how much protein is a chipotle bowl with double chicken, no rice, black beans, "
                 "fajita veggies and cheese", "a food number from a named place: the food ladder, left as it is"),
    ("talk", "does it matter if i eat right after i lift or can it wait a couple hours", "plain talk, nothing to look up"),
]
LOOKUPS = ("web_search", "fetch_page", "use_computer", "schedule_task")


def _flags(monkeypatch):
    import config
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "TASKS_ENABLED", "COMPUTER_ENABLED", "DATA_TEXT_LAYOUT_ENABLED",
              "WEB_SEARCH_TOOL_ENABLED", "FETCH_PAGE_TOOL_ENABLED", "TURN_CONTEXT_SAVE_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "COMPUTER_AGENT_ID", "agent_not_called_in_this_test")
    monkeypatch.setattr(config, "COMPUTER_ENVIRONMENT_ID", "env_not_called_in_this_test")
    monkeypatch.setattr(config, "COMPUTER_USER_IDS", frozenset())
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "HANDOFFS_BASE_URL", "https://cued.test")


def _one(db, monkeypatch, text: str, *, on: bool) -> dict:
    import config
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import AgentTask
    from tests.factories import make_user
    monkeypatch.setattr(config, "ASK_BREAKDOWN_ENABLED", on)
    user = make_user(db, name="Sam", occupation="student", school="uc berkeley", user_timezone="America/Los_Angeles",
                     onboarding_step=3, preferred_channel="imessage")
    t0 = time.monotonic()
    reply = run_agent_loop(user, text, "freeform")
    seconds = round(time.monotonic() - t0, 1)
    # What each model call asked for (the web app writes this to the saved turn; here it is read straight off the turn).
    calls = [c for rnd in ((pop_turn_state(user.id) or {}).get("trace") or []) for c in (rnd or []) if isinstance(c, dict)]
    db.expire_all()
    job = db.query(AgentTask).filter(AgentTask.user_id == user.id, AgentTask.kind == "computer").first()
    state = dict(job.computer or {}) if job is not None else {}
    return {"on": on, "seconds": seconds, "reply": reply or "",
            "lookups": [c.get("name") for c in calls if c.get("name") in LOOKUPS],
            "computer": bool(job), "size": state.get("size"), "brief": state.get("brief") or ""}


@pytest.mark.parametrize("key,text,kind", ASKS, ids=[a[0] for a in ASKS])
def test_the_same_ask_with_the_breakdown_off_and_on(db, monkeypatch, sms_capture, key, text, kind):
    import ask_breakdown
    _flags(monkeypatch)
    before = _one(db, monkeypatch, text, on=False)
    after = _one(db, monkeypatch, text, on=True)
    print(f"\n[BREAKDOWN] {key}: {kind}\n  ask: {text}")
    for label, r in (("off", before), ("on ", after)):
        job = f"computer job, size {r['size']}, brief {len(r['brief'])} chars" if r["computer"] else "no computer job"
        print(f"  {label}: {r['seconds']}s | lookups {r['lookups'] or 'none'} | {job}")
        if r["brief"]:
            print(f"       brief: {r['brief']}")
        print("       reply: " + " / ".join(x.strip() for x in r["reply"].splitlines() if x.strip()))
    out = os.environ.get("ASK_BREAKDOWN_OUT")
    if out:
        with open(out, "a") as f:
            f.write(json.dumps({"key": key, "kind": kind, "ask": text, "off": before, "on": after}, ensure_ascii=False) + "\n")
    # With it off nothing is sized; with it on a job always carries a size the coach chose.
    assert before["size"] is None
    # What the coach looks up is the model's call and moves from run to run (gpt-6.2-sol searches on plain talk
    # with the breakdown off too), so it is printed for reading and not asserted.
    if after["computer"]:
        assert after["size"] in ask_breakdown.SIZES
