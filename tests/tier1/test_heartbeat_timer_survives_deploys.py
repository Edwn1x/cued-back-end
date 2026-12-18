"""
The check-in timer survives a deploy (founder, 2026-12-17).

The check-in sweep is a 45-minute interval timer that used to start from zero in every new process, so the
first sweep after a deploy came 45 minutes after the DEPLOY. Deploys closer together than that meant no sweep
at all: on 2026-12-17 eleven deploys between 05:43 and 09:01 UTC left no check-in from 05:17 UTC on.

Now the time each sweep starts is kept on file (scheduler_runs) and a new process picks the clock up where
the old one left it: the first sweep runs as soon as the last one on file is 45 minutes old (straight away,
after a short start-up pause, when it already is), and every 45 minutes after that.

During a deploy the old and the new process are briefly both alive and now aim at the same moment, so a sweep
first CLAIMS its slot in the database: one of them gets it, the other skips. Bookkeeping that fails never
stops a sweep.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

JOB = "global_heartbeat"
EVERY = timedelta(minutes=45)
NOW = datetime(2026, 12, 17, 9, 2, tzinfo=timezone.utc)


def _naive(dt):
    return dt if dt.tzinfo is None else dt.astimezone(timezone.utc).replace(tzinfo=None)


def _tick(db, user, at):
    from models import HeartbeatTick
    db.add(HeartbeatTick(user_id=user.id, spoke=False, reason="guardrail:quiet_hours", decided_at=_naive(at)))
    db.commit()


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(config, "HEARTBEAT_TICK_MINUTES", 45)
    monkeypatch.setattr(config, "HEARTBEAT_STARTUP_DELAY_SECONDS", 60)


# ── when the first sweep of a new process runs ───────────────────────────────

def test_a_deploy_ten_minutes_after_a_sweep_waits_the_other_thirty_five(db):
    import job_clock
    assert job_clock.claim(JOB, EVERY / 2, now=NOW - timedelta(minutes=10))
    assert job_clock.first_run_at(JOB, EVERY, now=NOW) == NOW + timedelta(minutes=35)


def test_an_overdue_sweep_runs_as_soon_as_the_process_is_up(db):
    """The night this was found: the last sweep was 3h45m old and every deploy pushed it back again."""
    import job_clock
    assert job_clock.claim(JOB, EVERY / 2, now=NOW - timedelta(hours=3, minutes=45))
    assert job_clock.first_run_at(JOB, EVERY, now=NOW) == NOW + timedelta(seconds=60)


def test_a_sweep_due_in_seconds_still_gets_the_start_up_pause(db):
    import job_clock
    assert job_clock.claim(JOB, EVERY / 2, now=NOW - timedelta(minutes=44, seconds=50))
    assert job_clock.first_run_at(JOB, EVERY, now=NOW) == NOW + timedelta(seconds=60)


def test_before_any_sweep_is_on_file_the_newest_check_in_is_the_clock(db):
    """The first deploy of this change: scheduler_runs is empty, heartbeat_ticks is not."""
    import heartbeat
    u = make_user(db, onboarding_step=3)
    _tick(db, u, NOW - timedelta(hours=2))
    _tick(db, u, NOW - timedelta(minutes=20))
    assert _naive(heartbeat.first_sweep_at(now=NOW)) == _naive(NOW + timedelta(minutes=25))


def test_with_nothing_on_file_at_all_it_runs_after_the_pause(db):
    import heartbeat
    assert _naive(heartbeat.first_sweep_at(now=NOW)) == _naive(NOW + timedelta(seconds=60))


def test_the_timer_starts_there_and_then_keeps_its_forty_five_minutes(db):
    import job_clock
    import scheduler
    assert job_clock.claim(JOB, EVERY / 2, now=NOW - timedelta(minutes=10))
    trig = scheduler.heartbeat_trigger(now=NOW)
    first = trig.get_next_fire_time(None, NOW)
    assert first == NOW + timedelta(minutes=35)
    assert trig.get_next_fire_time(first, first) == first + EVERY


# ── one sweep per slot, whoever gets there first ─────────────────────────────

def test_a_slot_is_claimed_once(db):
    import job_clock
    assert job_clock.claim(JOB, EVERY / 2, now=NOW) is True
    assert job_clock.claim(JOB, EVERY / 2, now=NOW + timedelta(seconds=2)) is False, "the other process, same moment"
    assert job_clock.claim(JOB, EVERY / 2, now=NOW + EVERY) is True, "the next slot is free again"
    assert _naive(job_clock.last_started(JOB)) == _naive(NOW + EVERY)


def test_the_scheduled_sweep_runs_once_when_two_processes_fire_together(db, monkeypatch):
    import heartbeat
    import scheduler
    ran = []
    monkeypatch.setattr(heartbeat, "heartbeat_all", lambda: ran.append(1))
    scheduler.heartbeat_sweep()
    scheduler.heartbeat_sweep()          # the outgoing process, or the incoming one
    assert ran == [1]


def test_bookkeeping_that_fails_never_costs_a_sweep(db, monkeypatch):
    import heartbeat
    import job_clock
    import scheduler
    ran = []
    monkeypatch.setattr(heartbeat, "heartbeat_all", lambda: ran.append(1))

    def boom(*a, **k):
        raise RuntimeError("db unavailable")
    monkeypatch.setattr(job_clock, "_claim", boom)
    monkeypatch.setattr(job_clock, "_last_started", boom)
    scheduler.heartbeat_sweep()
    assert ran == [1], "a failed claim runs the sweep"
    assert job_clock.first_run_at(JOB, EVERY, now=NOW) == NOW + timedelta(seconds=60), "a failed read starts the clock now"


def test_a_check_in_run_by_hand_does_not_take_the_sweeps_slot(db, monkeypatch):
    """The admin console can run one person's check-in; that writes a tick, not a sweep."""
    import heartbeat
    import job_clock
    import scheduler
    u = make_user(db, onboarding_step=3)
    assert job_clock.claim(JOB, EVERY / 2, now=NOW - timedelta(minutes=40))
    _tick(db, u, NOW - timedelta(minutes=1))
    assert _naive(heartbeat.first_sweep_at(now=NOW)) == _naive(NOW + timedelta(minutes=5)), "the sweep on file is the clock"
    ran = []
    monkeypatch.setattr(heartbeat, "heartbeat_all", lambda: ran.append(1))
    monkeypatch.setattr(job_clock, "_utcnow", lambda: _naive(NOW + timedelta(minutes=5)))
    scheduler.heartbeat_sweep()
    assert ran == [1]


