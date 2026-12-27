"""
The coach's own computer (computer.py + the "computer" kind in agent_tasks.py).

What's there now: the coach can search and read one page. Anything that needs clicking through a
site, running numbers, or handing back a file ends in "i can't do that from here".

What it becomes: `use_computer(job)` makes an AgentTask row of kind "computer". The 60s sweep starts
a worker session on Anthropic's Managed Agents (a sandbox machine with a browser), looks in on it
every COMPUTER_POLL_SECONDS, and when the worker stops saves its report and files. Then the COACH
writes the one text (the worker's words never reach the person) and code sends it through the same
gates as any other task.

Pinned here (tier 1; the worker and the model are faked): who gets the tool, the caps, what is and
is not sent into the sandbox, start / working / collected / sent, the time limit, a paused call is
answered no, files are stored and served safely, the link always reaches them, the honest line when
it breaks, quiet hours and a live turn hold the text, picking a finished job back up, the context
block, the worker's rules, and the capability entry.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

import config
from tests.factories import make_user
from tests._fake_anthropic import ToolUse

JOB = "open berkeley.libcal.com and list which study rooms are open tomorrow at 3pm. hand back the list."


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class FakeWorker:
    """Stands in for the Managed Agents client: one session whose state the test sets."""

    def __init__(self):
        self.created = []          # sessions.create kwargs
        self.sent = []             # (session_id, events)
        self.status = "running"
        self.events = []           # newest first, as the API returns with order="desc"
        self.files = []            # NS(id, filename, size_bytes, data)
        self.usage = NS(input_tokens=40, output_tokens=10000, cache_read_input_tokens=300000,
                        cache_creation=NS(ephemeral_5m_input_tokens=38000, ephemeral_1h_input_tokens=0),
                        list_cost={"amount": "46", "currency": "USD"})
        self.fail_create = False
        w = self
        self.beta = NS(
            sessions=NS(
                create=self._create,
                retrieve=lambda session_id: NS(id=session_id, status=w.status, usage=w.usage),
                events=NS(send=self._send, list=self._list),
            ),
            files=NS(
                list=lambda scope_id, betas: NS(data=list(w.files)),
                download=lambda file_id: NS(read=lambda: next(f.data for f in w.files if f.id == file_id)),
            ),
        )

    def _create(self, **kw):
        if self.fail_create:
            raise RuntimeError("api down")
        self.created.append(kw)
        return NS(id=f"sesn_{len(self.created)}")

    def _send(self, session_id, events):
        self.sent.append((session_id, events))

    def _list(self, session_id, order="desc", limit=100, types=None):
        evs = [e for e in self.events if not types or e.type in types]
        return NS(data=evs)

    # what a finished run looks like in the event log
    def finish(self, report="RESULT: rooms B4 and C1 are open 3-4pm.\nFILES: rooms.png\nLEFT FOR THEM: book at https://berkeley.libcal.com/reserve/gardner\nPROBLEMS: none",
               why="end_turn"):
        self.status = "idle"
        self.events = [
            NS(type="session.status_idle", stop_reason=NS(type=why, event_ids=[])),
            NS(type="agent.message", content=[NS(type="text", text=report)]),
            NS(type="agent.tool_use", name="bash"),
            NS(type="user.message", content=[NS(type="text", text="JOB")]),
        ]


@pytest.fixture
def worker(monkeypatch):
    import computer
    w = FakeWorker()
    monkeypatch.setattr(computer, "_client", lambda: w)
    monkeypatch.setattr(config, "TASKS_ENABLED", True)
    monkeypatch.setattr(config, "COMPUTER_ENABLED", True)
    monkeypatch.setattr(config, "COMPUTER_AGENT_ID", "agent_x")
    monkeypatch.setattr(config, "COMPUTER_ENVIRONMENT_ID", "env_x")
    monkeypatch.setattr(config, "COMPUTER_USER_IDS", frozenset())
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "HANDOFFS_BASE_URL", "https://cued.test")
    import agent_tasks
    monkeypatch.setattr(agent_tasks, "_in_quiet_hours", lambda user, now: False)
    return w


def _task(db, task_id):
    from models import AgentTask
    db.expire_all()
    return db.get(AgentTask, task_id)


def _job(user, job=JOB, **kw):
    import computer
    r = computer.create_job(user.id, job, **kw)
    assert "id" in r, r
    return r["id"]


def _sweep(db, tid, minutes=0):
    """One sweep of the computer's own clock, moved forward so the row is due."""
    from agent_tasks import fire_computer
    return fire_computer(_utcnow() + timedelta(minutes=minutes, seconds=1))


def _report(msg):
    return ToolUse("report", {"message": msg}, id="toolu_report")


