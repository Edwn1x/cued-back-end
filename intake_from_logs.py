"""
What they eat, read off their log instead of asked.

Setup used to end on "roughly how many calories do you think you eat on a normal day?" (2026-10-27, user 77: ate
about 2000, was handed 3100, "I cannot afford that much food"; the answer caps the first target near what they
eat). In practice almost nobody knows. In the week to 2026-12-10 the question went out five times in its current
wording: two people said "No idea" and three never answered, and it was the last thing standing between each of
them and a finished setup. Founder, 2026-12-10: "i feel like no one has known and we can find a better approach
for this that isnt blocking the complete set up thing".

Founder, the next morning, on the first version of this (which dropped the question): "wait no i feel like we
should still ask it but it shouldnt be a limiter. we also need to use the polls more".

So it is still asked, once, as a one-tap poll, after setup is done. With INTAKE_FROM_LOGS_ENABLED:
  - setup does not wait for it (onboarding_agent leaves `current_intake` out of what is missing).
    A number they volunteer ("i eat like 2000") is still stored, as before.
  - about a day into coaching the setup sequence sends the ask as a poll (send_ask): "About how much do you eat
    on a normal day?" with three ranges and "No idea, help me figure it out". A tap is stored by code (on_vote)
    the same way a typed answer was: a range as its middle, "No idea" as 0 (asked, doesn't know).
  - no tap is saved too, as "not answered" (settle_unanswered), once the poll has aged out. Founder, 12-11: "just
    save it as not answered, its similiar enough to the coaching being told they have no idea but just without
    them explicitly saying that". It is asked once either way.
    Someone whose phone cannot take a poll is not sent one; the coach may ask once in words when it fits.
  - once they have FULL_DAYS_NEEDED full days logged, the coach is shown their real average beside the target
    (fact_line, in TODAY'S TOTALS). What to do about a gap is the coach's call: it already has set_targets
    (current_intake=...) to re-base a target on what someone eats.
  - before that, the coach is told the target is the formula's estimate and nobody has said what they eat.
  - the poll is not sent when their log is already answering it (log_answers): day one is open (setup closed by
    asking to see a day of their eating, day_one.py), or they have logged a full day. Live 2026-12-14 (user 133):
    the poll went out the morning after he had sent a whole day of food photos. Founder: "yeah we need to fix
    this as well".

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


# ── the ask, as a poll ───────────────────────────────────────────────────────

ASK_TOPIC = "normal day eating"
ASK_TITLE = "About how much do you eat on a normal day?"
ASK_OPTIONS = ("Under 1,500 cal", "1,500 to 2,000", "Over 2,000", "No idea, help me figure it out")   # founder's wording, 12-11
ASK_AFTER_HOURS = 20                 # a day into coaching, not in the minutes after setup closes


def asked(session, user) -> bool:
    """The poll has gone to them (answered or not): it is asked once."""
    from models import Message
    return (session.query(Message.id)
            .filter(Message.user_id == user.id, Message.direction == "out", Message.message_type == "poll",
                    Message.body.like(f"%({ASK_TOPIC})%")).first()) is not None


NOT_ANSWERED = "not_answered"


def _ask_state(user) -> str | None:
    feats = getattr(user, "features_introduced", None)
    return feats.get("intake_ask") if isinstance(feats, dict) else None


def unanswered(session, user, now: datetime | None = None) -> bool:
    """The poll went out, nothing is on file from them, and it has aged out (or was already saved as such)."""
    if getattr(user, "reported_intake", None) is not None:
        return False
    if _ask_state(user) == NOT_ANSWERED:
        return True
    from models import Message
    row = (session.query(Message.created_at)
           .filter(Message.user_id == user.id, Message.direction == "out", Message.message_type == "poll",
                   Message.body.like(f"%({ASK_TOPIC})%")).order_by(Message.id.desc()).first())
    if not row or not row[0]:
        return False
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return now - row[0] >= timedelta(hours=int(getattr(config, "POLL_LIFETIME_HOURS", 4)))


def settle_unanswered(session, user, now: datetime | None = None) -> bool:
    """Save "not answered" on the person once the poll has aged out with no tap. True when it is (now) saved."""
    if not enabled() or _ask_state(user) == NOT_ANSWERED:
        return _ask_state(user) == NOT_ANSWERED
    if not unanswered(session, user, now):
        return False
    from sqlalchemy.orm.attributes import flag_modified
    feats = dict(user.features_introduced or {})
    feats["intake_ask"] = NOT_ANSWERED
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()
    logger.info("INTAKE_POLL_NOT_ANSWERED user=%s", user.id)
    return True


def _poll_can_land(session, user) -> bool:
    try:
        import polls
        import sms
        return (polls.send_poll_enabled_for(user.id) and sms._resolve_channel(user.id) == "imessage"
                and not polls.untapped_streak(session, user.id))
    except Exception:  # noqa: BLE001
        return False


def _full_days(session, user, since: datetime) -> int:
    """Local days since `since` (today included) with MEALS_FOR_A_FULL_DAY eating occasions or more."""
    from models import Meal, active
    from timefmt import local_day_bounds
    start_today, _ = local_day_bounds(user)
    rows = active(session, Meal, user_id=user.id).filter(Meal.eaten_at >= since).all()
    days: dict[int, list] = {}
    for m in rows:
        if m.eaten_at is not None:
            days.setdefault(int((m.eaten_at - start_today).total_seconds() // 86400), []).append(m.eaten_at)
    return sum(1 for ts in days.values() if _occasions(ts) >= MEALS_FOR_A_FULL_DAY)


def log_answers(session, user, now: datetime | None = None) -> bool:
    """Their log is already answering "how much do you eat": day one is open (they were asked to send a day of
    food, and the coach is watching it), or a full day is logged. Asking them on top of that reads as not
    having looked."""
    try:
        import day_one
        if day_one.is_open(user):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        now = now or datetime.now(timezone.utc).replace(tzinfo=None)
        return _full_days(session, user, now - timedelta(days=LOOKBACK_DAYS)) >= 1
    except Exception as e:  # noqa: BLE001 — a fact must never break a sweep
        logger.warning("INTAKE_LOG_ANSWERS_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return False


def ask_due(session, user, now: datetime | None = None) -> bool:
    """The setup sequence's question: is this the moment to send the poll?"""
    if not enabled() or (getattr(user, "onboarding_step", 0) or 0) < 3:
        return False
    if getattr(user, "reported_intake", None) is not None:        # a number, or 0 = already said they don't know
        return False
    try:
        import goals
        if not goals.food_now(user):          # they asked for food to be left out: nobody asks how much they eat
            return False
    except Exception:  # noqa: BLE001
        pass
    done = getattr(user, "onboarding_completed_at", None)
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    if done is None or now - done < timedelta(hours=ASK_AFTER_HOURS):
        return False
    if asked(session, user):
        settle_unanswered(session, user, now)       # the sweep that would have sent it is where no-tap gets saved
        return False
    if log_answers(session, user, now):
        logger.info("INTAKE_POLL_SKIPPED user=%s reason=log_answers", user.id)
        return False
    return _poll_can_land(session, user)