def test_start_scheduler_registers_the_sweep_on_the_resumed_clock(db, monkeypatch):
    import dining_scraper
    import job_clock
    import scheduler
    monkeypatch.setattr(config, "HEARTBEAT_ENABLED", True)
    monkeypatch.setattr(config, "CONSOLIDATION_ENABLED", False)
    monkeypatch.setattr(config, "EPISODIC_ENABLED", False)
    monkeypatch.setattr(dining_scraper, "scrape_all_halls", lambda *a, **k: None)   # no network
    monkeypatch.setattr(scheduler.scheduler, "start", lambda *a, **k: None)         # no real thread
    job_clock.claim(JOB, EVERY / 2, now=datetime.now(timezone.utc) - timedelta(minutes=30))
    try:
        scheduler.start_scheduler()
        job = scheduler.scheduler.get_job(JOB)
        assert job is not None and job.func is scheduler.heartbeat_sweep
        now = datetime.now(timezone.utc)
        wait = (job.trigger.get_next_fire_time(None, now) - now).total_seconds() / 60
        assert 13 < wait < 16, f"15 minutes left on the clock, not 45 (got {wait:.1f})"
    finally:
        for jid in (JOB, "daily_dining_scrape"):
            if scheduler.scheduler.get_job(jid):
                scheduler.scheduler.remove_job(jid)