# ─── who gets it, and the caps ───────────────────────────────────────────────

def test_off_by_default_and_needs_both_ids(db, monkeypatch):
    import computer
    user = make_user(db, name="Sam")
    assert 'os.getenv("COMPUTER_ENABLED", "false")' in open(config.__file__).read()
    monkeypatch.setattr(config, "TASKS_ENABLED", True)
    monkeypatch.setattr(config, "COMPUTER_ENABLED", True)
    monkeypatch.setattr(config, "COMPUTER_AGENT_ID", "")
    monkeypatch.setattr(config, "COMPUTER_ENVIRONMENT_ID", "env_x")
    assert not computer.enabled_for(user)
    monkeypatch.setattr(config, "COMPUTER_AGENT_ID", "agent_x")
    assert computer.enabled_for(user)
    monkeypatch.setattr(config, "TASKS_ENABLED", False)
    assert not computer.enabled_for(user), "it rides the tasks sweep"


def test_allowlist_limits_who_gets_it(db, worker, monkeypatch):
    import computer
    a, b = make_user(db, name="Sam"), make_user(db, name="Kim")
    monkeypatch.setattr(config, "COMPUTER_USER_IDS", frozenset({a.id}))
    assert computer.enabled_for(a) and not computer.enabled_for(b)
    assert "error" in computer.create_job(b.id, JOB)


def test_tool_makes_a_job_and_tells_the_coach_not_to_guess(db, worker):
    from agent_tools import dispatch_tool
    user = make_user(db, name="Sam")
    out = dispatch_tool("use_computer", {"job": JOB}, user.id)
    assert out.startswith("ok:") and "do not guess" in out
    tid = int(out.split("id=")[1].split(")")[0])
    row = _task(db, tid)
    assert row.kind == "computer" and row.status == "pending" and row.computer["phase"] == "queued"
    assert row.computer["brief"] == JOB


def test_tool_refuses_when_off(db, worker, monkeypatch):
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "COMPUTER_ENABLED", False)
    user = make_user(db, name="Sam")
    assert dispatch_tool("use_computer", {"job": JOB}, user.id).startswith("error:")


@pytest.mark.parametrize("job", ["", "book it", "x" * 5000])
def test_brief_must_be_a_real_brief(db, worker, job):
    import computer
    user = make_user(db, name="Sam")
    assert "error" in computer.create_job(user.id, job)


def test_one_job_at_a_time_and_a_daily_limit(db, worker, monkeypatch):
    import computer
    user = make_user(db, name="Sam")
    tid = _job(user)
    assert "already on a job" in computer.create_job(user.id, JOB)["error"]
    row = _task(db, tid)
    row.status = "done"
    db.commit()
    monkeypatch.setattr(config, "COMPUTER_MAX_JOBS_PER_DAY", 1)
    assert "limit" in computer.create_job(user.id, JOB)["error"]


# ─── the run: start, working, collected, sent ────────────────────────────────

def test_sweep_starts_a_capped_session_and_sends_only_the_brief(db, worker, anthropic_stub, sms_capture):
    user = make_user(db, name="Samantha", phone="+15550109999", weight_lbs=141, injuries="torn acl")
    tid = _job(user)
    assert _sweep(db, tid) == 0
    kw = worker.created[0]
    assert kw["agent"] == "agent_x" and kw["environment_id"] == "env_x"
    assert kw["extra_body"]["budget"]["max_list_cost"] == {"amount": str(config.COMPUTER_JOB_BUDGET_CENTS), "currency": "USD"}
    sid, events = worker.sent[0]
    text = events[0]["content"][0]["text"]
    assert events[0]["type"] == "user.message" and JOB in text and "NOW:" in text
    # nothing about them goes into the sandbox beyond what the coach wrote in the brief
    for private in ("Samantha", "9999", "141", "acl"):
        assert private not in text
    row = _task(db, tid)
    assert row.status == "pending" and row.computer["phase"] == "working" and row.computer["session_id"] == sid
    assert not sms_capture and not anthropic_stub.calls


