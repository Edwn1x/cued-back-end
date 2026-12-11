"""
What they eat, read off their log instead of asked.

Setup used to end on "roughly how many calories do you think you eat on a normal day?" (2026-10-27, user 77: ate
about 2000, was handed 3100, "I cannot afford that much food"; the answer caps the first target near what they
eat). In practice almost nobody knows. In the week to 2026-12-10 the question went out five times in its current
wording: two people said "No idea" and three never answered, and it was the last thing standing between each of
them and a finished setup. Founder, 2026-12-10: "i feel like no one has known and we can find a better approach
for this that isnt blocking the complete set up thing".

The better source is the log. With INTAKE_FROM_LOGS_ENABLED:
  - setup does not ask, and does not wait (onboarding_agent leaves `current_intake` out of what is missing).
    A number they volunteer ("i eat like 2000") is still stored, as before.
  - once they have FULL_DAYS_NEEDED full days logged, the coach is shown their real average beside the target
    (fact_line, in TODAY'S TOTALS). What to do about a gap is the coach's call: it already has set_targets
    (current_intake=...) to re-base a target on what someone eats.
  - before that, the coach is told the target is the formula's estimate and nobody has said what they eat.

A day counts as full only when it has at least MEALS_FOR_A_FULL_DAY eating occasions. A day with one logged snack
says nothing about what someone eats, and an average built from such days would read as "they eat 600".
This module only reports. It never changes a target.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.intake_from_logs")

LOOKBACK_DAYS = 10
FULL_DAYS_NEEDED = 3
MEALS_FOR_A_FULL_DAY = 3
OCCASION_GAP_MIN = 90            # items logged closer together than this are one eating occasion


def enabled() -> bool:
    return bool(getattr(config, "INTAKE_FROM_LOGS_ENABLED", False))


def _occasions(times: list[datetime]) -> int:
    n, last = 0, None
    for t in sorted(times):
        if last is None or (t - last) > timedelta(minutes=OCCASION_GAP_MIN):
            n += 1
        last = t
    return n


def observed(user, session, *, now: datetime | None = None) -> dict | None:
    """{'days': full days found, 'calories': their average, 'protein': their average} over the last LOOKBACK_DAYS,
    today excluded (it is not over). None until FULL_DAYS_NEEDED full days exist."""
    from models import Meal, active
    from timefmt import local_day_bounds
    try:
        start_today, _ = local_day_bounds(user, now=now)
        since = start_today - timedelta(days=LOOKBACK_DAYS)
        rows = (active(session, Meal, user_id=user.id)
                .filter(Meal.eaten_at >= since, Meal.eaten_at < start_today).all())
        days: dict[int, list] = {}
        for m in rows:
            if m.eaten_at is None:
                continue
            days.setdefault(int((m.eaten_at - since).total_seconds() // 86400), []).append(m)
        full = [ms for ms in days.values() if _occasions([m.eaten_at for m in ms]) >= MEALS_FOR_A_FULL_DAY]
        if len(full) < FULL_DAYS_NEEDED:
            return None
        cal = sum(sum(m.calories or 0 for m in ms) for ms in full) / len(full)
        pro = sum(sum(m.protein_g or 0 for m in ms) for ms in full) / len(full)
        return {"days": len(full), "calories": int(round(cal / 10.0) * 10), "protein": int(round(pro))}
    except Exception as e:  # noqa: BLE001 — a fact must never break a turn
        logger.warning("INTAKE_FROM_LOGS_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


def fact_line(user, session, *, now: datetime | None = None) -> str | None:
    """The line for the coach, or None when the switch is off or they told us what they eat themselves."""
    if not enabled() or getattr(user, "reported_intake", None):
        return None
    seen = observed(user, session, now=now)
    target = getattr(user, "calorie_target", None)
    if seen is None:
        return ("nobody has asked them how much they eat, and fewer than "
                f"{FULL_DAYS_NEEDED} full days are logged, so the calorie target is the formula's estimate: a starting "
                "number, said as one. A few logged days will show what they really eat")
    line = (f"from their own log: {seen['days']} full days in the last {LOOKBACK_DAYS}, averaging {seen['calories']:,} cal "
            f"and {seen['protein']}g protein a day (days with fewer than {MEALS_FOR_A_FULL_DAY} meals logged are left out). "
            "That is what they actually eat; they were never asked")
    if target:
        gap = int(target) - seen["calories"]
        if abs(gap) >= 300:
            line += (f". Their target is {int(target):,}, {abs(gap):,} {'above' if gap > 0 else 'below'} that. A target that far "
                     "from what someone eats rarely holds: say what you see, and if it should start nearer to what they "
                     "eat, re-base it with set_targets (current_intake)")
        else:
            line += f". Their target of {int(target):,} is close to it"
    return line
