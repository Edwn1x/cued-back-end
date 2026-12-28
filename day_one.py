"""
Day one is for watching: setup closes by asking to see a normal day of eating, and the numbers come after
(DAY_ONE_OBSERVE_ENABLED).

What the founder does by hand. To five new people in a row, right after code's close had told them "2850 cal and
125g protein a day to start", he sent his own version:

  12-05  "For today we're going to start off with you sending me a picture of everything you eat/drink just so I
          can get an idea of your calorie intake for a day."
  12-07  "Hey Samuel, have you ate anything today? I want to get an understanding of what a normal day of eating
          looks for you."
  12-10  "To keep it easy for today, just send me pics of your food so I can get an idea of what a day of eating
          looks like for you."
  12-13  "For today I just want you to send me pics of all the food you eat, snacks and drinks included. I want to
          get a basic understanding of what a day of eating looks like for you. I know its Sunday so enjoy yourself."

A number on day one is a formula's guess about a person nobody has watched yet (four of this week's first
targets were recalculated by hand). So the close asks for the day, in his words, and says no number. The coach
knows the starting numbers and that they have not been shared; it shares them once, after it has seen a day of
their eating or when they ask, tied to what it saw.

  close_line     the founder's line, in place of "X cal and Yg protein a day to start ... Text me what you eat"
  open           from the close until the numbers have been said. Code notices that by itself: an outbound text
                 carrying both of their target numbers.
  while open     the day's totals stay in what the coach sees; "remaining vs target" does not, here or in the
                 briefing, the evening check or the recap.

State: users.features_introduced["day_one"] = {"at": iso, "told_at": iso | None}.
In plan mode also "mode": "provisional", then "plan": {...} once set; with the plan from facts (the last section of
this file) "habits": {"at": iso, "items": [...]} while the habits are set and the number is still to come.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

KEY = "day_one"
LINE = ("For today I just want you to send me pics of all the food you eat, snacks and drinks included. I want to get "
        "a basic understanding of what a day of eating looks like for you.")
LINE_TOMORROW = ("Tomorrow I just want you to send me pics of all the food you eat, snacks and drinks included. I want "
                 "to get a basic understanding of what a day of eating looks like for you.")
LATE_HOUR = 20                  # a close this late has no "today" left to watch

# The plan, together (FIRST_PLAN_ENABLED; founder 2026-12-15). The close gives a number from the start, said as a
# formula's starting point to take with a grain of salt; the coach watches how they eat and live; once it has seen
# enough it proposes a plan built from them, they talk it over, and the plan is set when they agree. Founder: "we can
# give them a number from the start, but we also tell them to take it with a grain of salt for now since that number
# is based off a formula and not actually tailored to them and once we see how they eat and live for a while we can set
# a plan in motion for real change"; "ideally we want as much days as possible, but also setting a nice clear easy
# achievable number keeps them engaged"; "it doesnt have to be set up on the sundays, but it should be something that
# could be reviewed and discussed".
PROVISIONAL_LINE = ("Here's a starting point: {cal} cal and {pro}g protein a day. Take it with a grain of salt for now, "
                    "it's from a formula, not tailored to you yet. For the next week just send me what you eat and how "
                    "your days go, and once I've seen how you eat and live, we'll set a plan that's actually yours.")
FULL_DAY_CAL = 800              # a logged day under this is a day of not logging, not a day of eating
READY_FULL_DAYS = 5             # this many full days seen → ready to talk about the plan
READY_AFTER_DAYS = 7            # ... or this many days in, with at least READY_MIN_FULL full days seen
READY_MIN_FULL = 3
CUT_FIRST_STEP = 300            # a cut starts this much under what they actually eat (never under the formula's number)


def enabled() -> bool:
    return bool(getattr(config, "DAY_ONE_OBSERVE_ENABLED", False)) or plan_mode()


def plan_mode() -> bool:
    return bool(getattr(config, "FIRST_PLAN_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _state(user) -> dict | None:
    feats = getattr(user, "features_introduced", None)
    st = feats.get(KEY) if isinstance(feats, dict) else None
    return st if isinstance(st, dict) and st.get("at") else None


def close_line(user, now: datetime | None = None, targets: dict | None = None) -> str:
    if plan_mode():
        cal = (targets or {}).get("calories") or getattr(user, "calorie_target", None)
        pro = (targets or {}).get("protein") or getattr(user, "protein_target", None)
        if cal and pro:
            return PROVISIONAL_LINE.format(cal=f"{int(cal):,}", pro=int(pro))
    try:
        from timefmt import resolve_tz
        local = (now or _utcnow()).replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))
        return LINE_TOMORROW if local.hour >= LATE_HOUR else LINE
    except Exception:  # noqa: BLE001
        return LINE


def start(user_id: int, now: datetime | None = None) -> None:
    """The close asked for the day and gave no number. Called by week_one.send_close."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return
        feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        feats[KEY] = {"at": (now or _utcnow()).replace(microsecond=0).isoformat(), "told_at": None}
        if plan_mode():
            feats[KEY]["mode"] = "provisional"           # the number was given at the close; the plan is still to come
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
    finally:
        session.close()
    logger.info("DAY_ONE_STARTED user=%s", user_id)


def is_open(user) -> bool:
    """The numbers have not been shared yet. Read by everything that would put a target next to a total."""
    st = _state(user) if enabled() else None
    return bool(st) and not st.get("told_at")


def _says_both(body: str, cal: int, pro: int) -> bool:
    text = (body or "").replace(",", "")
    return bool(re.search(rf"(?<!\d){int(cal)}(?!\d)", text)) and bool(re.search(rf"(?<!\d){int(pro)} ?g\b", text))


