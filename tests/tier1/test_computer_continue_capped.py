"""
A computer job that stopped at its spending limit can be picked up.

What happened: 2026-12-26, the founder asked for a full birthday plan. The job cost $1.56 in 7.8 minutes, hit the
$1.50 limit for one job and came back cut off, with "Want me to finish it and check everything?". A yes sends the
computer back to the same session (`continue_task_id`), and a session at its limit takes no new message: the
platform answers 400 until the limit is raised. So the offer could not be kept.

Now a job that picks up an earlier one gets one job's budget of its own, counted from what the session has spent,
before its message goes. And while that message is still waiting behind the work the session had paused, the job
is not read as finished.
"""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_computer import FakeWorker, _job, _report, _sweep, _task
from tests.tier1.test_computer import worker as _plain_worker  # noqa: F401  (the fixture this one builds on)


class AtItsLimit(FakeWorker):
    """A session whose spending limit behaves as the platform's does: at the limit a new message is refused."""

    def __init__(self):
        super().__init__()
        self.limit = 150
        self.moved = []                # (session_id, new limit in cents), in order
        self.order = []                # "limit" / "message", in the order they reached the platform
        self.beta.sessions.update = self._update

    def spent(self):
        return int(self.usage.list_cost["amount"])

    def _update(self, session_id, extra_body=None, **kw):
        cap = int(extra_body["budget"]["max_list_cost"]["amount"])
        if cap <= self.spent():
            raise RuntimeError("400: budget.max_list_cost must be greater than the session's consumed list cost")
        self.limit = cap
        self.moved.append((session_id, cap))
        self.order.append("limit")

    def _send(self, session_id, events):
        if self.spent() >= self.limit and any(e.get("type") == "user.message" for e in events):
            raise RuntimeError("400: session is paused at its budget")
        self.order.append("message")
        super()._send(session_id, events)


@pytest.fixture
def capped(_plain_worker, monkeypatch):
    import computer
    w = AtItsLimit()
    monkeypatch.setattr(computer, "_client", lambda: w)
    return w


def _first_job_stops_at_the_limit(db, w, anthropic_stub, user):
    tid = _job(user)
    _sweep(db, tid)
    w.usage.list_cost = {"amount": "156", "currency": "USD"}
    w.finish(report="", why="budget_reached")
    anthropic_stub.push(_report("it got cut off before it was done. want me to finish it?"))
    _sweep(db, tid, minutes=1)
    row = _task(db, tid)
    assert row.status == "done" and row.computer["why"] == "budget_reached"
    return tid


def test_a_job_cut_off_at_the_limit_is_picked_up_with_a_budget_of_its_own(db, capped, anthropic_stub, sms_capture):
    user = make_user(db, name="Sam")
    first = _first_job_stops_at_the_limit(db, capped, anthropic_stub, user)
    capped.order.clear()

    second = _job(user, "finish the plan and check every time and price", continue_task_id=first)
    _sweep(db, second, minutes=2)

    row = _task(db, second)
    assert row.computer["phase"] == "working" and row.computer["session_id"] == _task(db, first).computer["session_id"]
    assert capped.moved == [(row.computer["session_id"], 156 + config.COMPUTER_JOB_BUDGET_CENTS)], "one job's budget, from what was spent"
    assert capped.order == ["limit", "message"], "the limit moves first: at the limit the message is refused"
    assert len(capped.created) == 1, "the same session: its files and what it had found are still there"


def test_a_picked_up_job_that_ended_under_the_limit_also_gets_its_own_budget(db, capped, anthropic_stub, sms_capture):
    """It asked the person a question at $1.40 of $1.50: the job that brings the answer is not left with ten cents."""
    user = make_user(db, name="Sam")
    first = _job(user)
    _sweep(db, first)
    capped.usage.list_cost = {"amount": "140", "currency": "USD"}
    capped.finish()
    anthropic_stub.push(_report("which day works for you?"))
    _sweep(db, first, minutes=1)
    second = _job(user, "they said saturday works: finish the booking page check for saturday and hand back the link", continue_task_id=first)
    _sweep(db, second, minutes=2)
    assert capped.moved[-1][1] == 140 + config.COMPUTER_JOB_BUDGET_CENTS
    assert _task(db, second).computer["phase"] == "working"


def test_if_the_limit_cannot_be_moved_the_message_is_still_tried(db, capped, anthropic_stub, sms_capture, monkeypatch):
    user = make_user(db, name="Sam")
    first = _job(user)
    _sweep(db, first)
    capped.finish()
    anthropic_stub.push(_report("done"))
    _sweep(db, first, minutes=1)

    def down(session_id, extra_body=None, **kw):
        raise RuntimeError("api down")
    capped.beta.sessions.update = down
    second = _job(user, "one more thing: also check sunday on the same page and hand back the open rooms", continue_task_id=first)
    _sweep(db, second, minutes=2)
    assert _task(db, second).computer["phase"] == "working" and capped.sent[-1][1][0]["type"] == "user.message"


def test_a_new_job_does_not_touch_any_limit(db, capped, sms_capture):
    user = make_user(db, name="Sam")
    _sweep(db, _job(user))
    assert capped.moved == [] and len(capped.created) == 1


def test_idle_with_our_message_still_waiting_is_not_the_end(capped):
    """Picked up at the limit: the paused work resumes and ends first (an idle), with our message queued behind it."""
    import computer
    capped.status = "idle"
    capped.events = [
        NS(type="session.status_idle", stop_reason=NS(type="end_turn", event_ids=[]), processed_at="2026-12-27T00:41:00Z"),
        NS(type="agent.message", content=[NS(type="text", text="RESULT: the plan")], processed_at="2026-12-27T00:40:59Z"),
        NS(type="user.message", content=[NS(type="text", text="finish it")], processed_at=None),
        NS(type="session.status_idle", stop_reason=NS(type="budget_reached", event_ids=[]), processed_at="2026-12-27T00:30:39Z"),
        NS(type="user.message", content=[NS(type="text", text="JOB")], processed_at="2026-12-27T00:22:58Z"),
    ]
    assert computer.poll("sesn_1") == {"state": "working"}
    capped.events[2].processed_at = "2026-12-27T00:41:01Z"          # picked up, worked, idle again
    capped.events.insert(0, NS(type="agent.message", content=[NS(type="text", text="RESULT: checked")], processed_at="2026-12-27T00:42:00Z"))
    capped.events.insert(0, NS(type="session.status_idle", stop_reason=NS(type="end_turn", event_ids=[]), processed_at="2026-12-27T00:42:01Z"))
    got = computer.poll("sesn_1")
    assert got["state"] == "stopped" and got["why"] == "end_turn" and "checked" in got["report"]
