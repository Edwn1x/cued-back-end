"""
Reminders — an explicit "remind me" / "ping me after class" is a dated promise the
coach made, not a hope that a heartbeat tick lands in the right half hour.

Live 2026-09-22 (user 42, first conversation): "Wanna remind me to after class to
run?" → the coach said "yeah i can do that, i'll ping u after" and nothing existed
to do it. The onboarding surface has no tools, the regex Event floor logged an
EVENT_NEAR_MISS, and the memory fact ("wants a reminder after class ends to go run")
carried no time. The only path to the promised ping was the heartbeat model noticing
two memory lines during a 45-minute-cadence tick inside a 90-minute window.

Design:
  - A Reminder row: text, local time, optional recurrence days (a standing ask like
    "after class Tue/Thu"), or a date (one-off). fire_at is code-computed in the
    user's timezone; a recurring reminder re-arms itself after each send.
  - Creation paths: the agent loop's set_reminder tool (coaching), and during
    onboarding a small extraction that runs only when the inbound reads like a
    reminder request (or corrects one already set — "nah class ends 7:30").
  - Firing is a 60s scheduler sweep (fire_due): independent of the heartbeat's
    cadence, its model, and its guardrails. The only gates are the user being
    active and not opted out. Quiet hours do NOT apply — the user named the time.
  - The message is composed by the coach model in the shared voice (one short line
    that does exactly what was asked); on any model failure a plain deterministic
    line goes out instead. A promise is kept even when the model isn't available.
  - The heartbeat sees what code will send (REMINDERS block) so it doesn't pre-empt
    or duplicate it; a sent reminder counts as a proactive message for anti-stack.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from models import Message, Reminder, User, get_session
from plain_voice import cap_first

logger = logging.getLogger("cued.reminders")

DAY_ABBR = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_DAY_ALIASES = {
    "monday": "mon", "tuesday": "tue", "tues": "tue", "wednesday": "wed", "weds": "wed",
    "thursday": "thu", "thurs": "thu", "friday": "fri", "saturday": "sat", "sunday": "sun",
    "weekdays": "mon,tue,wed,thu,fri", "weekends": "sat,sun", "everyday": "mon,tue,wed,thu,fri,sat,sun",
    "every day": "mon,tue,wed,thu,fri,sat,sun", "daily": "mon,tue,wed,thu,fri,sat,sun",
}

# Inbound that reads like a reminder request (onboarding has no tools; this is the
# floor that triggers the extraction). Precision over recall: "remind" / "ping me" /
# "text me at|after|when" / "hit me up at|after".
REMIND_REQUEST_RE = re.compile(
    r"\b(remind(?:er)?s?\b|ping me\b|(?:text|message|hit) me (?:up )?(?:at|after|when|before)\b|nudge me\b)",
    re.IGNORECASE,
)


def _tz(tz_str: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(tz_str or "America/Los_Angeles")
    except Exception:
        return ZoneInfo("America/Los_Angeles")


def _naive_utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_days(days) -> str | None:
    """'tue,thu' / ['tue','thu'] / 'Tuesdays and Thursdays' / 'weekdays' → canonical
    'tue,thu' (ordered mon..sun), or None if nothing parses."""
    if not days:
        return None
    if isinstance(days, (list, tuple)):
        raw = ",".join(str(d) for d in days)
    else:
        raw = str(days)
    raw = raw.lower()
    for alias, canon in _DAY_ALIASES.items():
        raw = raw.replace(alias, canon)
    found = {tok for tok in re.findall(r"[a-z]+", raw) if tok in DAY_ABBR}
    # "tues" → "tue" via alias; bare "tue"/"thu" already canonical; also accept "tuesdays"
    for tok in re.findall(r"[a-z]+", raw):
        for d in DAY_ABBR:
            if tok.startswith(d):
                found.add(d)
    if not found:
        return None
    return ",".join(d for d in DAY_ABBR if d in found)


def parse_local_time(hhmm) -> tuple[int, int] | None:
    """'19:30' / '7:30pm' / '7pm' / '19' → (19, 30). None if unparseable."""
    if hhmm is None:
        return None
    s = str(hhmm).strip().lower().replace(" ", "")
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", s)
    if not m:
        return None
    h, mm, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if not (0 <= h <= 23 and 0 <= mm <= 59):
        return None
    return h, mm


def _weekday_from(raw: str) -> int | None:
    """'wednesday' / 'wed' / 'next wed' / 'on thursday' → weekday index, else None."""
    import re as _re
    m = _re.search(r"\b(mon|tue|tues|wed|weds|thu|thur|thurs|fri|sat|sun)[a-z]*\b", raw or "")
    if not m:
        return None
    return DAY_ABBR.index(m.group(1)[:3])


def next_fire_at(tz: ZoneInfo, local_time: str, recur_days: str | None, *, after: datetime | None = None,
                 date_str: str | None = None, adjust=None) -> datetime | None:
    """Naive-UTC instant of the next occurrence strictly after `after` (default now).
    Recurring: the next listed weekday at local_time (today if still ahead). One-off
    with a date: that day. One-off without: today if ahead, else tomorrow.
    `adjust(local_aware) -> local_aware | None` is applied to each candidate before the
    'still ahead' test (the gym-hours fit); None from it skips that day."""
    parsed = parse_local_time(local_time)
    if not parsed:
        return None
    h, mm = parsed
    after_utc = (after or _naive_utcnow()).replace(tzinfo=timezone.utc)
    now_local = after_utc.astimezone(tz)

    def _fit(cand):
        return adjust(cand) if adjust else cand

    if recur_days:
        days = [d for d in recur_days.split(",") if d in DAY_ABBR]
        if not days:
            return None
        for offset in range(0, 8):
            d = (now_local + timedelta(days=offset)).date()
            if DAY_ABBR[d.weekday()] not in days:
                continue
            cand = _fit(datetime(d.year, d.month, d.day, h, mm, tzinfo=tz))
            if cand is not None and cand > now_local:
                return cand.astimezone(timezone.utc).replace(tzinfo=None)
        return None
    if date_str and str(date_str).strip().lower() not in ("", "today", "tomorrow"):
        raw = str(date_str).strip().lower()
        wd = _weekday_from(raw)
        if wd is not None:
            # "wednesday" / "next wed" → the next such day (today only if the time is still ahead)
            for offset in range(0, 8):
                cand_d = (now_local + timedelta(days=offset)).date()
                if cand_d.weekday() != wd:
                    continue
                cand = _fit(datetime(cand_d.year, cand_d.month, cand_d.day, h, mm, tzinfo=tz))
                if cand is not None and cand > now_local and not (raw.startswith("next") and offset == 0):
                    return cand.astimezone(timezone.utc).replace(tzinfo=None)
            return None
        try:
            d = datetime.fromisoformat(raw).date()
        except ValueError:
            # Live 2026-10-18 (user 40): "wednesday" fell through to TODAY and armed a 10pm
            # "gym" ping for tonight. An unreadable date is an error, never a guess.
            logger.warning("REMINDER_DATE_UNREADABLE date_str=%r", date_str)
            return None
    elif str(date_str or "").strip().lower() == "tomorrow":
        d = (now_local + timedelta(days=1)).date()
    else:
        d = now_local.date()
    cand = datetime(d.year, d.month, d.day, h, mm, tzinfo=tz)
    fit = _fit(cand)
    if fit is None or fit <= now_local:
        if date_str and str(date_str).strip().lower() not in ("", "today"):
            return None          # an explicit day the gym can't take: an error, not a silent slide
        fit = _fit(cand + timedelta(days=1))
    if fit is None:
        return None
    return fit.astimezone(timezone.utc).replace(tzinfo=None)


# ─── interval recurrence (daily rhythm: water) ───────────────────────────────
# One row = "every N hours between window_start and window_end, every day". Slots
# anchor at the window start (07:00, 09:00, ...); past the window end the next slot
# is tomorrow's start. A null window follows the user's wake/sleep at fire time.

INTERVAL_MAX_HOURS = 12
_DEFAULT_WINDOW = ("08:00", "22:00")   # when neither the row nor the profile gives a parseable time


def _norm_hhmm(value) -> str | None:
    p = parse_local_time(value)
    return f"{p[0]:02d}:{p[1]:02d}" if p else None


def interval_window(user, row=None) -> tuple[str, str]:
    """('HH:MM', 'HH:MM') for an interval row: the row's own window when set, else the
    user's wake/sleep when they parse, else 08:00–22:00."""
    ws = (_norm_hhmm(getattr(row, "window_start", None)) or _norm_hhmm(getattr(user, "wake_time", None))
          or _DEFAULT_WINDOW[0])
    we = (_norm_hhmm(getattr(row, "window_end", None)) or _norm_hhmm(getattr(user, "sleep_time", None))
          or _DEFAULT_WINDOW[1])
    return ws, we


def next_interval_fire_at(tz: ZoneInfo, every_hours, window_start: str, window_end: str, *,
                          after: datetime | None = None) -> datetime | None:
    """Naive-UTC instant of the next interval slot strictly after `after` (default now).
    Slots: window_start + k*every_hours while <= window_end (a window whose end is
    earlier than its start crosses midnight). Past the last slot → the next day's start."""
    try:
        n = int(every_hours)
    except (TypeError, ValueError):
        return None
    if not (1 <= n <= INTERVAL_MAX_HOURS):
        return None
    ps, pe = parse_local_time(window_start), parse_local_time(window_end)
    if not ps or not pe:
        return None
    after_utc = (after or _naive_utcnow()).replace(tzinfo=timezone.utc)
    now_local = after_utc.astimezone(tz)
    # A crossing window (10:00–01:00) may still be open from YESTERDAY's start at 00:30.
    for offset in (-1, 0, 1, 2):
        d = (now_local + timedelta(days=offset)).date()
        start = datetime(d.year, d.month, d.day, ps[0], ps[1], tzinfo=tz)
        end = datetime(d.year, d.month, d.day, pe[0], pe[1], tzinfo=tz)
        if end <= start:
            end += timedelta(days=1)
        t = start
        while t <= end:
            if t > now_local:
                return t.astimezone(timezone.utc).replace(tzinfo=None)
            t += timedelta(hours=n)
    return None


