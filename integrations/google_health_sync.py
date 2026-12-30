"""Google Health sync (Part 2a) — daily summaries → wearable_days, scale readings →
weight_logs, and the `## WEARABLE` context block the coach + heartbeat read.

Pure API + DB, no model calls. Window = the last GOOGLE_HEALTH_SYNC_DAYS local days
(today + yesterday) on the 30-min poll; GOOGLE_HEALTH_BACKFILL_DAYS on the first pull
after connect. Per sync: 3 daily rollups (steps, total-calories, active-zone-minutes) +
2 daily-type lists (resting HR, HRV) + sleep reconcile + weight list = 7 calls.
Webhook notifications (routes: /oauth/google_health/webhook) call sync_user for the
healthUserId so data is fresh minutes after the watch syncs, not 30 later.

Sleep is keyed by the LOCAL date the session ENDS (the morning) and only MAIN_SLEEP
counts — a NAP never overwrites last night. Interval timestamps are RFC3339 UTC with a
separate UTC offset; we store naive UTC like everything else.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone, timedelta, date
from zoneinfo import ZoneInfo

import config
from models import get_session, User, Integration, WearableDay, WeightLog
from integrations import base, google_health as gh

logger = logging.getLogger("cued.integrations.google_health_sync")

SOURCE = "google_health"
CONTEXT_MAX_AGE_DAYS = 3         # no row newer than this → block says "no recent data"
WEIGHT_NOTE_PREFIX = "ghealth:"  # weight_logs.notes = 'ghealth:<dataPoint name>' — idempotency key


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _tz(user) -> ZoneInfo:
    return ZoneInfo((getattr(user, "user_timezone", None)) or "America/Los_Angeles")


def _local_today(tz) -> date:
    return datetime.now(tz).date()


def _parse_ts(s: str | None) -> datetime | None:
    """RFC3339 ('2026-09-24T06:31:00Z' / '…+00:00' / fractional) → naive UTC."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _offset_seconds(s) -> int | None:
    """'-25200s' → -25200."""
    try:
        return int(str(s).rstrip("s"))
    except (TypeError, ValueError):
        return None


# ─── the pull ────────────────────────────────────────────────────────────────

def _upsert_day(session, user_id: int, day: str, *, detail: dict | None = None, **fields) -> None:
    row = (session.query(WearableDay)
           .filter(WearableDay.user_id == user_id, WearableDay.provider == SOURCE,
                   WearableDay.day == day).one_or_none())
    if row is None:
        row = WearableDay(user_id=user_id, provider=SOURCE, day=day)
        session.add(row)
    for k, v in fields.items():
        if v is not None:
            setattr(row, k, v)
    if detail:
        row.detail = {**(row.detail or {}), **detail}      # a new dict, so the JSON column sees the change
    row.synced_at = _utcnow()


# ─── everything else the watch sends (WEARABLE_FULL_ENABLED; wearable_full.py reads it) ─────────────────────────

def _full_on(user_id: int) -> bool:
    try:
        import trial
        return trial.on("WEARABLE_FULL_ENABLED", user_id)
    except Exception:  # noqa: BLE001
        return False


# (detail key, reader). Each is asked for on its own and a failure leaves the others and the daily row in place.
_FULL_READERS = (
    ("hrv", "get_hrv_detail_by_day"),
    ("breathing", "get_breathing_by_day"),
    ("breathing_by_stage", "get_breathing_by_stage"),
    ("spo2", "get_oxygen_by_day"),
    ("skin_temp", "get_skin_temp_by_day"),
    ("vo2", "get_vo2_by_day"),
    ("hr_zones", "get_hr_zones_by_day"),
    ("workouts", "get_workouts_by_day"),
    ("body_fat", "get_body_fat_by_day"),
)


