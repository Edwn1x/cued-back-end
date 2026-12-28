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
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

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


def tools() -> list[dict]:
    return [SET_PLAN_TOOL] if plan_mode() else []


def context_block(user, session, now: datetime | None = None) -> str | None:
    """What the coach is told while the numbers are still unshared: keep watching, or, once a full day is in,
    share them now. In plan mode: watching with a provisional number, then time to set the plan together."""
    if not is_open(user):
        return None
    if (_state(user) or {}).get("mode") == "provisional":
        try:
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