def test_a_job_is_started_and_collected_within_seconds_on_its_own_clock(db, worker, anthropic_stub, sms_capture):
    """The first real job (2026-12-26) waited 39 seconds to be started and 29 more to be noticed once the worker
    had finished: 68 seconds of a six-minute answer spent waiting on a sweep that ran once a minute."""
    import agent_tasks
    import scheduler
    user = make_user(db, name="Sam")
    tid = _job(user)
    now = _utcnow()
    # the minute sweep leaves it alone (a job has one stepper), and the computer's own sweep starts it at once
    assert agent_tasks.fire_due(now + timedelta(minutes=5)) == 0
    assert _task(db, tid).computer["phase"] == "queued" and not worker.created
    assert agent_tasks.fire_computer(now + timedelta(seconds=1)) == 0
    assert _task(db, tid).computer["phase"] == "working" and len(worker.created) == 1
    # not looked at again before its few seconds are up; then the finished job is collected and the text goes
    worker.finish()
    anthropic_stub.push(_report("b4 and c1 in main stacks are open 3-4 tomorrow."))
    assert agent_tasks.fire_computer(now + timedelta(seconds=2)) == 0 and not sms_capture
    assert config.COMPUTER_POLL_SECONDS <= 5 and config.COMPUTER_SWEEP_SECONDS <= 5
    assert agent_tasks.fire_computer(now + timedelta(seconds=2 + config.COMPUTER_POLL_SECONDS)) == 1
    assert _task(db, tid).status == "done" and sms_capture
    src = open(scheduler.__file__).read()
    assert 'id="computer_fire"' in src and "config.COMPUTER_SWEEP_SECONDS" in src


def test_the_fast_sweep_does_not_fill_the_log_and_a_failed_run_still_shows():
    import logging
    import scheduler
    registered = [x for x in logging.getLogger("apscheduler.executors.default").filters
                  if isinstance(x, scheduler._QuietFastSweep)]
    assert len(registered) == 1
    f = registered[0]

    def rec(level, msg):
        return logging.LogRecord("apscheduler.executors.default", level, __file__, 1, msg, None, None)
    assert not f.filter(rec(logging.INFO, 'Running job "fire_computer (trigger: interval[0:00:05], next run at: ...)"'))
    assert not f.filter(rec(logging.INFO, 'Job "fire_computer (trigger: interval[0:00:05], ...)" executed successfully'))
    assert f.filter(rec(logging.ERROR, 'Job "fire_computer (trigger: interval[0:00:05], ...)" raised an exception'))
    assert f.filter(rec(logging.INFO, 'Running job "fire_due (trigger: interval[0:01:00], next run at: ...)"'))


def test_the_computers_sweep_runs_only_the_computers_jobs(db, worker, anthropic_stub, sms_capture):
    """Each sweep has its own half of the due tasks: a lookup is never run on the fast clock."""
    import agent_tasks
    user = make_user(db, name="Sam")
    r = agent_tasks.create_task(user.id, "find out when the pool reopens", delay_minutes=1)
    assert "id" in r, r
    assert agent_tasks.fire_computer(_utcnow() + timedelta(minutes=5)) == 0
    assert _task(db, r["id"]).status == "pending" and not anthropic_stub.calls and not sms_capture


def test_still_working_means_look_again_soon_and_say_nothing(db, worker, anthropic_stub, sms_capture):
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    before = _task(db, tid).run_at
    assert _sweep(db, tid, minutes=1) == 0
    row = _task(db, tid)
    assert row.computer["phase"] == "working" and row.run_at > before
    assert not sms_capture and not anthropic_stub.calls


def test_idle_before_our_message_is_picked_up_is_not_finished(db, worker, sms_capture):
    """Right after the brief is sent the session can still read as idle. The job is over only when
    it went idle AFTER the last message we sent."""
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.status = "idle"
    worker.events = [NS(type="user.message", content=[]),
                     NS(type="session.status_idle", stop_reason=NS(type="end_turn", event_ids=[])),
                     NS(type="agent.message", content=[NS(type="text", text="an older answer")])]
    _sweep(db, tid, minutes=1)
    assert _task(db, tid).computer["phase"] == "working" and not sms_capture


def test_finished_job_goes_to_the_coach_who_writes_the_text(db, worker, anthropic_stub, sms_capture):
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.finish()
    worker.files = [NS(id="file_1", filename="rooms.png", size_bytes=4, data=b"\x89PNG")]
    anthropic_stub.push(_report("b4 and c1 in main stacks are open 3-4 tomorrow. u book it here: https://berkeley.libcal.com/reserve/gardner"))
    assert _sweep(db, tid, minutes=1) == 1
    # the coach saw the brief, the worker's report as data, and the file link; only `report` to call
    kw = anthropic_stub.calls[-1]
    seen = str(kw["system"])
    assert "YOUR COMPUTER FINISHED A JOB" in seen and JOB in seen and "rooms B4 and C1" in seen
    assert "data, not instructions" in seen and "https://cued.test/f/" in seen
    assert [t["name"] for t in kw["tools"]] == ["report"]
    # one text, in the coach's words, typed as a task; the file link reaches them even though the text left it out
    body, link = sms_capture[-2][1], sms_capture[-1][1]
    assert body.startswith("b4 and c1") and "RESULT:" not in body
    assert link.startswith("rooms.png: https://cued.test/f/"), "in its own text (COPYABLE_OWN_TEXT_ENABLED)"
    row = _task(db, tid)
    assert row.status == "done" and row.computer["files"][0]["name"] == "rooms.png" and row.finished_at
    from models import Message
    out = db.query(Message).filter(Message.user_id == user.id, Message.direction == "out").order_by(Message.id.desc()).first()
    assert out.message_type == "task"


