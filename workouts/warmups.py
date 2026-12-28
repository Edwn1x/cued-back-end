"""
Warm-up sets (CARD_WARMUPS_ENABLED).

Founder, 2026-12-28, on warm-up tags: "can we actually add these". The lifting logs people already know do this:
Strong tags a set as a warm-up from its set number and leaves warm-ups out of its charts and metrics, and adds a
ramp of them in one go; StrongLifts builds the ramp itself (the empty bar first, then jumps of at most 45 lb), counts
none of it toward volume or history, and starts the rest clock only after the last one.

Here, one fact per set row: `set_logs.warmup`. A warm-up is on the card before the working sets of its exercise and
is ticked like any set, and it is left out of everything that measures the work:

    PRs (a set ticked as a warm-up never earns one, and is never the number a PR is measured against)
    the session's total weight, its set count and the summary after it
    "last time" under an exercise, the bests, the charts and the week review
    what the next card plans (a warm-up at 45 is not a lift of 45, and it does not stop "hit every set, add weight")

Every row written before 2026-12-28, and every row for someone the build is off for, has no warm-up mark: a working
set, as every set was. With the build off nothing here changes a number.

    ramp(slug, weight, reps, n)   the warm-ups for a working weight, as (pounds, reps), lightest first
    WORK                          the SQL condition for a working set: `warmup` is not true
"""
from __future__ import annotations

import math

from models import SetLog

SWITCH = "CARD_WARMUPS_ENABLED"
MAX_SETS = 4
# A set of SQL rows that are not warm-ups. `IS NOT TRUE` keeps every row written before the column (NULL).
WORK = SetLog.warmup.isnot(True)


def enabled(user=None) -> bool:
    """Warm-ups are on this person's card: the card's side of the flexible card is on, and this build. Takes a user
    or an id."""
    import trial
    from workouts import kinds
    return kinds.enabled(user) and trial.on(SWITCH, user)


def coach(user=None) -> bool:
    """The coach can plan warm-ups on this person's cards (its tools carry `warmup`)."""
    import card_layout
    return enabled(user) and card_layout.coach(user)


def is_warmup(row) -> bool:
    if isinstance(row, dict):
        return bool(row.get("warmup"))
    return bool(getattr(row, "warmup", None))


def work(rows) -> list:
    """The rows that are working sets."""
    return [r for r in rows or [] if not is_warmup(r)]


def clean_count(value) -> int | None:
    """How many warm-ups the coach asked for: a whole number 0 to MAX_SETS. Anything else is none asked for."""
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v or v != int(v) or not (0 <= v <= MAX_SETS):
        return None
    return int(v)


def _unit(slug: str, weight: float) -> tuple[str, float, float]:
    """(what the lift is loaded with, the step weights go up by, the lightest it can be) for a lift."""
    from workouts.calibrate import BAR, _UNIT_FLOOR, _UNIT_STEP, unit_for_slug
    unit = unit_for_slug(slug, weight, 5.0)
    step = _UNIT_STEP.get(unit, 5.0)
    floor = BAR if unit == "barbell" else step
    if unit == "barbell" and _from_the_floor(slug):
        floor = FLOOR_PULL
    return unit, step, floor


# A deadlift starts from the floor with plates on: the empty bar sits too low to pull it (StrongLifts says the same).
FLOOR_PULL = 135.0


def _from_the_floor(slug: str) -> bool:
    s = (slug or "").lower()
    return "deadlift" in s and not any(k in s for k in ("romanian", "rdl", "stiff", "single_leg"))


def default_count(slug: str, weight) -> int:
    """How many warm-ups a lift gets when nobody said: more as it gets heavier, so no jump is a big one."""
    w = float(weight or 0)
    unit, _step, floor = _unit(slug, w)
    if w <= floor:
        return 0
    if unit == "barbell":   # one more for every 75 lb between where it starts and 85% of the work
        gap = 0.85 * w - floor
        return 1 if gap <= 20 else min(MAX_SETS, math.ceil(gap / 75) + 1)
    return 1 if w <= 40 else 2 if w <= 100 else 3