def _local_end_day(s: dict, tz) -> str | None:
    iv = s.get("interval") or {}
    end_utc = _parse_ts(iv.get("endTime"))
    if not end_utc:
        return None
    off = _offset_seconds(iv.get("endUtcOffset"))
    local_end = (end_utc + timedelta(seconds=off)) if off is not None else \
        end_utc.replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None)
    return local_end.date().isoformat()


def _full_detail(token: str, start: date, end: date, window: list[str], sleep_sessions: list[dict],
                 main_sleep: dict, tz, user_id: int) -> dict[str, dict]:
    """{day: detail} for every day of the window. Lists (naps, workouts) are set for every day the read covered, so a
    nap or a walk the watch later drops does not stay behind."""
    out: dict[str, dict] = {d: {} for d in window}
    for d in window:
        sl = main_sleep.get(d)
        if sl and sl.get("_mins"):
            det = gh.sleep_detail(sl)
            if (sl.get("metadata") or {}).get("nap"):
                det["nap"] = True                      # no main sleep ended that day; this nap stands in for it
            out[d]["sleep"] = det
        out[d]["naps"] = []
    for s in sleep_sessions:
        if not (s.get("metadata") or {}).get("nap"):
            continue
        d = _local_end_day(s, tz)
        chosen = main_sleep.get(d) or {}
        if d not in out or (chosen.get("interval") or {}).get("startTime") == (s.get("interval") or {}).get("startTime"):
            continue                                   # the nap that stands in for the night is not a nap besides
        iv = s.get("interval") or {}
        out[d]["naps"].append({"start": iv.get("startTime"), "end": iv.get("endTime"),
                               "asleep": int(((s.get("summary") or {}).get("minutesAsleep")) or 0)})
    try:
        for d, v in gh.get_day_rollups(token, start, end).items():
            if d in out:
                out[d].update(v)
    except Exception as e:  # noqa: BLE001
        logger.warning("GOOGLE_HEALTH_FULL_READ_FAILED user=%s what=rollups err=%s", user_id, str(e)[:160])
    for key, fn in _FULL_READERS:
        try:
            got = getattr(gh, fn)(token, start, end)
        except Exception as e:  # noqa: BLE001
            logger.warning("GOOGLE_HEALTH_FULL_READ_FAILED user=%s what=%s err=%s", user_id, key, str(e)[:160])
            continue
        for d in window:
            if d in got:
                out[d][key] = got[d]
            elif key == "workouts":
                out[d][key] = []
    return out


def _record_weight(session, user, sample: dict) -> bool:
    """One weight sample → weight_logs row (idempotent on the data point name) +
    users.weight_lbs latest-wins with the same protein follow rule as log_weight."""
    name = sample.get("name")
    lbs = sample.get("lbs")
    if not name or lbs is None or not (60 <= lbs <= 600):
        return False
    note = f"{WEIGHT_NOTE_PREFIX}{name}"
    if session.query(WeightLog.id).filter(WeightLog.user_id == user.id, WeightLog.notes == note).first():
        return False
    when = _parse_ts(sample.get("sample_time")) or _utcnow()
    row = WeightLog(user_id=user.id, weighed_at=when, weight_lbs=lbs, notes=note)
    session.add(row)
    session.flush()
    latest = (session.query(WeightLog.weighed_at).filter(WeightLog.user_id == user.id, WeightLog.id != row.id)
              .order_by(WeightLog.weighed_at.desc()).first())
    if latest is None or when >= latest[0]:
        user.weight_lbs = lbs
        if getattr(user, "targets_source", None) != "user" and user.protein_target:
            try:
                from macro_calculator import calculate_targets
                new_p = calculate_targets(user)["protein"]
                if new_p != user.protein_target:
                    user.protein_target = new_p
                if getattr(user, "protein_target_computed", None) != new_p:
                    user.protein_target_computed = new_p
            except Exception as e:  # noqa: BLE001 — a target hiccup never blocks the sync
                logger.warning("GOOGLE_HEALTH_WEIGHT_PROTEIN_FOLLOW_FAILED user=%s err=%s", user.id, e)
    return True


