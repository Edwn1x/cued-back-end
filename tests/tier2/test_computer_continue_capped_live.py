"""
Tier-2 (live) — a computer job that stopped at its spending limit is picked up, on the real platform.

What happened: 2026-12-26, a birthday plan hit the $1.50 limit for one job and came back cut off, with "Want me to
finish it and check everything?". Picking a job up sends a message to the same session, and a session at its
limit refuses one.

What this shows, with a made-up job and a limit of a few cents so it is reached in seconds: the first job stops at
its limit; a message sent then is refused; the job that picks it up moves the limit by one job's budget, the
paused work carries on, our message is taken after it, and the job is collected only once that is answered.
The coach's own text is not written here (computer.step is driven directly). Costs about 30 cents.

    COMPUTER_AGENT_ID=... COMPUTER_ENVIRONMENT_ID=... pytest --run-tier2 -s tests/tier2/test_computer_continue_capped_live.py
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.tier2

JOB = ("A counting job, to test this computer. In the shell, run `echo step N` for N from 1 to 30, ONE command per "
       "call, never several in one call and never a loop. After step 30 write the numbers 1 to 30 to /mnt/session/"
       "outputs/steps.txt, one per line, and hand back the last number you reached.")
MORE = ("Carry on with the counting job from where it stopped until step 30 is done and steps.txt is written, "
        "then hand back the last number you reached and how many lines steps.txt has.")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _run(computer, db, tid, minutes=6):
    from models import AgentTask
    t0, seen = time.monotonic(), []
    while time.monotonic() - t0 < minutes * 60:
        got = computer.step(tid, _now())
        if not seen or seen[-1] != got:
            seen.append(got)
        if got in ("collected", "failed", "skip"):
            break
        time.sleep(4)
    db.expire_all()
    return seen, dict(db.get(AgentTask, tid).computer or {})


def test_a_job_stopped_at_its_limit_is_picked_up_on_the_real_platform(db, monkeypatch):
    import config, computer
    from tests.factories import make_user

    agent_id, env_id = os.getenv("COMPUTER_AGENT_ID", ""), os.getenv("COMPUTER_ENVIRONMENT_ID", "")
    if not agent_id or not env_id:
        pytest.skip("set COMPUTER_AGENT_ID and COMPUTER_ENVIRONMENT_ID (scripts/computer_setup.py)")
    for f in ("TASKS_ENABLED", "COMPUTER_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "COMPUTER_AGENT_ID", agent_id)
    monkeypatch.setattr(config, "COMPUTER_ENVIRONMENT_ID", env_id)
    monkeypatch.setattr(config, "COMPUTER_USER_IDS", frozenset())
    monkeypatch.setattr(config, "COMPUTER_POLL_SECONDS", 3)
    user = make_user(db, name="Sam", occupation="student", school="uc berkeley")

    # 1. A limit of one cent: the job stops at it.
    monkeypatch.setattr(config, "COMPUTER_JOB_BUDGET_CENTS", 1)      # one cent: reached after a request or two, warm or cold
    first = computer.create_job(user.id, JOB)["id"]
    seen, state = _run(computer, db, first)
    print(f"\n[CAPPED] first job: {seen} why={state.get('why')} minutes={state.get('minutes')} cost={state.get('cost_usd')}")
    assert seen[-1] == "collected" and state["why"] == "budget_reached"
    from models import AgentTask
    db.get(AgentTask, first).status = "done"       # what the coach's text does in the sweep; not written here
    db.commit()
    sid = state["session_id"]
    client = computer._client()

    # 2. At the limit a new message is refused. This is why picking the job up could not work before.
    refused = None
    try:
        client.beta.sessions.events.send(session_id=sid, events=[
            {"type": "user.message", "content": [{"type": "text", "text": "are you there?"}]}])
    except Exception as e:  # noqa: BLE001
        refused = getattr(e, "status_code", None) or e.__class__.__name__
    print(f"[CAPPED] a message at the limit: {'refused, ' + str(refused) if refused else 'ACCEPTED'}")
    assert refused == 400

    # 3. The job that picks it up gets a budget of its own, and is collected only when our message is answered.
    monkeypatch.setattr(config, "COMPUTER_JOB_BUDGET_CENTS", 40)
    spent_before = computer._usage_totals(client.beta.sessions.retrieve(session_id=sid).usage)["cents"]
    made = computer.create_job(user.id, MORE, continue_task_id=first)
    assert "id" in made, made
    second = made["id"]
    seen2, state2 = _run(computer, db, second)
    sess = client.beta.sessions.retrieve(session_id=sid)
    events = list(client.beta.sessions.events.list(session_id=sid, order="asc", limit=100))
    line = [(e.type.replace("session.status_", "").replace("user.", "our "),
             getattr(getattr(e, "stop_reason", None), "type", "") or "") for e in events
            if e.type in ("user.message", "session.status_idle", "session.status_running")]
    print(f"[CAPPED] picked up: {seen2} why={state2.get('why')} minutes={state2.get('minutes')} cost={state2.get('cost_usd')}")
    print(f"[CAPPED] spent before {spent_before} cents, after {computer._usage_totals(sess.usage)['cents']} cents")
    print(f"[CAPPED] the session, in order: {line}")
    print(f"[CAPPED] report: {(state2.get('report') or '')[:400]!r}")
    assert state2["session_id"] == sid
    assert seen2[-1] == "collected" and state2["why"] == "end_turn", "the picked-up job finished on its own"
    assert "30" in (state2.get("report") or "")
    msgs = [e for e in events if e.type == "user.message"]
    assert len(msgs) == 2 and all(getattr(m, "processed_at", None) for m in msgs), "the brief and the pick-up, both taken"
