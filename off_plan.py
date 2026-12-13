"""
When the plan and what they actually do stay apart, the coach protects their health on the path they are on
(OFF_PLAN_FLOORS_ENABLED).

Production 2026-12-10 to 12-12 (user 128). She wants visible abs by a trip on Jan 11. Her target was 1,900 cal and
125g protein; she ate 1,000 to 1,500 and 53 to 63g, day after day, and every recap and log told her how far short
she was. The founder, 12-12: "if her goal is to get abs by jan 11, then the coach should try its best to help her
reach that goal and also help her safely achieve it. for example if we see that she is not really eating more even
though we've told her, there is only so much the coach can do, we cant force feed her. so then the next best thing
to do is make sure she's staying relatively healthy while shes trying to acheive her goal."

Nothing here decides what the coach says. It adds facts the coach did not have, and one principle:

  the days      what they logged on each of the last days, beside the targets (today is not counted: it is not over)
  the floors    the least that is still fine for their body, from the same rules the calculator already uses
                (macro_calculator: resting need x 1.1 and never under CALORIE_FLOOR; the protein that holds muscle,
                protein_pick_bounds). A floor is not a target and is never announced as a goal.
  apart         whether the target and the days have stayed apart: under UNDER_SHARE of the calorie target on most
                of at least MIN_DAYS logged days. Only then is the principle added: saying the plan again is not
                coaching; hold the floors; put the effort where it moves their goal on the path they are on.

Under-eating only. Someone eating over a target has no floor to hold; that case is not handled here.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

LOOKBACK_DAYS = 7
MIN_DAYS = 3                 # logged days needed before "apart" can be said at all
UNDER_SHARE = 0.85           # a day under this share of the calorie target is a day apart from the plan
APART_SHARE = 0.6            # ... on at least this share of the logged days
MIN_DAY_CAL = 300            # a day with less than this logged is a day of not logging, not a day of not eating
FLOOR_RUN_DAYS = 3           # logged days in a row under the calorie floor before that is said on its own


def enabled() -> bool:
    return bool(getattr(config, "OFF_PLAN_FLOORS_ENABLED", False))


def floors(user, session=None) -> dict | None:
    """{'calories': n, 'protein': n} for this person, or None without the stats to work them out."""
    try:
        import macro_calculator as mc
        if not (getattr(user, "weight_lbs", None) and getattr(user, "height_ft", None)):
            return None
        t = mc.calculate_targets(user, session)
        resting = float(t["bmr"])
        if t.get("bmr_formula") == "ten_haaf":
            # The athlete formula is chosen off the training days they LISTED, and charges more at rest. A floor
            # has to be the conservative number: live 2026-12-13 (user 132, seven days ticked on the form) it
            # put the floor at 2,200 against a 2,300 target. The plain resting formula gives 1,950.
            kg = float(user.weight_lbs) * 0.45359237
            cm = (int(user.height_ft) * 12 + int(getattr(user, "height_in", 0) or 0)) * 2.54
            resting = 10 * kg + 6.25 * cm - 5 * int(getattr(user, "age", None) or 25) - 161 + 166 * mc.male_share(getattr(user, "gender", None))
        cal = max(mc.CALORIE_FLOOR, int(round(resting * mc.CUT_INTAKE_FLOOR_X_BMR / 50.0) * 50))
        pro, _hi = mc.protein_pick_bounds(user, t)
        return {"calories": int(cal), "protein": int(pro)}
    except Exception as e:  # noqa: BLE001 — a fact must never break a turn
        logger.warning("OFF_PLAN_FLOORS_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


def days(user, session, now: datetime | None = None) -> list[dict]:
    """[{'day': date, 'calories': n, 'protein': n, 'items': n}] for each of the last LOOKBACK_DAYS local days with
    something real logged, oldest first. Today is left out."""
    from models import Meal, active
    from timefmt import local_day_bounds, resolve_tz
    start_today, _ = local_day_bounds(user, now=now)
    since = start_today - timedelta(days=LOOKBACK_DAYS)
    rows = (active(session, Meal, user_id=user.id).filter(Meal.eaten_at >= since, Meal.eaten_at < start_today).all())
    tz = resolve_tz(user)
    by: dict[int, list] = {}
    for m in rows:
        if m.eaten_at is not None:
            by.setdefault(int((m.eaten_at - since).total_seconds() // 86400), []).append(m)
    out = []
    for i in sorted(by):
        ms = by[i]
        cal = sum(m.calories or 0 for m in ms)
        if cal < MIN_DAY_CAL:
            continue
        local_day = (since + timedelta(days=i, hours=12)).replace(tzinfo=timezone.utc).astimezone(tz).date()
        out.append({"day": local_day, "calories": int(cal), "protein": int(sum(m.protein_g or 0 for m in ms)),
                    "items": len(ms)})
    return out


def facts(user, session, now: datetime | None = None) -> dict | None:
    """Everything the block says, as data. None when there are no targets or nothing logged, or when food is
    something they asked to be left out (goals.food_now): targets are not held against someone here for their workouts."""
    ct, pt = getattr(user, "calorie_target", None), getattr(user, "protein_target", None)
    if not ct or not pt:
        return None
    try:
        import goals
        if not goals.food_now(user):
            return None
        import day_one
        if day_one.is_open(user):          # nobody is "off the plan" before they have been told what it is
            return None
    except Exception:  # noqa: BLE001
        pass
    ds = days(user, session, now)
    if not ds:
        return None
    fl = floors(user, session)
    n = len(ds)
    under_target = sum(1 for d in ds if d["calories"] < UNDER_SHARE * ct)
    f = {"calorie_target": int(ct), "protein_target": int(pt), "days": ds, "n": n, "floors": fl,
         "under_target": under_target, "under_protein_target": sum(1 for d in ds if d["protein"] < pt),
         "apart": n >= MIN_DAYS and under_target >= max(2, math.ceil(n * APART_SHARE))}
    if fl:
        f["under_calorie_floor"] = sum(1 for d in ds if d["calories"] < fl["calories"])
        f["under_protein_floor"] = sum(1 for d in ds if d["protein"] < fl["protein"])
        run = 0
        for d in reversed(ds):
            if d["calories"] >= fl["calories"]:
                break
            run += 1
        f["floor_run"] = run                       # logged days in a row, ending yesterday, under the calorie floor
    return f


PRINCIPLE = (
    "What this means for how you coach them. The target and what they eat have stayed apart for days, so they have "
    "heard the target: saying it again, or how far short they came, is not coaching, and you cannot make anyone eat. "
    "Their goal is still theirs and still yours to help with. So:\n"
    "- Stop restating the calorie target and the shortfall. Do not open a log or a recap with what is missing.\n"
    "- Hold the floors. A day at or above both floors is a fine day on the path they have chosen: say so. A day "
    "under a floor is the one thing worth naming, once, with one concrete thing that fixes it (what to add to a "
    "meal they already eat).\n"
    "- Put your effort where it moves THEIR goal on this path. For almost every goal that is protein at each meal "
    "and the sessions actually getting done, more than the calorie number.\n"
    "- If you have not yet, say plainly, once, what to expect for their goal on the path they are on.\n"
    "- Several days in a row under the calorie floor, or signs their body is paying for it (dizzy, exhausted, "
    "getting sick, a missed period, food taking over their thoughts): say that directly and do not help them go "
    "lower. That outranks the goal.")


def _day_words(d: dict) -> str:
    return f"{d['day'].strftime('%a')} {d['calories']:,} cal / {d['protein']}g"


def context_block(user, session, now: datetime | None = None) -> str | None:
    """The block for the coach, or None when switched off or there is nothing to say."""
    if not enabled():
        return None
    try:
        f = facts(user, session, now)
    except Exception as e:  # noqa: BLE001
        logger.warning("OFF_PLAN_FACTS_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    if not f:
        return None
    n = f["n"]
    lines = ["## THE PLAN AND WHAT THEY ACTUALLY EAT (worked out in code from their log; today is not counted)",
             f"- Targets: {f['calorie_target']:,} cal and {f['protein_target']}g protein a day.",
             "- Logged days: " + " · ".join(_day_words(d) for d in f["days"]) + ".",
             f"- Well under the calorie target (less than {int(UNDER_SHARE * 100)}% of it) on {f['under_target']} of "
             f"{n}; under the protein target on {f['under_protein_target']} of {n}."]
    fl = f.get("floors")
    if fl:
        lines.append(
            f"- Their floors, the least that is still fine for their body: {fl['calories']:,} cal and {fl['protein']}g "
            f"protein. These are not targets and not something to set as a goal or quote as one, and \"floor\" is "
            f"your word, never said to them (a day above them is \"a good day\", not \"above your floors\"). Under the calorie "
            f"floor on {f['under_calorie_floor']} of {n} days ({f['floor_run']} in a row up to yesterday); under the "
            f"protein floor on {f['under_protein_floor']} of {n}.")
    if fl and f.get("floor_run", 0) >= FLOOR_RUN_DAYS and not f["apart"]:
        # Said even when the days are not "apart" from the target by the count above (a target that sits close
        # to the floor): live 2026-12-13 (user 110, travelling) five logged days in a row under 1,400.
        lines.append(
            f"- {f['floor_run']} logged days in a row under the calorie floor. First make sure it is what they ate "
            "and not only what they logged (a missed dinner in the log is not a missed dinner): ask once, plainly. "
            "If it is real, say directly that it is too little for their body and help them add one thing to a "
            "meal they already eat. Do not help them go lower. That outranks the goal.")
    if f["apart"]:
        lines.append(PRINCIPLE)
    return "\n".join(lines)


def recap_note(user, session, now: datetime | None = None) -> str | None:
    """One line for the nightly recap's facts when they are off the plan: the recap is where the shortfall was
    restated every night."""
    if not enabled():
        return None
    try:
        f = facts(user, session, now)
    except Exception:  # noqa: BLE001
        return None
    if not f or not f["apart"]:
        return None
    fl = f.get("floors")
    floor_words = (f" The least that is still fine for their body is {fl['calories']:,} cal and {fl['protein']}g protein: "
                   "at or above both, call it a good day in those plain words; under one, that is the single thing to "
                   "name, with one fix. Never use the word \"floor\" or those two numbers as a goal with them." if fl else "")
    return ("They have eaten well under their calorie target on most logged days and have heard the target. Do NOT "
            "write how far short of the calorie or protein target they came tonight, and give tonight's totals as "
            "plain numbers (\"1,620 cal · 100g protein\"), not \"of\" the target." + floor_words)