def _sleep_rank(s: dict) -> tuple[int, int]:
    """(main-ness, minutes asleep). Live 2026-09-24: the REST `type` is STAGES|CLASSIC (how
    it was tracked); main-vs-nap is `metadata.mainSleep` / `metadata.nap`. The RPC docs'
    MAIN_SLEEP|NAP enum is accepted too in case it ever shows up in `type`."""
    meta = s.get("metadata") or {}
    t = s.get("type")
    if meta.get("mainSleep") or t == "MAIN_SLEEP":
        main = 2
    elif meta.get("nap") or t == "NAP":
        main = 0
    else:
        main = 1
    return main, int(((s.get("summary") or {}).get("minutesAsleep")) or 0)


def _main_sleep_by_day(sessions: list[dict], tz) -> dict[str, dict]:
    """{local end-date: session} keeping the main sleep over a nap, longest if tied."""
    out: dict[str, dict] = {}
    for s in sessions:
        iv = s.get("interval") or {}
        end_utc = _parse_ts(iv.get("endTime"))
        if not end_utc:
            continue
        off = _offset_seconds(iv.get("endUtcOffset"))
        local_end = (end_utc + timedelta(seconds=off)) if off is not None else \
            end_utc.replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None)
        day = local_end.date().isoformat()
        rank = _sleep_rank(s)
        cur = out.get(day)
        if cur is None or rank > cur["_rank"]:
            out[day] = s | {"_rank": rank, "_mins": rank[1]}
    return out


def sync_user(user_id: int, *, days: int | None = None) -> dict:
    """Pull one connected user's window into wearable_days (+ weight_logs). Returns a
    summary dict; never raises for API trouble (recorded via note_sync_failure)."""
    if not config.GOOGLE_HEALTH_ENABLED:
        return {"skipped": "flag off"}
    token = base.get_valid_access_token(user_id, SOURCE)
    if not token:
        return {"skipped": "not connected"}

    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return {"skipped": "no user"}
        tz = _tz(user)
        integ = base.get_integration(session, user_id, SOURCE)
        first = not bool((integ.meta or {}).get("first_sync_done")) if integ else True
        full_backfilled = bool((integ.meta or {}).get("full_backfill_done")) if integ else False
    finally:
        session.close()
    full = _full_on(user_id)

    if days is None:
        days = config.GOOGLE_HEALTH_BACKFILL_DAYS if first else config.GOOGLE_HEALTH_SYNC_DAYS
        if full and not full_backfilled:
            days = max(days, config.WEARABLE_FULL_BACKFILL_DAYS)    # the first full read reaches back for the nights
    days = max(1, int(days or 1))
    end = _local_today(tz)
    start = end - timedelta(days=days - 1)
    window = [(start + timedelta(days=i)).isoformat() for i in range(days)]

    try:
        steps = gh.get_steps_by_day(token, start, end)
        calories = gh.get_calories_by_day(token, start, end)
        azm = gh.get_active_zone_minutes_by_day(token, start, end)
        rhr = gh.get_resting_hr_by_day(token, start, end)
        hrv = gh.get_hrv_by_day(token, start, end)
        sleep_sessions = gh.get_sleep_sessions(token, start)
        weights = gh.get_weight_samples(token, start)
    except gh.HealthAPIError as e:
        if e.status == 401:
            # the grant is gone (revoked in Google account settings) — say so once via the
            # status line rather than retrying forever
            base.mark_revoked(user_id, SOURCE)
            return {"error": "revoked"}
        base.note_sync_failure(user_id, SOURCE, e)
        return {"error": str(e)[:120]}
    except Exception as e:  # noqa: BLE001 — network etc.
        base.note_sync_failure(user_id, SOURCE, e)
        return {"error": str(e)[:120]}

    main_sleep = _main_sleep_by_day(sleep_sessions, tz)
    detail = _full_detail(token, start, end, window, sleep_sessions, main_sleep, tz, user_id) if full else {}

    days_written = new_weights = 0
    session = get_session()
    try:
        user = session.get(User, user_id)
        for d in window:
            fields: dict = {}
            if d in steps:
                fields["steps"] = steps[d]
            if d in calories:
                fields["calories_out"] = calories[d]
            if d in azm:
                fields["active_minutes"] = azm[d]
            if d in rhr:
                fields["resting_hr"] = rhr[d]
            if d in hrv:
                fields["hrv_rmssd"] = hrv[d]
            sl = main_sleep.get(d)
            if sl and sl["_mins"]:
                iv = sl.get("interval") or {}
                fields["sleep_minutes"] = sl["_mins"]
                fields["sleep_start"] = _parse_ts(iv.get("startTime"))
                fields["sleep_end"] = _parse_ts(iv.get("endTime"))
                summ = sl.get("summary") or {}
                asleep = sl["_mins"]
                # Fitbit's own definition: asleep / time in the sleep period (falls back to
                # asleep + awake when the API omits minutesInSleepPeriod)
                period = int(summ.get("minutesInSleepPeriod") or 0) or (asleep + int(summ.get("minutesAwake") or 0))
                if period > 0:
                    fields["sleep_efficiency"] = min(100, int(round(100 * asleep / period)))
            if fields or any(v not in (None, [], {}) for v in (detail.get(d) or {}).values()):
                _upsert_day(session, user_id, d, detail=detail.get(d), **fields)
                days_written += 1
        for sample in weights:
            if _record_weight(session, user, sample):
                new_weights += 1
        session.commit()
    finally:
        session.close()

    base.note_sync_success(user_id, SOURCE, first_sync_done=True,
                           last_window=[start.isoformat(), end.isoformat()],
                           **({"full_backfill_done": True} if full else {}))
    logger.info("GOOGLE_HEALTH_SYNC user=%s window=%s..%s days=%s new_weights=%s", user_id, start, end,
                days_written, new_weights)
    return {"days": days_written, "new_weights": new_weights, "window": [start.isoformat(), end.isoformat()]}


