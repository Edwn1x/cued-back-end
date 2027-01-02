"""
Someone's week, day by day, from everything code knows about it: one reader for every place that shows a week.

Why: the week card (stat_cards.week_state) drew only two things, calendar rows whose title reads as a deadline and
lift days from the split. A student's classes, a club meeting or an internship shift never showed; someone whose
training is walks and kettlebells (what_they_train.py) got "full body" chips on their days, and with no days on file
an empty card told them "tell me your lift days". The plan card (plan_card.state), the coach's UPCOMING EVENTS block
and their page each read the week their own way, so they can disagree about which day is which.

This first step feeds the week card. Later steps are meant to read the same days: the plan card, their page and the
coach's context.

  days(user, start, n, now=, session=)  →  [{"date", "today", "items": [item, ...]}, ...]   n local days from `start`

An item:  {"kind", "label", "time", "source", "ref_id", "status"}

  kind    exam | due | class | event        a calendar row (any calendar they synced, or one the coach added)
          lift | training                   a workout card planned or under way, or a day their training days project;
                                            training when they said their training is not a lifting program
          rest                              one of their days with no training on it, when they have training days
  label   the row's title (the 'due: ' prefix dropped); a session's name (the coach's title for the card when it set
          one, else its day); a projected day's name in the split, or their own word for what they train
  time    local "HH:MM", or None (all day, or a projected day)
  source  gcal | bcourses | canvas | model (calendar rows) · session (a workout card) · projected (their days)
  ref_id  the Event or WorkoutSession id; None for a projected day
  status  calendar: upcoming | past (a deadline is past from its due time, anything else from its end)
          session: planned | active | done · projected: projected

Which rows are which is decided by rules that already existed: schedule._is_deadline for exam and due (unchanged
from the old card), schedule.is_class for class (the same class-type rule that keeps a lecture from being a
deadline), and everything else on the calendar is an event. No new keyword lists.

Read-only and fail-open per source: a calendar read that fails leaves the training days, and the other way round.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger("cued.week_view")

CALENDAR_KINDS = ("exam", "due", "class", "event")
TRAINING_KINDS = ("lift", "training")
KINDS = CALENDAR_KINDS + TRAINING_KINDS + ("rest",)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _item(kind, label, *, time=None, source, ref_id=None, status) -> dict:
    return {"kind": kind, "label": label, "time": time, "source": source, "ref_id": ref_id, "status": status}


def _naive_utc(now) -> datetime:
    if now is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    return now.astimezone(timezone.utc).replace(tzinfo=None) if now.tzinfo else now


def _midnight_utc(d: date, tz) -> datetime:
    return datetime.combine(d, datetime.min.time(), tz).astimezone(timezone.utc).replace(tzinfo=None)


def _local(dt_naive_utc: datetime, tz) -> datetime:
    return dt_naive_utc.replace(tzinfo=timezone.utc).astimezone(tz)


def training_weekdays(user) -> set[int]:
    """Their training days (users.confirmed_training_days, 'mon,wed,fri') as weekday numbers, Monday 0."""
    raw = (getattr(user, "confirmed_training_days", None) or "").lower()
    return {WEEKDAYS.index(d.strip()[:3]) for d in raw.split(",") if d.strip()[:3] in WEEKDAYS}


def lifting(user) -> bool:
    """A lifting program may be assumed for them (what_they_train.lifting; fail-open to yes, today's behaviour)."""
    try:
        import what_they_train
        return what_they_train.lifting(user)
    except Exception:  # noqa: BLE001
        return True


_WHAT_CUT_RE = re.compile(r"\s*(?:[,;:+&/(]|\band\b|\bplus\b|\bwith\b|\d).*$", re.IGNORECASE)


def their_word(user) -> str:
    """What a projected day is called for someone whose training is not a lifting program: the start of what they
    said they train, up to the first joiner or number ('walks + kettlebell 4x a week' → 'walks', 'climbing, 8-10
    hours a week' → 'climbing', 'muay thai 3x' → 'muay thai'), at most two words. 'training' when nothing is on file."""
    try:
        import what_they_train
        fact = what_they_train.get(user) or {}
    except Exception:  # noqa: BLE001
        fact = {}
    what = " ".join(str(fact.get("what") or "").split()).lower()
    head = _WHAT_CUT_RE.sub("", what).strip(" .-")
    words = head.split()[:2]
    return " ".join(words) or "training"


# ─── calendar ────────────────────────────────────────────────────────────────

def _calendar(user, session, lo: datetime, hi: datetime, now_utc: datetime, tz) -> list[tuple[date, dict]]:
    """Every active calendar row starting in [lo, hi): synced calendars and the ones the coach added, the two copies
    of one event on two calendars counted once (schedule.collect_rundown, the coach's own rundown reader)."""
    from schedule import collect_rundown, display_title, is_class
    out = []
    for e in collect_rundown(user.id, lo=lo, hi=hi, now=now_utc, session=session):
        local = _local(e.start, tz)
        if e.is_deadline:
            kind = "exam" if e.is_exam else "due"
            # Unchanged from the deadline radar: a timed deadline is past from its due time; an all-day one is due
            # all of its day.
            past = (not e.all_day) and e.start < now_utc
        else:
            kind = "class" if is_class(e.title) else "event"
            past = e.passed
        out.append((local.date(), _item(kind, display_title(e.title), time=None if e.all_day else local.strftime("%H:%M"),
                                        source=e.source, ref_id=e.id, status="past" if past else "upcoming")))
    return out


# ─── training ────────────────────────────────────────────────────────────────

def _training(user, session, dates: list[date], today: date, lo: datetime, hi: datetime, now_utc: datetime, tz,
              lifts: bool) -> dict[date, list[dict]]:
    """Each day's training: the workout cards planned or under way (named the way the card is: the coach's title
    when it set one), today's finished one, then their training days ahead projected. A lifter's projected days walk
    their split from the next day in it, as the gym beat's 'quick legs?' does (workouts.start.infer_template); for
    someone whose training is something else, a projected day is called by their own word for it."""
    from models import WorkoutSession
    from split_pointer import cycle_for
    from workouts.start import infer_template
    from workouts.templates import day_label, normalize_template_key, session_name

    kind = "lift" if lifts else "training"
    out: dict[date, list[dict]] = {d: [] for d in dates}
    rows = (session.query(WorkoutSession)
            .filter(WorkoutSession.user_id == user.id, WorkoutSession.date >= lo, WorkoutSession.date < hi,
                    WorkoutSession.status.in_(("planned", "active", "done")))
            .order_by(WorkoutSession.date, WorkoutSession.id).all())
    for ws in rows:
        d = _local(ws.date, tz).date()
        if d not in out:
            continue
        if ws.status == "done" and d != today:
            continue                     # a finished card on another day is history, not the week ahead
        t = _local(ws.date, tz)
        out[d].append(_item(kind, session_name(ws), time=t.strftime("%H:%M") if (t.hour, t.minute) != (0, 0) else None,
                            source="session", ref_id=ws.id, status=ws.status))

    # Today already trained by the split pointer (moved today) with no card for it: that day, done.
    if today in out and not any(i["status"] == "done" for i in out[today]):
        at = getattr(user, "split_pointer_at", None)
        if at and getattr(user, "split_pointer_day", None) and _local(at, tz).date() == today:
            out[today] = [i for i in out[today] if i["status"] not in ("planned",)]
            out[today].append(_item(kind, day_label(user.split_pointer_day) if lifts else their_word(user),
                                    source="projected", status="done"))

    weekdays = training_weekdays(user)
    if lifts:
        cycle = [k for k in (normalize_template_key(d) for d in cycle_for(user)) if k]
        nxt = infer_template(user, now=now_utc.replace(tzinfo=timezone.utc))
        idx = cycle.index(nxt) if nxt in cycle else None
    for d in dates:
        if out[d] or d.weekday() not in weekdays:
            continue
        if lifts:
            if idx is not None:
                key = cycle[idx % len(cycle)]
                idx += 1
            else:
                key = nxt
            label = day_label(key) if key else "lift"
        else:
            label = their_word(user)
        out[d].append(_item(kind, label, source="projected", status="projected"))
    if weekdays:
        for d in dates:
            if not out[d]:
                out[d].append(_item("rest", "rest", source="projected", status="projected"))
    return out


# ─── the reader ──────────────────────────────────────────────────────────────

def _sort_key(item: dict):
    # All-day rows first, then by time; training without a time after the day's timed rows.
    t = item.get("time")
    return (0 if t is None and item["kind"] in CALENDAR_KINDS else 1, t or "99:99")


def days(user, start: date, n: int, *, now: datetime | None = None, session=None) -> list[dict]:
    """`n` local days from `start` for `user` (a User row): each {"date", "today", "items"}, items in the order of
    the day (all-day rows first, then by time). See the module docstring for an item."""
    from models import get_session
    from timefmt import resolve_tz
    own = session is None
    session = session or get_session()
    try:
        tz = resolve_tz(user)
        now_utc = _naive_utc(now)
        today = _local(now_utc, tz).date()
        dates = [start + timedelta(days=i) for i in range(n)]
        lo, hi = _midnight_utc(dates[0], tz), _midnight_utc(dates[-1] + timedelta(days=1), tz)
        by: dict[date, list[dict]] = {d: [] for d in dates}
        try:
            for d, it in _calendar(user, session, lo, hi, now_utc, tz):
                if d in by:
                    by[d].append(it)
        except Exception as e:  # noqa: BLE001 — the training days still show
            logger.warning("WEEK_VIEW_CALENDAR_FAILED user=%s err=%s", getattr(user, "id", None), e)
        try:
            for d, items in _training(user, session, dates, today, lo, hi, now_utc, tz, lifting(user)).items():
                by[d].extend(items)
        except Exception as e:  # noqa: BLE001 — the calendar still shows
            logger.warning("WEEK_VIEW_TRAINING_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return [{"date": d, "today": d == today, "items": sorted(by[d], key=_sort_key)} for d in dates]
    finally:
        if own:
            session.close()