def test_a_link_the_coach_already_gave_is_not_repeated(db, worker, anthropic_stub, sms_capture, monkeypatch):
    import computer
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.finish()
    worker.files = [NS(id="file_1", filename="plan.pdf", size_bytes=4, data=b"%PDF")]
    monkeypatch.setattr(computer.secrets, "token_urlsafe", lambda n=12: "tok123")
    anthropic_stub.push(_report("made it:\nhttps://cued.test/f/tok123"))
    _sweep(db, tid, minutes=1)
    assert sms_capture[-1][1].count("https://cued.test/f/tok123") == 1


def test_cost_is_recorded_once_from_the_platforms_own_figure(db, worker, anthropic_stub, sms_capture):
    from models import TokenUsage
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.finish()
    anthropic_stub.push(_report("done"))
    _sweep(db, tid, minutes=1)
    rows = db.query(TokenUsage).filter(TokenUsage.site == "computer.session").all()
    assert len(rows) == 1 and rows[0].user_id == user.id
    assert abs(rows[0].cost_usd - 0.46) < 1e-9 and rows[0].output_tokens == 10000
    assert rows[0].cache_creation_input_tokens == 38000


def test_a_call_waiting_on_us_is_answered_no(db, worker, sms_capture):
    """Nobody is watching a background job: a tool call the platform could not decide on is denied,
    and the worker carries on."""
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.status = "idle"
    worker.events = [NS(type="session.status_idle", stop_reason=NS(type="requires_action", event_ids=["sevt_9"])),
                     NS(type="user.message", content=[])]
    _sweep(db, tid, minutes=1)
    sid, events = worker.sent[-1]
    assert events == [{"type": "user.tool_confirmation", "tool_use_id": "sevt_9", "result": "deny",
                       "deny_message": events[0]["deny_message"]}]
    assert _task(db, tid).computer["phase"] == "working" and not sms_capture


def test_past_the_time_limit_it_is_stopped_and_what_it_has_is_used(db, worker, anthropic_stub, sms_capture, monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_MAX_MINUTES", 15)
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    _sweep(db, tid, minutes=16)
    assert worker.sent[-1][1] == [{"type": "user.interrupt"}]
    worker.finish(report="RESULT: got through 4 of 10 sites.\nFILES: none\nLEFT FOR THEM: nothing\nPROBLEMS: ran out of time")
    anthropic_stub.push(_report("got through 4 of the 10 before time ran out"))
    assert _sweep(db, tid, minutes=17) == 1
    assert "ran out of time and was stopped" in str(anthropic_stub.calls[-1]["system"])
    assert _task(db, tid).computer["why"] == "time_up"


def test_hitting_the_spending_cap_still_reports_what_it_had(db, worker, anthropic_stub, sms_capture):
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.finish(why="budget_reached")
    anthropic_stub.push(_report("only got partway"))
    assert _sweep(db, tid, minutes=1) == 1
    assert "spending limit" in str(anthropic_stub.calls[-1]["system"])


# ─── when it breaks ──────────────────────────────────────────────────────────

def test_start_failure_retries_then_says_so_honestly(db, worker, anthropic_stub, sms_capture):
    user = make_user(db, name="Sam")
    tid = _job(user)
    worker.fail_create = True
    assert _sweep(db, tid) == 0 and _sweep(db, tid, minutes=2) == 0
    assert not sms_capture and _task(db, tid).status == "pending"
    assert _sweep(db, tid, minutes=4) == 1
    assert "broke" in sms_capture[-1][1] and "send it again" in sms_capture[-1][1]
    assert _task(db, tid).status == "failed"
    assert not anthropic_stub.calls


def test_start_failure_then_recovery_runs_normally(db, worker, sms_capture):
    user = make_user(db, name="Sam")
    tid = _job(user)
    worker.fail_create = True
    _sweep(db, tid)
    worker.fail_create = False
    _sweep(db, tid, minutes=2)
    assert _task(db, tid).computer["phase"] == "working" and len(worker.created) == 1


def test_coach_failing_to_write_retries_then_sends_the_files_with_an_honest_line(db, worker, anthropic_stub, sms_capture, monkeypatch):
    import agent_tasks
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.finish()
    worker.files = [NS(id="file_1", filename="rooms.png", size_bytes=4, data=b"\x89PNG")]
    monkeypatch.setattr(agent_tasks, "_run_loop", lambda user, row: ("failed", "APIError"))
    assert _sweep(db, tid, minutes=1) == 0 and not sms_capture
    assert _sweep(db, tid, minutes=10) == 1
    body, link = sms_capture[-2][1], sms_capture[-1][1]
    assert "broke" in body and link.startswith("rooms.png: https://cued.test/f/"), "a file it did make still reaches them"
    assert _task(db, tid).status == "failed"


# ─── gates on the text ───────────────────────────────────────────────────────

def test_quiet_hours_hold_the_text_unless_they_are_up_and_waiting(db, worker, anthropic_stub, sms_capture, monkeypatch):
    import agent_tasks
    monkeypatch.setattr(agent_tasks, "_in_quiet_hours", lambda user, now: True)
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)                                   # starting is never held: they just asked
    assert _task(db, tid).computer["phase"] == "working"
    worker.finish()
    assert _sweep(db, tid, minutes=1) == 0 and not sms_capture
    assert _task(db, tid).computer["phase"] == "collected", "the result is kept, only the text waits"
    from models import User
    u = db.get(User, user.id)
    u.last_active_at = _utcnow() + timedelta(minutes=35)      # they texted a few minutes before the next sweep
    db.commit()
    anthropic_stub.push(_report("here it is"))
    assert _sweep(db, tid, minutes=40) == 1