def settle(user, session, now: datetime | None = None) -> bool:
    """True when the numbers have now been said (an outbound text since the close carries both): the state is
    closed and everything reads targets again."""
    from models import Message
    from sqlalchemy.orm.attributes import flag_modified
    st = _state(user)
    if not st or st.get("told_at") or st.get("mode") == "provisional":
        return False
    cal, pro = getattr(user, "calorie_target", None), getattr(user, "protein_target", None)
    if not cal or not pro:
        return False
    try:
        since = datetime.fromisoformat(str(st["at"]))
    except (TypeError, ValueError):
        return False
    rows = (session.query(Message.body).filter(Message.user_id == user.id, Message.direction == "out",
                                               Message.created_at >= since).order_by(Message.id).all())
    if not any(_says_both(r[0], cal, pro) for r in rows):
        return False
    feats = dict(user.features_introduced)
    feats[KEY] = {**st, "told_at": (now or _utcnow()).replace(microsecond=0).isoformat()}
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()
    logger.info("DAY_ONE_NUMBERS_TOLD user=%s", user.id)
    return True


def _seen(user, session, since: datetime) -> tuple[int, list[tuple[int, int]]]:
    """(items logged since the close, [(calories, protein)] for each full local day that has ended with food on it)."""
    from models import Meal, active
    from timefmt import local_day_bounds
    rows = active(session, Meal, user_id=user.id).filter(Meal.eaten_at >= since).all()
    start_today, _ = local_day_bounds(user)
    by: dict[int, list] = {}
    for m in rows:
        if m.eaten_at is not None and m.eaten_at < start_today:
            by.setdefault((start_today - m.eaten_at).days, []).append(m)
    done = [(sum(x.calories or 0 for x in ms), sum(x.protein_g or 0 for x in ms)) for _d, ms in sorted(by.items(), reverse=True)]
    return len(rows), done


def _start_from_seen(target: int, day_cal: int, user=None) -> int | None:
    """The start from the day seen when the formula's number is more than macro_calculator.RAMP_MAX_STEP above it,
    else None. Only for someone gaining, the same rule set_targets(current_intake) steps by
    (TARGET_RAMP_GAIN_ONLY_ENABLED): a cut is never ramped up, so it is never promised here either."""
    try:
        import macro_calculator as mc
        if user is not None:
            gp = mc.goal_profile(user)
            pct, _label = mc.goal_pct(getattr(user, "goal", None) or "", age=gp["age"], bmi=gp["bmi"],
                                      experience=gp["experience"])
            if pct < 0:
                return None
        if day_cal and day_cal >= 800 and target > mc.ramp_cap(int(day_cal)):
            return mc.ramp_cap(int(day_cal))
    except Exception:  # noqa: BLE001
        pass
    return None


def _formula(user) -> tuple[int | None, int | None]:
    """The formula's numbers they were given at the close (or the computed ones)."""
    cal = getattr(user, "calorie_target_computed", None) or getattr(user, "calorie_target", None)
    pro = getattr(user, "protein_target_computed", None) or getattr(user, "protein_target", None)
    return (int(cal) if cal else None, int(pro) if pro else None)


def propose(user, avg_cal: int) -> tuple[int, int, str]:
    """(calories, protein, why) for the plan, from what they actually eat toward their goal, one step."""
    import macro_calculator as mc
    cal, pro = _formula(user)
    cal, pro = cal or 2000, pro or 120
    gp = mc.goal_profile(user)
    pct, _label = mc.goal_pct(getattr(user, "goal", None) or "", age=gp["age"], bmi=gp["bmi"], experience=gp["experience"])
    easy = mc.easy_calories if mc.easy_numbers() else (lambda x: int(round(float(x) / 50.0) * 50))
    if pct < 0:
        if avg_cal > cal:
            start = max(cal, easy(avg_cal - CUT_FIRST_STEP))
            why = f"about {CUT_FIRST_STEP} under what they eat now, a first step toward the formula's {cal:,}"
        else:
            start, why = cal, "the formula's number already sits at or above what they eat"
    else:
        if cal > mc.ramp_cap(avg_cal):
            start = mc.ramp_cap(avg_cal)
            why = f"about 20% above what they eat now, a first step toward the formula's {cal:,}"
        elif avg_cal > cal:
            start, why = easy(avg_cal), "what they already eat, which is above the formula's number"
        else:
            start, why = cal, "the formula's number is within reach of what they eat"
    return int(max(start, mc.CALORIE_FLOOR)), int(pro), why


def plan_facts(user, session, now: datetime | None = None) -> dict | None:
    st = _state(user)
    if not st or st.get("told_at") or st.get("mode") != "provisional":
        return None
    import hand_texts
    if hand_texts.held(user):          # their number was set by hand: there is no plan left to propose over it
        return None
    since = datetime.fromisoformat(str(st["at"]))
    _items, done = _seen(user, session, since)
    full = [(c, p) for c, p in done if c >= FULL_DAY_CAL]
    days_in = ((now or _utcnow()) - since).days
    ready = len(full) >= READY_FULL_DAYS or (days_in >= READY_AFTER_DAYS and len(full) >= READY_MIN_FULL)
    f = {"days_in": days_in, "full": len(full), "ready": ready, "given": _formula(user)}
    if full:
        f["avg_cal"] = int(round(sum(c for c, _ in full) / len(full) / 10.0) * 10)
        f["avg_pro"] = int(round(sum(p for _, p in full) / len(full)))
        f["proposal"] = propose(user, f["avg_cal"])
    return f