def send_ask(user_id: int) -> bool:
    import polls
    out = polls.send_poll_to_user(user_id, ASK_TITLE, list(ASK_OPTIONS), topic=ASK_TOPIC, source="setup")
    logger.info("INTAKE_POLL user=%s result=%s", user_id, str(out)[:80])
    return str(out).startswith("ok")


def answer_from_option(option: str) -> int | None:
    """A tapped option as a daily number: a range is its middle, "under"/"over" a step past the bound, no number
    at all ("No idea") is 0, which is how "asked, doesn't know" has always been stored."""
    import re
    text = (option or "").lower()
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", text)]
    nums = [n for n in nums if n >= 500]
    if not nums:
        return 0
    if len(nums) >= 2:
        return int(round(sum(nums[:2]) / 2 / 50.0) * 50)
    n = nums[0]
    if re.search(r"\b(under|below|less)\b", text):
        return int(round(n * 0.85 / 50.0) * 50)
    if re.search(r"\b(over|above|more)\b|\+", text):
        return int(round(n * 1.15 / 50.0) * 50)
    return n


def on_vote(session, user, vote: dict) -> int | None:
    """A tap on OUR poll is their answer, stored by code. Returns what was stored, or None when the vote is not
    on this poll (or they un-picked)."""
    if not enabled() or not isinstance(vote, dict) or vote.get("selected") is False:
        return None
    try:
        import polls
        from models import Message
        poll_id = str(vote.get("poll_id") or "")
        if not poll_id:
            return None
        row = (session.query(Message)
               .filter(Message.user_id == user.id, Message.direction == "out", Message.message_type == "poll",
                       Message.provider_sid == poll_id).order_by(Message.id.desc()).first())
        if row is None or polls.poll_topic(row.body) != ASK_TOPIC:
            return None
        value = answer_from_option(str(vote.get("option") or ""))
        user.reported_intake = value
        session.commit()
        logger.info("INTAKE_POLL_ANSWER user=%s option=%r stored=%s", user.id, str(vote.get("option"))[:40], value)
        return value
    except Exception as e:  # noqa: BLE001 — the vote still reaches the coach as text
        logger.warning("INTAKE_POLL_ANSWER_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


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
        line = ("nobody knows yet how much they eat: fewer than "
                f"{FULL_DAYS_NEEDED} full days are logged, so the calorie target is the formula's estimate: a starting "
                "number, said as one. A few logged days will show what they really eat")
        if getattr(user, "reported_intake", None) == 0:
            line += (". They were asked and said they have no idea and want help figuring it out: do not ask again. The "
                     "way to figure it out is a few full days logged; say that once, when it fits, and then show them "
                     "the average when it is there")
        elif unanswered(session, user):
            line += (". They were asked once by poll and did not answer. Treat that like not knowing: do not ask "
                     "again, the log will show it")
        elif asked(session, user):
            line += ". A poll asking it is in their thread right now: leave it, do not ask in words"
        elif log_answers(session, user, now):
            line += (". They are logging their days, so their log will answer it: do not ask them how much they eat, "
                     "in words or by poll")
        elif _poll_can_land(session, user):
            line += ". A one-tap poll asking it goes out on its own about a day in: do not ask it yourself"
        else:
            line += (". They cannot be sent a poll, so if a moment fits, ask once in a few words (a guess is fine, so is "
                     "'no idea'); nothing waits on the answer")
        return line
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