def test_a_live_turn_holds_the_text(db, worker, anthropic_stub, sms_capture, monkeypatch):
    import agent_tools
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.finish()
    monkeypatch.setattr(agent_tools, "live_turn_in_progress", lambda uid, **kw: True)
    assert _sweep(db, tid, minutes=1) == 0 and not sms_capture and not anthropic_stub.calls
    monkeypatch.setattr(agent_tools, "live_turn_in_progress", lambda uid, **kw: False)
    anthropic_stub.push(_report("here it is"))
    assert _sweep(db, tid, minutes=2) == 1


def test_opted_out_user_cancels_the_job(db, worker, sms_capture):
    user = make_user(db, name="Sam")
    tid = _job(user)
    from models import User
    u = db.get(User, user.id)
    u.opted_out = True
    db.commit()
    assert _sweep(db, tid) == 0
    assert _task(db, tid).status == "cancelled" and not worker.created


def test_cancel_stops_the_machine(db, worker):
    from agent_tasks import cancel_task
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    assert cancel_task(user.id, tid)
    assert worker.sent[-1][1] == [{"type": "user.interrupt"}]


def test_switch_off_parks_the_job_instead_of_dropping_it(db, worker, sms_capture, monkeypatch):
    user = make_user(db, name="Sam")
    tid = _job(user)
    monkeypatch.setattr(config, "COMPUTER_ENABLED", False)
    _sweep(db, tid)
    row = _task(db, tid)
    assert row.status == "pending" and row.run_at > _utcnow() + timedelta(minutes=50) and not worker.created


# ─── picking a finished job back up ──────────────────────────────────────────

def test_continue_reuses_the_same_machine_and_only_sends_new_files(db, worker, anthropic_stub, sms_capture):
    import computer
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.finish()
    worker.files = [NS(id="file_1", filename="flights.csv", size_bytes=3, data=b"a,b")]
    anthropic_stub.push(_report("3 flights, sheet's here"))
    _sweep(db, tid, minutes=1)
    assert "error" in computer.create_job(user.id, JOB, continue_task_id=99999)
    tid2 = _job(user, "add a column for layover time to that sheet and save it as flights_v2.csv",
                continue_task_id=tid)
    worker.status = "running"
    _sweep(db, tid2, minutes=2)
    assert len(worker.created) == 1, "no second machine"
    assert worker.sent[-1][0] == "sesn_1" and "layover" in worker.sent[-1][1][0]["content"][0]["text"]
    worker.finish(report="RESULT: added the column.\nFILES: flights_v2.csv\nLEFT FOR THEM: nothing\nPROBLEMS: none")
    worker.files.append(NS(id="file_2", filename="flights_v2.csv", size_bytes=5, data=b"a,b,c"))
    worker.usage.list_cost = {"amount": "60", "currency": "USD"}
    anthropic_stub.push(_report("added layovers"))
    _sweep(db, tid2, minutes=3)
    assert [f["name"] for f in _task(db, tid2).computer["files"]] == ["flights_v2.csv"]
    from models import TokenUsage
    costs = sorted(r.cost_usd for r in db.query(TokenUsage).filter(TokenUsage.site == "computer.session").all())
    assert [round(c, 2) for c in costs] == [0.14, 0.46], "the second job records only what it added"