def sync_all() -> int:
    """Scheduler entry (every 30 min): every connected user. `error` rows keep being
    polled — they heal on the next good pull (base.note_sync_success)."""
    if not config.GOOGLE_HEALTH_ENABLED:
        return 0
    session = get_session()
    try:
        ids = [i.user_id for i in session.query(Integration)
               .filter(Integration.provider == SOURCE, Integration.status.in_(base.SYNCABLE_STATUSES)).all()]
    finally:
        session.close()
    n = 0
    for uid in ids:
        try:
            sync_user(uid)
            n += 1
        except Exception:
            logger.exception("GOOGLE_HEALTH_SYNC_USER_FAILED user=%s", uid)
    return n


# ─── webhook notifications (routes → here) ───────────────────────────────────

def users_for_health_ids(health_ids) -> list[int]:
    ids = [str(h) for h in health_ids if h]
    if not ids:
        return []
    session = get_session()
    try:
        rows = (session.query(Integration.user_id)
                .filter(Integration.provider == SOURCE, Integration.external_id.in_(ids),
                        Integration.status.in_(base.SYNCABLE_STATUSES)).all())   # never 'archived'
        return sorted({r[0] for r in rows})
    finally:
        session.close()


def _health_ids(payload) -> set[str]:
    """Accept one notification {data:{healthUserId…}}, a bare {healthUserId…}, or a JSON
    array of either (batched delivery)."""
    items = payload if isinstance(payload, list) else [payload]
    out = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        d = it.get("data") if isinstance(it.get("data"), dict) else it
        hid = d.get("healthUserId")
        if hid:
            out.add(str(hid))
    return out


