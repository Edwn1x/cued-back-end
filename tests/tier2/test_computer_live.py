"""
Tier-2 (live) — one computer job end to end: the real worker on Anthropic's Managed Agents, a real
browser on a real public site, the real coach writing the text.

A person asks which study rooms are open tomorrow afternoon. The job goes through the same sweep
production runs (agent_tasks.fire_computer): start a capped session, look in on it, save the report and
the screenshot, have the coach write the one text. Costs about $0.50 and takes 3-6 minutes.

Needs the worker and its sandbox template to exist (scripts/computer_setup.py prints the ids):
    COMPUTER_AGENT_ID=... COMPUTER_ENVIRONMENT_ID=... pytest --run-tier2 -s tests/tier2/test_computer_live.py
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.tier2

JOB = ("Open https://berkeley.libcal.com/ in the browser and find which group study rooms in Main (Gardner) "
       "Stacks have an open one-hour slot tomorrow between noon and 6pm. Hand back the room names with their "
       "open hours, the booking page link, and a screenshot of the availability grid saved as rooms.png. "
       "Do not book anything.")


def test_study_room_job_runs_on_the_real_computer_and_the_coach_texts_the_result(db, monkeypatch, sms_capture):
    import config, computer
    from tests.factories import make_user
    from agent_tasks import fire_computer
    from models import AgentTask, ComputerFile, TokenUsage

    agent_id, env_id = os.getenv("COMPUTER_AGENT_ID", ""), os.getenv("COMPUTER_ENVIRONMENT_ID", "")
    if not agent_id or not env_id:
        pytest.skip("set COMPUTER_AGENT_ID and COMPUTER_ENVIRONMENT_ID (scripts/computer_setup.py)")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "TASKS_ENABLED", "COMPUTER_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "COMPUTER_AGENT_ID", agent_id)
    monkeypatch.setattr(config, "COMPUTER_ENVIRONMENT_ID", env_id)
    monkeypatch.setattr(config, "COMPUTER_USER_IDS", frozenset())
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "HANDOFFS_BASE_URL", "https://cued.test")
    import agent_tasks
    monkeypatch.setattr(agent_tasks, "_in_quiet_hours", lambda user, now: False)

    user = make_user(db, name="Sam", occupation="student", school="uc berkeley")
    r = computer.create_job(user.id, JOB)
    assert "id" in r, r
    tid = r["id"]

    t0 = time.monotonic()
    row = None
    while time.monotonic() - t0 < 14 * 60:
        fire_computer(datetime.now(timezone.utc).replace(tzinfo=None))
        db.expire_all()
        row = db.get(AgentTask, tid)
        if row.status in ("done", "failed", "cancelled"):
            break
        time.sleep(config.COMPUTER_SWEEP_SECONDS)
    state = row.computer or {}
    print(f"\n--- status={row.status} minutes={state.get('minutes')} why={state.get('why')} cost=${state.get('cost_usd')}")
    print("--- worker report:\n" + (state.get("report") or ""))
    print("--- files:", state.get("files"))
    bubbles = [b for _, b in sms_capture]
    print("--- text sent (one line per bubble):\n" + ("\n".join(f"  | {b}" for b in bubbles) or "(none)"))

    assert row.status == "done", state
    assert state.get("why") == "end_turn" and (state.get("report") or "").strip()
    body = "\n".join(bubbles)
    assert any(room in body for room in ("B4", "B5", "B6", "B7", "C1", "C2", "C4", "C6", "C7", "D")) or "no " in body.lower(), \
        "the answer itself (which rooms, or that none are open) must be in the text"
    assert "RESULT:" not in body and "LEFT FOR THEM" not in body, "the worker's notes must not be forwarded"
    assert "libcal" in body.lower(), "the booking link is what is left for them to do"
    low = body.lower()
    assert not any(claim in low for claim in ("i booked", "booked it for", "booked u ", "booked you", "i reserved", "reserved it for")), \
        "it cannot book: the text must never say it did"
    files = db.query(ComputerFile).filter(ComputerFile.task_id == tid).all()
    assert any(f.filename.endswith(".png") and f.size > 10_000 for f in files), [f.filename for f in files]
    assert any(f"https://cued.test/f/{f.token}" in body for f in files), "the screenshot link reaches them"
    cost = db.query(TokenUsage).filter(TokenUsage.site == "computer.session").one()
    assert 0 < cost.cost_usd <= config.COMPUTER_JOB_BUDGET_CENTS / 100 + 0.25


# ─── the reply turn: does the coach reach for it, and only when it should ────

def _reply_flags(monkeypatch):
    import config
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "TASKS_ENABLED", "COMPUTER_ENABLED", "FETCH_PAGE_TOOL_ENABLED",
              "WEB_SEARCH_TOOL_ENABLED", "WEATHER_ENABLED", "REMINDERS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "COMPUTER_AGENT_ID", "agent_not_called_in_this_test")
    monkeypatch.setattr(config, "COMPUTER_ENVIRONMENT_ID", "env_not_called_in_this_test")
    monkeypatch.setattr(config, "COMPUTER_USER_IDS", frozenset())
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])


def _computer_jobs(db, user):
    from models import AgentTask
    db.expire_all()
    return db.query(AgentTask).filter(AgentTask.user_id == user.id, AgentTask.kind == "computer").all()


def test_a_job_with_a_file_at_the_end_goes_to_the_computer_with_a_real_brief(db, monkeypatch, sms_capture):
    from tests.factories import make_user
    from agent_loop import run_agent_loop
    _reply_flags(monkeypatch)
    user = make_user(db, name="Sam", occupation="student", school="uc berkeley", user_timezone="America/Los_Angeles")
    # a date that is always ahead: with "dec 19" written in, the coach rightly asked which date once it had passed
    day = datetime.now(timezone.utc) + timedelta(days=12)
    when = f"{day.strftime('%b').lower()} {day.day}"
    reply = run_agent_loop(user, f"can u find me 3 nonstop flights from oakland to san diego on {when}, under $200, "
                                 "and put them in a spreadsheet i can send my mom", "freeform")
    jobs = _computer_jobs(db, user)
    print(f"\n[COMPUTER] reply: {reply}")
    print(f"[COMPUTER] briefs: {[j.computer.get('brief') for j in jobs]}")
    assert len(jobs) == 1, "a multi-site job with a file at the end is what the computer is for"
    brief = jobs[0].computer["brief"].lower()
    assert "oakland" in brief and "san diego" in brief and (str(day.day) in brief) and "200" in brief
    assert any(w in brief for w in ("spreadsheet", "csv", "xlsx", "sheet"))
    low = reply.lower()
    import re
    prices = set(re.findall(r"\$\s?\d+", low)) - {"$200", "$ 200"}       # echoing their own budget is fine
    assert not prices and "southwest" not in low and "alaska" not in low and "united" not in low, \
        "guessed a result before the job ran"
    assert "password" not in low and "log in" not in low and "login" not in low


def test_a_quick_fact_does_not_go_to_the_computer(db, monkeypatch, sms_capture):
    from tests.factories import make_user
    from agent_loop import run_agent_loop
    _reply_flags(monkeypatch)
    user = make_user(db, name="Sam", occupation="student", school="uc berkeley", user_timezone="America/Los_Angeles")
    reply = run_agent_loop(user, "whats the weather like rn", "freeform")
    print(f"\n[COMPUTER] reply: {reply}")
    assert not _computer_jobs(db, user), "a quick fact is answered in the turn, not sent to the computer"


# ─── the jobs that serve the coaching (COMPUTER_FOR_COACHING_ENABLED) ────────
# Founder, 2026-12-24, on pointing the computer first at the jobs that make the coaching right: "yeah i like these".
# Live that day, the same texts with the switch off and on: off, "find me a gym near me i can lift at and what a day
# pass costs" was answered from one quick search (one gym, under a name it no longer uses); on, the computer went to
# five gyms' own sites and came back with each day pass, the 5-pack, the hours passes work, and what two weeks cost.

def test_a_gym_near_home_over_break_goes_to_the_computer_and_no_price_is_guessed(db, monkeypatch, sms_capture):
    import config
    import re
    from tests.factories import make_user
    from agent_loop import run_agent_loop
    _reply_flags(monkeypatch)
    monkeypatch.setattr(config, "COMPUTER_FOR_COACHING_ENABLED", True)
    user = make_user(db, name="Sam", occupation="student", school="uc berkeley", user_timezone="America/Los_Angeles")
    reply = run_agent_loop(user, "im home in sacramento (midtown) for break til jan 10. find me a gym near me i can "
                                 "lift at and what a day pass costs", "freeform")
    jobs = _computer_jobs(db, user)
    print(f"\n[COMPUTER] reply: {reply}")
    print(f"[COMPUTER] briefs: {[j.computer.get('brief') for j in jobs]}")
    assert len(jobs) == 1, "comparing a few gyms' own price pages is the computer's job"
    brief = jobs[0].computer["brief"].lower()
    assert "sacramento" in brief and re.search(r"day[- ]pass", brief) and ("jan" in brief or "1/10" in brief)
    assert str(user.weight_lbs or "no weight") not in brief and "fat loss" not in brief, "only what the job needs goes in the brief"
    assert not re.findall(r"\$\s?\d+", reply), "a price before the job ran is a guess"


def test_a_meal_they_just_logged_and_a_trip_they_mention_do_not_start_a_job(db, monkeypatch, sms_capture):
    """The coaching jobs are for when they ask, or the answer needs the legwork: a job takes minutes and costs
    about fifty cents, so an ordinary log or a passing mention must not start one."""
    import config
    from tests.factories import make_user
    from agent_loop import run_agent_loop
    _reply_flags(monkeypatch)
    monkeypatch.setattr(config, "COMPUTER_FOR_COACHING_ENABLED", True)
    for text in ("had chipotle for lunch. bowl w double chicken, no rice, black beans, fajita veggies, corn salsa, cheese",
                 "heading home to sacramento tmrw for break til jan 10, prob wont be able to lift much while im there"):
        user = make_user(db, name="Sam", occupation="student", school="uc berkeley", user_timezone="America/Los_Angeles")
        reply = run_agent_loop(user, text, "freeform")
        print(f"\n[COMPUTER] {text!r}\n[COMPUTER] reply: {reply}")
        assert not _computer_jobs(db, user), f"started a job nobody asked for: {text!r}"