def gym_hours_adjuster(user, text: str):
    """The per-occurrence fit for a gym reminder of someone whose gym on file is the RSF: a start
    inside opening hours and GYM_SESSION_MIN_BEFORE_CLOSE_MIN before close, else pulled back
    to the latest start that day (closed date → that day is skipped). None when the gate is
    off, the text isn't about training, or the RSF isn't on file as their gym. Live Sat 2026-10-31
    (user 51): a 6pm pull reminder on a day the RSF closes at 6 — "they closed"."""
    if not getattr(config, "GYM_REMINDER_HOURS_GATE_ENABLED", True):
        return None
    if not _GYM_REMINDER_RE.search(text or ""):
        return None
    try:
        from gym_beats import campus_gym_user
        if not campus_gym_user(user):
            return None
        from integrations import rsf
    except Exception as e:  # noqa: BLE001 — never block a reminder on the gate
        logger.warning("GYM_HOURS_ADJUSTER_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    lead = int(getattr(config, "GYM_SESSION_MIN_BEFORE_CLOSE_MIN", 90))
    return lambda cand: rsf.fit_session_start(cand, lead)


def gym_hours_note(fire_utc_naive: datetime, local_time: str, tz: ZoneInfo) -> str | None:
    """'rsf closes at 6pm sat, so it's set for 4:30pm' when the first fire isn't at the
    asked-for clock time; None when it is."""
    local = fire_utc_naive.replace(tzinfo=timezone.utc).astimezone(tz)
    if local.strftime("%H:%M") == _norm_hhmm(local_time):
        return None
    from integrations import rsf
    return (f"rsf closes at {rsf.closing_text(local.weekday(), local.date())} {local.strftime('%a').lower()}, "
            f"so it's set for {_fmt_time(local.strftime('%H:%M'))}")


# ─── following what they do (REMINDER_FOLLOWS_ENABLED) ────────────────────────
# Production 2026-12-27 (user 110): "would you mind remind me of that intuitive eating after dessert of a meal".
# The tool took a clock time, so the coach guessed 1:30pm and 7:45pm every day, next to her noon lunch and 7pm
# dinner reminders. A row with `follows` goes follow_delay_min after a meal or workout is logged from follows_from
# on; local_time is when it goes on a day nothing is logged. Nothing hooks the places a meal or a workout is
# written: the 60s sweep reads the log, so a meal moved or added by any path counts the same.

FOLLOWS = ("meal", "workout")
FOLLOW_MAX_DELAY_MIN = 240


def follows_on(user) -> bool:
    import trial
    return trial.on("REMINDER_FOLLOWS_ENABLED", user)


def one_text_on(user) -> bool:
    import trial
    return trial.on("REMINDERS_ONE_TEXT_ENABLED", user)


def parse_after(after, local_time) -> dict:
    """What set_reminder's `after` asks for: {} when it is not given, {"what", "delay", "from"} when it is good,
    {"error": ...} when it is not. `local_time` is the reminder's own time, which `from` must come before."""
    if after in (None, "", {}):
        return {}
    if isinstance(after, str):
        after = {"what": after}
    if not isinstance(after, dict):
        return {"error": "after must be an object like {\"what\": \"meal\", \"delay_min\": 30, \"from\": \"11:00\"}"}
    what = str(after.get("what") or "").strip().lower()
    if what not in FOLLOWS:
        return {"error": f"after.what {after.get('what')!r} not understood: use 'meal' or 'workout'"}
    delay = after.get("delay_min")
    if delay in (None, ""):
        delay = int(getattr(config, "REMINDER_FOLLOW_DEFAULT_DELAY_MIN", 30))
    try:
        delay = int(delay)
    except (TypeError, ValueError):
        return {"error": f"after.delay_min {after.get('delay_min')!r} must be a whole number of minutes"}
    if not (0 <= delay <= FOLLOW_MAX_DELAY_MIN):
        return {"error": f"after.delay_min must be 0 to {FOLLOW_MAX_DELAY_MIN}, got {delay}"}
    frm = after.get("from")
    if frm in (None, ""):
        frm = None
    else:
        hm, slot = parse_local_time(frm), parse_local_time(local_time)
        if hm is None:
            return {"error": f"after.from {frm!r} not understood: use their local 'HH:MM' (24h)"}
        if slot is None:
            return {"error": "a reminder that follows something needs `time`: when it goes on a day nothing is logged"}
        if hm >= slot:
            return {"error": f"after.from ({hm[0]:02d}:{hm[1]:02d}) must be earlier than time ({slot[0]:02d}:{slot[1]:02d}): "
                             "from is when one starts to count, time is the latest the reminder goes"}
        frm = f"{hm[0]:02d}:{hm[1]:02d}"
    return {"what": what, "delay": delay, "from": frm}


def _on_its_slot(row: Reminder, tz: ZoneInfo) -> bool:
    """Its next one is at its own clock time: not moved for a meal or workout, and not moved by the coach for today."""
    return row.fire_at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%H:%M") == _norm_hhmm(row.local_time)


def _follow_window_start(row: Reminder, tz: ZoneInfo) -> datetime:
    """From when a meal or workout counts for the occurrence at row.fire_at (naive UTC)."""
    slot = row.fire_at.replace(tzinfo=timezone.utc).astimezone(tz)
    hm = parse_local_time(row.follows_from) if row.follows_from else None
    if hm is None:
        return row.fire_at - timedelta(minutes=int(getattr(config, "REMINDER_FOLLOW_WINDOW_MIN", 180)))
    start = slot.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def _followed_event(session, row: Reminder, start: datetime, end: datetime) -> datetime | None:
    """When the first meal was eaten, or workout done, between start and end (naive UTC). None when there is none."""
    from models import Meal, Workout
    if row.follows == "meal":
        got = (session.query(Meal.eaten_at)
               .filter(Meal.user_id == row.user_id, Meal.deleted_at.is_(None), Meal.eaten_at >= start, Meal.eaten_at <= end)
               .order_by(Meal.eaten_at).first())
    else:
        got = (session.query(Workout.date)
               .filter(Workout.user_id == row.user_id, Workout.deleted_at.is_(None), Workout.completed.is_(True),
                       Workout.date >= start, Workout.date <= end)
               .order_by(Workout.date).first())
    return got[0] if got else None


def follow_logged(now: datetime | None = None) -> int:
    """Sweep: each reminder that follows a meal or a workout, and is still at its clock time, moves to its delay
    after the first one logged since its `from`. Returns how many moved. Nothing logged: nothing changes, and it goes
    at its clock time."""
    now = now or _naive_utcnow()
    session = get_session()
    moved = 0
    try:
        rows = (session.query(Reminder)
                .filter(Reminder.active.is_(True), Reminder.follows.isnot(None), Reminder.fire_at > now,
                        Reminder.fire_at <= now + timedelta(hours=24)).all())
        for row in rows:
            try:
                user = session.get(User, row.user_id)
                if user is None or row.follows not in FOLLOWS or not follows_on(user):
                    continue
                import reminder_season
                if reminder_season.is_held(row):
                    continue
                tz = _tz(user.user_timezone)
                if not _on_its_slot(row, tz):
                    continue
                start = _follow_window_start(row, tz)
                if now < start:
                    continue
                at = _followed_event(session, row, start, now)
                if at is None:
                    continue
                delay = row.follow_delay_min
                if delay is None:
                    delay = int(getattr(config, "REMINDER_FOLLOW_DEFAULT_DELAY_MIN", 30))
                was = row.fire_at
                row.fire_at = max(at + timedelta(minutes=int(delay)), now)
                row.followed_at = at
                row.deferred_since = None
                session.commit()
                moved += 1
                logger.info("REMINDER_FOLLOWED user=%s id=%s follows=%s logged_for=%s delay_min=%s was=%s now=%s",
                            row.user_id, row.id, row.follows, at, delay, was, row.fire_at)
            except Exception as e:  # noqa: BLE001 — one bad row must not stop the others, or the sends after
                session.rollback()
                logger.warning("REMINDER_FOLLOW_FAILED id=%s err=%s", getattr(row, "id", None), e)
        return moved
    finally:
        session.close()


def _after_its_slot(row: Reminder, tz: ZoneInfo, after: datetime | None) -> datetime | None:
    """A reminder that moved earlier for a meal has had today's one: the next is never today's clock time."""
    if not getattr(row, "follows", None) or row.followed_at is None:
        return after
    hm = parse_local_time(row.local_time)
    if hm is None:
        return after
    day = row.followed_at.replace(tzinfo=timezone.utc).astimezone(tz)
    slot = day.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    base = after or _naive_utcnow()
    return slot if base < slot else after


def _next_for_row(user, row: Reminder, tz: ZoneInfo, *, after: datetime | None = None) -> datetime | None:
    """Re-arm helper: the right next instant for any recurring row (interval or weekly)."""
    if row.every_hours:
        ws, we = interval_window(user, row)
        return next_interval_fire_at(tz, row.every_hours, ws, we, after=after)
    if row.recur_days:
        return next_fire_at(tz, row.local_time, row.recur_days, after=_after_its_slot(row, tz, after),
                            adjust=gym_hours_adjuster(user, row.text))
    return None


def rearm_for_timezone(user_id: int) -> int:
    """Their clock moved (where.py): every standing reminder keeps its LOCAL time and is re-armed for the next one
    on the new clock. One-off reminders are instants and are left alone. Returns how many moved."""
    from zoneinfo import ZoneInfo
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return 0
        tz = ZoneInfo(user.user_timezone or "America/Los_Angeles")
        moved = 0
        for row in session.query(Reminder).filter(Reminder.user_id == user_id, Reminder.active.is_(True)).all():
            if not (row.recur_days or row.every_hours):
                continue
            nxt = _next_for_row(user, row, tz)
            if nxt is not None and nxt != row.fire_at:
                row.fire_at = nxt
                moved += 1
        session.commit()
        if moved:
            logger.info("REMINDERS_REARMED_FOR_TIMEZONE user=%s tz=%s n=%d", user_id, tz.key, moved)
        return moved
    finally:
        session.close()


def create_reminder(user_id: int, text: str, local_time: str | None = None, *, days=None,
                    date_str: str | None = None, source: str = "model", replace_id: int | None = None,
                    every_hours=None, window_start: str | None = None, window_end: str | None = None,
                    after=None) -> dict:
    """Create (or, with replace_id, rewrite) a reminder. Returns {"id", "fire_at", "local_time",
    "recur_days", "every_hours"} or {"error": ...}. Never raises on bad input. With
    every_hours the row is an interval reminder: local_time is optional (it records the
    window start) and days/date are ignored."""
    text = (text or "").strip()
    if not text:
        return {"error": "text required"}
    interval = None
    if every_hours is not None and every_hours != "":
        try:
            interval = int(every_hours)
        except (TypeError, ValueError):
            return {"error": f"every_hours {every_hours!r} must be a whole number of hours (1–{INTERVAL_MAX_HOURS})"}
        if not (1 <= interval <= INTERVAL_MAX_HOURS):
            return {"error": f"every_hours must be 1–{INTERVAL_MAX_HOURS}, got {interval}"}
        for label, v in (("window_start", window_start), ("window_end", window_end)):
            if v not in (None, "") and parse_local_time(v) is None:
                return {"error": f"{label} {v!r} not understood — use local 'HH:MM' (24h)"}
    elif parse_local_time(local_time) is None:
        return {"error": f"time {local_time!r} not understood — use local 'HH:MM' (24h)"}
    recur = None if interval else parse_days(days)
    follow = parse_after(after, local_time)
    if "error" in follow:
        return follow
    if follow and interval:
        return {"error": "a reminder is either every N hours or after something they do, not both"}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"error": "user not found"}
        tz = _tz(user.user_timezone)
        row = session.get(Reminder, replace_id) if replace_id else None
        if row is None or row.user_id != user_id:
            row = Reminder(user_id=user_id, source=source)
            session.add(row)
        if interval:
            row.every_hours = interval
            row.window_start = _norm_hhmm(window_start) if window_start else None
            row.window_end = _norm_hhmm(window_end) if window_end else None
            ws, we = interval_window(user, row)
            local_norm = ws
            fire = next_interval_fire_at(tz, interval, ws, we)
        else:
            row.every_hours = row.window_start = row.window_end = None
            h, mm = parse_local_time(local_time)
            local_norm = f"{h:02d}:{mm:02d}"
            adjust = gym_hours_adjuster(user, text)
            fire = next_fire_at(tz, local_norm, recur, date_str=date_str, adjust=adjust)
            if fire is None and adjust is not None and next_fire_at(tz, local_norm, recur, date_str=date_str):
                from integrations import rsf
                probe = next_fire_at(tz, local_norm, recur, date_str=date_str).replace(tzinfo=timezone.utc).astimezone(tz)
                return {"error": f"the rsf is closed then ({probe.strftime('%a').lower()} hours "
                                 f"{rsf.hours_text(probe.weekday(), probe.date())}) — pick a time inside its hours or another day"}
        if fire is None:
            return {"error": "could not compute a next time"}
        note = gym_hours_note(fire, local_norm, tz) if (not interval and adjust is not None) else None
        row.text, row.local_time, row.recur_days, row.fire_at, row.active = text[:300], local_norm, recur, fire, True
        row.cancelled_at = None
        row.follows = follow.get("what")
        row.follow_delay_min = follow.get("delay")
        row.follows_from = follow.get("from")
        row.followed_at = None
        session.commit()
        logger.info("REMINDER_SET user=%s id=%s text=%r at=%s days=%s every_hours=%s fire_at=%s source=%s%s",
                    user_id, row.id, text[:60], local_norm, recur, interval, fire, source,
                    f" gym_hours_fit={note!r}" if note else "")
        out = {"id": row.id, "fire_at": fire, "local_time": local_norm, "recur_days": recur,
               "every_hours": interval}
        if note:
            out["note"] = note
        return out
    finally:
        session.close()


