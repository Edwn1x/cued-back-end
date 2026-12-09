"""
The week against its target, from rows that exist (build plan step 2.4).

The goal on file (goals.py) has a week target with optional numbers: sessions, and days with
food logged. progress() counts what actually happened in that week; line() says it in one
line for the coach's GOAL block (and, later, the recap card).

Two rules:
  - missing data is "unknown", never zero. A day with nothing logged is a day Cued knows
    nothing about, not a day they ate nothing.
  - a session is a finished card, a logged workout, or "im at the gym" with no sets (counted,
    and flagged as said). A pasted routine recorded as "said they were at the gym" is not one
    (live 2026-12-03, user 104), and neither is cardio, an abandoned card or a deleted row.

The week is the seven days ending on the goal's week date. With no goal, or once that date has
passed, it is the current Monday to Sunday, and there is no target to compare against.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SAID_PREFIX = "said they were at the gym"
# The quoted text of a "said" row that is really a pasted routine: several lines, or sets/reps/weights listed.
_PASTED = re.compile(r"\\n|\n|\b\d+\s*(?:sets?|reps?)\b|\b\d+\s*x\s*\d+\b|:\s*\d{2,3}\b", re.I)


def _local_today(user, now: datetime | None) -> date:
    from timefmt import resolve_tz, _as_aware_utc
    ref = _as_aware_utc(now) if now else datetime.now(timezone.utc)
    return ref.astimezone(resolve_tz(user)).date()


def _day_bounds(user, day: date) -> tuple[datetime, datetime]:
    """[start, end) of that local day as naive UTC, on the same rollover the meal totals use."""
    from timefmt import resolve_tz, local_day_bounds
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=resolve_tz(user))
    return local_day_bounds(user, now=noon)


def window(user, today: date) -> tuple[date, date, dict | None]:
    """(first day, last day, the week target it is measured against or None)."""
    try:
        import goals
        g = goals.get(user) if goals.enabled() else None
    except Exception:  # noqa: BLE001
        g = None
    week = (g or {}).get("week") or {}
    try:
        by = date.fromisoformat(week["by"])
    except Exception:  # noqa: BLE001
        by = None
    if by and by - timedelta(days=6) <= today <= by:
        return by - timedelta(days=6), by, week
    start = today - timedelta(days=today.weekday())
    return start, start + timedelta(days=6), None


def _is_said(w) -> bool:
    return (w.user_notes or "").startswith(SAID_PREFIX) and not (w.exercises or [])


def _is_pasted_routine(w) -> bool:
    return _is_said(w) and bool(_PASTED.search((w.user_notes or "")[len(SAID_PREFIX):]))


def progress(user, session, *, now: datetime | None = None) -> dict:
    from models import Meal, Workout, WorkoutSession
    today = _local_today(user, now)
    start, end, week = window(user, today)
    session_days, said_days, food_days, unknown = [], set(), [], []
    try:
        import goals as _goals
        counts = _goals.session_kind(user, week)
    except Exception:  # noqa: BLE001
        counts = "lifting"
    day = start
    while day <= min(today, end):
        d0, d1 = _day_bounds(user, day)
        key = WEEKDAYS[day.weekday()]
        card = (session.query(WorkoutSession.id)
                .filter(WorkoutSession.user_id == user.id, WorkoutSession.status == "done",
                        WorkoutSession.finished_at >= d0, WorkoutSession.finished_at < d1).first())
        rows = (session.query(Workout)
                .filter(Workout.user_id == user.id, Workout.deleted_at.is_(None), Workout.completed.is_(True),
                        Workout.date >= d0, Workout.date < d1).all())
        # What counts toward the week's number (goals.session_kind). Production 2026-12-08 (user 112): her week
        # was "3 brisk 20-minute walks", she walked, the coach said "1 of 3 walks this week", and that night's
        # card said "0 of 3 sessions": a walk is logged as cardio, and cardio never counted.
        if counts == "lifting":
            rows = [w for w in rows if w.workout_type != "cardio"]
        elif counts == "cardio":
            rows, card = [w for w in rows if w.workout_type == "cardio"], None
        real = [w for w in rows if not _is_pasted_routine(w)]
        if card or real:
            session_days.append(key)
            if not card and all(_is_said(w) for w in real):
                said_days.add(key)
        ate = (session.query(Meal.id)
               .filter(Meal.user_id == user.id, Meal.deleted_at.is_(None), Meal.eaten_at >= d0, Meal.eaten_at < d1).first())
        (food_days if ate else unknown).append(key)
        day += timedelta(days=1)
    try:
        import goals
        focus = goals.focus(user)
    except Exception:  # noqa: BLE001
        focus = None
    return {
        "from": start.isoformat(), "to": end.isoformat(), "days_left": max(0, (end - today).days), "focus": focus,
        "sessions": {"done": len(session_days), "target": (week or {}).get("sessions"), "days": session_days,
                     "said": len(said_days)},
        "food": {"days_logged": len(food_days), "target": (week or {}).get("food_days"), "days": food_days,
                 "unknown_days": unknown},
    }


def line(p: dict) -> str:
    """'1 of 3 sessions (mon); food logged 1 of 4 days (mon); nothing logged tue (unknown, not zero)'."""
    s, f = p["sessions"], p["food"]
    n = s["done"]
    sess = (f"{n} of {s['target']} sessions" if s["target"] is not None else f"{n} session{'' if n == 1 else 's'}")
    if s["days"]:
        sess += f" ({', '.join(s['days'])}" + (f"; {s['said']} only said, no sets" if s["said"] else "") + ")"
    food = (f"food logged {f['days_logged']} of {f['target']} days" if f["target"] is not None
            else f"food logged {f['days_logged']} day{'' if f['days_logged'] == 1 else 's'}")
    if f["days"]:
        food += f" ({', '.join(f['days'])})"
    # Someone whose first change is not about training is not behind on sessions: with no session
    # target and none done, sessions are left out rather than shown as "0 sessions".
    focus = p.get("focus")
    quiet_sessions = bool(focus) and "training" not in focus and s["target"] is None and n == 0
    out = food if quiet_sessions else f"{sess}; {food}"
    if f["unknown_days"]:
        out += f"; nothing logged {', '.join(f['unknown_days'])} (unknown, not zero)"
    return out
