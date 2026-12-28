"""
One full recap a day (DAY_RECAP_ENABLED).

Production 2026-12-08 (user 110): "I ate it! Let's recap today" got three texts of numbers. They were right, and they
left out the barre class and the ten minutes of abs she had told the coach about, came with no card, and half an hour
later the automatic nightly recap was still queued to say it all again. The founder: "make the recap better (food,
workouts, everything) while also getting rid of the later recap".

  facts()      everything on file for their day, in one place: what they ate and when, the totals against their
               targets, every session, every logged workout and cardio, what was on their day (a class, a shift),
               a weigh-in, and what they said they'd do that has no outcome yet.
  recap_day    the coach's tool when they ask for a recap, or when it is closing the day with them. It returns the
               facts and marks today's recap as given, so the automatic one does not follow it.
  the nightly  recap (nightly_recap.py) reads the same facts for its line, and stays home when one was given.

Nothing here decides what a recap says. The coach writes it; this is what it is handed.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

FOOD_ROWS = 16
EXERCISES = 10
WEIGH_INS_BACK = 3      # earlier weigh-ins shown beside today's, each with how it was taken
WEIGH_INS_DAYS = 21


def enabled() -> bool:
    return bool(getattr(config, "DAY_RECAP_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _clock(dt_naive_utc: datetime, tz) -> str:
    return dt_naive_utc.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%I:%M %p").lstrip("0").lower()


def _one_line(text, n=50) -> str:
    return " ".join(str(text or "").split())[:n]


def _reading(w, tz, day: str | None = None) -> str:
    """One weigh-in as it was taken: the number, when it was logged, and the note saved with it."""
    local = w.weighed_at.replace(tzinfo=timezone.utc).astimezone(tz)
    note = _one_line(w.notes, 120)
    return (f"{day or local.strftime('%a %b %-d')}, logged {_clock(w.weighed_at, tz)}: {w.weight_lbs:g} lb"
            + (f'. Note saved with it: "{note}"' if note else ". No note saved with it"))


def _exercise_bits(exercises) -> list[str]:
    out = []
    for e in (exercises or [])[:EXERCISES]:
        if not isinstance(e, dict) or not e.get("name"):
            continue
        bit = _one_line(e["name"], 40)
        if e.get("text") and e.get("kind"):
            bit += f" {_one_line(e['text'], 40)}"       # a hold or added-weight row, as its card wrote it ("10 s ×6")
        elif e.get("duration_min"):
            bit += f" {int(e['duration_min'])} min"
        elif e.get("sets") and e.get("reps"):
            bit += f" {e['sets']}x{e['reps']}" + (f" at {e['weight']:g} lb" if isinstance(e.get("weight"), (int, float)) and e["weight"] else "")
        out.append(bit)
    return out


SMALL_HOURS = 5          # a recap asked for before 5 am is about the day that just ended


def day_bounds(user, now: datetime | None = None) -> tuple[datetime, datetime]:
    """[start, end) of the day a recap asked for right now is about, naive UTC."""
    from timefmt import local_day_bounds, resolve_tz
    now = now or _utcnow()
    local = now.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))
    if local.hour < SMALL_HOURS:
        local = (local - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    return local_day_bounds(user, now=local)


def facts(session, user, now: datetime | None = None, bounds: tuple[datetime, datetime] | None = None) -> dict:
    """{'food': [...], 'totals': str|None, 'training': [...], 'on_their_day': [...], 'weight': str|None,
    'not_heard': [...]} for their local day. Every list is of plain sentences the coach can read."""
    from models import Commitment, Event, Meal, SetLog, WeightLog, Workout, WorkoutSession
    from timefmt import resolve_tz
    now = now or _utcnow()
    tz = resolve_tz(user)
    d0, d1 = bounds or day_bounds(user, now)
    out = {"food": [], "totals": None, "training": [], "on_their_day": [], "weight": None, "not_heard": [], "still_ahead": []}

    meals = (session.query(Meal).filter(Meal.user_id == user.id, Meal.deleted_at.is_(None),
                                        Meal.eaten_at >= d0, Meal.eaten_at < d1).order_by(Meal.eaten_at, Meal.id).all())
    for m in meals[:FOOD_ROWS]:
        out["food"].append(f"{_clock(m.eaten_at, tz)} {_one_line(m.description)} ({m.calories or 0} cal, {m.protein_g or 0}g protein)")
    if len(meals) > FOOD_ROWS:
        out["food"].append(f"and {len(meals) - FOOD_ROWS} more items")
    if meals:
        cal, pro = sum(m.calories or 0 for m in meals), sum(m.protein_g or 0 for m in meals)
        t = f"{cal} cal and {pro}g protein eaten"
        ct, pt = getattr(user, "calorie_target", None), getattr(user, "protein_target", None)
        try:
            import goals
            food_in_focus = goals.food_now(user)
        except Exception:  # noqa: BLE001
            food_in_focus = True
        try:
            import day_one
            watching = day_one.is_open(user)
        except Exception:  # noqa: BLE001
            watching = False
        if watching and food_in_focus:
            t += (". Their numbers have not been shared yet (day one is for watching): list what they logged and the "
                  "totals, with no targets and nothing about what was short")
        elif not food_in_focus:
            t += (". They asked for food to be left out: list what they logged and stop there. No targets, "
                  "nothing about what was short, no advice about eating")
        elif ct and pt:
            t += f"; their targets are {ct} cal and {pt}g protein ({ct - cal:+d} cal, {pt - pro:+d}g protein to target)"
        out["totals"] = t
    # Someone who has eaten well under the target for days has heard the target (off_plan.py): the recap was where
    # the shortfall got restated every night.
    try:
        import off_plan
        note = off_plan.recap_note(user, session, now)
        if note:
            out["off_plan"] = note
    except Exception as e:  # noqa: BLE001
        logger.warning("DAY_RECAP_OFF_PLAN_FAILED user=%s err=%s", user.id, e)

    for ws in (session.query(WorkoutSession)
               .filter(WorkoutSession.user_id == user.id, WorkoutSession.status == "done",
                       WorkoutSession.finished_at >= d0, WorkoutSession.finished_at < d1).order_by(WorkoutSession.id).all()):
        rows = session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(True), SetLog.warmup.isnot(True)).order_by(SetLog.id).all()
        names = []
        for r in rows:
            label = r.exercise_label or r.exercise
            if label not in names:
                names.append(label)
        from workouts.templates import title_of
        called = title_of(ws) or (ws.template_key or 'a').replace('_', ' ')     # the name on its card, else its day
        out["training"].append(f"{called} session on the card, {len(rows)} sets done: "
                               + ", ".join(names[:EXERCISES]))
    for w in (session.query(Workout).filter(Workout.user_id == user.id, Workout.deleted_at.is_(None),
                                            Workout.completed.is_(True), Workout.date >= d0, Workout.date < d1)
              .order_by(Workout.date, Workout.id).all()):
        bits = _exercise_bits(w.exercises)
        kind = (w.workout_type or "logged").replace("_", " ")
        out["training"].append((f"{kind}: " + ", ".join(bits)) if bits else f"{kind} (they said they went; no exercises given)")

    opens = (session.query(Commitment).filter(Commitment.user_id == user.id, Commitment.status == "open",
                                              Commitment.who == "user", Commitment.due_at.isnot(None),
                                              Commitment.due_at >= d0, Commitment.due_at < d1).order_by(Commitment.due_at).all())
    # A plan whose time has not come is not something to ask "how did it go" about. Production 2026-12-10 and
    # 12-11 (user 103): the recap asked "How did push day go?" two hours after "going tonight", and "How did the
    # run go?" 33 minutes after "planning on going for a run tonight" (due 10 pm).
    out["not_heard"] = [f"{_one_line(c.what, 80)} (they said they would; you have not heard how it went)"
                        for c in opens if c.due_at <= now]
    out["still_ahead"] = [f"{_one_line(c.what, 80)} (planned for {_clock(c.due_at, tz)}; that time has not come)"
                          for c in opens if c.due_at > now]
    try:
        events = (session.query(Event).filter(Event.user_id == user.id, Event.occurred_at >= d0, Event.occurred_at < d1,
                                              Event.deleted_at.is_(None),
                                              Event.event_type.in_(("scheduled", "in_class", "life", "traveling")))
                  .order_by(Event.occurred_at).all())
    except Exception as e:  # noqa: BLE001
        logger.warning("DAY_RECAP_EVENTS_FAILED user=%s err=%s", user.id, e)
        events = []
    for ev in events[:8]:
        label = _one_line(getattr(ev, "title", None) or getattr(ev, "raw_text", None), 50)
        if label:
            end = f" to {_clock(ev.ends_at, tz)}" if getattr(ev, "ends_at", None) else ""
            out["on_their_day"].append(f"{label}, {_clock(ev.occurred_at, tz)}{end}")

    wl = (session.query(WeightLog).filter(WeightLog.user_id == user.id, WeightLog.weighed_at >= d0, WeightLog.weighed_at < d1)
          .order_by(WeightLog.weighed_at.desc()).first())
    if wl:
        # With the change since the last weigh-in on file (founder 2026-12-09: "the weighed in has more detais like
        # '(-1.5lb)'"). The day is named so a change over a week does not read as overnight.
        earlier = (session.query(WeightLog).filter(WeightLog.user_id == user.id, WeightLog.weighed_at < d0,
                                                   WeightLog.weighed_at >= d0 - timedelta(days=WEIGH_INS_DAYS))
                   .order_by(WeightLog.weighed_at.desc()).limit(WEIGH_INS_BACK).all())
        prev = earlier[0] if earlier else (session.query(WeightLog).filter(WeightLog.user_id == user.id, WeightLog.weighed_at < d0)
                                           .order_by(WeightLog.weighed_at.desc()).first())
        out["weight"] = f"weighed {wl.weight_lbs:g} lb"
        if prev and prev.weight_lbs:
            delta = round(float(wl.weight_lbs) - float(prev.weight_lbs), 1)
            when = prev.weighed_at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%a")
            out["weight"] += (f" ({'+' if delta > 0 else '−' if delta < 0 else '±'}{abs(delta):g} lb since {when})"
                              if delta else f" (same as {when})")
            # How each one was taken, beside the change. Production 2026-12-24 (user 110): "weighed 119.5 lb, −1.8
            # since Tue" set a morning reading at home against Tuesday's, taken in the afternoon after lunch on the
            # gym's machine. Both notes were on file; only the two numbers were handed over.
            out["weigh_ins"] = [_reading(wl, tz, "today")] + [_reading(w, tz) for w in (earlier or [prev])]
        else:
            out["weight"] += " (first weigh-in on file)"
    return out


def render(f: dict) -> str:
    """The facts as the coach reads them."""
    lines = []
    lines.append("FOOD (one line per item logged, with when they ate it; items eaten together are one meal):")
    lines += [f"- {x}" for x in f["food"]] or ["- nothing logged today (unknown, not zero)"]
    if f["totals"]:
        lines.append(f"TOTALS: {f['totals']}")
    if f.get("off_plan"):
        lines.append(f"HOW TO TREAT THOSE TOTALS TONIGHT (this outranks the example about coming up short): {f['off_plan']}")
    lines.append("TRAINING AND MOVEMENT (everything on file for today):")
    lines += [f"- {x}" for x in f["training"]] or ["- nothing on file"]
    if f["on_their_day"]:
        lines.append("ALSO ON THEIR DAY:")
        lines += [f"- {x}" for x in f["on_their_day"]]
    if f.get("still_ahead"):
        lines.append("STILL AHEAD TODAY (a plan, not a result: do not ask how it went; at most wish them well for it):")
        lines += [f"- {x}" for x in f["still_ahead"]]
    if f["not_heard"]:
        lines.append("SAID THEY WOULD, NO OUTCOME ON FILE:")
        lines += [f"- {x}" for x in f["not_heard"]]
    if f["weight"]:
        lines.append(f"WEIGH-IN: {f['weight']}")
    if f.get("weigh_ins"):
        lines.append("HOW EACH WEIGH-IN WAS TAKEN (a change says something only between two taken the same way: the same "
                     "time of day, the same scale, before or after eating. When today's and the last one differ in that, "
                     "set today's against an earlier one taken like it, or give today's number without a change):")
        lines += [f"- {x}" for x in f["weigh_ins"]]
    return "\n".join(lines)


def today_note(session, user, d0: datetime, d1: datetime) -> str | None:
    """The same facts for the automatic nightly line (nightly_recap.write_line). None when nothing happened."""
    f = facts(session, user, bounds=(d0, d1))
    if not (f["food"] or f["training"]):
        return None
    return render(f)


def given_today(user, now: datetime | None = None) -> bool:
    """A recap already reached them for this day: the nightly one, or one the coach gave when they asked."""
    import nightly_recap
    d0, d1 = day_bounds(user, now)
    return any(d0 <= at < d1 for at in nightly_recap._log(user))


def mark_given(user_id: int, now: datetime | None = None) -> None:
    """Stamp the recapped day in the nightly recap's own log. A recap given after midnight for the day that just
    ended is stamped inside that day, so it does not also cancel the coming evening's."""
    import nightly_recap
    from models import get_session, User
    now = now or _utcnow()
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return
        log = [at.isoformat() for at in nightly_recap._log(user)][-7:]
        _, d1 = day_bounds(user, now)
    finally:
        session.close()
    at = min(now, d1 - timedelta(minutes=1)).replace(microsecond=0)
    nightly_recap._set_pref(user_id, nightly_recap_log=log + [at.isoformat()])
    logger.info("DAY_RECAP_GIVEN user=%s at=%s (the automatic recap stays home for that day)", user_id, at)