def cancel_reminder(user_id: int, reminder_id: int) -> bool:
    session = get_session()
    try:
        row = session.get(Reminder, reminder_id)
        if not row or row.user_id != user_id or not row.active:
            return False
        row.active = False
        row.cancelled_at = _naive_utcnow()
        session.commit()
        logger.info("REMINDER_CANCELLED user=%s id=%s", user_id, reminder_id)
        return True
    finally:
        session.close()


def update_reminder_text(user_id: int, reminder_id: int, text: str) -> dict:
    """Rewrite what an active reminder SAYS; its time, days, next fire and sent count stay. Returns
    {"id", "text"} or {"error": ...}. Never raises on bad input. Live 2026-10-28 (user 77): a swapped
    stretch left both daily posture reminders prescribing the move he'd just been told to drop."""
    text = (text or "").strip()
    if not text:
        return {"error": "text required"}
    session = get_session()
    try:
        row = session.get(Reminder, reminder_id)
        if not row or row.user_id != user_id or not row.active:
            return {"error": "no active reminder with that id"}
        old = row.text
        row.text = text[:300]
        session.commit()
        logger.info("REMINDER_UPDATED user=%s id=%s old=%r new=%r", user_id, reminder_id, (old or "")[:60], text[:60])
        return {"id": row.id, "text": row.text}
    finally:
        session.close()


def active_reminders(user_id: int, session=None) -> list:
    own = session is None
    session = session or get_session()
    try:
        return (session.query(Reminder)
                .filter(Reminder.user_id == user_id, Reminder.active.is_(True))
                .order_by(Reminder.fire_at).all())
    finally:
        if own:
            session.close()


def _fmt_local(dt_naive_utc: datetime, tz: ZoneInfo) -> str:
    loc = dt_naive_utc.replace(tzinfo=timezone.utc).astimezone(tz)
    return loc.strftime("%a %-I:%M%p").replace("AM", "am").replace("PM", "pm")


def _fmt_time(local_time: str) -> str:
    h, mm = parse_local_time(local_time)
    d = datetime(2000, 1, 1, h, mm)
    return d.strftime("%-I:%M%p").replace("AM", "am").replace("PM", "pm")


def describe(row: Reminder, tz: ZoneInfo, user=None) -> str:
    if row.every_hours:
        if user is None:   # a null window follows the profile — resolve it the same way firing does
            s = get_session()
            try:
                user = s.get(User, row.user_id)
            finally:
                s.close()
        ws, we = interval_window(user, row)
        when = f"every {row.every_hours}h {_fmt_time(ws)}–{_fmt_time(we)} daily"
    elif row.recur_days:
        when = f"{row.recur_days.replace(',', '/')} {_fmt_time(row.local_time)}"
    else:
        when = _fmt_local(row.fire_at, tz)
    if getattr(row, "follows", None) in FOLLOWS:
        delay = row.follow_delay_min
        if delay is None:
            delay = int(getattr(config, "REMINDER_FOLLOW_DEFAULT_DELAY_MIN", 30))
        thing = "a meal" if row.follows == "meal" else "a workout"
        frm = f" from {_fmt_time(row.follows_from)} on" if row.follows_from else ""
        days = f"{row.recur_days.replace(',', '/')}, " if row.recur_days else ""
        when = (f"{days}{delay} min after {thing} is logged{frm}; at {_fmt_time(row.local_time)} on a day none is")
    return f"'{row.text}' — {when} (next: {_fmt_local(row.fire_at, tz)}, id={row.id})"


def context_block(user, session) -> str | None:
    """What the heartbeat / loop sees: reminders code WILL send (don't pre-empt them)
    and any sent today (don't repeat them)."""
    if not config.REMINDERS_ENABLED:
        return None
    tz = _tz(user.user_timezone)
    rows = active_reminders(user.id, session)
    day_ago = _naive_utcnow() - timedelta(hours=24)
    sent = (session.query(Reminder)
            .filter(Reminder.user_id == user.id, Reminder.last_sent_at.isnot(None),
                    Reminder.last_sent_at >= day_ago).all())
    if not rows and not sent:
        return None
    lines = ["## REMINDERS (code sends these at the named time — do NOT pre-empt or duplicate them)"]
    import reminder_season
    for r in rows:
        if not reminder_season.is_held(r):
            lines.append(f"- pending: {describe(r, tz, user)}")
    lines.extend(reminder_season.context_lines(user, rows, tz))
    if any(r.source == "program" for r in rows) and getattr(config, "GYM_PING_FACT_ENABLED", True):
        # What the gym ping IS. Live 2026-12-10 (user 128): the coach told a new person "At 2 I'll send today's
        # upper workout"; at 2 the ping went and no card did, because a card is only sent when they say they
        # are going (founder, 12-10: "we dont want to be sending a bunch of cards if theyre not actually going
        # to be working out"). The same day it told two others "text me when you're starting and I'll send the
        # workout", which is what happens.
        lines.append("- what the 'gym' one is: a short text at that time, nothing more. The workout card does NOT go "
                     "out with it and nothing sends a workout on a clock. A card goes the moment they tell you they are "
                     "starting or heading in (start_workout_session). So never promise a workout or a card \"at 2\"; "
                     "say it the way it works: \"text me when you're heading in and I'll send it\".")
    try:
        import quiet_pings
        lines.extend(quiet_pings.context_lines(user, tz))
    except Exception as e:  # noqa: BLE001
        logger.warning("QUIET_PINGS_CONTEXT_FAILED user=%s err=%s", user.id, e)
    for r in sent:
        lines.append(f"- sent {_fmt_local(r.last_sent_at, tz)}: '{r.text}'")
    return "\n".join(lines)