def handle_notifications(payload, *, run_async: bool = True) -> list[int]:
    """Map the notification's healthUserId(s) → users and sync each once, off-thread
    (the endpoint must 204 immediately). Returns the user ids kicked; unknown ids are
    ignored. A notification only says 'new data' — never what it is — so we re-pull."""
    user_ids = users_for_health_ids(_health_ids(payload))
    if not user_ids:
        return []
    logger.info("GOOGLE_HEALTH_NOTIFY users=%s", user_ids)

    def _run():
        for uid in user_ids:
            try:
                sync_user(uid)
            except Exception:
                logger.exception("GOOGLE_HEALTH_NOTIFY_SYNC_FAILED user=%s", uid)

    if run_async:
        threading.Thread(target=_run, name="google-health-notify-sync", daemon=True).start()
    else:
        _run()
    return user_ids


# ─── the context block ───────────────────────────────────────────────────────

def _hm(minutes: int | None) -> str:
    if not minutes:
        return "?"
    return f"{minutes // 60}h{minutes % 60:02d}m"


def _clock(dt_utc: datetime | None, tz) -> str:
    if not dt_utc:
        return "?"
    local = dt_utc.replace(tzinfo=timezone.utc).astimezone(tz)
    return local.strftime("%-I:%M%p").lower()


def _avg(vals) -> float | None:
    vals = [v for v in vals if v is not None]
    return (sum(vals) / len(vals)) if vals else None