def _plan_block(user, session, now: datetime | None = None) -> str | None:
    f = plan_facts(user, session, now)
    if not f:
        return None
    gcal, gpro = f["given"]
    given = f"{gcal:,} cal and {gpro}g protein" if gcal and gpro else "a starting number"
    if not f["ready"]:
        return ("## THEIR NUMBERS ARE A STARTING POINT, NOT THE PLAN YET\n"
                f"At the close they got {given} a day as a formula's starting point, to take with a grain of salt, "
                "and were told you'd set a plan that's actually theirs once you've seen how they eat and live. "
                f"So far: {f['full']} full day{'s' if f['full'] != 1 else ''} logged, {f['days_in']} days in.\n"
                "- Log what they send and give the day's total beside that number, plainly. No \"short\", no \"over\", "
                "no \"left\", and no changes to how they eat yet: you are learning them.\n"
                "- If they ask about the number: it's the formula's estimate, and the real plan comes from what you "
                "see over these days.")
    cal, pro, why = f["proposal"]
    return ("## TIME TO SET THEIR PLAN TOGETHER\n"
            f"You've seen {f['full']} full days over {f['days_in']} days: about {f['avg_cal']:,} cal and {f['avg_pro']}g "
            f"protein a day (the days themselves are in THE LAST 7 DAYS). They started on {given}, the formula's "
            f"number. The plan you'd propose: {cal:,} cal and {pro}g protein a day ({why}).\n"
            "Bring it up in THIS reply, after anything they asked or sent is handled (log their food first), unless "
            "they are in the middle of something that can't wait: say what you saw in a line or two, put the numbers "
            "to them as a plan to talk over, and ask if they work. When they agree, call set_plan (with their number "
            "instead, if they want a different one). If you already proposed it and they haven't answered, don't "
            "propose again; leave it with them.\n"
            "Until it is set, their numbers are still the formula's starting point: give totals plainly, never "
            "\"short\", \"over\" or \"left\" against them.")


SET_PLAN_TOOL = {
    "name": "set_plan",
    "description": (
        "Set the plan you talked over with them, once they agree (the TIME TO SET THEIR PLAN TOGETHER block). "
        "Without calories it sets the plan in that block; with calories (and protein_g), the numbers they asked for "
        "instead, within reason of it. Code records what they actually eat beside it. Only after they said yes."
    ),
    "input_schema": {"type": "object", "properties": {
        "calories": {"type": "integer", "description": "only if they asked for a different number"},
        "protein_g": {"type": "integer", "description": "only if they asked for a different number"}},
        "required": []},
}


def handle_set_plan(user_id: int, tool_input: dict, *, message_id=None) -> str:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is not None and from_facts(user):
            return _set_from_facts(session, user, tool_input or {})
        f = plan_facts(user, session) if user else None
        if not f or not f.get("proposal"):
            return "error: there is no plan to set yet (keep watching)"
        cal, pro, _why = f["proposal"]
        ti = tool_input or {}
        want_cal, want_pro = ti.get("calories"), ti.get("protein_g")
        if want_cal:
            if not (0.8 * cal <= int(want_cal) <= 1.2 * cal):
                return f"error: {want_cal} is too far from the plan's {cal:,}; offer something within about 20% of it"
            cal = int(want_cal)
        if want_pro:
            if not (0.7 * pro <= int(want_pro) <= 1.4 * pro):
                return f"error: {want_pro}g is too far from {pro}g; offer something closer"
            pro = int(want_pro)
        user.calorie_target, user.protein_target, user.targets_source = cal, pro, "plan"
        user.reported_intake = f["avg_cal"]
        feats = dict(user.features_introduced)
        feats[KEY] = {**feats[KEY], "told_at": _utcnow().replace(microsecond=0).isoformat(),
                      "plan": {"calories": cal, "protein": pro, "from_avg": f["avg_cal"], "days": f["full"]}}
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
    finally:
        session.close()
    logger.info("FIRST_PLAN_SET user=%s calories=%s protein=%s from_avg=%s days=%s", user_id, cal, pro, f["avg_cal"], f["full"])
    return (f"ok: their plan is {cal:,} cal and {pro}g protein a day, set together from what you've seen. From here "
            "you coach from it as usual, and it steps with their weight.")


def tools(user=None) -> list[dict]:
    """set_plan while the plan step exists. For the list everyone is sent (user None) the switch alone decides which
    of the two definitions it is (trial.py)."""
    if not plan_mode():
        return []
    return [SET_PLAN_FACTS_TOOL] if from_facts(user) else [SET_PLAN_TOOL]