def due_soon_line(user, session, now: datetime | None = None) -> str | None:
    """For a reply turn: what code is about to send while they are here. The coach can say it in the reply and drop
    that one occurrence (update_reminder `once`), so a second text does not land a few minutes after its answer.
    None when the build is off for them, the coach cannot move pings, or nothing is that close."""
    try:
        import ping_control
        if not config.REMINDERS_ENABLED or not follows_on(user) or not ping_control.enabled():
            return None
        now = now or _naive_utcnow()
        soon = now + timedelta(minutes=int(getattr(config, "REMINDER_IN_REPLY_MIN", 20)))
        import reminder_season
        tz = _tz(user.user_timezone)
        rows = [r for r in active_reminders(user.id, session)
                if not r.every_hours and r.fire_at <= soon and now - r.fire_at < timedelta(hours=1)
                and not reminder_season.is_held(r)]
        if not rows:
            return None
        named = "; ".join(f"'{r.text}' ({_fmt_local(r.fire_at, tz)}, id={r.id})" for r in rows)
        return ("## A REMINDER IS ABOUT TO GO WHILE THEY ARE HERE\n"
                f"Due within minutes: {named}. You are answering them now, so you can say it in this reply instead: "
                "work it in where it fits, then drop that one occurrence (update_reminder with once: {\"skip\": true}; "
                "for a one-off, cancel_reminder) so it does not also arrive as a separate text right after. If it does "
                "not fit this reply, leave it and code sends it at its time.")
    except Exception as e:  # noqa: BLE001 — a block must never break a turn
        logger.warning("REMINDER_DUE_SOON_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


def _minute_of_day(local_time: str) -> int | None:
    hm = parse_local_time(local_time)
    return hm[0] * 60 + hm[1] if hm else None


def _days_of(row: Reminder, tz: ZoneInfo) -> set[str]:
    if row.recur_days:
        return {d for d in row.recur_days.split(",") if d in DAY_ABBR}
    return {DAY_ABBR[row.fire_at.replace(tzinfo=timezone.utc).astimezone(tz).weekday()]}


def nearby_note(user_id: int, reminder_id: int) -> str | None:
    """A fact for the coach, in the result of set_reminder: this one lands near one they already have. Which, when,
    how many that makes on such a day. None when nothing is within REMINDER_NEAR_MIN, or the build is off for them.
    The coach decides what to do with it."""
    session = get_session()
    try:
        row = session.get(Reminder, reminder_id)
        user = session.get(User, user_id) if row else None
        if row is None or user is None or row.every_hours or not one_text_on(user):
            return None
        import reminder_season
        tz = _tz(user.user_timezone)
        mine, days = _minute_of_day(row.local_time), _days_of(row, tz)
        if mine is None:
            return None
        same_day = []
        for o in active_reminders(user_id, session):
            if o.id == row.id or o.every_hours or reminder_season.is_held(o):
                continue
            at = _minute_of_day(o.local_time)
            if at is None or not (_days_of(o, tz) & days):
                continue
            if not o.recur_days and not row.recur_days and (
                    o.fire_at.replace(tzinfo=timezone.utc).astimezone(tz).date()
                    != row.fire_at.replace(tzinfo=timezone.utc).astimezone(tz).date()):
                continue
            same_day.append((at, o))
        near = [(abs(at - mine), at, o) for at, o in same_day
                if abs(at - mine) <= int(getattr(config, "REMINDER_NEAR_MIN", 120))]
        if not near:
            return None
        gap, at, nearest = min(near, key=lambda x: (x[0], x[2].id))
        day = sorted(same_day + [(mine, row)], key=lambda x: (x[0], x[1].id))
        listed = ", ".join(f"{_fmt_time(o.local_time)} " + ("this one" if o.id == row.id else f"'{o.text[:50]}' (id={o.id})")
                           for _, o in day)
        where = "at the same time as" if gap == 0 else f"{gap} minutes {'before' if at < mine else 'after'}"
        window = int(getattr(config, "REMINDERS_ONE_TEXT_WINDOW_MIN", 45))
        return (f"On a day this goes out they now have {len(day)} reminders: {listed}. The nearest is '{nearest.text[:50]}' "
                f"(id={nearest.id}), {where} this one. If this belongs with one of those, put the line on that reminder "
                f"instead (update_reminder with its whole new text) and cancel this one (id={row.id}). Reminders due within "
                f"{window} minutes of each other go out as one text.")
    except Exception as e:  # noqa: BLE001 — the reminder is set either way
        logger.warning("REMINDER_NEARBY_NOTE_FAILED user=%s id=%s err=%s", user_id, reminder_id, e)
        return None
    finally:
        session.close()


def _companions(session, user, row: Reminder, now: datetime, tz: ZoneInfo) -> list:
    """The other reminders of theirs that go out in the same text as `row`, which is due now: the ones due already or
    within REMINDERS_ONE_TEXT_WINDOW_MIN. Never a water rhythm, the program's gym ping (it has its own rules for when
    it may go), one on hold, or one still waiting for the meal or workout it follows. A one-off is a ping they asked
    for at a named time: it is never sent early inside another text, only joined when it is already due."""
    if row.every_hours or not one_text_on(user):
        return []
    import reminder_season
    until = now + timedelta(minutes=int(getattr(config, "REMINDERS_ONE_TEXT_WINDOW_MIN", 45)))
    rows = (session.query(Reminder)
            .filter(Reminder.user_id == user.id, Reminder.active.is_(True), Reminder.id != row.id,
                    Reminder.every_hours.is_(None), Reminder.fire_at <= until)
            .order_by(Reminder.fire_at, Reminder.id).all())
    out = []
    for r in rows:
        if r.source == "program" or reminder_season.is_held(r) or now - r.fire_at > timedelta(hours=24):
            continue
        if r.fire_at > now and not r.recur_days:
            continue
        if r.fire_at > now and getattr(r, "follows", None) in FOLLOWS and follows_on(user) and _on_its_slot(r, tz):
            continue
        out.append(r)
    return out


def _many_fallback(rows: list) -> str:
    return "reminder: " + "; ".join(r.text for r in rows)


def _many_instruction(user, rows: list, day: str | None) -> str:
    tz = _tz(user.user_timezone)
    listed = "\n".join(f"- due {_fmt_local(r.fire_at, tz)}: \"{r.text}\"" for r in rows)
    n = len(rows)
    ask = (f"{n} reminders for them are due around now. Each one's purpose, as written when it was set up:\n{listed}\n"
           f"Write ONE text that carries all of them, in the order they happen, so they get one text and not {n}. "
           f"In your voice, no greeting, no explanation of why you are texting, under {20 + 12 * (n - 1)} words. If one "
           "is for a time later than now, say that time.")
    if day:
        ask += (" Their day so far is above. Where today's thread says something specific, use it instead of the "
                "generic words in a reminder, and never suggest something that contradicts what they told you. Leave "
                "out one that is plainly moot today (they already did it, or told you they won't).")
        if all(r.recur_days for r in rows):
            ask += (f" If every one of them is moot today, send nothing: reply with exactly `{SKIP_PREFIX} <the reason, "
                    "a few words>`. When in doubt, send it.")
    return ask


# ─── composing + firing ──────────────────────────────────────────────────────

# A reminder whose line IS a question with a pick answer goes out as a poll (2026-11-26, user
# 42: "got time for internship or research apps rn?" three times in words — this path had no
# poll). The model marks it in its TEXT — question, then a `POLL: a / b / c` line — not with a
# tool: reminder.compose shares the tool-less cached voice prefix with every other small call,
# and a tool would fork it. `_split_poll` is the only reader; a POLL line never reaches a phone.
_POLL_LINE_RE = re.compile(r"^[ \t]*POLL:[ \t]*(.*)$", re.I | re.M)


def _split_poll(text) -> tuple[str, list[str] | None]:
    """'u got time for apps rn?\nPOLL: yeah / not now / later' → (question, options). No POLL
    line, or one that isn't 2+ options under a one-line question → (the text without any POLL
    line, None)."""
    raw = str(text or "")
    m = _POLL_LINE_RE.search(raw)
    if not m:
        return raw.strip(), None
    question = " ".join(_POLL_LINE_RE.sub("", raw).split())
    options = [o for o in (" ".join(x.split()) for x in m.group(1).split(" / ")) if o]
    if not question or len(options) < 2 or len(_POLL_LINE_RE.findall(raw)) != 1:
        return question, None
    return question, options


def _poll_ok(user, row: Reminder) -> bool:
    """May THIS reminder go out as a poll: not a standing interval ping, the flag, and
    polls.proactive_ok (send_poll covers them, setup done, iMessage, they tap polls, room
    under the open cap)."""
    if row.every_hours or not getattr(config, "REMINDER_POLL_ENABLED", True):
        return False
    try:
        from polls import proactive_ok
        return proactive_ok(user.id)
    except Exception as e:  # noqa: BLE001 — unknown → words
        logger.warning("REMINDER_POLL_CHECK_FAILED user=%s id=%s err=%s", user.id, getattr(row, "id", None), e)
        return False


SKIP_PREFIX = "SKIP:"
DAY_CONTEXT_MESSAGES = 14


def _day_context(user, row: Reminder) -> str | None:
    """What the coach knows about their day when a reminder fires: the recent thread with times, and what they have
    logged today. None when there is nothing to show. Never raises."""
    if not getattr(config, "REMINDER_SEES_THE_DAY_ENABLED", False):
        return None
    try:
        from models import Meal, Message, Workout
        from timefmt import local_day_bounds
        tz = _tz(user.user_timezone)
        fmt = lambda dt: dt.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%a %-I:%M%p").replace("AM", "am").replace("PM", "pm")
        session = get_session()
        try:
            since = _naive_utcnow() - timedelta(hours=18)
            msgs = (session.query(Message).filter(Message.user_id == user.id, Message.created_at >= since,
                                                  Message.message_type.notin_(("water_reminder",)))
                    .order_by(Message.created_at.desc()).limit(DAY_CONTEXT_MESSAGES).all())
            d0, d1 = local_day_bounds(user)
            meals = (session.query(Meal).filter(Meal.user_id == user.id, Meal.deleted_at.is_(None),
                                                Meal.eaten_at >= d0, Meal.eaten_at < d1).order_by(Meal.eaten_at).all())
            works = (session.query(Workout).filter(Workout.user_id == user.id, Workout.deleted_at.is_(None),
                                                   Workout.completed.is_(True), Workout.date >= d0, Workout.date < d1).all())
        finally:
            session.close()
        lines = []
        if msgs:
            lines.append("Their thread, most recent last:")
            for m in reversed(msgs):
                who = "THEM" if m.direction == "in" else "YOU"
                lines.append(f"- {fmt(m.created_at)} {who}: {' '.join((m.body or '').split())[:180]}")
        lines.append("Logged today: " + ("; ".join(f"{fmt(m.eaten_at)} {' '.join((m.description or '').split())[:60]}"
                                                   for m in meals) if meals else "no food yet"))
        if works:
            lines.append("Training logged today: " + "; ".join((w.workout_type or "session") for w in works))
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        logger.warning("REMINDER_DAY_CONTEXT_FAILED user=%s id=%s err=%s", getattr(user, "id", None), row.id, e)
        return None


def _compose(user, row: Reminder, also: list | None = None) -> str:
    """One short line in the coach's voice that does exactly what they asked. Any
    failure → the plain line; the promise is kept either way. When the reminder may go out
    as a poll (_poll_ok) the line can come back as 'question\nPOLL: a / b / c' — _fire_one
    splits it; otherwise any POLL line is dropped here."""
    fallback = f"Reminder: {row.text}"
    in_block = _program_block_note(user, row)
    if in_block:
        fallback += f" — after {in_block[0]}, you're out at {in_block[1]}"
    if also:
        # One text for every reminder due around now (REMINDERS_ONE_TEXT_ENABLED): `row` and the ones in `also`.
        fallback = _many_fallback([row] + list(also))
    try:
        from agent_loop import _join_text, _voice_prompt, stable_cache_control
        from cost_tracking import track
        from llm_client import make_client
        tz = _tz(user.user_timezone)
        now_local = datetime.now(tz).strftime("%A %b %-d, %-I:%M%p").replace("AM", "am").replace("PM", "pm")
        # The SAME bytes as every other site (_voice_prompt already starts with identity)
        # so a water ping reads the warm voice-prompt entry instead of writing its own.
        system = [
            {"type": "text", "text": _voice_prompt(), "cache_control": stable_cache_control()},
            {"type": "text", "text": f"Their name: {user.name}. It's {now_local} their time."},
        ]
        from plain_voice import prompt_block as _plain_voice_block
        _pv = _plain_voice_block(user)
        if _pv:
            system.append({"type": "text", "text": _pv})
        day = _day_context(user, row)
        if day:
            system.append({"type": "text", "text": "## THEIR DAY SO FAR (from the log and the thread)\n" + day})
        import reminder_season
        _season = (reminder_season.season_line(user, datetime.now(tz).date())
                   if reminder_season.enabled() and (row.recur_days or row.every_hours) else None)
        if _season:
            system.append({"type": "text", "text": "## THEIR SCHOOL YEAR\n" + _season})
        _origin = (reminder_season.origin(user, row)
                   if reminder_season.enabled() and (row.recur_days or row.every_hours) else None)
        if _origin:
            system.append({"type": "text", "text": "## WHERE THIS REMINDER CAME FROM\n" + _origin})
        try:
            import coaching_scope
            _scope = coaching_scope.note(user).strip()
            if _scope:
                system.append({"type": "text", "text": _scope})
        except Exception:  # noqa: BLE001
            pass
        instruction = (
            f"Earlier they asked you to remind them: \"{row.text}\". It's time. Send that reminder "
            f"now — ONE short line in your voice that does exactly that. No preamble, no "
            f"explanation of why you're texting, no greeting, no question unless it's the natural "
            f"way to say it. Under 20 words."
        )
        if in_block:
            instruction += (
                f" Right now they're in '{in_block[0]}' until {in_block[1]} — still send it (a reminder mid-class "
                f"is welcome), but as a heads-up for after, not 'go now': e.g. 'legs after {in_block[0]}, "
                f"ur out at {in_block[1]}'. One line, nothing nagging."
            )
        if day:
            # The row's text was written when the reminder was set up, before today existed. It is the PURPOSE, not
            # the script: a first version that only added "adapt if needed" still sent "eggs or chicken, broccoli"
            # to someone who had told the coach exactly what she packed (live check, 2 of 2).
            instruction = (
                f"A reminder is due now. Its purpose, as written when it was set up (before today): \"{row.text}\". "
                "Their day so far is above. Write the reminder for TODAY: ONE short line in your voice, under 20 "
                "words, no greeting. Where today's thread says something specific, use it instead of the generic "
                "words in the reminder: they told you the food they packed or plan to eat, so name THAT food and "
                "drop the generic food list; they moved the session, so say the new time. Never suggest something "
                "that contradicts what they told you. If nothing today bears on it, keep the reminder's own words.")
            if row.recur_days or row.every_hours:
                instruction += (
                    f" This is a repeating reminder. If today it is plainly moot (they already did it, ate that meal, or "
                    f"told you they won't or can't today), send nothing: reply with exactly `{SKIP_PREFIX} <the reason, "
                    "a few words>` and it is skipped this once. When in doubt, send it.")
                if reminder_season.enabled():
                    instruction += reminder_season.INSTRUCTION
        if row.every_hours:
            instruction += (
                f" This one is a standing ping they get every {row.every_hours} hours, not a one-off: "
                f"a few words, no question, no explanation, and not the same wording every time."
            )
        poll_ok = _poll_ok(user, row) and not also
        if also:
            instruction = _many_instruction(user, [row] + list(also), day)
        if poll_ok:
            instruction += (
                " ONE exception to the single line: if — and only if — the reminder is itself a "
                "question they answer with a pick (a yes or no, a did-you, a when), write the question "
                "on the first line and add a second line `POLL: a / b / c` with 2 or 3 short options in "
                "your voice (e.g. `POLL: yeah / not now / later tonight`) — it goes out as a tappable "
                "poll under the question. A reminder that tells them to do something ('go run', "
                "'creatine time') is not a poll: one line, no POLL line."
            )
        client = make_client()
        from cache_keepalive import note as keepalive_note
        keepalive_note("reminder.compose", model=config.AGENT_LOOP_MODEL, system=system,
                       thinking={"type": "adaptive"}, output_config={"effort": "low"})
        # Opus 5.5: thinking always on and counted in max_tokens — effort low keeps it
        # short; the cap has room for reasoning + a <20-word line.
        resp = client.messages.create(model=config.AGENT_LOOP_MODEL, max_tokens=800,
                                      thinking={"type": "adaptive"}, output_config={"effort": "low"},
                                      system=system, messages=[{"role": "user", "content": instruction}])
        try:
            track(user.id, "reminder.compose", config.AGENT_LOOP_MODEL, resp)
        except Exception as e:  # noqa: BLE001
            logger.warning("REMINDER_COST_TRACK_FAILED user=%s err=%s", user.id, e)
        if getattr(resp, "stop_reason", None) == "max_tokens":
            logger.warning("REMINDER_COMPOSE_TRUNCATED user=%s id=%s", user.id, row.id)
            return fallback
        raw = (_join_text(resp.content) or "").strip()
        # Live 2026-11-20 (user 42, id 57): the line came back wrapped in a tool-call
        # element and went out verbatim. One lone invoke → its text; XML in prose → the
        # plain fallback. Never the wrapper.
        from agent_tools import has_leaked_tool_xml, unwrap_leaked_tool_xml
        text = raw
        if has_leaked_tool_xml(raw):
            text = unwrap_leaked_tool_xml(raw)
            if text:
                logger.info("REMINDER_COMPOSE_TOOL_XML_UNWRAPPED user=%s id=%s text=%r", user.id, row.id, text[:80])
            else:
                logger.warning("REMINDER_COMPOSE_TOOL_XML_FALLBACK user=%s id=%s raw=%r", user.id, row.id, raw[:120])
                return fallback
        if not poll_ok and _POLL_LINE_RE.search(text or ""):
            text = _split_poll(text)[0]
        if text and not text.startswith(SKIP_PREFIX) and not text.upper().startswith("HOLD:") and not _POLL_LINE_RE.search(text):
            # Read once more against what the coach knows (second_look.py). Live 2026-12-15 (user 128): "Gym time:
            # chicken thighs first, then a 30-minute pull session before English at 3:30", English being 19 entries on
            # her calendar she has never mentioned.
            try:
                import second_look
                text = second_look.check(user.id, text, "reminder") or text
            except Exception as e:  # noqa: BLE001
                logger.warning("REMINDER_SECOND_LOOK_FAILED user=%s id=%s err=%s", user.id, row.id, e)
        return text or fallback
    except Exception as e:  # noqa: BLE001 — never lose the promise to a model error
        logger.warning("REMINDER_COMPOSE_FAILED user=%s id=%s err=%s", user.id, row.id, e)
        return fallback


def fire_due(now: datetime | None = None) -> int:
    """Scheduler sweep: send every active reminder whose fire_at has passed. Recurring
    ones re-arm; one-offs deactivate. Returns the number sent."""
    if not config.REMINDERS_ENABLED:
        return 0
    now = now or _naive_utcnow()
    try:
        follow_logged(now)          # one that follows a meal or workout just logged may be due in this same sweep
    except Exception as e:  # noqa: BLE001 — the sends below never wait on it
        logger.error("REMINDER_FOLLOW_SWEEP_FAILED err=%s", e, exc_info=True)
    session = get_session()
    try:
        due = (session.query(Reminder)
               .filter(Reminder.active.is_(True), Reminder.fire_at <= now)
               .order_by(Reminder.fire_at).all())
        ids = [r.id for r in due]
    finally:
        session.close()
    sent = 0
    for rid in ids:
        try:
            if _fire_one(rid, now):
                sent += 1
        except Exception as e:  # noqa: BLE001 — one bad row must not block the rest
            logger.error("REMINDER_FIRE_FAILED id=%s err=%s", rid, e, exc_info=True)
    try:
        rearm_bailed_gym_reminders(now)
    except Exception as e:  # noqa: BLE001
        logger.error("REMINDER_GYM_REARM_FAILED err=%s", e, exc_info=True)
    return sent


_GYM_REMINDER_RE = re.compile(r"\b(gym|work ?out|lift(?:ing)?|train(?:ing)?|session|rsf|run)\b", re.I)


def rearm_bailed_gym_reminders(now: datetime | None = None) -> int:
    """A one-off "go to the gym" reminder that fired and was NOT followed by a workout
    session within REMINDER_GYM_REARM_AFTER_H hours re-arms once for the same local time
    tomorrow (source='rearm'), so the coach's "go tomorrow" is a row in REMINDERS, not a
    sentence. Live 2026-10-17 22:42 (user 40): "go tomorrow, it's on the books" — the
    reminder was one-off and inactive, nothing was on the books. Never re-arms a re-arm
    (one extra chance, not a nag), never when a session did start, never when an
    equivalent active reminder already exists. Returns the number created."""
    if not getattr(config, "REMINDER_GYM_REARM_ENABLED", True):
        return 0
    now = now or _naive_utcnow()
    after_h = float(getattr(config, "REMINDER_GYM_REARM_AFTER_H", 3))
    lo, hi = now - timedelta(hours=24), now - timedelta(hours=after_h)
    created = 0
    session = get_session()
    try:
        from models import WorkoutSession
        rows = (session.query(Reminder)
                .filter(Reminder.active.is_(False), Reminder.recur_days.is_(None), Reminder.every_hours.is_(None),
                        Reminder.cancelled_at.is_(None), Reminder.last_sent_at.isnot(None),
                        Reminder.last_sent_at >= lo, Reminder.last_sent_at <= hi,
                        Reminder.source != "rearm", Reminder.local_time.isnot(None)).all())
        todo = []
        for r in rows:
            if not _GYM_REMINDER_RE.search(r.text or ""):
                continue
            started = (session.query(WorkoutSession.id)
                       .filter(WorkoutSession.user_id == r.user_id, WorkoutSession.started_at.isnot(None),
                               WorkoutSession.started_at >= r.last_sent_at).first())
            if started:
                continue
            dup = (session.query(Reminder.id)
                   .filter(Reminder.user_id == r.user_id, Reminder.active.is_(True), Reminder.text == r.text).first())
            if dup:
                continue
            todo.append((r.id, r.user_id, r.text, r.local_time))
    finally:
        session.close()
    for rid, uid, text, local_time in todo:
        res = create_reminder(uid, text, local_time, date_str="tomorrow", source="rearm")
        if "error" in res:
            logger.info("REMINDER_GYM_REARM_SKIPPED user=%s from=%s err=%s", uid, rid, res["error"])
            continue
        created += 1
        logger.info("REMINDER_GYM_REARMED user=%s from=%s new=%s fire_at=%s text=%r", uid, rid, res["id"], res["fire_at"], text[:60])
    return created


_EXAM_TITLE_RE = re.compile(r"\b(?:exam|midterm|finals?|quiz|test)\b", re.I)


def _block_is_exam(b: dict) -> bool:
    """events.current_blocks carries is_exam (schedule._is_deadline's judgement — a class with a
    '(friday = quiz)' note is an exam only on Friday); a block without the key (older callers,
    stubs) keeps the title regex."""
    if getattr(config, "EXAM_GATE_TITLE_AWARE_ENABLED", True) and "is_exam" in b:
        return bool(b["is_exam"])
    return bool(_EXAM_TITLE_RE.search(b.get("title") or ""))


def _interval_gate(user, now: datetime, row: Reminder | None = None, session=None) -> dict:
    """Why an interval (water) ping should wait, and until when:
      {"reason": None}                              → fire
      {"reason": "quiet_hours", "until": None}      → overnight, re-arm to the grid
      {"reason": "exam"|"calendar_block", "until": block_end}
    `now` is naive UTC. Inert ({"reason": None}) unless WATER_REMINDER_GATES_ENABLED.

    v1 reused the heartbeat's gate: a block ONGOING OR STARTING WITHIN 90 MIN deferred the
    ping to the next grid slot, whatever the block was. Live 2026-10-27 (user 77): asked for
    water every 2h at 11:47; Phys 111A lab 12–7pm then a 7–8pm discussion → every slot from
    1pm slid, first ping at 9pm. v2 (INTERVAL_GATE_V2_ENABLED):
      - ongoing only — a one-line ping needs no runway;
      - a block of INTERVAL_GATE_LONG_BLOCK_MIN or more (a lab, a shift, a study block) does
        NOT gate — a water nudge during it is the point; shorter blocks (a lecture, a
        meeting) still do;
      - an exam/midterm/final/quiz title always gates, whatever the length;
      - a ping that has been deferred INTERVAL_GATE_MAX_DEFER_H hours (row.deferred_since)
        fires through a short block anyway — never through quiet hours or an exam.
    The caller re-arms a calendar gate to block_end + INTERVAL_GATE_CATCHUP_MIN (not the next
    grid slot) — see _fire_one."""
    none = {"reason": None, "until": None}
    if not config.WATER_REMINDER_GATES_ENABLED or user is None:
        return none
    try:
        from heartbeat import _in_standing_quiet_hours
        # `session` lets the layered wake model see TODAY's observed wake (a text, a tapback, a
        # card open) and their usual one. Without it the window ends at the stated wake+15, so a
        # slot anchored on the wake minute was quiet every day (live 2026-10-27, user 51: texted
        # at 11:01, the 12:30 water slot — his stated wake — gated quiet_hours, pushed to 14:30).
        if _in_standing_quiet_hours(user, now=now, session=session):
            return {"reason": "quiet_hours", "until": None}
    except Exception as e:  # noqa: BLE001 — a gate import/eval failure must never drop the ping
        logger.warning("INTERVAL_GATE_QUIET_FAILED user=%s err=%s", getattr(user, "id", None), e)
    if getattr(config, "WATER_LIVE_CONVERSATION_GATE_ENABLED", False) and session is not None:
        # They are texting right now: wait until the conversation has been quiet for a few minutes.
        try:
            from models import Message
            last_in = (session.query(Message.created_at)
                       .filter(Message.user_id == user.id, Message.direction == "in")
                       .order_by(Message.created_at.desc()).first())
            hold = timedelta(minutes=int(getattr(config, "WATER_LIVE_CONVERSATION_MIN", 15)))
            if last_in and last_in[0] and timedelta(0) <= (now - last_in[0]) < hold:
                # _catchup_fire_at adds INTERVAL_GATE_CATCHUP_MIN on top of `until`
                until = last_in[0] + hold - timedelta(minutes=int(getattr(config, "INTERVAL_GATE_CATCHUP_MIN", 5)))
                return {"reason": "live_conversation", "until": max(until, now)}
        except Exception as e:  # noqa: BLE001 — a gate failure must never drop the ping
            logger.warning("INTERVAL_GATE_LIVE_FAILED user=%s err=%s", getattr(user, "id", None), e)
    if not getattr(config, "INTERVAL_GATE_V2_ENABLED", True):
        try:
            from events import calendar_block_soon
            if calendar_block_soon(user.id, now=now):
                return {"reason": "calendar_block", "until": None}
        except Exception as e:  # noqa: BLE001
            logger.warning("INTERVAL_GATE_CALENDAR_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return none
    try:
        from events import current_blocks
        blocks = current_blocks(user.id, now=now)
    except Exception as e:  # noqa: BLE001
        logger.warning("INTERVAL_GATE_CALENDAR_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return none
    if not blocks:
        return none
    exam = next((b for b in blocks if _block_is_exam(b)), None)
    if exam:
        return {"reason": "exam", "until": exam["end"]}
    long_min = int(getattr(config, "INTERVAL_GATE_LONG_BLOCK_MIN", 120))
    short = [b for b in blocks if b["minutes"] < long_min]
    if not short:
        return none                                   # only long blocks → a nudge during it is the point
    since = getattr(row, "deferred_since", None) if row is not None else None
    max_h = float(getattr(config, "INTERVAL_GATE_MAX_DEFER_H", 4))
    if since and (now - since) >= timedelta(hours=max_h):
        logger.info("INTERVAL_GATE_MAX_DEFER_OVERRIDE user=%s id=%s deferred_since=%s block=%r",
                    getattr(user, "id", None), getattr(row, "id", None), since, short[0]["title"][:40])
        return none
    until = max(b["end"] for b in short)
    return {"reason": "calendar_block", "until": until}


def _interval_gate_reason(user, now: datetime, row: Reminder | None = None, session=None) -> str | None:
    """Back-compat: the reason only (defer) or None (fire)."""
    return _interval_gate(user, now, row, session=session)["reason"]


def _catchup_fire_at(user, row: Reminder, tz: ZoneInfo, now: datetime, until: datetime | None,
                     session=None) -> datetime | None:
    """Where a gated ping lands: just after the block (or the quiet window) ends, if that
    comes before the next grid slot and isn't quiet hours; else the next grid slot."""
    grid = _next_for_row(user, row, tz, after=now)
    if not until:
        return grid
    cand = until + timedelta(minutes=int(getattr(config, "INTERVAL_GATE_CATCHUP_MIN", 5)))
    if cand <= now or (grid is not None and cand >= grid):
        return grid
    try:
        from heartbeat import _in_standing_quiet_hours
        if _in_standing_quiet_hours(user, now=cand, session=session):
            return grid
    except Exception:  # noqa: BLE001
        return grid
    return cand


def _send_demo_links_once(user, row: Reminder) -> bool:
    """The first time a reminder that names library movements fires, a second bubble carries
    the verified how-to clips (exercise_demos: PT channels, about a minute each); the demos
    are then marked seen so no later fire repeats them. Live 2026-10-27 (user 77): the 2pm
    posture break went out as a line, he asked for reference videos, the coach searched and
    said "couldn't pull links". Fail-open, flag-gated; never affects the reminder itself."""
    if not getattr(config, "REMINDER_DEMO_LINKS_ENABLED", True) or not config.EXERCISE_DEMOS_ENABLED:
        return False
    try:
        from exercise_demos import demo_links_for_reminder, mark_demos_seen, _resolve
        from sms import send_sms
        demos = demo_links_for_reminder(user, row.text)
        if not demos:
            return False
        lines = "\n".join(f"{cap_first(name)}\n{url}" for name, url in demos.items())
        send_sms(user.phone, f"How-to clips, about a minute each:\n{lines}", user_id=user.id, message_type="reminder")
        keys = [k for k in (_resolve(n) for n in demos) if k]
        mark_demos_seen(user.id, keys)
        logger.info("REMINDER_DEMO_LINKS_SENT user=%s id=%s keys=%s", user.id, row.id, keys)
        return True
    except Exception as e:  # noqa: BLE001 — the clips are extra; the reminder already went
        logger.warning("REMINDER_DEMO_LINKS_FAILED user=%s id=%s err=%s", getattr(user, "id", None), row.id, e)
        return False


def _first_slot_waits_for_briefing(user, row: Reminder, session, now: datetime) -> bool:
    """The day's FIRST water slot yields to a morning briefing that is still owed — the
    briefing carries "big glass of water first" and IS that ping (founder 2026-10-29). A
    7:00 waker's GIF lands at 7:15 and the briefing tick at ~7:30: without this the GIF
    goes first and the fold never has anything to fold. Only the first slot of the local
    day, only while _morning_open_signal still renders (nobody has talked since they woke
    and the window is open), only when the daily briefing is on. Fail-open → False."""
    if not (getattr(config, "BRIEFING_WATER_ENABLED", True)
            and getattr(config, "BRIEFING_WATER_FOLDS_FIRST_PING_ENABLED", True)
            and config.CALENDAR_ASSISTANT_ENABLED and config.CALENDAR_DAILY_BRIEFING_ENABLED):
        return False
    try:
        from water_gif import is_water_row
        if not is_water_row(row):
            return False
        from timefmt import local_day_bounds
        d0, _d1 = local_day_bounds(user, now=now.replace(tzinfo=timezone.utc))
        if row.last_sent_at is not None and row.last_sent_at >= d0:
            return False                                   # not the first slot of the day
        from heartbeat import _morning_open_signal
        return _morning_open_signal(user, session, now=now) is not None
    except Exception as e:  # noqa: BLE001
        logger.warning("WATER_BRIEFING_WAIT_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return False


def fold_first_water_slot(user_id: int, *, now: datetime | None = None) -> int:
    """The morning briefing just told them "big glass of water first" — that IS the day's
    first water ping (founder 2026-10-29). Every active water row (water_gif.is_water_row)
    whose pending slot is already due or lands within one interval of `now` moves to the
    grid slot after it; a slot further out (a catch-up already past the next slot) stays.
    Returns the number of rows moved. `now` naive UTC."""
    from water_gif import is_water_row
    now = now or _naive_utcnow()
    session = get_session()
    moved = 0
    try:
        rows = (session.query(Reminder)
                .filter(Reminder.user_id == user_id, Reminder.active.is_(True), Reminder.every_hours.isnot(None))
                .all())
        for row in rows:
            if not is_water_row(row) or row.fire_at is None:
                continue
            if row.fire_at > now + timedelta(hours=int(row.every_hours)):
                continue
            user = session.get(User, user_id)
            tz = _tz(user.user_timezone if user else None)
            nxt = _next_for_row(user, row, tz, after=max(now, row.fire_at))
            if not nxt:
                continue
            logger.info("WATER_FIRST_SLOT_FOLDED user=%s id=%s was=%s now=%s", user_id, row.id, row.fire_at, nxt)
            row.fire_at = nxt
            row.deferred_since = None
            moved += 1
        if moved:
            session.commit()
        return moved
    finally:
        session.close()


def _program_slot_today_utc(user, row: Reminder, tz: ZoneInfo, now: datetime) -> datetime | None:
    """Today's scheduled instant for a weekly program row (local_time on the local day of
    `now`), naive UTC — the lateness reference once fire_at has been re-armed by a gate."""
    hm = parse_local_time(row.local_time)
    if hm is None:
        return None
    local_now = now.replace(tzinfo=timezone.utc).astimezone(tz)
    slot = local_now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    return slot.astimezone(timezone.utc).replace(tzinfo=None)


_GYM_BLOCK_RE = re.compile(r"\b(gym|rsf|lift(?:ing)?|workout|training|push day|pull day|leg day|legs)\b", re.I)


def _program_block_note(user, row: Reminder) -> tuple[str, str] | None:
    """('CE 93 lecture', '5pm') when a program 'gym' ping is going out while a saved class /
    work block covers now — the ping still goes (founder 2026-11-04: "even in class it's nice
    to get reminders"), phrased as a heads-up for after. None otherwise. Fail-open."""
    if row.every_hours or row.source != "program" or not getattr(config, "PROGRAM_REMINDER_CLASS_NOTE_ENABLED", True):
        return None
    session = get_session()
    try:
        now = _naive_utcnow()
        tz = _tz(user.user_timezone)
        try:
            from schedule import _timed_events
            from events import event_end
            rows = _timed_events(user.id, session, now, now + timedelta(minutes=1))
        except Exception as e:  # noqa: BLE001
            logger.warning("PROGRAM_BLOCK_NOTE_FAILED user=%s err=%s", getattr(user, "id", None), e)
            return None
        best = None
        for ev in rows:
            label = (getattr(ev, "title", None) or getattr(ev, "raw_text", None) or "").strip()
            if not label or _GYM_BLOCK_RE.search(label) or ev.occurred_at > now:
                continue
            end = event_end(ev)
            if best is None or end > best[1]:
                best = (label, end)
        if not best:
            return None
        end_local = best[1].replace(tzinfo=timezone.utc).astimezone(tz)
        return (best[0][:40], _fmt_time(end_local.strftime("%H:%M")))
    finally:
        session.close()


def _program_ping_waits_for_briefing(user, row: Reminder, session, now: datetime) -> bool:
    """The program's "gym" ping yields while the morning briefing is still owed (live
    2026-10-30, user 77): a fired `reminder` is a PROACTIVE type, so a ping that lands before
    the briefing tick arms the anti-stack gate for 180 min and the 90-min morning window closes
    with no briefing. Only source='program' weekly rows (user-asked reminders named their time),
    only while _morning_open_signal still renders (window open, nobody has talked since they
    woke — a sent briefing or their text closes it), only with the heartbeat on. Fail-open → False."""
    if not (getattr(config, "PROGRAM_REMINDER_YIELDS_TO_BRIEFING_ENABLED", True)
            and getattr(config, "HEARTBEAT_ENABLED", True)):
        return False
    if row.every_hours or row.source != "program":
        return False
    try:
        from heartbeat import _morning_open_signal
        return _morning_open_signal(user, session, now=now) is not None
    except Exception as e:  # noqa: BLE001
        logger.warning("PROGRAM_BRIEFING_WAIT_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return False


def fold_held_program_ping(user_id: int, *, now: datetime | None = None) -> int:
    """The morning briefing just went out and it names today's session: a program "gym" ping
    that was HELD for it (deferred_since set today by _program_ping_waits_for_briefing) is
    covered — today's occurrence is skipped, the row re-arms to its next program day. A ping
    that was never held (its slot is still ahead) is left alone: a 7:30 briefing and the 8:00
    "gym" are the normal day. Returns the number of rows folded. `now` naive UTC."""
    if not getattr(config, "PROGRAM_REMINDER_YIELDS_TO_BRIEFING_ENABLED", True):
        return 0
    now = now or _naive_utcnow()
    session = get_session()
    folded = 0
    try:
        rows = (session.query(Reminder)
                .filter(Reminder.user_id == user_id, Reminder.active.is_(True), Reminder.source == "program",
                        Reminder.every_hours.is_(None), Reminder.deferred_since.isnot(None))
                .all())
        if not rows:
            return 0
        user = session.get(User, user_id)
        tz = _tz(user.user_timezone if user else None)
        from timefmt import local_day_bounds
        d0, d1 = local_day_bounds(user, now=now.replace(tzinfo=timezone.utc))
        for row in rows:
            if not (d0 <= row.deferred_since < d1) or row.fire_at is None or not (d0 <= row.fire_at < d1):
                continue                                   # a hold from another day: not ours to fold
            nxt = _next_for_row(user, row, tz, after=max(now, row.fire_at))
            if not nxt:
                continue
            logger.info("PROGRAM_PING_FOLDED user=%s id=%s was=%s now=%s", user_id, row.id, row.fire_at, nxt)
            row.fire_at = nxt
            row.deferred_since = None
            folded += 1
        if folded:
            session.commit()
        return folded
    finally:
        session.close()


QUIET_CHECKIN_TYPE = "reminder_checkin"


def _quiet_days(user, session, now: datetime) -> float | None:
    try:
        from stale_skip import days_quiet
        return days_quiet(user, session, now=now)
    except Exception as e:  # noqa: BLE001 — never touch a reminder on the gate
        logger.warning("REMINDER_QUIET_GATE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


def _quiet_checkin_due(user, session, now: datetime) -> bool:
    """Silent longer than REMINDER_MAX_QUIET_DAYS (last text / tapback / card open) and no
    check-in sent in the last REMINDER_QUIET_CHECKIN_EVERY_DAYS. A brand-new account with
    nothing on record is never quiet."""
    if not getattr(config, "REMINDER_QUIET_CHECKIN_ENABLED", True):
        return False
    limit = float(getattr(config, "REMINDER_MAX_QUIET_DAYS", 3))
    if limit <= 0:
        return False
    dq = _quiet_days(user, session, now)
    if dq is None or dq <= limit:
        return False
    every = float(getattr(config, "REMINDER_QUIET_CHECKIN_EVERY_DAYS", 14))
    last = (session.query(Message.created_at)
            .filter(Message.user_id == user.id, Message.direction == "out", Message.message_type == QUIET_CHECKIN_TYPE)
            .order_by(Message.created_at.desc()).first())
    if last and last[0] and (now - last[0].replace(tzinfo=None)) < timedelta(days=every):
        # Asked not long ago. With quiet_pings on, that only counts for THIS silence: someone who showed up after
        # the ask and has gone quiet again is asked again at the limit, not left for the rest of the window
        # (live 2026-12-12, user 77: asked 11-29, texted 11-30, then 80 pings a week with the next ask due 12-13).
        try:
            import quiet_pings
            ask_age = (now - last[0].replace(tzinfo=None)).total_seconds() / 86400.0
            if quiet_pings.enabled() and dq < ask_age:
                return True
        except Exception as e:  # noqa: BLE001
            logger.warning("QUIET_PINGS_ASK_CHECK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return False
    return True


def _quiet_checkin_text(row: Reminder) -> str:
    if row.every_hours:
        what = "the water pings"
    elif row.source == "program":
        what = "the gym pings"
    else:
        what = f"the '{row.text}' reminders"
    return f"Been a min. Still want {what}? 👍 and they stay, say stop and they're gone"


def _fire_one(rid: int, now: datetime) -> bool:
    from sms import send_sms
    session = get_session()
    try:
        row = session.get(Reminder, rid)
        if not row or not row.active or row.fire_at > now:
            return False
        user = session.get(User, row.user_id)
        tz = _tz(user.user_timezone if user else None)
        # Stale by more than a day (container down, row seeded in the past): re-arm
        # rather than send a reminder about a moment that's long gone.
        if now - row.fire_at > timedelta(hours=24):
            logger.warning("REMINDER_STALE_SKIPPED id=%s user=%s fire_at=%s", rid, row.user_id, row.fire_at)
            nxt = _next_for_row(user, row, tz, after=now)
            row.fire_at, row.active = (nxt, True) if nxt else (row.fire_at, False)
            session.commit()
            return False
        # On hold because its reason is over (reminder_season.py): it waits for its date, then goes as usual.
        import reminder_season
        if reminder_season.is_held(row) and not reminder_season.release_due(row, now):
            nxt = _next_for_row(user, row, tz, after=max(now, row.held_until or now))
            row.fire_at = nxt or row.fire_at
            session.commit()
            logger.info("REMINDER_GATED user=%s id=%s reason=held next=%s", row.user_id, rid, row.fire_at)
            return False
        if not user or not user.active or getattr(user, "opted_out", False):
            logger.info("REMINDER_SKIPPED id=%s user=%s reason=%s", rid, row.user_id,
                        "opted_out" if user and getattr(user, "opted_out", False) else "inactive")
            row.active = False
            session.commit()
            return False
        # A hold the coach set that covers reminders (ping_control.hold_texts): this occurrence waits for the
        # end of the hold, or is skipped for today when that would be hours late.
        try:
            import ping_control
            held_to = ping_control.held_reminder_fire_at(user, row, now, lambda after: _next_for_row(user, row, tz, after=after))
        except Exception as e:  # noqa: BLE001 — a failed check sends the reminder as usual
            logger.warning("REMINDER_HOLD_CHECK_FAILED user=%s id=%s err=%s", row.user_id, rid, e)
            held_to = None
        if held_to is not None:
            row.fire_at = held_to
            session.commit()
            logger.info("REMINDER_GATED user=%s id=%s reason=texts_on_hold next=%s", row.user_id, rid, held_to)
            return False
        # The program's standing "gym" ping (source='program') is code's own rhythm, not a time
        # they asked for: it honours the quiet window. Live 2026-10-28 (user 77): "gym time" at
        # 08:00 while he slept till 11:20. Lands at quiet-end + catch-up when that is within
        # PROGRAM_REMINDER_QUIET_CATCHUP_MIN of its slot (usually up ~9 → 9:20), else this
        # occurrence is skipped (a 3.5h-late "gym time" is noise, not a reminder).
        if True:
            # The coach has gone silent on them (gone_quiet.py): no reminder goes either, theirs included (founder
            # 2026-12-09: "silence this too unless the user responds"). Each occurrence is skipped and the row
            # re-armed, so their reminders pick up again the moment they text.
            try:
                import gone_quiet
                silent = gone_quiet.is_silent(user)
            except Exception:  # noqa: BLE001
                silent = False
            if silent:
                nxt = _next_for_row(user, row, tz, after=now)
                row.fire_at, row.active = (nxt, True) if nxt else (row.fire_at, False)
                session.commit()
                logger.info("REMINDER_GATED user=%s id=%s reason=gone_quiet next=%s", row.user_id, rid,
                            row.fire_at if row.active else None)
                return False
        # They went quiet and their repeating pings were stopped, and they were told (quiet_pings.py). Each
        # occurrence is skipped and the row re-armed; anything from them since lifts it right here.
        try:
            import quiet_pings
            stopped = quiet_pings.holds(user, row, session, now)
        except Exception as e:  # noqa: BLE001 — a failed check sends the reminder as usual
            logger.warning("QUIET_PINGS_CHECK_FAILED user=%s id=%s err=%s", row.user_id, rid, e)
            stopped = False
        if stopped:
            nxt = _next_for_row(user, row, tz, after=now)
            row.fire_at, row.active = (nxt, True) if nxt else (row.fire_at, False)
            session.commit()
            logger.info("REMINDER_GATED user=%s id=%s reason=pings_stopped next=%s", row.user_id, rid,
                        row.fire_at if row.active else None)
            return False
        if not row.every_hours and row.source == "program":
            from training_pause import is_paused
            if is_paused(user, now):
                # They told the coach they're out (sick / away / exams): no "gym time" till it lapses.
                nxt = _next_for_row(user, row, tz, after=now)
                row.fire_at, row.active = (nxt, True) if nxt else (row.fire_at, False)
                session.commit()
                logger.info("REMINDER_GATED user=%s id=%s reason=training_paused next=%s", row.user_id, rid,
                            row.fire_at if row.active else None)
                return False
        if (not row.every_hours and row.source == "program"
                and getattr(config, "PROGRAM_REMINDER_QUIET_GATE_ENABLED", True)):
            try:
                from heartbeat import _in_standing_quiet_hours, quiet_end_utc
                quiet = _in_standing_quiet_hours(user, now=now, session=session)
            except Exception as e:  # noqa: BLE001 — never drop the ping on a gate failure
                logger.warning("PROGRAM_GATE_QUIET_FAILED user=%s err=%s", user.id, e)
                quiet = False
            if quiet:
                until = quiet_end_utc(user, session, now=now)
                cand = (until + timedelta(minutes=int(getattr(config, "INTERVAL_GATE_CATCHUP_MIN", 5)))
                        if until else None)
                late_ok = timedelta(minutes=int(getattr(config, "PROGRAM_REMINDER_QUIET_CATCHUP_MIN", 90)))
                if cand is not None and cand > now and (cand - row.fire_at) <= late_ok:
                    nxt = cand
                else:
                    nxt = _next_for_row(user, row, tz, after=now)
                row.fire_at, row.active = (nxt, True) if nxt else (row.fire_at, False)
                session.commit()
                logger.info("REMINDER_GATED user=%s id=%s reason=quiet_hours until=%s next=%s source=program",
                            row.user_id, rid, until, row.fire_at if row.active else None)
                return False
        # The program's ping yields while the morning briefing is still owed (live 2026-10-30,
        # user 77: "gym time" at quiet-end + 5 → proactive_stack on every tick → no briefing).
        # Re-arm a few minutes out and mark the hold; the sent briefing folds it
        # (fold_held_program_ping). Past the lateness tolerance today's occurrence is noise → skip.
        if _program_ping_waits_for_briefing(user, row, session, now):
            late_ok = timedelta(minutes=int(getattr(config, "PROGRAM_REMINDER_QUIET_CATCHUP_MIN", 90)))
            wait = timedelta(minutes=int(getattr(config, "PROGRAM_REMINDER_BRIEFING_WAIT_MIN", 10)))
            slot = _program_slot_today_utc(user, row, tz, now)
            if slot is not None and now - slot > late_ok:
                nxt = _next_for_row(user, row, tz, after=now)
                row.fire_at, row.active = (nxt, True) if nxt else (row.fire_at, False)
                row.deferred_since = None
                session.commit()
                logger.info("REMINDER_GATED user=%s id=%s reason=briefing_owed_too_late slot=%s next=%s source=program",
                            row.user_id, rid, slot, row.fire_at if row.active else None)
                return False
            if row.deferred_since is None:
                row.deferred_since = now
            row.fire_at = now + wait
            session.commit()
            logger.info("REMINDER_GATED user=%s id=%s reason=briefing_owed next=%s deferred_since=%s source=program",
                        row.user_id, rid, row.fire_at, row.deferred_since)
            return False
        # Interval (water) rhythm pings defer through quiet hours / calendar blocks —
        # the same gates the heartbeat honours. Re-arm to the next slot, don't send.
        if row.every_hours and _first_slot_waits_for_briefing(user, row, session, now):
            nxt = _next_for_row(user, row, tz, after=now)
            row.fire_at, row.active = (nxt, True) if nxt else (row.fire_at, False)
            session.commit()
            logger.info("REMINDER_GATED user=%s id=%s reason=briefing_owed next=%s", row.user_id, rid,
                        row.fire_at if row.active else None)
            return False
        if row.every_hours:
            gate = _interval_gate(user, now, row, session=session)
            if gate["reason"]:
                if gate["reason"] == "live_conversation" or (
                        gate["reason"] in ("calendar_block", "exam") and getattr(config, "INTERVAL_GATE_V2_ENABLED", True)):
                    nxt = _catchup_fire_at(user, row, tz, now, gate.get("until"), session=session)
                elif gate["reason"] == "quiet_hours" and getattr(config, "INTERVAL_QUIET_CATCHUP_ENABLED", True):
                    # Land right after quiet ends when that beats the next grid slot — a row
                    # anchored on the wake minute used to lose its first slot every morning.
                    try:
                        from heartbeat import quiet_end_utc
                        until = quiet_end_utc(user, session, now=now)
                    except Exception as e:  # noqa: BLE001
                        logger.warning("INTERVAL_GATE_QUIET_END_FAILED user=%s err=%s", user.id, e)
                        until = None
                    nxt = _catchup_fire_at(user, row, tz, now, until, session=session)
                else:
                    nxt = _next_for_row(user, row, tz, after=now)
                if getattr(row, "deferred_since", None) is None:
                    row.deferred_since = now
                row.fire_at, row.active = (nxt, True) if nxt else (row.fire_at, False)
                session.commit()
                logger.info("REMINDER_GATED user=%s id=%s reason=%s until=%s next=%s deferred_since=%s", row.user_id, rid,
                            gate["reason"], gate.get("until"), row.fire_at if row.active else None, row.deferred_since)
                return False
        # Water pings go out as the character GIF when the flag is on (water_gif.py,
        # founder 2026-10-26) — no model call, no line. The plain line below is the
        # fallback for every other case, including a GIF that didn't land.
        # Silent a while? Before another ping lands, ONE ask whether they still want them —
        # they may be using the pings without ever replying (founder 2026-11-04: "ask them,
        # what if they're actually using them"). The ask replaces this occurrence; the next
        # ones go out as usual; it repeats only after REMINDER_QUIET_CHECKIN_EVERY_DAYS more
        # silent days. Their reply (👍 / "stop") goes through the coach: cancel_reminder on stop.
        # Asked already and still nothing (founder 2026-12-12: "it should stop them and tell them that"): this
        # occurrence becomes the one text that says the pings are stopped. quiet_pings.py; off → the ask below.
        if row.recur_days or row.every_hours:
            try:
                import quiet_pings
                told = quiet_pings.stop_if_due(user, session, now)
            except Exception as e:  # noqa: BLE001 — a failed check sends the reminder as usual
                logger.warning("QUIET_PINGS_STOP_FAILED user=%s id=%s err=%s", row.user_id, rid, e)
                told = None
            if told:
                row.deferred_since = None
                row.fire_at = _next_for_row(user, row, tz, after=now) or row.fire_at
                session.commit()
                return True
        if (row.recur_days or row.every_hours) and _quiet_checkin_due(user, session, now):
            ask = _quiet_checkin_text(row)
            send_sms(user.phone, ask, user_id=user.id, message_type=QUIET_CHECKIN_TYPE)
            row.last_sent_at = now
            row.deferred_since = None
            row.fire_at = _next_for_row(user, row, tz, after=now) or row.fire_at
            session.commit()
            logger.info("REMINDER_QUIET_CHECKIN user=%s id=%s source=%s text=%r next=%s", user.id, rid, row.source,
                        ask[:80], row.fire_at)
            return True
        sent_as_gif = False
        also: list = []
        if row.every_hours and config.WATER_GIF_ENABLED:
            from water_gif import MARKER, is_water_row, send_water_gif
            if is_water_row(row):
                sent_as_gif = send_water_gif(user, row)
        if sent_as_gif:
            text = MARKER
        else:
            # A POLL line never reaches a phone: the line splits into (question, options) and
            # goes out as a poll when it can; refused or failed → the question in words.
            # One text per moment (REMINDERS_ONE_TEXT_ENABLED): what else of theirs is due now or within the window
            # goes out in this same text, written once from all of them.
            try:
                also = _companions(session, user, row, now, tz)
            except Exception as e:  # noqa: BLE001 — on any doubt this one goes alone, as before
                logger.warning("REMINDER_COMPANIONS_FAILED user=%s id=%s err=%s", user.id, rid, e)
                also = []
            composed = _compose(user, row, also) if also else _compose(user, row)
            if also:
                everyone = [row] + also
                head = (composed or "").strip().upper()
                if head.startswith(SKIP_PREFIX) and all(r.recur_days for r in everyone):
                    why = composed.strip()[len(SKIP_PREFIX):].strip()[:160]
                    for r in everyone:
                        r.deferred_since = None
                        r.fire_at = _next_for_row(user, r, tz, after=max(now, r.fire_at)) or r.fire_at
                    session.commit()
                    logger.info("REMINDER_SKIPPED_BY_COACH user=%s ids=%s why=%r", user.id, [r.id for r in everyone], why)
                    return False
                if head.startswith(SKIP_PREFIX) or head.startswith("HOLD:") or _POLL_LINE_RE.search(composed or ""):
                    composed = _many_fallback(everyone)     # a text that carries a one-off always goes, in words
            why_over = reminder_season.parse_hold(composed) if ((row.recur_days or row.every_hours) and not also) else None
            if why_over and reminder_season.enabled():
                reminder_season.hold_for(user, row, why_over, session, now)
                row.fire_at = _next_for_row(user, row, tz, after=max(now, row.held_until or now)) or row.fire_at
                session.commit()
                return True
            if (composed or "").strip().upper().startswith("HOLD:"):
                composed = f"Reminder: {row.text}"          # a one-off always goes
            if (composed or "").strip().upper().startswith(SKIP_PREFIX):
                why = composed.strip()[len(SKIP_PREFIX):].strip()[:160]
                if row.recur_days or row.every_hours:
                    # The coach read their day and this occurrence is moot (REMINDER_SEES_THE_DAY_ENABLED).
                    row.deferred_since = None
                    row.fire_at = _next_for_row(user, row, tz, after=now) or row.fire_at
                    session.commit()
                    logger.info("REMINDER_SKIPPED_BY_COACH user=%s id=%s why=%r next=%s", user.id, rid, why, row.fire_at)
                    return False
                composed = f"Reminder: {row.text}"          # a one-off always goes
            text, options = _split_poll(composed)
            text = text or f"Reminder: {row.text}"
            as_poll = False
            if options and not row.every_hours:
                from polls import QUESTION_OUT_PREFIX, poll_row_body, reminder_topic, send_poll_to_user
                # Keyed on the TEXT, not the id: the same reminder in ten slots is one question
                # to the gate (same question open, or met with silence last time → words).
                topic = reminder_topic(row.text)
                out = send_poll_to_user(user.id, text, options, topic=topic, source="reminder")
                logger.info("REMINDER_POLL user=%s id=%s ok=%s title=%r", user.id, rid, out.startswith("ok:"), text[:60])
                if out.startswith("ok:"):
                    as_poll, text = True, poll_row_body(text, options, topic)
                elif out.startswith(QUESTION_OUT_PREFIX):
                    as_poll = True      # the question bubble IS the reminder; it's already out
            # Interval pings carry their own type so the heartbeat's anti-stack gate and the
            # rhythm gates can tell "a water ping landed" from "the coach spoke" (engagement_
            # tracker.WATER_REMINDER_TYPE). One-offs stay "reminder".
            from engagement_tracker import WATER_REMINDER_TYPE
            if not as_poll:
                send_sms(user.phone, text, user_id=user.id,
                         message_type=WATER_REMINDER_TYPE if row.every_hours else "reminder")
            if not row.every_hours:
                _send_demo_links_once(user, row)
        row.last_sent_at = now
        row.sent_count = (row.sent_count or 0) + 1
        row.deferred_since = None
        if row.every_hours or row.recur_days:
            row.fire_at = _next_for_row(user, row, tz, after=now) or row.fire_at
        else:
            row.active = False
        for r in (also if not sent_as_gif else []):
            # It went in this text: sent, and its next one is the one after the time it was due.
            r.last_sent_at = now
            r.sent_count = (r.sent_count or 0) + 1
            r.deferred_since = None
            if r.recur_days:
                r.fire_at = _next_for_row(user, r, tz, after=max(now, r.fire_at)) or r.fire_at
            else:
                r.active = False
            _send_demo_links_once(user, r)
        session.commit()
        logger.info("REMINDER_SENT user=%s id=%s text=%r next=%s", user.id, rid, text[:80],
                    row.fire_at if row.active else None)
        if also and not sent_as_gif:
            logger.info("REMINDERS_SENT_AS_ONE user=%s lead=%s with=%s", user.id, rid, [r.id for r in also])
        return True
    finally:
        session.close()


# ─── water ack ────────────────────────────────────────────────────────────────
# "drank" / "done" / 👍 right after an interval (water) ping is closure, not coaching
# input. app.py routes it through the existing closing-ack branch (no model call, a 👍
# tapback on iMessage) when this says so — never a second handler.

_WATER_ACK_RE = re.compile(
    r"^(?:(?:ok|okay|k|yes|yep|yup|ya|yea|yeah|bet|done|did|drank|drinking|drank it|drank some|"
    r"on it|just did|chugged|chugging|got it|gotchu|👍|💧|💪|🙏|✅)[\s.!,]*){1,4}$",
    re.IGNORECASE,
)
WATER_ACK_WINDOW_MINUTES = 90


def is_water_ack(user_id: int, body: str) -> bool:
    """True when the inbound is a short ack and the most recent outbound was a reminder
    sent within WATER_ACK_WINDOW_MINUTES for a user who has an active interval reminder."""
    b = (body or "").strip().lower()
    if not b or len(b) > 40 or not _WATER_ACK_RE.match(b):
        return False
    from models import Message
    session = get_session()
    try:
        has_interval = (session.query(Reminder.id)
                        .filter(Reminder.user_id == user_id, Reminder.active.is_(True),
                                Reminder.every_hours.isnot(None)).first()) is not None
        if not has_interval:
            return False
        last_out = (session.query(Message)
                    .filter(Message.user_id == user_id, Message.direction == "out")
                    .order_by(Message.created_at.desc()).first())
        from engagement_tracker import REMINDER_TYPES
        if not last_out or not last_out.created_at or last_out.message_type not in REMINDER_TYPES:
            return False
        age = _naive_utcnow() - last_out.created_at.replace(tzinfo=None)
        return age <= timedelta(minutes=WATER_ACK_WINDOW_MINUTES)
    finally:
        session.close()


# ─── onboarding capture (no tools on that surface) ───────────────────────────

_EXTRACT_PROMPT = """The user is in their first conversation with a fitness coach (text messages). Decide whether they have asked the coach to REMIND / PING / TEXT them at a specific time, and if so extract it.

Conversation so far (oldest first; "them:" is the user, "you:" is the coach):
{history}

Their latest message: "{incoming}"

Rules:
- Only a request TO BE REMINDED counts ("remind me to run after class", "ping me at 7", "text me when class is over"). A schedule fact alone ("class till 6") is NOT a reminder request unless a reminder was already asked for earlier in the conversation — then a corrected time updates it.
- The time is the user's LOCAL time. "after class" = the class END time stated anywhere in the conversation (use the LATEST correction). If no time can be resolved, return null.
- days: for a recurring ask, the weekdays it applies to ("Tuesdays and Thursdays" → ["tue","thu"]); a one-off → null. "every day"/"daily" → all seven.
- text: what to remind them of, in a few words, from their point of view ("go run", "take creatine").

Return ONLY JSON: {{"text": "...", "time": "HH:MM", "days": ["tue","thu"] or null, "date": "today"|"tomorrow"|"YYYY-MM-DD"|null}} or null."""


def maybe_capture_onboarding_reminder(user_id: int, incoming: str, history: str) -> dict | None:
    """Run only when the inbound reads like a reminder request, or when an onboarding
    reminder already exists and the inbound carries a number (a time correction —
    live: "class till 6" → "Nah class starts at 6 pm ends at 7:30 pm"). Small Sonnet
    JSON call; upserts the ONE onboarding-sourced reminder."""
    if not config.REMINDERS_ENABLED:
        return None
    existing = None
    session = get_session()
    try:
        existing = (session.query(Reminder)
                    .filter(Reminder.user_id == user_id, Reminder.active.is_(True),
                            Reminder.source == "onboarding").order_by(Reminder.id.desc()).first())
        existing_id = existing.id if existing else None
        user = session.get(User, user_id)
        name = user.name if user else "them"
    finally:
        session.close()
    asked = bool(REMIND_REQUEST_RE.search(incoming or ""))
    correcting = existing_id is not None and bool(re.search(r"\d", incoming or ""))
    if not (asked or correcting):
        return None
    try:
        from agent_loop import _join_text
        from cost_tracking import track
        from llm_client import make_client
        client = make_client()
        prompt = _EXTRACT_PROMPT.format(history=(history or "(nothing yet)")[-4000:], incoming=(incoming or "")[:600])
        resp = client.messages.create(model=config.ONBOARDING_EXTRACTOR_MODEL, max_tokens=400,
                                      messages=[{"role": "user", "content": prompt}])
        try:
            track(user_id, "reminder.onboarding_extract", config.ONBOARDING_EXTRACTOR_MODEL, resp)
        except Exception as e:  # noqa: BLE001
            logger.warning("REMINDER_COST_TRACK_FAILED user=%s err=%s", user_id, e)
        raw = (_join_text(resp.content) or "").replace("```json", "").replace("```", "").strip()
        data = json.loads(raw) if raw else None
    except Exception as e:  # noqa: BLE001
        logger.warning("REMINDER_ONBOARDING_EXTRACT_FAILED user=%s err=%s", user_id, e)
        return None
    if not isinstance(data, dict) or not data.get("text") or not data.get("time"):
        logger.info("REMINDER_ONBOARDING_NONE user=%s asked=%s correcting=%s", user_id, asked, correcting)
        return None
    r = create_reminder(user_id, data["text"], data["time"], days=data.get("days"),
                        date_str=data.get("date"), source="onboarding", replace_id=existing_id)
    if "error" in r:
        logger.info("REMINDER_ONBOARDING_REJECTED user=%s err=%s", user_id, r["error"])
        return None
    logger.info("REMINDER_ONBOARDING user=%s id=%s %s text=%r at=%s days=%s", user_id, r["id"],
                "updated" if existing_id else "created", data["text"], r["local_time"], r["recur_days"])
    return r
