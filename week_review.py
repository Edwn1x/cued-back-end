"""
The last week at a glance, and how much the coach actually knows (WEEK_REVIEW_FACTS_ENABLED).

Production 2026-12-05 to 12-13 (user 108), read back by the founder as "the most serious user we've had so far":

  - The coach saw each night's total clearly and the week not at all. She ate the same things every night (two or
    three big bowls of popcorn, a dozen carrots, three or four cups of yogurt, a pint of ice cream) inside a few
    hours, and told it that daytime food bloats her and the gym feels harder. It answered each night on its own
    and never put the days side by side.
  - It told her "your weight has held at 110 on about 2,100 a day". There was one weigh-in on file, from that
    morning, and the 2,100 was what she said she eats.
  - Her goal ("lose 15 pounds") went on file in one minute, with no why, no history, and a starting weight that
    turned out to be a typo.

Nothing here tells the coach what to conclude. It puts the facts it was missing in front of it:

  the days       each of the last 7 days with what was logged, and when they ate (first and last item)
  staples        foods that show up on 3 or more of those days
  training       what is on file for the week
  evidence       weigh-ins on file and over what span, against what the app itself needs before it calls a weight
                 trend (adaptive_targets.MIN_WEIGHINS over MIN_SPAN_DAYS); full days logged since they joined;
                 whether an intake number is something they said or something the log shows
  goal gaps      (goals.context_block) what is not known about their goal yet: why, what they tried before
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

DAYS = 7
STAPLE_DAYS = 3
MIN_DAY_CAL = 300                 # less than this logged is a day of not logging, not a day of not eating
_UNITS = frozenset("cup cups oz ounce ounces g gram grams tbsp tsp lb lbs x pieces piece slice slices bowl bowls "
                   "scoop scoops pack packs bag bags small medium large big about approx serving servings half "
                   "whole full one two three four five six of the a an and my some more another usual".split())


def enabled() -> bool:
    return bool(getattr(config, "WEEK_REVIEW_FACTS_ENABLED", False))


def food_name(desc: str) -> str:
    """'3 cups nonfat greek yogurt' and 'Nonfat Greek yogurt, 4 cups' → 'nonfat greek yogurt'. For grouping the
    same food across days; it decides nothing."""
    t = re.sub(r"\([^)]*\)", " ", str(desc or "").lower())
    t = t.split(",")[0].split(" with ")[0]
    words = [w for w in re.findall(r"(?<![0-9a-z])[a-z][a-z'\-]*", t) if w not in _UNITS]
    return " ".join(words[:3])


def _clock(dt_utc: datetime, tz) -> str:
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%-I:%M%p").lower().replace(":00", "")


def facts(user, session, now: datetime | None = None) -> dict | None:
    from models import Meal, Workout, WorkoutSession, WeightLog, active
    from timefmt import local_day_bounds, resolve_tz
    import adaptive_targets
    tz = resolve_tz(user)
    start_today, _ = local_day_bounds(user, now=now)
    since = start_today - timedelta(days=DAYS)
    meals = active(session, Meal, user_id=user.id).filter(Meal.eaten_at >= since, Meal.eaten_at < start_today).all()
    by_day: dict[int, list] = defaultdict(list)
    for m in meals:
        if m.eaten_at is not None:
            by_day[int((start_today - m.eaten_at).total_seconds() // 86400)].append(m)
    days = []
    for back in range(DAYS, 0, -1):
        ms = sorted(by_day.get(back - 1, []), key=lambda m: m.eaten_at)
        label = (start_today - timedelta(days=back) + timedelta(hours=12)).replace(tzinfo=timezone.utc).astimezone(tz).strftime("%a")
        cal = sum(m.calories or 0 for m in ms)
        days.append({"label": label, "items": len(ms), "calories": int(cal), "protein": int(sum(m.protein_g or 0 for m in ms)),
                     "first": _clock(ms[0].eaten_at, tz) if ms else None, "last": _clock(ms[-1].eaten_at, tz) if ms else None,
                     "logged": cal >= MIN_DAY_CAL})
    on_days: dict[str, set] = defaultdict(set)
    per_day_count: Counter = Counter()
    for back, ms in by_day.items():
        for m in ms:
            name = food_name(m.description)
            if name:
                on_days[name].add(back)
                per_day_count[name] += 1
    staples = sorted(((n, len(d), round(per_day_count[n] / len(d), 1)) for n, d in on_days.items() if len(d) >= STAPLE_DAYS),
                     key=lambda x: (-x[1], x[0]))[:6]
    workouts = (active(session, Workout, user_id=user.id)
                .filter(Workout.date >= since, Workout.date < start_today + timedelta(days=1)).all())
    sessions = (session.query(WorkoutSession).filter(WorkoutSession.user_id == user.id, WorkoutSession.status == "done",
                                                     WorkoutSession.finished_at >= since).all())
    # A finished card is one session: closing it also writes a `workouts` row that points back at it. Production
    # 2026-12-20 (user 115): both were counted, and they were told four sessions after doing three.
    mirrored = {w.user_notes for w in workouts if w.user_notes}
    training = ([(w.workout_type or "workout") for w in workouts]
                + [(s.template_key or "session").replace("_", " ") for s in sessions
                   if f"card session #{s.id}" not in mirrored])
    weighins = session.query(WeightLog).filter(WeightLog.user_id == user.id).order_by(WeightLog.weighed_at).all()
    span = (weighins[-1].weighed_at - weighins[0].weighed_at).days if len(weighins) > 1 else 0
    all_meals = active(session, Meal, user_id=user.id).filter(Meal.eaten_at < start_today).all()
    by_all: dict = defaultdict(int)
    for m in all_meals:
        if m.eaten_at is not None:
            by_all[(start_today - m.eaten_at).days] += m.calories or 0
    joined = getattr(user, "created_at", None)
    return {
        "days": days, "staples": staples, "training": training,
        "weighins": len(weighins), "weigh_span_days": span,
        "first_weighin": weighins[0].weighed_at if weighins else None,
        "trend_ok": len(weighins) >= adaptive_targets.MIN_WEIGHINS and span >= adaptive_targets.MIN_SPAN_DAYS,
        "need_weighins": adaptive_targets.MIN_WEIGHINS, "need_span": adaptive_targets.MIN_SPAN_DAYS,
        "days_logged_ever": sum(1 for c in by_all.values() if c >= MIN_DAY_CAL),
        "days_since_joined": (((now or datetime.now(timezone.utc).replace(tzinfo=None)) - joined).days if joined else None),
        "said_intake": getattr(user, "reported_intake", None) or None,
    }


EATING_DAY_LOOKBACK = 10
EATING_DAY_MIN_DAYS = 3


def eating_day(user, session, now: datetime | None = None) -> dict | None:
    """Where they are in their own eating day, from the days they logged: how much of a day's food they have usually
    eaten by this time of day, and when their last item usually comes. None with fewer than EATING_DAY_MIN_DAYS days.
    A fact; it concludes nothing."""
    from models import Meal, active
    from timefmt import local_day_bounds, resolve_tz, utc_now
    now = now or utc_now().replace(tzinfo=None)      # the context clock (timefmt.pinned_clock)
    start_today, _ = local_day_bounds(user, now=now)
    offset = now - start_today
    rows = (active(session, Meal, user_id=user.id)
            .filter(Meal.eaten_at >= start_today - timedelta(days=EATING_DAY_LOOKBACK), Meal.eaten_at < start_today).all())
    by: dict[int, list] = defaultdict(list)
    for m in rows:
        if m.eaten_at is not None:
            by[int((start_today - m.eaten_at).total_seconds() // 86400)].append(m)
    shares, lasts = [], []
    for back, ms in by.items():
        total = sum(m.calories or 0 for m in ms)
        if total < MIN_DAY_CAL:
            continue
        day_start = start_today - timedelta(days=back + 1)
        shares.append(sum(m.calories or 0 for m in ms if m.eaten_at - day_start <= offset) / total)
        lasts.append(max(m.eaten_at for m in ms) - day_start)
    if len(shares) < EATING_DAY_MIN_DAYS:
        return None
    shares.sort()
    lasts.sort()
    last = start_today + lasts[len(lasts) // 2]
    return {"days": len(shares), "share": shares[len(shares) // 2], "last": _clock(last, resolve_tz(user)),
            "now": _clock(now, resolve_tz(user))}


def eating_day_line(user, session, now: datetime | None = None) -> str | None:
    try:
        f = eating_day(user, session, now)
    except Exception as e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("EATING_DAY_FACT_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    if not f:
        return None
    pct = int(round(f["share"] * 100 / 5.0) * 5)
    line = (f"where they are in their eating day (from {f['days']} logged days): by {f['now']} they have usually eaten "
            f"about {pct}% of the day's food, and their last item usually comes around {f['last']}")
    if pct <= 60:
        line += ". Most of today's food is probably still ahead of them: today's total is a running count, not their day"
    elif pct >= 90:
        line += ". Their day is usually about done by now"
    return line


NEAR_TARGET = 0.10               # within a tenth of the target is on it
LEAN_MIN_DAYS = 3                # fewer logged days than this is not a pattern


def against_targets(days: list[dict], user) -> str | None:
    """The logged days put against their targets, in either direction: '- Against their targets, over the 5 days with
    food logged: calories averaged 1,010 of 1,500 (under on 5) …'. None with too few days or no targets.

    Production 2026-12-20: one person had logged about 1,000 calories a day against 1,500 all week and another 3,250
    against 1,650, and the coach talked to both about single meals. Each day was in front of it; the lean was not."""
    logged = [d for d in days if d["logged"]]
    if len(logged) < LEAN_MIN_DAYS:
        return None
    bits = []
    for key, name, unit, target in (("calories", "calories", "", getattr(user, "calorie_target", None)),
                                    ("protein", "protein", "g", getattr(user, "protein_target", None))):
        if not target:
            continue
        under = sum(1 for d in logged if d[key] < target * (1 - NEAR_TARGET))
        over = sum(1 for d in logged if d[key] > target * (1 + NEAR_TARGET))
        avg = sum(d[key] for d in logged) / len(logged)
        lean = ", ".join(x for x in (f"under on {under}" if under else "", f"over on {over}" if over else "") if x) or "on it every day"
        bits.append(f"{name} averaged {avg:,.0f}{unit} of {target:,.0f}{unit} ({lean})")
    if not bits:
        return None
    return (f"- Against their targets, over the {len(logged)} days with food logged: " + "; ".join(bits)
            + ". When most of those days lean one way, that is the thing to talk about, more than any one meal, and it "
              "cuts both ways: too little is as real as too much. It can mean food that wasn't logged, a target that "
              "doesn't fit them, or how they are really eating: you don't know which until you ask.")


def _day_line(d: dict) -> str:
    if not d["items"]:
        return f"{d['label']} nothing logged"
    when = d["first"] if d["first"] == d["last"] else f"{d['first']}–{d['last']}"
    thin = "" if d["logged"] else " (barely logged)"
    return f"{d['label']} {d['calories']:,} cal / {d['protein']}g, {d['items']} items, {when}{thin}"


def _numbers_held(user) -> bool:
    """Their targets have not been shared with them yet (day_one.py): then no target goes beside a total."""
    try:
        import day_one
        return day_one.is_open(user)
    except Exception:  # noqa: BLE001
        return True


def context_block(user, session, now: datetime | None = None) -> str | None:
    if not enabled() or (getattr(user, "onboarding_step", 0) or 0) < 3:
        return None
    try:
        f = facts(user, session, now)
    except Exception as e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("WEEK_REVIEW_FACTS_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    if not f or not any(d["items"] for d in f["days"]):
        return None
    lines = ["## THE LAST 7 DAYS, AND HOW MUCH YOU ACTUALLY KNOW (code-computed from their log; today not included)",
             "- Days: " + " · ".join(_day_line(d) for d in f["days"]) + "."]
    lean = None if _numbers_held(user) else against_targets(f["days"], user)
    if lean:
        lines.append(lean)
    if f["staples"]:
        lines.append("- On 3 or more of those days: " + ", ".join(
            f"{n} ({k} days" + (f", about {per:g} a day" if per >= 2 else "") + ")" for n, k, per in f["staples"]) + ".")
    # What is LOGGED, not what they did (live 2026-12-15, user 108: she lifts without logging, and the coach told her
    # "Squat at 50 after 8 days off during finals").
    lines.append("- Training LOGGED with you this week: " + (", ".join(f["training"]) if f["training"] else "nothing")
                 + ". That is what is logged, not necessarily what they did: never call a gap \"days off\" unless they "
                 "said so.")
    if f["weighins"] == 0:
        weigh = "no weigh-ins on file"
    elif f["weighins"] == 1:
        weigh = f"1 weigh-in on file ({f['first_weighin'].strftime('%b %-d')})"
    else:
        weigh = f"{f['weighins']} weigh-ins on file over {f['weigh_span_days']} days"
    trend = ("enough for a weight trend" if f["trend_ok"] else
             f"not enough for a weight trend: the app needs {f['need_weighins']} over {f['need_span']}+ days")
    joined = f" since they joined {f['days_since_joined']} days ago" if f["days_since_joined"] is not None else ""
    said = (f" The {f['said_intake']:,} cal a day on file is what they SAID they eat, not something the log has shown."
            if f["said_intake"] else "")
    lines.append(f"- What you actually know: {weigh}, {trend}. {f['days_logged_ever']} days with food logged{joined}; a "
                 f"logged day is what they logged, not necessarily everything they ate.{said}")
    lines.append("- Before you say a weight is holding, dropping or rising, what their body burns, or that a plan is "
                 "working, check those counts. With less than that, say what you have seen as what you have seen so far "
                 "(\"from the week I've seen\", \"one weigh-in isn't a trend yet\"), never as a fact about their body.")
    lines.append("- Look across the days, not only today: when they eat, what repeats, where training sits. When they "
                 "bring up a problem (bloating, low energy, the gym feeling harder), check it against this week first, "
                 "and ask what they have already tried before you suggest a fix.")
    return "\n".join(lines)