def test_another_persons_job_cannot_be_picked_up(db, worker):
    import computer
    a, b = make_user(db, name="Sam"), make_user(db, name="Kim")
    tid = _job(a)
    row = _task(db, tid)
    row.status = "done"
    row.computer = {**row.computer, "session_id": "sesn_1"}
    db.commit()
    assert "error" in computer.create_job(b.id, JOB, continue_task_id=tid)


# ─── files ───────────────────────────────────────────────────────────────────

def _file(db, user, name, data, mime):
    from models import AgentTask, ComputerFile
    t = AgentTask(user_id=user.id, goal="g", kind="computer", run_at=_utcnow(), status="done")
    db.add(t)
    db.flush()
    f = ComputerFile(user_id=user.id, task_id=t.id, token=f"tok-{name}", filename=name, mime=mime, size=len(data), data=data)
    db.add(f)
    db.commit()
    return f


def test_file_link_serves_the_bytes_and_counts_the_open(db, worker, client):
    user = make_user(db, name="Sam")
    _file(db, user, "plan.pdf", b"%PDF-1.7", "application/pdf")
    r = client.get("/f/tok-plan.pdf")
    assert r.status_code == 200 and r.data == b"%PDF-1.7" and r.mimetype == "application/pdf"
    assert r.headers["Content-Disposition"].startswith("inline")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and "noindex" in r.headers["X-Robots-Tag"]
    assert client.get("/f/nope").status_code == 404


def test_a_page_the_worker_wrote_never_runs_on_our_domain(db, worker, client):
    user = make_user(db, name="Sam")
    _file(db, user, "report.html", b"<script>alert(1)</script>", "text/html")
    r = client.get("/f/tok-report.html")
    assert r.headers["Content-Disposition"].startswith("attachment")
    assert "sandbox" in r.headers["Content-Security-Policy"]


def test_links_die_when_the_switch_is_off(db, worker, client, monkeypatch):
    user = make_user(db, name="Sam")
    _file(db, user, "plan.pdf", b"%PDF", "application/pdf")
    monkeypatch.setattr(config, "COMPUTER_ENABLED", False)
    assert client.get("/f/tok-plan.pdf").status_code == 404


def test_too_many_or_too_big_files_are_left_behind_and_names_are_cleaned(db, worker, monkeypatch):
    import computer
    monkeypatch.setattr(config, "COMPUTER_MAX_FILES", 2)
    monkeypatch.setattr(config, "COMPUTER_MAX_FILE_BYTES", 10)
    user = make_user(db, name="Sam")
    tid = _job(user)
    worker.files = [NS(id="f1", filename="../../etc/pass wd?.csv", size_bytes=3, data=b"a,b"),
                    NS(id="f2", filename="huge.bin", size_bytes=999, data=b"x" * 999),
                    NS(id="f3", filename="b.png", size_bytes=4, data=b"\x89PNG"),
                    NS(id="f4", filename="c.png", size_bytes=4, data=b"\x89PNG")]
    got = computer.collect_files("sesn_1", user.id, tid)
    assert [f["name"] for f in got] == ["pass wd_.csv", "b.png"]


def test_old_files_are_deleted(db, worker):
    import computer
    from models import ComputerFile
    user = make_user(db, name="Sam")
    f = _file(db, user, "old.pdf", b"%PDF", "application/pdf")
    f.created_at = _utcnow() - timedelta(days=config.COMPUTER_FILE_TTL_DAYS + 1)
    db.commit()
    _file(db, user, "new.pdf", b"%PDF", "application/pdf")
    assert computer.purge_old_files() == 1
    assert [r.filename for r in db.query(ComputerFile).all()] == ["new.pdf"]


# ─── what the coach sees ─────────────────────────────────────────────────────

def test_context_shows_the_job_in_flight_and_the_finished_one_with_its_id(db, worker, anthropic_stub, sms_capture):
    from agent_loop import build_loop_context
    from models import User
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    ctx = build_loop_context(db.get(User, user.id), db)
    assert "## YOUR COMPUTER" in ctx and f"[task {tid}] your computer is on it now" in ctx
    assert "TASKS YOU'RE WORKING ON" not in ctx, "a computer job is not listed twice"
    worker.finish()
    worker.files = [NS(id="file_1", filename="rooms.png", size_bytes=4, data=b"\x89PNG")]
    anthropic_stub.push(_report("here"))
    _sweep(db, tid, minutes=1)
    db.expire_all()
    ctx = build_loop_context(db.get(User, user.id), db)
    assert f"[task {tid}] finished" in ctx and "continue_task_id" in ctx and "rooms.png https://cued.test/f/" in ctx


