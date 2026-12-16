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


def enabled() -> bool:
    return bool(getattr(config, "DAY_ONE_OBSERVE_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _state(user) -> dict | None:
    feats = getattr(user, "features_introduced", None)
    st = feats.get(KEY) if isinstance(feats, dict) else None
    return st if isinstance(st, dict) and st.get("at") else None


def close_line(user, now: datetime | None = None) -> str:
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
    if not st or st.get("told_at"):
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


def context_block(user, session, now: datetime | None = None) -> str | None:
    """What the coach is told while the numbers are still unshared: keep watching, or, once a full day is in,
    share them now."""
    if not is_open(user):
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
