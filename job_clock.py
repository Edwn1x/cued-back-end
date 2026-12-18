"""
A timed job's clock, kept on file so a restart resumes it instead of resetting it.

An APScheduler interval job counts from the moment its process started. Every deploy is a new process, so a
job on a long interval ran `interval` after the DEPLOY, and deploys closer together than the interval meant
it never ran: on 2026-12-17 eleven deploys in three hours left the 45-minute check-in sweep without a single
run from 05:17 UTC on.

Two pieces, both in `scheduler_runs` (one row per job id: when it last STARTED):

  first_run_at(job, interval)   when a new process should first run the job: as soon as the last start on
                                file is `interval` old, never sooner than a short start-up pause.
  claim(job, min_gap)           called by the job as it starts. Atomic: stamps the start and returns True,
                                or returns False when another process stamped one less than `min_gap` ago.
                                During a deploy the outgoing and incoming process are both alive and aim at
                                the same moment; this is what makes that one run, not two.

Both fail OPEN: bookkeeping that cannot be read or written never stops the job (first_run_at falls back to
"after the pause", claim to True).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

import config
from models import get_session

logger = logging.getLogger("cued.job_clock")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt: datetime | None) -> datetime | None:
    if dt is None or dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _last_started(job_id: str) -> datetime | None:
    s = get_session()
    try:
        row = s.execute(text("SELECT last_started_at FROM scheduler_runs WHERE job_id = :j"), {"j": job_id}).first()
        return row[0] if row else None
    finally:
        s.close()


def last_started(job_id: str) -> datetime | None:
    """When this job last started (naive UTC), or None: never, or not readable."""
    try:
        return _last_started(job_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("JOB_CLOCK_READ_FAILED job=%s err=%s", job_id, e)
        return None


def first_run_at(job_id: str, interval: timedelta, *, now: datetime | None = None,
                 fallback: datetime | None = None, startup_delay: timedelta | None = None) -> datetime:
    """When a new process should first run `job_id`. `fallback` is the last run known some other way, used
    only while nothing is on file for the job yet. Returns the same kind of datetime as `now` (aware in,
    aware out; with no `now`, aware UTC)."""
    ref = now if now is not None else datetime.now(timezone.utc)
    aware = ref.tzinfo is not None
    ref_naive = _naive(ref)
    if startup_delay is None:
        startup_delay = timedelta(seconds=getattr(config, "HEARTBEAT_STARTUP_DELAY_SECONDS", 60))
    last = last_started(job_id) or _naive(fallback)
    due = ref_naive + startup_delay
    if last is not None:
        due = max(due, last + interval)
    return due.replace(tzinfo=timezone.utc) if aware else due


def _claim(job_id: str, min_gap: timedelta, now: datetime) -> bool:
    s = get_session()
    try:
        row = s.execute(text(
            "INSERT INTO scheduler_runs (job_id, last_started_at) VALUES (:j, :now) "
            "ON CONFLICT (job_id) DO UPDATE SET last_started_at = EXCLUDED.last_started_at "
            "WHERE scheduler_runs.last_started_at IS NULL OR scheduler_runs.last_started_at <= :cutoff "
            "RETURNING job_id"), {"j": job_id, "now": now, "cutoff": now - min_gap}).first()
        s.commit()
        return row is not None
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def claim(job_id: str, min_gap: timedelta, *, now: datetime | None = None) -> bool:
    """Stamp a start for `job_id`. False only when another start was stamped less than `min_gap` ago."""
    try:
        return _claim(job_id, min_gap, _naive(now) if now is not None else _utcnow())
    except Exception as e:  # noqa: BLE001 — the job matters more than its bookkeeping
        logger.warning("JOB_CLOCK_CLAIM_FAILED job=%s err=%s (running anyway)", job_id, e)
        return True