# ── the same clock for the calendar, Google Health, Canvas and bCourses syncs (2026-12-17) ──

SYNCS = {"gcal_sync": (timedelta(minutes=30), "GCAL_ENABLED", 60),
         "google_health_sync": (timedelta(minutes=30), "GOOGLE_HEALTH_ENABLED", 90),
         "canvas_sync": (timedelta(minutes=30), "CANVAS_ENABLED", 120),
         "bcourses_sync": (timedelta(hours=6), "BCOURSES_ENABLED", 150)}


def _boot(monkeypatch):
    import dining_scraper
    import scheduler
    for flag in ("GCAL_ENABLED", "GOOGLE_HEALTH_ENABLED", "CANVAS_ENABLED", "BCOURSES_ENABLED"):
        monkeypatch.setattr(config, flag, True)
    monkeypatch.setattr(config, "CONSOLIDATION_ENABLED", False)
    monkeypatch.setattr(config, "EPISODIC_ENABLED", False)
    monkeypatch.setattr(dining_scraper, "scrape_all_halls", lambda *a, **k: None)
    monkeypatch.setattr(scheduler.scheduler, "start", lambda *a, **k: None)
    scheduler.start_scheduler()
    return scheduler


def _unboot(scheduler):
    for job in list(scheduler.scheduler.get_jobs()):
        scheduler.scheduler.remove_job(job.id)


def _wait_minutes(scheduler, job_id):
    now = datetime.now(timezone.utc)
    return (scheduler.scheduler.get_job(job_id).trigger.get_next_fire_time(None, now) - now).total_seconds() / 60


def test_a_deploy_does_not_push_the_syncs_back(db, monkeypatch):
    """bCourses is the one that mattered: on a 6-hour timer that restarted with every deploy it ran 18
    times of 27 in a week of 53 deploys, once 22 hours apart."""
    import job_clock
    now = datetime.now(timezone.utc)
    job_clock.claim("gcal_sync", timedelta(minutes=15), now=now - timedelta(minutes=10))
    job_clock.claim("bcourses_sync", timedelta(hours=3), now=now - timedelta(hours=5))
    scheduler = _boot(monkeypatch)
    try:
        assert 19 < _wait_minutes(scheduler, "gcal_sync") < 21, "20 minutes left of its 30"
        assert 59 < _wait_minutes(scheduler, "bcourses_sync") < 61, "one hour left of its six"
    finally:
        _unboot(scheduler)


@pytest.mark.parametrize("job_id", sorted(SYNCS))
def test_an_overdue_or_never_stamped_sync_runs_right_after_start_up(db, monkeypatch, job_id):
    import job_clock
    interval, _flag, delay = SYNCS[job_id]
    if job_id != "canvas_sync":                     # canvas: nothing on file at all (the first deploy of this)
        job_clock.claim(job_id, interval / 2, now=datetime.now(timezone.utc) - interval * 3)
    scheduler = _boot(monkeypatch)
    try:
        wait_s = _wait_minutes(scheduler, job_id) * 60
        assert delay - 5 < wait_s <= delay, "after its own short pause, so the four do not start together"
        nxt = scheduler.scheduler.get_job(job_id).trigger
        first = nxt.get_next_fire_time(None, datetime.now(timezone.utc))
        assert nxt.get_next_fire_time(first, first) == first + interval, "then its usual interval"
    finally:
        _unboot(scheduler)


def test_a_sync_claims_its_slot_so_two_processes_run_it_once(db, monkeypatch):
    import scheduler
    ran = []
    _trigger, run = scheduler.resumed_job("gcal_sync", lambda: ran.append(1) or 7, timedelta(minutes=30))
    assert run() == 7 and run() is None and ran == [1]