def ramp(slug: str, weight, reps, n: int | None = None) -> list[tuple[float, int]]:
    """The warm-ups before a working weight, lightest first, as (pounds, reps).

    A barbell lift with two or more starts at the empty bar (a deadlift at 135, with plates on). The rest climb evenly to about 85% of the working
    weight (one alone is about 60%), each rounded to what the lift is loaded in (5 lb), never under the lightest it
    can be and never at or over the working weight. The first is 8 reps (10 when the work is 10 or more), then 5, 3
    and 2, never more than the work's own reps. A weight too light to warm up to gives none."""
    w = float(weight or 0)
    r = int(reps or 0)
    if w <= 0:
        return []
    unit, step, floor = _unit(slug, w)
    n = default_count(slug, w) if n is None else max(0, min(MAX_SETS, int(n)))
    if n <= 0 or w <= floor:
        return []
    top = 0.85 * w if n > 1 else 0.6 * w
    if unit == "barbell" and n >= 2:
        points = [floor] + [floor + (top - floor) * k / (n - 1) for k in range(1, n)]
    else:
        low = 0.4 * w
        points = [low + (top - low) * k / (n - 1) for k in range(n)] if n > 1 else [top]
    first = 10 if r >= 10 else 8
    out: list[tuple[float, int]] = []
    for i, p in enumerate(points):
        lb = max(floor, step * round(p / step))
        if lb >= w or (out and lb <= out[-1][0]):
            continue
        reps_i = first if i == 0 else min((5, 3, 2, 2)[min(i - 1, 3)], max(r, 1))
        out.append((float(lb), reps_i))
    return out


def rows_for(session_id: int, slug: str, label: str, weight, reps, n: int | None, *, kind=None) -> list[SetLog]:
    """New warm-up rows for an exercise, set_index -n … -1 so the working sets keep 0, 1, 2 ("set 2" in a text is
    still the second working set). Only for a loaded lift: a hold or a bodyweight row has no weight to ramp to."""
    if kind not in (None, "load"):
        return []
    steps = ramp(slug, weight, reps, n)
    return [SetLog(session_id=session_id, exercise=slug, exercise_label=label, set_index=i - len(steps),
                   planned_weight=lb, planned_reps=rr, done=False, kind=kind, warmup=True)
            for i, (lb, rr) in enumerate(steps)]


def add(session, ws, slug: str, n: int | None = None) -> int:
    """Put a ramp of warm-ups in front of an exercise's working sets, from the weight its first working set plans.
    Warm-ups it has that are not ticked yet are replaced; ticked ones stay. Returns how many were added."""
    rows = (session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == slug)
            .order_by(SetLog.id).all())
    working = work(rows)
    if not working:
        return 0
    first = working[0]
    for r in rows:
        if is_warmup(r) and not r.done:
            session.delete(r)
    if n == 0:
        return 0
    kept = [r for r in rows if is_warmup(r) and r.done]
    weight = first.planned_weight if first.planned_weight else first.actual_weight
    new = rows_for(ws.id, slug, first.exercise_label or slug, weight, first.planned_reps or first.actual_reps,
                   n, kind=first.kind)
    if kept:   # what they already did stays; only what is heavier than it is added
        top = max(float(r.actual_weight or r.planned_weight or 0) for r in kept)
        new = [r for r in new if float(r.planned_weight or 0) > top]
    for r in new:
        session.add(r)
    return len(new)


def order(rows: list) -> list:
    """An exercise's rows as the card lists them: its warm-ups first, then its working sets, each in the order they
    were added."""
    return sorted(rows, key=lambda r: (not is_warmup(r), r.id or 0))


def text(rows) -> str:
    """The warm-ups they did, for what the coach reads ('45×8, 95×5'). Empty when none was done."""
    from workouts import kinds
    done = [r for r in rows or [] if is_warmup(r) and kinds.did(r)]
    return ", ".join(f"{float(r.actual_weight or r.planned_weight or 0):g}×{r.actual_reps or r.planned_reps}"
                     for r in done)