def context_block(user, session, now: datetime | None = None) -> str | None:
    """What the coach is told while the numbers are still unshared: keep watching, or, once a full day is in,
    share them now. In plan mode: watching with a provisional number, then time to set the plan together."""
    if not is_open(user):
        return None
    if (_state(user) or {}).get("mode") == "provisional":
        try:
            if from_facts(user):
                return _facts_block(user, session, now)
            return _plan_block(user, session, now)
        except Exception as e:  # noqa: BLE001
            logger.warning("FIRST_PLAN_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
            return None
    try:
        if settle(user, session, now):
            return None
        st = _state(user)
        since = datetime.fromisoformat(str(st["at"]))
        items, done = _seen(user, session, since)
    except Exception as e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("DAY_ONE_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    cal, pro = getattr(user, "calorie_target", None), getattr(user, "protein_target", None)
    numbers = f"{cal:,} cal and {pro}g protein a day" if cal and pro else "not worked out yet"
    if done and cal and pro:
        day_cal, day_pro = done[-1]
        start = _start_from_seen(cal, day_cal, user)
        if start:
            # The formula's number sits far above the day they ate: start from the day seen. Live 2026-12-15 (user
            # 115): "Yesterday came to 2,020 cal and 186g protein. From that, I'd start you at 3,500" — 1,500 a day
            # more than he eats, and not from that day at all.
            return ("## YOU HAVE SEEN A DAY OF THEIR EATING: SHARE THEIR NUMBERS NOW (they have not heard them)\n"
                    "Setup closed by asking to see a normal day before giving any number. That day is in: "
                    f"{day_cal:,} cal and {day_pro}g protein logged. The formula's starting number is {cal:,} cal, "
                    f"{cal - day_cal:,} a day more than they ate: too far to start from. Start from the day you saw: in "
                    f"THIS turn call set_targets with current_intake={day_cal}; it records what they eat now and "
                    f"steps the start to about {start:,} cal (and protein to match). Then tell them, in one or two "
                    "sentences, what their day came to and the numbers the tool gave, as a start that comes from that "
                    "day and goes up as they settle in (\"Yesterday came to about 2,020. I'd start you at 2,450 and "
                    "build from there.\"). Say the one thing you would change first, if anything. This is said once.")
        return ("## YOU HAVE SEEN A DAY OF THEIR EATING: SHARE THEIR NUMBERS NOW (they have not heard them)\n"
                "Setup closed by asking to see a normal day before giving any number. That day is in: "
                f"{day_cal:,} cal and {day_pro}g protein logged"
                + (f" (and {len(done) - 1} more day{'s' if len(done) > 2 else ''} since)" if len(done) > 1 else "") + ". "
                f"Their starting numbers are {numbers}.\n"
                "In THIS text, unless they are in the middle of something that cannot wait, tell them: what their day "
                "came to, then the numbers you are starting them at, both of them, in one or two sentences, as a "
                "starting point that comes from what you saw (\"Yesterday came to about 2,070 cal and 148g protein. "
                "From that I'd start you at 2,300 and 164g.\"). Say the one thing you would change first, if "
                "anything. This is said once; after it you coach from the numbers as usual.")
    seen = "nothing logged yet" if not items else f"{items} item{'s' if items != 1 else ''} logged so far, the first day still going"
    return ("## DAY ONE IS FOR WATCHING (their numbers have NOT been shared yet)\n"
            "Setup closed by asking for one thing: pictures of everything they eat for a day, so you can see what a "
            f"normal day looks like. No number was given. Their starting numbers are {numbers}; that is the "
            f"formula's estimate and they have not heard it. Since then: {seen}.\n"
            "- While you are still watching: log what they send and give the running total for the day. Nothing "
            "about targets, what is left or what is short, and no changes to how they eat. You are learning them.\n"
            "- If they ask for their numbers, tell them, both, as a starting estimate. Otherwise they come once a "
            "full day is in.")


# ── The plan from facts (PLAN_FROM_FACTS_ENABLED; founder 2026-12-27) ────────────────────────────────────────────────
# Founder: "since it is the holidays and vacations, we're not really getting a real representation of their diet. so
# i feel like perhaps we dont necessarily take just numbers from their logs, but more like patterns, habits, foods
# they eat, etc etc, and pair that with our calculated number, combine it with the goal that they want, and combine
# it with their input to get the actual number and plan".
#
# Production that day: a plan was set from five days that were a buffet, Christmas Eve, Christmas Day and a day typed
# in from memory the next afternoon, 400 a day above the formula's number; and someone who asked what they burn was
# told "about 3,000" when the app's own formula said 3,520, then given a number worked out from the 3,000. The step
# averaged whatever was logged (the two hours after setup counted as a day) and handed the coach a finished number.
# The coach was never shown what the formula says they burn, or what their goal needs a week.
#
# With the switch on the coach gets the facts and no number: the formula's burn and what it rests on, the goal and
# its arithmetic, each day seen with what code can tell about it, and where to look for what repeats. It asks them
# how a normal week goes, may set habits first and leave the number for a normal week, and sets the number with them.
# Code concludes nothing here. The one thing it decides is the range set_plan takes (allowed()).
SWITCH = "PLAN_FROM_FACTS_ENABLED"
NORMAL_DAYS_FOR_NUMBER = 3      # days with no mark, after the habits were set, before the block says the number is due
DAYS_SHOWN = 10
HABITS_MAX = 3
REBUILT_GRACE_HOURS = 4         # a late dinner logged after midnight is not a day typed in from memory
KCAL_PER_LB = 3500
_SOURCES = {"user": "their own pick, or set for them by hand", "plan": "a plan set with them",
            "adaptive": "moved by the scale"}
_LIMITS = {"deficit≤500 (training)": "no more than 500 a day under while they train",
           "deficit≤31kcal/lb fat": "no more than their body fat can supply in a day",
           "EA floor 30kcal/kg FFM": "not under what their training needs"}


def from_facts(user=None) -> bool:
    """The plan step hands the coach facts, not a number: on for everyone (the switch) or for this person (trial.py)."""
    if not plan_mode():
        return False
    try:
        import trial
        return trial.on(SWITCH, user)
    except Exception:  # noqa: BLE001
        return False


def holiday(d) -> str | None:
    """The public holidays people eat differently on. A date's name; it decides nothing."""
    fixed = {(1, 1): "New Year's Day", (7, 4): "July 4th", (12, 24): "Christmas Eve", (12, 25): "Christmas Day",
             (12, 31): "New Year's Eve"}
    if (d.month, d.day) in fixed:
        return fixed[(d.month, d.day)]
    if d.month == 11 and d.weekday() == 3 and 22 <= d.day <= 28:
        return "Thanksgiving"
    return None


def days_seen(user, session, since: datetime, now: datetime | None = None) -> list[dict]:
    """Each local day from the day setup closed through yesterday, oldest first (the last DAYS_SHOWN), with what was
    logged on it and what code can tell about it:

      setup day        the day setup closed: they started logging partway through it
      nothing logged / barely logged (under FULL_DAY_CAL: a day of not logging, not a day of eating)
      typed in later   half or more of its calories were logged after the day was over
      a public holiday

    `marks` is empty for a day code has nothing to say about. A trip, a party, being ill: those are in what the
    person said, and the coach reads that; nothing here reads their words."""
    from models import Meal, active
    from timefmt import local_day_bounds, resolve_tz
    from week_review import _clock
    tz = resolve_tz(user)
    start_today, _ = local_day_bounds(user, now=now)
    bounds = []
    s, e = local_day_bounds(user, now=since)
    while s < start_today and len(bounds) < 400:
        bounds.append((s, e))
        s, e = local_day_bounds(user, now=e + timedelta(hours=12))
    bounds = bounds[-DAYS_SHOWN:]
    if not bounds:
        return []
    rows = (active(session, Meal, user_id=user.id)
            .filter(Meal.eaten_at >= bounds[0][0], Meal.eaten_at < start_today).all())
    out = []
    for s, e in bounds:
        ms = sorted((m for m in rows if m.eaten_at is not None and s <= m.eaten_at < e), key=lambda m: m.eaten_at)
        local = s.replace(tzinfo=timezone.utc).astimezone(tz)
        cal = int(sum(m.calories or 0 for m in ms))
        setup = s <= since < e
        marks = []
        if setup:
            marks.append(f"setup day, setup closed at {_clock(since, tz)}")
        if not ms:
            marks.append("nothing logged")
        elif cal < FULL_DAY_CAL:
            marks.append("barely logged")
        late = [m for m in ms if m.logged_at is not None and m.logged_at >= e + timedelta(hours=REBUILT_GRACE_HOURS)]
        if ms and cal and sum(m.calories or 0 for m in late) * 2 >= cal:
            marks.append(f"typed in a day or more later ({len(late)} of {len(ms)} items)")
        name = holiday(local.date())
        if name:
            marks.append(name)
        out.append({"start": s, "date": local.date(), "label": local.strftime("%a %b %-d"), "items": len(ms),
                    "calories": cal, "protein": int(sum(m.protein_g or 0 for m in ms)),
                    "first": _clock(ms[0].eaten_at, tz) if ms else None, "last": _clock(ms[-1].eaten_at, tz) if ms else None,
                    "setup": setup, "full": cal >= FULL_DAY_CAL, "marks": marks})
    return out


def allowed(user, computed: dict, eaten: int | None = None) -> dict:
    """The numbers set_plan takes for this person: {"calories": (lo, hi), "protein": (lo, hi)}.

    THE one place that decides it. Today it is exactly the rules that already exist, and nothing new:
      - what set_targets takes: 15% either side of the formula's number for their goal (centred on their own
        maintenance number when they brought one), protein by their size (macro_calculator.protein_pick_bounds);
      - a plan may sit at what they eat on their normal days (`eaten`): up to it for anyone, down to it for someone
        gaining, which is the step the old proposal took (one step from where they are);
      - never under macro_calculator.CALORIE_FLOOR.
    How hard the coach may push someone toward a dated goal is the pace agreed with them (pace.py,
    PACE_WITH_PERSON_ENABLED): macro_calculator.calorie_pick_bounds, the function set_targets asks too, moves the
    bottom of the range by it. With that switch off this is today's range."""
    import macro_calculator as mc
    lo, hi, _centre, by_pace = mc.calorie_pick_bounds(user, computed)
    if eaten:
        hi = max(hi, int(eaten))
        if (computed.get("goal_pct") or 0) >= 0:
            lo = min(lo, int(eaten))
    floor = int(by_pace["floor"]) if by_pace else mc.CALORIE_FLOOR       # with a pace, the floor is the person's own
    lo = max(lo, floor)
    if by_pace and by_pace["teen"]:
        lo = max(lo, int(by_pace["lowest"]))        # under 18 the pace's bottom holds whatever they have been eating
    plo, phi = (mc.protein_pick_bounds(user, computed) if mc.fit_person() else mc.override_bounds(int(computed["protein"])))
    return {"calories": (int(lo), int(max(hi, lo))), "protein": (int(plo), int(max(phi, plo))), "floor": int(floor)}


def _avg(days: list[dict]) -> tuple[int, int] | None:
    if not days:
        return None
    return (int(round(sum(d["calories"] for d in days) / len(days) / 10.0) * 10),
            int(round(sum(d["protein"] for d in days) / len(days))))


def facts(user, session, now: datetime | None = None) -> dict | None:
    """Everything the block says, as data. None when the plan step is not open for them."""
    if plan_facts(user, session, now) is None:
        return None
    import macro_calculator as mc
    st = _state(user)
    since = datetime.fromisoformat(str(st["at"]))
    now = now or _utcnow()
    days = days_seen(user, session, since, now)
    full = [d for d in days if d["full"] and not d["setup"]]
    clean = [d for d in days if d["full"] and not d["marks"]]
    habits = st.get("habits") if isinstance(st.get("habits"), dict) and st["habits"].get("items") else None
    clean_since = 0
    if habits:
        try:
            at = datetime.fromisoformat(str(habits["at"]))
            clean_since = sum(1 for d in clean if d["start"] >= at)
        except (TypeError, ValueError):
            clean_since = 0
    days_in = (now - since).days
    computed = mc.calculate_targets(user, session)
    clean_avg = _avg(clean)
    eaten = clean_avg[0] if clean_avg and len(clean) >= NORMAL_DAYS_FOR_NUMBER else None
    return {"days_in": days_in, "days": days, "full": len(full), "clean": len(clean), "clean_avg": clean_avg,
            "eaten": eaten, "habits": habits, "clean_since": clean_since,
            "talk": len(full) >= READY_FULL_DAYS or (days_in >= READY_AFTER_DAYS and len(full) >= READY_MIN_FULL),
            "number_due": bool(habits) and clean_since >= NORMAL_DAYS_FOR_NUMBER,
            "given": _formula(user), "computed": computed, "allowed": allowed(user, computed, eaten)}


def _r10(x) -> int:
    return int(round(float(x) / 10.0) * 10)


def pace(burn: int, calories: int) -> str:
    """What eating `calories` against a burn of `burn` comes to, in words: the arithmetic, never a promise."""
    gap = int(burn) - int(calories)
    if abs(gap) < 50:
        return "about level with it"
    lb = abs(gap) * 7.0 / KCAL_PER_LB
    return (f"about {_r10(abs(gap)):,} a day {'under' if gap > 0 else 'over'}, about {lb:.1f} lb a week "
            f"{'down' if gap > 0 else 'up'}")


def _formula_lines(user, f: dict) -> list[str]:
    t = f["computed"]
    b = t.get("basis") or {}
    burn = int(t["tdee"])
    days = b.get("training_days")
    rests = (f"about {b['steps']:,} steps a day and {days} training days a week on file" if b.get("steps")
             else f"{days} training days a week from their form; no step count is on file")
    lines = [f"- It says they burn about {_r10(burn):,} cal a day. That rests on {rests}."]
    own = getattr(user, "reported_maintenance", None)
    if own:
        lines.append(f"- They brought a maintenance number of their own, from their own tracking: {int(own):,}.")
    adult = b.get("tdee_adult") if b.get("teen") else None
    if adult:
        if b.get("capped"):
            lines.append("- They are under 18, where this figure is least certain: the adult equation gives about "
                         f"{_r10(adult):,} for the same activity, the teen equation (growth included) about "
                         f"{_r10(b['tdee_teen']):,}, and the app caps the teen figure at 15% above the adult one.")
        else:
            lines.append("- They are under 18, where this figure is least certain: it comes from the teen equation "
                         f"(growth included); the adult equation gives about {_r10(adult):,} for the same activity.")
    pct = float(t.get("goal_pct") or 0)
    if pct:
        rule = f"{abs(pct):.0%} {'under' if pct < 0 else 'over'} that burn"
        if b.get("teen") and pct < 0:
            rule += ", the app's rule for someone under 18"
    else:
        rule = "level with that burn"
    step = t.get("ramp") or t.get("cut_from_intake")
    if step:
        rule += (f", then stepped from the {int(step['from_intake']):,} a day they said they eat (the full number is "
                 f"{int(step['full_calories']):,})")
    held = [_LIMITS.get(x, x) for x in (t.get("goal_limits") or [])]
    if held:
        rule += "; held by: " + ", ".join(held)
    lines.append(f"- For their goal ({t.get('goal_label') or 'maintenance'}) the formula's number is "
                 f"{int(t['calories']):,} cal and {int(t['protein'])}g protein: {rule}.")
    cal, pro = getattr(user, "calorie_target", None), getattr(user, "protein_target", None)
    if cal and pro and (int(cal), int(pro)) != (int(t["calories"]), int(t["protein"])):
        src = _SOURCES.get(getattr(user, "targets_source", None) or "", "the number they were given at setup")
        lines.append(f"- The number on file now is {int(cal):,} cal and {int(pro)}g protein ({src}).")
    if cal:
        line = f"- Against that burn, {int(cal):,} is {pace(burn, int(cal))}."
        if adult:
            line += f" Against the adult figure, {pace(int(adult), int(cal))}."
        lines.append(line)
    lines.append("- When you talk about what they burn or how fast a number moves them, use these figures and say they "
                 "are estimates. Don't work out a burn figure of your own.")
    return lines


def _goal_lines(user, session, f: dict, now: datetime) -> list[str]:
    import macro_calculator as mc
    lines = []
    g = None
    try:
        import goals
        g = goals.get(user) if goals.enabled() else None
    except Exception:  # noqa: BLE001
        g = None
    if g:
        try:
            from datetime import date
            from timefmt import to_local
            by = date.fromisoformat(g["by"])
            left = (by - to_local(now, user).date()).days
            label = f" ({g['by_label']})" if g.get("by_label") else ""
            if left > 0:
                lines.append(f'- Going for: "{g["destination"]}" by {by.strftime("%a %b %-d, %Y")}{label}, '
                             f"{left // 7} weeks out. Each pound to lose or gain by then is about "
                             f"{max(5, int(round(KCAL_PER_LB / left / 5.0) * 5))} cal a day.")
            else:
                lines.append(f'- Going for: "{g["destination"]}" (its date, {by.strftime("%b %-d")}, has passed).')
        except Exception:  # noqa: BLE001
            lines.append(f'- Going for: "{g.get("destination")}".')
    else:
        kind = (getattr(user, "goal", None) or "").replace("_", " ").replace(",", ", ")
        lines.append("- No goal with a date is on file" + (f". On their form: {kind}." if kind else "."))
    try:
        from models import WeightLog
        from timefmt import to_local
        q = session.query(WeightLog).filter(WeightLog.user_id == user.id)
        last, n = q.order_by(WeightLog.weighed_at.desc()).first(), q.count()
        if last:
            lines.append(f"- Weight: {last.weight_lbs:g} lb at their last weigh-in "
                         f"({to_local(last.weighed_at, user).strftime('%b %-d')}); {n} weigh-in{'s' if n != 1 else ''} "
                         "on file.")
        elif getattr(user, "weight_lbs", None):
            lines.append(f"- Weight: {float(user.weight_lbs):g} lb from their form; no weigh-in on file.")
    except Exception as e:  # noqa: BLE001
        logger.warning("PLAN_FACTS_WEIGHT_FAILED user=%s err=%s", getattr(user, "id", None), e)
    lines.append("- Every 500 cal a day under or over what they burn is about 1 lb a week.")
    (lo, hi), (plo, phi) = f["allowed"]["calories"], f["allowed"]["protein"]
    lines.append(f"- Limits: no plan under {f['allowed'].get('floor', mc.CALORIE_FLOOR):,} cal. For them set_plan takes {lo:,} to {hi:,} cal and "
                 f"{plo} to {phi}g protein.")
    return lines


def _day_line(d: dict) -> str:
    if d["items"]:
        when = d["first"] if d["first"] == d["last"] else f"{d['first']}–{d['last']}"
        body = f"{d['calories']:,} cal / {d['protein']}g, {d['items']} item{'s' if d['items'] != 1 else ''}, {when}"
    else:
        body = "nothing logged"
    marks = [m for m in d["marks"] if m != "nothing logged"]
    return f"- {d['label']}: {body}" + ("".join(f" · {m}" for m in marks))


def _days_lines(f: dict) -> list[str]:
    days = f["days"]
    if not days:
        return ["- None yet: today is the first day."]
    lines = [_day_line(d) for d in days]
    lines.append("- Code marks only what it can see: the setup day, a day barely logged, a day typed in later from "
                 "memory, a public holiday. A trip, a party, a buffet, being ill: you know those from what they told "
                 "you (your notes and this thread). Count a day as their normal only when nothing says otherwise.")
    n = len([d for d in days if d["items"]])
    if f["clean_avg"]:
        cal, pro = f["clean_avg"]
        lines.append(f"- {f['clean']} of the {n} day{'s' if n != 1 else ''} with food carry no mark. Across "
                     + ("that one" if f["clean"] == 1 else f"those {f['clean']}")
                     + f": about {cal:,} cal and {pro}g protein a day. That is what was logged on them, not yet \"how "
                     "they eat\".")
    else:
        lines.append(f"- None of the {n} day{'s' if n != 1 else ''} with food is free of a mark: there is no average "
                     "here to call how they eat.")
    try:
        import week_review
        seven = week_review.enabled()
    except Exception:  # noqa: BLE001
        seven = False
    lines.append("- What repeats matters more than the totals: when they eat, which foods come back, what the big days "
                 "and the small days have in common" + (" (THE LAST 7 DAYS has the times and the foods)" if seven else "")
                 + ". Name the two or three things that repeat before you name a number.")
    return lines


def _facts_block(user, session, now: datetime | None = None) -> str | None:
    f = facts(user, session, now)
    if not f:
        return None
    now = now or _utcnow()
    gcal, gpro = f["given"]
    given = f"{gcal:,} cal and {gpro}g protein a day" if gcal and gpro else "a starting number"
    habits = f["habits"]
    if habits:
        head = ("## THEIR HABITS ARE SET; THE NUMBER IS STILL TO COME" if not f["number_due"]
                else "## THEIR HABITS ARE SET; TIME FOR THE NUMBER")
    elif f["talk"]:
        head = "## TIME TO SET THEIR PLAN TOGETHER: WHAT YOU HAVE TO GO ON"
    else:
        head = "## THEIR NUMBERS ARE A STARTING POINT, NOT THE PLAN YET: WHAT YOU HAVE TO GO ON"
    out = [head,
           f"At the close they got {given} as a formula's starting point, to take with a grain of salt, and were told "
           "you'd set a plan that's actually theirs once you've seen how they eat and live. No number is worked out "
           "for you here: the plan is yours to reason out with them, from these facts."]
    if habits:
        try:
            from timefmt import to_local
            when = to_local(datetime.fromisoformat(str(habits["at"])), user).strftime("%b %-d")
        except Exception:  # noqa: BLE001
            when = "earlier"
        out.append(f"Habits you set with them on {when}: " + "; ".join(str(x) for x in habits["items"]) + ".")
    out.append("The formula (an estimate, never a measurement):")
    out += _formula_lines(user, f)
    out.append("Their goal:")
    out += _goal_lines(user, session, f, now)
    out.append("The days you have seen (today not included):")
    out += _days_lines(f)
    out.append("What to do:")
    plain = "- Until the number is set, give totals plainly: never \"short\", \"over\" or \"left\" against a number."
    propose_how = ("propose a number and, if you haven't set them, two or three habits, as a plan to talk over. Say "
                   "where the number comes from and the pace it gives, as an estimate (\"that should be about half a "
                   "pound a week\"), and ask if it works. When they agree, call set_plan with the number and what it "
                   "was built from.")
    if habits and not f["number_due"]:
        out.append(f"- Coach the habits. Don't bring the number up: it comes once you've seen their normal days. "
                   f"{f['clean_since']} day{'s' if f['clean_since'] != 1 else ''} since the habits carry no mark (it "
                   f"takes about {NORMAL_DAYS_FOR_NUMBER}).")
        out.append("- If they ask for the number now, you can set it with them: " + propose_how)
        out.append(plain)
    elif habits:
        out.append(f"- You have seen {f['clean_since']} days since the habits with no mark. If those were their normal, "
                   "it is time for the number. Bring it up in THIS reply, after anything they asked or sent is handled "
                   "(log their food first), unless they are in the middle of something that can't wait: "
                   + propose_how)
        out.append("- If those days were not their normal either (by what they told you), say you want another "
                   "normal week first, once, and leave it.")
        out.append("- If you already raised it and they haven't answered, don't raise it again; leave it with them.")
        out.append(plain)
    elif f["talk"]:
        out.append("- Bring the plan up in THIS reply, after anything they asked or sent is handled (log their food "
                   "first), unless they are in the middle of something that can't wait.")
        out.append("- Ask before you propose: what a normal week of eating looks like for them, and what they want to "
                   "keep. Skip what they have already told you.")
        out.append("- If the days you have seen were mostly not their normal (marked above, or by what they told you), "
                   "don't take a number from them. Agree two or three habits from what repeats, call set_plan with "
                   "the habits, and tell them the number comes after a normal week. The number on file stays as it is.")
        out.append("- When you have enough to stand behind a number: " + propose_how)
        out.append("- If you already raised it and they haven't answered, don't raise it again; leave it with them.")
        out.append(plain)
    else:
        out.append("- You are still learning them. Log what they send and give the day's total plainly. No \"short\", "
                   "no \"over\", no \"left\", and no changes to how they eat yet.")
        out.append("- If they ask about their number, what they burn, a pace or how much to eat for their goal: answer "
                   "from the facts above, as estimates, and say the real plan comes from what you see over these days.")
        out.append("- If they want a number set now and the two of you agree on one, call set_plan with it, so the "
                   "number on file is the one you said. Otherwise the number on file stays as it is.")
    return "\n".join(out)


SET_PLAN_FACTS_TOOL = {
    "name": "set_plan",
    "description": (
        "Set what you agreed with them in the plan talk (the block about their plan). Only after they said yes. "
        "Two uses. habits alone: the two or three habits you agreed on, when the days you have seen are not their "
        "normal and the number waits for a normal week; the plan stays open for the number. calories (with "
        "protein_g): the number they agreed to, with built_from, and the habits if you are setting them in the same "
        "breath. The result tells you the pace the number gives on the formula's burn."
    ),
    "input_schema": {"type": "object", "properties": {
        "calories": {"type": "integer", "description": "the daily number they agreed to"},
        "protein_g": {"type": "integer", "description": "the protein that goes with it (left out: their protein stays)"},
        "habits": {"type": "array", "items": {"type": "string"},
                   "description": "two or three habits, each one short plain line, as you said them"},
        "built_from": {"type": "string", "description": "with calories: what the number rests on, in one line "
                                                        "(which days, the formula, what they told you)"}},
        "required": []},
}


def _set_from_facts(session, user, ti: dict) -> str:
    """set_plan with the switch on. Habits alone leave the step open for the number; a number closes it."""
    from sqlalchemy.orm.attributes import flag_modified
    f = facts(user, session)
    if not f:
        return "error: no plan is open to set for them (their numbers are already set; set_targets changes one)"
    st = _state(user)
    raw = ti.get("habits")
    habits = [" ".join(str(x).split())[:200] for x in (raw if isinstance(raw, list) else []) if str(x or "").strip()]
    if len(habits) > HABITS_MAX:
        return f"error: {len(habits)} habits is too many to hold at once; agree the two or three that matter most"
    want_cal, want_pro = ti.get("calories"), ti.get("protein_g")
    if want_pro and not want_cal:
        return "error: protein alone is not a plan; set it with the calories, or leave both for the number"
    if not want_cal and not habits:
        return "error: nothing to set: give the habits you agreed on, the number they agreed to, or both"
    now_iso = _utcnow().replace(microsecond=0).isoformat()
    feats = dict(user.features_introduced)
    if not want_cal:
        feats[KEY] = {**st, "habits": {"at": now_iso, "items": habits}}
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
        logger.info("FIRST_PLAN_HABITS_SET user=%s habits=%s days=%s clean=%s", user.id, len(habits), f["full"], f["clean"])
        return ("ok: habits set: " + "; ".join(habits) + ". The number is still open: it comes after a normal week, "
                "and you will be told when enough normal days are in. If you haven't told them that, say it in a line. "
                "Until then give totals plainly.")
    try:
        cal = int(want_cal)
        pro = int(want_pro) if want_pro else int(getattr(user, "protein_target", None) or f["computed"]["protein"])
    except (TypeError, ValueError):
        return "error: calories and protein_g must be whole numbers"
    (lo, hi), (plo, phi) = f["allowed"]["calories"], f["allowed"]["protein"]
    if not lo <= cal <= hi:
        return (f"error: {cal:,} is outside what can be set for them ({lo:,} to {hi:,} cal). Offer a number inside "
                "that, or tell them what you want to see first.")
    if not plo <= pro <= phi:
        return f"error: {pro}g is outside what can be set for them ({plo} to {phi}g protein); offer something inside that"
    kept = habits or list((f["habits"] or {}).get("items") or [])
    built = " ".join(str(ti.get("built_from") or "").split())[:300]
    burn = int(f["computed"]["tdee"])
    user.calorie_target, user.protein_target, user.targets_source = cal, pro, "plan"
    # users.reported_intake is left alone: the old step wrote its average there as "what they eat", and an average of
    # days only the coach can tell apart (a trip looks like any other day to code) is not that. It is kept below, as
    # what was logged.
    feats[KEY] = {**st, "told_at": now_iso,
                  "plan": {"calories": cal, "protein": pro, "built_from": built, "habits": kept,
                           "seen": {"days": f["full"], "unmarked": f["clean"], "unmarked_avg": f["eaten"],
                                    "burn": burn, "formula": int(f["computed"]["calories"])}}}
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()
    logger.info("FIRST_PLAN_SET user=%s calories=%s protein=%s burn=%s days=%s unmarked=%s habits=%s built_from=%r",
                user.id, cal, pro, burn, f["full"], f["clean"], len(kept), built[:80])
    adult = (f["computed"].get("basis") or {}).get("tdee_adult") if (f["computed"].get("basis") or {}).get("teen") else None
    out = (f"ok: their plan is {cal:,} cal and {pro}g protein a day"
           + (", with these habits: " + "; ".join(kept) if kept else "")
           + f". On the formula's burn of about {_r10(burn):,} that is {pace(burn, cal)}"
           + (f"; on the adult figure, {pace(int(adult), cal)}" if adult else "")
           + ". If you haven't told them the pace, say it now, as an estimate. From here you coach from the plan as "
             "usual, and it steps with their weight.")
    return out

