from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from models import get_session
import config
import logging

logger = logging.getLogger(__name__)
scheduler = BackgroundScheduler()


class _QuietFastSweep(logging.Filter):
    """The computer's sweep runs every few seconds, and the scheduler writes "Running job" and "executed
    successfully" for every run: 24 lines a minute that say nothing (seen in production in its first minute,
    2026-12-26). Those two lines are dropped for that one job. A run that fails or is skipped is still logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.levelno <= logging.INFO and "fire_computer" in record.getMessage())


logging.getLogger("apscheduler.executors.default").addFilter(_QuietFastSweep())


def parse_time(time_str: str) -> tuple[int, int]:
    """Extract hour and minute from a time string, even if freeform."""
    import re
    if not time_str:
        return 18, 0
    # First try HH:MM pattern
    match = re.search(r'\b(\d{1,2}):(\d{2})\b', time_str)
    if match:
        return int(match.group(1)), int(match.group(2))
    # Fall back to bare hour
    match = re.search(r'\b(\d{1,2})\b', time_str)
    if match:
        return int(match.group(1)), 0
    return 18, 0


def add_minutes(time_str: str, minutes: int) -> str:
    """Add minutes to a 'HH:MM' time string."""
    h, m = parse_time(time_str)
    dt = datetime(2000, 1, 1, h, m) + timedelta(minutes=minutes)
    return dt.strftime("%H:%M")


def user_local_to_utc(hour: int, minute: int, tz_str: str) -> tuple[int, int]:
    """
    Convert a local time (hour, minute) in the user's timezone to UTC hour and minute.
    Used so CronTrigger (which runs in UTC) fires at the right local time.
    """
    try:
        user_tz = ZoneInfo(tz_str or "America/Los_Angeles")
    except Exception:
        user_tz = ZoneInfo("America/Los_Angeles")

    # Use today's date for DST accuracy
    today = datetime.now(user_tz).date()
    local_dt = datetime(today.year, today.month, today.day, hour, minute, tzinfo=user_tz)
    utc_dt = local_dt.astimezone(ZoneInfo("UTC"))
    return utc_dt.hour, utc_dt.minute


# has_unanswered_outbound moved to engagement_tracker.py (a coach-free home) so the
# proactive path can gate on it without importing this legacy templated-scheduler
# module. Re-exported here for the scheduler's own callers. See phase-6 INVESTIGATION.
from engagement_tracker import has_unanswered_outbound


def heartbeat_trigger(*, now=None):
    """The check-in sweep's timer: every HEARTBEAT_TICK_MINUTES, FIRST at heartbeat.first_sweep_at, i.e.
    continuing from the last sweep on file. A plain IntervalTrigger first fires one interval after the
    process starts, so every deploy pushed the sweep back and a run of deploys stopped it (2026-12-17)."""
    from apscheduler.triggers.interval import IntervalTrigger
    from heartbeat import first_sweep_at
    return IntervalTrigger(minutes=config.HEARTBEAT_TICK_MINUTES, start_date=first_sweep_at(now=now))


def heartbeat_sweep():
    """What the timer runs: claim this slot, then sweep. During a deploy the outgoing and the incoming
    process can both reach the same slot; the claim lets one through (job_clock.claim)."""
    import heartbeat
    import job_clock
    gap = timedelta(minutes=config.HEARTBEAT_TICK_MINUTES) / 2
    if not job_clock.claim(heartbeat.SWEEP_JOB_ID, gap):
        logger.info("HEARTBEAT_SWEEP_SKIPPED another process started one in the last %s", gap)
        return
    heartbeat.heartbeat_all()


def resumed_job(job_id: str, fn, interval: timedelta, *, startup_delay_s: int = 60):
    """(trigger, runner) for an interval job whose clock survives a deploy (job_clock.py).

    A plain IntervalTrigger counts from process start, so every deploy pushed these jobs back by a whole
    interval. Counted from the scheduler's own log lines for the week to 2026-12-17 (53 deploys): the
    30-minute syncs ran 308 times of 329, longest gap 2h24m; the 6-hour bCourses feed sync ran 18 times
    of 27, once 22 hours apart. The trigger first fires when the
    last start on file is one interval old (after `startup_delay_s` when it already is, or when nothing
    is on file yet); the runner claims its slot first, so the outgoing and incoming process of a deploy
    cannot both run it."""
    from apscheduler.triggers.interval import IntervalTrigger
    import job_clock
    first = job_clock.first_run_at(job_id, interval, startup_delay=timedelta(seconds=startup_delay_s))

    def run():
        if not job_clock.claim(job_id, interval / 2):
            logger.info("JOB_SKIPPED job=%s another process started it in the last %s", job_id, interval / 2)
            return None
        return fn()
    run.__name__ = f"{job_id}_resumed"
    return IntervalTrigger(seconds=int(interval.total_seconds()), start_date=first), run


def start_scheduler():
    """Initialize and start the scheduler."""

    from dining_scraper import scrape_all_halls
    scheduler.add_job(
        scrape_all_halls,
        trigger=CronTrigger(hour=5, minute=30, timezone=ZoneInfo("America/Los_Angeles")),
        id="daily_dining_scrape",
        replace_existing=True,
    )
    try:
        scrape_all_halls()
    except Exception as e:
        logger.warning(f"Startup dining scrape failed: {e}")

    # iMessage-first signup: users who got an opt-in link but chose nothing get
    # their hook by SMS (with the link) after ONBOARDING_HOOK_FALLBACK_MINUTES.
    from apscheduler.triggers.interval import IntervalTrigger as _IT
    from onboarding_agent import send_fallback_hooks
    scheduler.add_job(
        send_fallback_hooks,
        trigger=_IT(minutes=2),
        id="onboarding_hook_fallback",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

    # The invite flow (invites.py): one line to the inviter when a friend finishes setup, held
    # through their quiet hours / a workout / a hold. A no-op while INVITE_FLOW_ENABLED is off.
    from invites import notify_joined_sweep
    scheduler.add_job(
        notify_joined_sweep,
        trigger=_IT(minutes=config.INVITE_JOIN_SWEEP_MINUTES),
        id="invite_join_notice_sweep",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

    # Water-reminder offer for EXISTING users: every 10 min, guarded by the heartbeat's
    # own guardrails, each user at most once ever (water_offer.sweep).
    if config.WATER_OFFER_ENABLED:
        from water_offer import sweep as water_offer_sweep
        scheduler.add_job(
            water_offer_sweep,
            trigger=_IT(minutes=10),
            id="water_offer_sweep",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    # Stalled-onboarding re-engagement (onboarding_reengage.sweep): two nudges max, ~20h and
    # ~72h after a mid-intake thread went quiet, inside 10:00–21:00 local.
    if getattr(config, "ONBOARDING_REENGAGE_ENABLED", True):
        from onboarding_reengage import sweep as onboarding_reengage_sweep
        scheduler.add_job(
            onboarding_reengage_sweep,
            trigger=_IT(minutes=30),
            id="onboarding_reengage_sweep",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    # A stay's clock (where.sweep_clocks): the person's time zone moves on the day a saved stay starts and back
    # when it ends, whether or not they text that day. Inert unless PLACE_CLOCK_ENABLED.
    if getattr(config, "CURRENT_PLACE_ENABLED", False):
        from where import sweep_clocks as place_clock_sweep
        scheduler.add_job(
            place_clock_sweep,
            trigger=_IT(minutes=15),
            id="place_clock_sweep",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    # Setup sequence (setup_sequence.sweep): the first card as the LAST setup step once
    # the connect offers are through and the conversation went quiet — every 10 min,
    # inside the heartbeat's guardrails.
    if config.CARD_SETUP_ENABLED and getattr(config, "SETUP_SEQUENCE_ENABLED", True):
        from setup_sequence import sweep as setup_sequence_sweep
        scheduler.add_job(
            setup_sequence_sweep,
            trigger=_IT(minutes=10),
            id="setup_sequence_sweep",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    # Connecting integrations proactively (connect_offers.sweep): the first offers a day
    # into coaching, the allowlist follow-through, and the reconnect nudge when a Google
    # token dies — every 10 min, inside the heartbeat's guardrails, one action per user.
    if config.CONNECT_OFFER_ENABLED or config.RECONNECT_NUDGE_ENABLED:
        from connect_offers import sweep as connect_offers_sweep
        scheduler.add_job(
            connect_offers_sweep,
            trigger=_IT(minutes=10),
            id="connect_offers_sweep",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    # Google Calendar sync (Part 1): incremental pull per connected user every 30 min
    # (pure API + DB, no model). Flag-gated OFF; no-op when no gcal users are connected.
    if config.GCAL_ENABLED:
        from integrations.gcal_sync import sync_all as gcal_sync_all
        _trig, _run = resumed_job("gcal_sync", gcal_sync_all, timedelta(minutes=30), startup_delay_s=60)
        scheduler.add_job(
            _run,
            trigger=_trig,
            id="gcal_sync",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("Google Calendar sync scheduled: every 30 min.")

    # Google Health sync (Part 2a): daily sleep / steps / HR / weight per connected user
    # every 30 min (pure API + DB, no model). Webhook notifications make it fresher;
    # this is the floor.
    if config.GOOGLE_HEALTH_ENABLED:
        from integrations.google_health_sync import sync_all as google_health_sync_all
        _trig, _run = resumed_job("google_health_sync", google_health_sync_all, timedelta(minutes=30), startup_delay_s=90)
        scheduler.add_job(
            _run,
            trigger=_trig,
            id="google_health_sync",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("Google Health sync scheduled: every 30 min.")

    # bCourses feed sync (Part 1.4): re-pull every pasted Canvas ICS feed every 6h
    # (pure HTTP + DB, no model). Flag-gated OFF; no-op when no feeds are on file.
    if config.BCOURSES_ENABLED:
        from integrations.bcourses import sync_all as bcourses_sync_all
        _trig, _run = resumed_job("bcourses_sync", bcourses_sync_all, timedelta(hours=6), startup_delay_s=150)
        scheduler.add_job(
            _run,
            trigger=_trig,
            id="bcourses_sync",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("bCourses feed sync scheduled: every 6h.")

    # Canvas token sync (Part 1.4b): planner items + submission status every 30 min
    # (submission freshness matters — a nag about turned-in homework is the failure).
    if config.CANVAS_ENABLED:
        from integrations.canvas import sync_all as canvas_sync_all
        _trig, _run = resumed_job("canvas_sync", canvas_sync_all, timedelta(minutes=30), startup_delay_s=120)
        scheduler.add_job(
            _run,
            trigger=_trig,
            id="canvas_sync",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("Canvas token sync scheduled: every 30 min.")

    # Adaptive targets: daily sweep; each user is only DUE every 14 days.
    if config.ADAPTIVE_TARGETS_ENABLED:
        from adaptive_targets import run_all as adaptive_run_all
        scheduler.add_job(
            adaptive_run_all,
            trigger=CronTrigger(hour=5, minute=45, timezone=ZoneInfo("America/Los_Angeles")),
            id="adaptive_targets_daily", replace_existing=True, coalesce=True, max_instances=1,
        )

    # Workout card: a session still open 6h after it started → abandoned, silently.
    from apscheduler.triggers.interval import IntervalTrigger as _IT2
    from workouts.session_ops import abandon_stale
    scheduler.add_job(abandon_stale, trigger=_IT2(minutes=30), id="workout_abandon_sweep",
                      replace_existing=True, coalesce=True, max_instances=1)
    # A session they only said ("hitting the gym now, just doing upper", card declined) becomes a
    # workouts row once it has clearly happened — the briefings count from that table.
    from workouts.said_sessions import settle_said_sessions
    scheduler.add_job(settle_said_sessions, trigger=_IT2(minutes=config.SAID_SESSION_SWEEP_MINUTES),
                      id="said_session_settle", replace_existing=True, coalesce=True, max_instances=1)

    # RSF crowd meter (series §2): poll during hours, refresh hours weekly, propose
    # beats every 15 min, poll open queue tickets every 60s. All flag-gated inside.
    from apscheduler.triggers.interval import IntervalTrigger as _IT3
    from integrations.rsf import poll_once as rsf_poll_once, refresh_hours as rsf_refresh_hours
    from gym_beats import sweep as gym_beats_sweep, poll_open_tickets
    scheduler.add_job(rsf_poll_once, trigger=_IT3(minutes=config.RSF_POLL_MINUTES), id="rsf_meter_poll",
                      replace_existing=True, coalesce=True, max_instances=1)
    # The posted hours live in memory, so read them as the process starts, then twice a day (they do get changed).
    scheduler.add_job(rsf_refresh_hours, trigger=_IT3(hours=12), id="rsf_hours_refresh", replace_existing=True,
                      next_run_time=datetime.now(timezone.utc), coalesce=True, max_instances=1)
    # Campus libraries: weekly room-directory refresh (unions over the seeds; flag-gated
    # inside). Availability + hours are fetched on demand with TTL caches, no job.
    from integrations.campus_libraries import refresh_rooms as library_rooms_refresh
    scheduler.add_job(library_rooms_refresh, trigger=CronTrigger(day_of_week="mon", hour=6, minute=10, timezone=ZoneInfo("America/Los_Angeles")),
                      id="library_rooms_refresh", replace_existing=True)
    # Schools' term dates: a few looked up each morning, on the school's own site, shared by its students.
    from school_terms import refresh_due as school_terms_refresh
    scheduler.add_job(school_terms_refresh, trigger=CronTrigger(hour=5, minute=40, timezone=ZoneInfo("America/Los_Angeles")),
                      id="school_terms_refresh", replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(gym_beats_sweep, trigger=_IT3(minutes=15), id="gym_beats_sweep",
                      replace_existing=True, coalesce=True, max_instances=1)
    # The nightly recap (nightly_recap.py): one line and the week card in their evening. The sweep
    # is registered always and does nothing while NIGHTLY_RECAP_ENABLED is off.
    from nightly_recap import sweep as nightly_recap_sweep
    scheduler.add_job(nightly_recap_sweep, trigger=_IT3(minutes=config.NIGHTLY_RECAP_SWEEP_MINUTES),
                      id="nightly_recap_sweep", replace_existing=True, coalesce=True, max_instances=1)
    # The Sunday sit-down (sunday_review.py). Registered always; inert while SUNDAY_REVIEW_ENABLED is off.
    from sunday_review import sweep as sunday_review_sweep
    scheduler.add_job(sunday_review_sweep, trigger=_IT3(minutes=config.NIGHTLY_RECAP_SWEEP_MINUTES),
                      id="sunday_review_sweep", replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(poll_open_tickets, trigger=_IT3(seconds=60), id="queue_ticket_poll",
                      replace_existing=True, coalesce=True, max_instances=1)

    # Reminders: explicit "remind me" promises fire at the named local time, on their
    # own 60s sweep — never on the heartbeat's cadence. Flag-gated inside fire_due.
    from reminders import fire_due as reminders_fire_due
    scheduler.add_job(reminders_fire_due, trigger=_IT3(seconds=60), id="reminders_fire",
                      replace_existing=True, coalesce=True, max_instances=1)

    # Deferred tasks: "i'll find out and text you" — same 60s sweep shape as reminders,
    # bounded read-only tool run per due row. Flag-gated inside fire_due.
    from agent_tasks import fire_due as tasks_fire_due
    scheduler.add_job(tasks_fire_due, trigger=_IT3(seconds=60), id="tasks_fire",
                      replace_existing=True, coalesce=True, max_instances=1)
    # The computer's jobs are stepped on a clock of their own, so one is started and collected within
    # seconds, not within a minute (agent_tasks.fire_computer). One run at a time: a job has one stepper.
    from agent_tasks import fire_computer as computer_fire
    scheduler.add_job(computer_fire, trigger=_IT3(seconds=max(2, config.COMPUTER_SWEEP_SECONDS)), id="computer_fire",
                      replace_existing=True, coalesce=True, max_instances=1)

    # The commitments ledger: a commitment that came due gets the coach's follow-up, once, when the
    # conversation is quiet (commitments.py). Flag-gated inside fire_due.
    from commitments import fire_due as commitments_fire_due
    scheduler.add_job(commitments_fire_due, trigger=_IT3(seconds=60), id="commitments_fire",
                      replace_existing=True, coalesce=True, max_instances=1)

    # The look-back: after a conversation has gone quiet, one cheap pass that keeps the commitments ledger
    # true. It cannot send (lookback.py). Flag-gated inside sweep.
    from lookback import sweep as lookback_sweep
    scheduler.add_job(lookback_sweep, trigger=_IT3(minutes=config.LOOKBACK_SWEEP_MINUTES), id="lookback_sweep",
                      replace_existing=True, coalesce=True, max_instances=1)

    # Held outbound (Photon outage): messages parked on an opted-in user's line
    # are re-tried here and delivered in order once Photon answers again; stale
    # ones expire. Cheap no-op when nothing is held. See held_outbound.drain.
    from held_outbound import drain as held_outbound_drain
    scheduler.add_job(held_outbound_drain, trigger=_IT3(seconds=config.IMESSAGE_HOLD_DRAIN_SECONDS),
                      id="held_outbound_drain", replace_existing=True, coalesce=True, max_instances=1)

    # Prompt-cache keep-alive: re-read each warm 1-hour prefix before it lapses (a
    # max_tokens=0 prefill, no output) while it's had a real call in the last few hours.
    from cache_keepalive import run_due as cache_keepalive_run_due
    scheduler.add_job(cache_keepalive_run_due, trigger=_IT3(minutes=config.CACHE_KEEPALIVE_SWEEP_MINUTES),
                      id="cache_keepalive", replace_existing=True, coalesce=True, max_instances=1)

    # What causes the daily re-store after 00:00 UTC: a forced look at every held prefix just before and
    # just after it (cache_keepalive.probe → cache_events; scripts/cache_midnight_report.py).
    if getattr(config, "CACHE_MIDNIGHT_PROBE_ENABLED", False):
        from cache_keepalive import probe as cache_probe
        for label, hour, minute in (("before", 23, 58), ("after", 0, 2), ("later", 0, 10)):
            scheduler.add_job(cache_probe, trigger=CronTrigger(hour=hour, minute=minute, timezone=timezone.utc),
                              args=[label], id=f"cache_probe_{label}", replace_existing=True, coalesce=True,
                              max_instances=1)

    # Phase 4 — heartbeat. A dumb interval clock; each fire runs a per-user
    # decision (default silent) with guardrails in code. Jitter the interval so
    # ticks never land on a predictable :00/:45 boundary — the message-shape tell
    # the founder called out. The tick itself is cheap when silent; the decision
    # call only runs after code guardrails pass.
    if config.HEARTBEAT_ENABLED:
        from apscheduler.triggers.interval import IntervalTrigger
        hb_trigger = heartbeat_trigger()
        # NOTE: `jitter` here has never applied. add_job only passes extra keyword arguments to a trigger
        # it builds itself from a name; given a trigger instance it drops them. Sweeps are an exact
        # interval apart. Left as it was (2026-12-17): turning it on would stretch the average interval.
        scheduler.add_job(
            heartbeat_sweep,
            trigger=hb_trigger,
            id="global_heartbeat",
            jitter=config.HEARTBEAT_JITTER_SECONDS,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("Heartbeat scheduled: every %s min, first sweep at %s (continuing from the last one on file).",
                    config.HEARTBEAT_TICK_MINUTES, hb_trigger.start_date)

    # Phase 5 — nightly consolidation (off-peak; single-tz user base) + episodic
    # digest sweep (fires when a conversation has gone quiet). Both flag-gated.
    if config.CONSOLIDATION_ENABLED:
        from consolidation import consolidate_all
        scheduler.add_job(
            consolidate_all,
            trigger=CronTrigger(hour=config.CONSOLIDATION_HOUR, minute=0,
                                timezone=ZoneInfo("America/Los_Angeles")),
            id="nightly_consolidation", replace_existing=True,
            coalesce=True, max_instances=1,
        )
        logger.info("Consolidation scheduled: daily at %02d:00 Pacific.", config.CONSOLIDATION_HOUR)

    if getattr(config, "PERSON_PAGE_ENABLED", False):
        from person_page import write_all as write_person_pages
        scheduler.add_job(
            write_person_pages,
            trigger=CronTrigger(hour=config.PERSON_PAGE_HOUR, minute=20,
                                timezone=ZoneInfo("America/Los_Angeles")),
            id="nightly_person_pages", replace_existing=True,
            coalesce=True, max_instances=1,
        )
        logger.info("Person pages scheduled: daily at %02d:20 Pacific.", config.PERSON_PAGE_HOUR)

    if getattr(config, "PANTRY_KEEPS_ENABLED", False) and config.RECEIPTS_ENABLED:
        from pantry_keeps import sweep as pantry_keeps_sweep
        scheduler.add_job(
            pantry_keeps_sweep,
            trigger=CronTrigger(hour=config.PERSON_PAGE_HOUR, minute=35, timezone=ZoneInfo("America/Los_Angeles")),
            id="nightly_pantry_keeps", replace_existing=True, coalesce=True, max_instances=1,
        )
        logger.info("Pantry keeping-time sweep scheduled: daily at %02d:35 Pacific.", config.PERSON_PAGE_HOUR)

    if config.EPISODIC_ENABLED:
        from apscheduler.triggers.interval import IntervalTrigger
        from episodic import digest_all
        scheduler.add_job(
            digest_all,
            trigger=IntervalTrigger(minutes=config.EPISODIC_SWEEP_MINUTES),
            id="episodic_digest_sweep", replace_existing=True,
            coalesce=True, max_instances=1,
        )
        logger.info("Episodic digest sweep scheduled: every %s min.", config.EPISODIC_SWEEP_MINUTES)

    scheduler.start()
    logger.info("Scheduler started.")


def stop_scheduler():
    """Shut down the scheduler."""
    scheduler.shutdown()
    logger.info("Scheduler stopped.")