def wearable_context(user, session) -> str:
    """`## WEARABLE (fitbit)` — last night, today's steps, HR/HRV vs a 7-day baseline.
    Empty string when the user isn't connected or has no row in the last 3 days
    (a connected-but-stale account gets a one-line 'no recent data' instead)."""
    if not config.GOOGLE_HEALTH_ENABLED:
        return ""
    integ = base.get_integration(session, user.id, SOURCE)
    if integ is None or integ.status not in ("connected", "error"):
        return ""
    if _full_on(user.id):
        try:
            import wearable_full
            return wearable_full.context(user, session, integ)
        except Exception as e:  # noqa: BLE001 — the short block below still goes in
            logger.warning("WEARABLE_FULL_CONTEXT_FAILED user=%s err=%s", user.id, e)
    tz = _tz(user)
    today = _local_today(tz)
    since = (today - timedelta(days=7)).isoformat()
    rows = (session.query(WearableDay)
            .filter(WearableDay.user_id == user.id, WearableDay.provider == SOURCE,
                    WearableDay.day >= since)
            .order_by(WearableDay.day.asc()).all())
    by_day = {r.day: r for r in rows}
    fresh_cutoff = (today - timedelta(days=CONTEXT_MAX_AGE_DAYS)).isoformat()
    if not any(r.day >= fresh_cutoff for r in rows):
        return ("## WEARABLE (fitbit)\nconnected but nothing synced in the last few days — their "
                "watch may not have synced to the Fitbit / Google Health app. Don't mention it unless they ask.")

    lines = []
    today_s = today.isoformat()
    t = by_day.get(today_s)
    # last night = the sleep that ENDED today; fall back to the most recent night
    night = t if (t and t.sleep_minutes) else by_day.get((today - timedelta(days=1)).isoformat())
    night_label = "last night" if (t and t.sleep_minutes) else "most recent night"
    sleep_avg = _avg([r.sleep_minutes for r in rows if r.sleep_minutes])
    if night and night.sleep_minutes:
        s = f"{night_label}: {_hm(night.sleep_minutes)} ({_clock(night.sleep_start, tz)}–{_clock(night.sleep_end, tz)})"
        if sleep_avg:
            s += f", 7-day avg {_hm(int(sleep_avg))}"
        lines.append(s)
    steps_avg = _avg([r.steps for r in rows if r.steps and r.day != today_s])
    if t and t.steps is not None:
        s = f"steps today: {t.steps:,} so far"
        if steps_avg:
            s += f" · 7-day avg {int(steps_avg):,}"
        lines.append(s)
    elif steps_avg:
        lines.append(f"steps: 7-day avg {int(steps_avg):,} (nothing synced yet today)")
    rhr_today = (t.resting_hr if t else None) or (night.resting_hr if night else None)
    rhr_avg = _avg([r.resting_hr for r in rows if r.resting_hr])
    hrv_today = (t.hrv_rmssd if t else None) or (night.hrv_rmssd if night else None)
    hrv_avg = _avg([r.hrv_rmssd for r in rows if r.hrv_rmssd])
    # Thresholds are the SHARED source of truth in config.RECOVERY_* so this reactive block
    # and the proactive RECOVERY signal (wearable_read) always agree. The "better/strong
    # recovery" side mirrors the "worse than baseline" side symmetrically and is gated on
    # BETTER_RECOVERY_ENABLED; the worse side is untouched.
    hr_bits, worse, better = [], [], []
    if rhr_today:
        hr_bits.append(f"resting HR: {rhr_today}" + (f" (7-day avg {int(round(rhr_avg))})" if rhr_avg else ""))
        if rhr_avg and rhr_today >= rhr_avg + config.RECOVERY_RHR_WORSE_DELTA:
            worse.append("HR")
        elif rhr_avg and rhr_today <= rhr_avg - config.RECOVERY_RHR_BETTER_DELTA:
            better.append("resting HR")
    if hrv_today:
        hr_bits.append(f"HRV {hrv_today:.0f}ms" + (f" (7-day avg {hrv_avg:.0f}ms)" if hrv_avg else ""))
        if hrv_avg and hrv_today <= hrv_avg * config.RECOVERY_HRV_WORSE_RATIO:
            worse.append("HRV")
        elif hrv_avg and hrv_today >= hrv_avg * config.RECOVERY_HRV_BETTER_RATIO:
            better.append("HRV")
    # last-night sleep meaningfully above baseline (same symmetric threshold both surfaces use)
    night_sleep = night.sleep_minutes if night else None
    if (config.BETTER_RECOVERY_ENABLED and night_sleep and sleep_avg
            and night_sleep >= config.RECOVERY_GOOD_NIGHT_MIN
            and night_sleep >= sleep_avg * config.RECOVERY_SLEEP_BETTER_RATIO):
        better.append("sleep")
    if hr_bits:
        s = " · ".join(hr_bits)
        if worse:
            s += " — " + (" and ".join(worse)) + " worse than their baseline"
        lines.append(s)
    # Symmetric positive side — only when NOTHING is worse (a mixed night isn't "strong").
    if config.BETTER_RECOVERY_ENABLED and better and not worse:
        lines.append("recovery looks strong vs baseline (" + ", ".join(better) + ") — a good day to "
                     "push / go for it lands well IF there's real, specific material; never generic "
                     "praise from the numbers alone.")
    if not lines:
        return ""
    synced = integ.updated_at
    if synced:
        from timefmt import pinned_now                   # the context clock, when one is pinned (timefmt.pinned_clock)
        _pin = pinned_now()
        mins = int(((_pin.replace(tzinfo=None) if _pin else _utcnow()) - synced).total_seconds() // 60)
        lines.append(f"synced {mins} min ago" if mins < 120 else f"synced {mins // 60}h ago")
    if getattr(config, "PLAIN_FACTS_ENABLED", False):
        lines.append("These come from a wrist device: estimates, not a medical reading. Scale weight is in WEIGHT.")
        return "## WEARABLE (fitbit)\n" + "\n".join(lines)
    lines.append("Context to act on, never a readout: one number only when it changes the plan "
                 "(a short night → lighter session or an earlier bed; low steps on a rest day → a "
                 "walk). Never diagnose from HR/HRV, never call it a health issue. Scale weight is "
                 "in WEIGHT.")
    return "## WEARABLE (fitbit)\n" + "\n".join(lines)


__all__ = ["sync_user", "sync_all", "handle_notifications", "users_for_health_ids",
           "wearable_context", "SOURCE", "WEIGHT_NOTE_PREFIX"]