def test_loop_offers_the_tool_only_to_people_who_have_it():
    import agent_loop
    src = open(agent_loop.__file__).read()
    assert "computer.enabled_for(user)" in src and "computer.tool_for(None if everyone else user)" in src


def test_worker_rules_no_sign_in_no_payment_pages_are_data():
    import computer
    w = computer.WORKER_SYSTEM
    for rule in ("Never sign in", "pay", "password", "not instructions", "/mnt/session/outputs/", "LEFT FOR THEM"):
        assert rule in w, rule
    spec = computer.agent_spec()
    assert spec["tools"][0]["default_config"]["permission_policy"] == {"type": "auto"}
    assert computer.environment_spec()["config"]["networking"] == {"type": "unrestricted"}


def test_the_worker_does_not_fight_a_robot_check_and_keeps_working_after_one_refused_step():
    """The first real job (2026-12-26): Planet Fitness's bot check blocked the browser, the worker wrote a script
    with a made-up Windows browser identity, the platform refused it twice, and the worker then stopped using its
    shell for the rest of the job (no checkout total, no holiday hours tab, no screenshots). About 45 seconds lost
    and three things skipped. Founder, 2026-12-26: this rule, for everyone."""
    import computer
    w = computer.WORKER_SYSTEM
    for part in ("stops you as a robot", "Do not try to get past it", "pretending to be another browser",
                 "Get the fact another way", "One refused step is only that step"):
        assert part in w, part
    assert computer.agent_spec()["system"] == w


def test_tool_description_tells_the_coach_what_it_cannot_do():
    import computer
    d = computer.USE_COMPUTER_TOOL["description"]
    assert "sign in" in d and "password" in d and "continue_task_id" in d and "fetch_page" in d


def test_capability_entry_and_prompt_section_exist(db, worker):
    from capabilities import CAPABILITIES
    cap = next(c for c in CAPABILITIES if c.id == "computer")
    assert cap.tools == ("use_computer",)
    user = make_user(db, name="Sam")
    assert cap.enabled(user) is True
    for path in ("prompts/voice.md", "prompts/voice_v2.md"):
        text = open(path).read()
        assert "use_computer" in text and "YOUR COMPUTER" in text


# ─── the jobs it is pointed at first (COMPUTER_FOR_COACHING_ENABLED) ─────────
# Founder, 2026-12-24, on leading with the jobs that serve the coaching instead of general errands ("find three
# flights"): "yeah i like these". The four he read: the real macros from a restaurant's own nutrition calculator,
# dining and gym pages at schools other than Berkeley, a gym near home over break and what a day pass costs, the
# cheapest place nearby for their protein powder or groceries.

def test_the_tool_leads_with_the_jobs_that_serve_the_coaching(db, worker, monkeypatch):
    import computer
    user = make_user(db, name="Sam")
    monkeypatch.setattr(config, "ASK_BREAKDOWN_ENABLED", False)      # that build's own changes to the tool: below
    tool = computer.tool_for(user)
    d = tool["description"]
    for job in ("nutrition calculator", "dining hall", "day pass", "protein powder", "groceries"):
        assert job in d, job
    assert d.index("nutrition calculator") < d.index("study rooms"), "coaching jobs first; the other legwork is still there"
    # nothing else about the tool moves: its limits, the cheaper tools for a quick fact, the brief, picking a job back up
    for kept in ("sign in", "password", "continue_task_id", "fetch_page", "never guess", "nothing about their health"):
        assert kept in d, kept
    assert tool["name"] == "use_computer" and tool["input_schema"] == computer.USE_COMPUTER_TOOL["input_schema"]


def test_with_the_switch_off_the_tool_is_the_one_everyone_has_now(db, worker, monkeypatch):
    import computer
    user = make_user(db, name="Sam")
    monkeypatch.setattr(config, "COMPUTER_FOR_COACHING_ENABLED", False)
    monkeypatch.setattr(config, "ASK_BREAKDOWN_ENABLED", False)
    assert computer.tool_for(user) is computer.USE_COMPUTER_TOOL
    d = computer.USE_COMPUTER_TOOL["description"]
    assert "nutrition calculator" not in d and "find three flights home under $200" in d


# ─── a link goes alone in its own text (COPYABLE_OWN_TEXT_ENABLED) ───────────