RECAP_DAY_TOOL = {
    "name": "recap_day",
    "description": (
        "Everything on file for their day, for when they ask for a recap ('let's recap today', 'how did today go', "
        "'sum up my day') or you are closing the day with them. Call it BEFORE you write the recap: a recap from "
        "memory leaves things out. The result lists what they ate, the totals against their targets, every session "
        "and logged workout, what else was on their day, and what they said they'd do that you have not heard "
        "about. Calling it also counts as today's recap, so the automatic nightly one does not follow yours."),
    "input_schema": {"type": "object", "properties": {}},
}


_SECTION_RE = re.compile(r"^\s*(food|training|also|tomorrow)\s*:\s*(.+)$", re.I)


def layout(text: str) -> str:
    """The coach's labelled lines, set apart for a phone (founder 2026-12-09: "add more spaces perhaps and also add
    more bold or different font types to distinguish each little section", then "add more bullet points"): each label
    in bold capitals on its own line, its items as bullets under it, a blank line between sections. Lines that are
    not a section stay as they are."""
    from workouts.summary_card import bold
    out, prev_section = [], False
    for line in (text or "").split("\n"):
        m = _SECTION_RE.match(line)
        if m:
            if out and out[-1].strip():
                out.append("")
            out.append(bold(m.group(1).upper()))
            # Each item its own bullet (founder 2026-12-09: "what if we also add more bullet points?").
            items = [x.strip() for x in re.split(r"\s+·\s+", m.group(2).strip()) if x.strip()]
            out.extend(f"• {x}" for x in items)
            prev_section = True
        else:
            if prev_section and line.strip() and out and out[-1].strip():
                out.append("")
            out.append(line)
            prev_section = False if not line.strip() else prev_section
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def how_text(*, totals: str = "none") -> str:
    """How a recap of the day is written, for the coach: on ask (recap_day) and for the nightly text.
    `totals` says where the day's calorie and protein totals go: 'card' (the macros card follows), 'text' (no day
    card follows, so they close the food line), or 'none'.

    Founder 2026-12-09, on the first demo (three dense paragraphs): "the wall of text might be too much ngl. we can
    better format the text and stuff to make it much more structured". One text, labelled lines, a few words each."""
    how = ("HOW TO WRITE IT: ONE text, laid out as short labelled lines, not paragraphs. A line for each that applies, in "
           "this order, its items separated by ' · ' (each item becomes a bullet point; a few words each):\n"
           "food: each meal as an item (shake at lunch · veggie fajitas at dinner · tiramisu and two bars), then the "
           "one thing to know as the last item (protein came up 47g short)\n"
           "training: every thing they did, however small (barre 60 min · upper · abs 10 min · incline walk 30 min)\n"
           "also: anything else on their day, with its detail: a weigh-in with its change as given above "
           "(weighed 117.5 lb, −0.5 since Sun). Leave the line out if nothing\n"
           "tomorrow: the one thing that would make tomorrow easier\n"
           "Something they said they'd do whose time has passed, with no outcome on file: ask about it as the last "
           "line, in a few words; do not leave it out and do not assume it happened. A plan that is still ahead is "
           "not asked about. No sentences longer than a line, no list of totals.")
    if totals == "card":
        how += (" The day's calorie and protein totals go on the card: call send_stat_card with kind 'macros' and don't "
                "list them. Every other number stays in the text: durations, weights, the weigh-in and its change, and "
                "one protein figure for the gap if it matters.")
    elif totals == "text":
        how += (" No card of the day follows, so close the food line with the day's totals against their targets, as "
                "two items exactly as TOTALS gives them (1,540 of 2,600 cal · 115 of 150g protein). Every other number "
                "stays too: durations, weights, the weigh-in and its change.")
    return how


def tools() -> list[dict]:
    return [RECAP_DAY_TOOL] if enabled() else []


def handle_recap_day(user_id: int, tool_input: dict, **_kw) -> str:
    if not enabled():
        return "error: not available"
    from models import get_session, User
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return "error: user not found"
        text = render(facts(session, user))
        card = bool(getattr(config, "STAT_CARD_TOOL_ENABLED", False))
    finally:
        session.close()
    try:
        mark_given(user_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("DAY_RECAP_MARK_FAILED user=%s err=%s", user_id, e)
    how = how_text(totals="card" if card else "none")
    return f"ok: their day, from the log.\n{text}\n{how}"