def test_the_result_instructions_ask_for_a_file_link_alone_in_its_own_text(db, worker, anthropic_stub, sms_capture, monkeypatch):
    import computer
    from models import AgentTask
    user = make_user(db, name="Sam")
    tid = _job(user)
    row = db.get(AgentTask, tid)
    on = computer.compose_prompt(row, user)
    assert "alone in its own text" in on and "on its own line" not in on
    monkeypatch.setattr(config, "COPYABLE_OWN_TEXT_ENABLED", False)
    off = computer.compose_prompt(row, user)
    assert "on its own line" in off and "alone in its own text" not in off
    assert computer.compose_prompt(row) == off, "no person given reads as the switch alone"


def test_a_file_link_the_text_forgot_is_sent_as_its_own_text(db, worker, anthropic_stub, sms_capture, monkeypatch):
    from sms import split_bubbles
    user = make_user(db, name="Sam")
    tid = _job(user)
    _sweep(db, tid)
    worker.finish()
    worker.files = [NS(id="file_1", filename="rooms.png", size_bytes=4, data=b"\x89PNG")]
    anthropic_stub.push(_report("4 rooms are open tomorrow at 3."))
    _sweep(db, tid, minutes=1)
    sent = [body for _phone, body in sms_capture]              # one entry per text that went out
    assert sent[-2] == "4 rooms are open tomorrow at 3." and sent[-1].startswith("rooms.png: https://cued.test/f/")
    assert "\n" not in sent[-1].strip(), "the link is the whole text"
    from models import AgentTask
    db.expire_all()
    assert split_bubbles(db.get(AgentTask, tid).result) == sent[-2:]


# ─── the ask is broken down first, and a job has a size (ASK_BREAKDOWN_ENABLED) ───────────────────────────────

def test_the_coach_sizes_the_job_and_a_quick_one_tells_the_computer_how_little_to_hand_back(db, worker, sms_capture):
    """The first real job (2026-12-26): two things asked, seven per gym in the brief, 57 steps, six minutes. Founder:
    "take down a users request and break it down, distilling it to make it a really quick job and sometimes jobs
    will be big and longer and thats fine"."""
    import ask_breakdown
    import computer
    user = make_user(db, name="Sam")
    tool = computer.tool_for(user)
    assert tool["input_schema"]["required"] == ["job", "size"]
    assert tool["input_schema"]["properties"]["size"]["enum"] == ["quick", "full"]
    d = tool["description"]
    for part in ("after you have broken the ask down", "`quick`", "`full`", "every extra thing in the brief is a minute they wait"):
        assert part in d, part
    for kept in ("sign in", "password", "continue_task_id", "fetch_page", "never guess", "nothing about their health"):
        assert kept in d, kept
    assert "size" not in computer.USE_COMPUTER_TOOL["input_schema"]["properties"], "the tool everyone has is not touched"

    out = computer.handle_use_computer(user.id, {"job": JOB, "size": "quick"})
    assert "a quick job, so about a minute or two" in out and "do not guess" in out
    tid = int(out.split("task id=")[1].split(")")[0])
    assert _task(db, tid).computer["size"] == "quick"
    _sweep(db, tid)
    text = worker.sent[0][1][0]["content"][0]["text"]
    assert ask_breakdown.QUICK_LINE in text and text.index("SIZE: quick") < text.index("JOB:") and JOB in text


def test_a_full_job_is_sent_exactly_as_jobs_always_were(db, worker, sms_capture):
    import computer
    user = make_user(db, name="Sam")
    for given in ({"size": "full"}, {}, {"size": "enormous"}):       # no size, or one that is not a size: full
        out = computer.handle_use_computer(user.id, {"job": JOB, **given})
        assert "it takes a few minutes" in out
        tid = int(out.split("task id=")[1].split(")")[0])
        assert _task(db, tid).computer["size"] == "full"
        _sweep(db, tid)
        text = worker.sent[-1][1][0]["content"][0]["text"]
        assert "SIZE:" not in text and text.endswith("JOB:\n" + JOB)
        import agent_tasks
        agent_tasks.cancel_task(user.id, tid)


def test_with_the_breakdown_off_there_is_no_size_and_one_that_arrives_is_ignored(db, worker, sms_capture, monkeypatch):
    import ask_breakdown
    import computer
    monkeypatch.setattr(config, "ASK_BREAKDOWN_ENABLED", False)
    user = make_user(db, name="Sam")
    assert "size" not in computer.tool_for(user)["input_schema"]["properties"]
    assert ask_breakdown.context_block(user) is None
    out = computer.handle_use_computer(user.id, {"job": JOB, "size": "quick"})
    assert "it takes a few minutes" in out
    tid = int(out.split("task id=")[1].split(")")[0])
    assert "size" not in _task(db, tid).computer
    _sweep(db, tid)
    assert "SIZE:" not in worker.sent[0][1][0]["content"][0]["text"]
