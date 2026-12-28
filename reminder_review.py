"""Standing reminders are looked at once a week, in the Sunday sit-down (SUNDAY_REVIEW_REMINDERS_ENABLED).

A reminder that repeats is set once and then goes out until someone cancels it. Nothing ever asked whether it still
did anything. Production, 2026-12-27 (user 110): her lunch reminder had gone out 17 times since Dec 8. Of the 26 lunch
and dinner reminders sent since Dec 12, 15 were followed by food logged within 90 minutes, and 5 went out when she
had already logged food in the two hours before. Across everyone, in the two weeks to that day, 27% of the 75 timed
reminders got a reply within an hour, and none of the 125 water reminders did.

What this does: while a sit-down is open, the coach is shown each standing reminder with what happened after it over
the last two weeks, as counts from the log. It brings up at most the one or two that look spent, as a question: keep
it, move it, or drop it. It never pauses, moves or cancels one on its own (founder, 2026-11-04 and since: pings ask,
they do not pause). A reminder is changed only when the person says so, with the tools the coach already has.

What the counts are, and are not:
  - "went at its time": a reminder text sent within SENT_WITHIN_MIN minutes after its clock time, on one of its days.
    One that was moved for a day, or skipped as moot, is not counted: it shows as the gap between "due" and "went".
  - after it, within AFTER_MIN minutes: food logged, a workout logged, a text from them. Code does not decide which of
    those a reminder is "about": all three are shown and the coach reads the one that matters for that reminder.
  - before it, within BEFORE_MIN minutes: food already logged (it went out after the thing was done).
  - a water rhythm: how many went, and how many were followed by a text. Nothing else can be read for it.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.reminder_review")

DAYS = 14
SENT_WITHIN_MIN = 10
AFTER_MIN = 90
BEFORE_MIN = 120
DAY_ABBR = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def enabled(user=None) -> bool:
    import trial
    return bool(getattr(config, "REMINDERS_ENABLED", False)) and trial.on("SUNDAY_REVIEW_REMINDERS_ENABLED", user)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _n(k: int) -> str:
    return "once" if k == 1 else f"{k} times"


def facts(user, session, now: datetime | None = None) -> list[dict]:
    """One dict per standing reminder (repeats on days, or every N hours), active and not on hold. Counts cover the
    last DAYS days, or since it was set when that is later."""
    import reminder_season
    from models import Meal, Message, Reminder, Workout
    from reminders import _tz, describe, parse_local_time
    now = now or _utcnow()
    tz = _tz(user.user_timezone)
    since = now - timedelta(days=DAYS)
    rows = [r for r in (session.query(Reminder).filter(Reminder.user_id == user.id, Reminder.active.is_(True))
                        .order_by(Reminder.local_time, Reminder.id).all())
            if (r.recur_days or r.every_hours) and not reminder_season.is_held(r)]
    if not rows:
        return []
    out_texts = (session.query(Message.created_at, Message.message_type)
                 .filter(Message.user_id == user.id, Message.direction == "out", Message.created_at >= since,
                         Message.created_at <= now, Message.message_type.in_(("reminder", "water_reminder"))).all())
    pad = timedelta(minutes=max(AFTER_MIN, BEFORE_MIN))
    theirs = [t for (t,) in session.query(Message.created_at).filter(
        Message.user_id == user.id, Message.direction == "in", Message.created_at >= since).all()]
    meals = [t for (t,) in session.query(Meal.eaten_at).filter(
        Meal.user_id == user.id, Meal.deleted_at.is_(None), Meal.eaten_at >= since - pad).all() if t]
    workouts = [t for (t,) in session.query(Workout.date).filter(
        Workout.user_id == user.id, Workout.deleted_at.is_(None), Workout.completed.is_(True), Workout.date >= since).all() if t]
    after, before = timedelta(minutes=AFTER_MIN), timedelta(minutes=BEFORE_MIN)

    def followed(sent: list[datetime], events: list[datetime]) -> int:
        return sum(1 for s in sent if any(s < e <= s + after for e in events))

    intervals = [r for r in rows if r.every_hours]
    out = []
    for r in rows:
        start = max(since, r.created_at or since)
        f = {"id": r.id, "text": r.text, "what": describe(r, tz, user)[len(f"'{r.text}' — "):].rsplit(" (next:", 1)[0],
             "set": (r.created_at or since).replace(tzinfo=timezone.utc).astimezone(tz).date(),
             "sent_in_all": int(r.sent_count or 0), "interval": bool(r.every_hours), "program": r.source == "program"}
        if r.every_hours:
            if len(intervals) != 1:
                continue                     # two rhythms: which ping was whose cannot be read from the thread
            sent = [t for t, kind in out_texts if kind == "water_reminder" and t >= start]
            f.update(went=len(sent), texts_after=followed(sent, theirs))
            out.append(f)
            continue
        hm = parse_local_time(r.local_time)
        days = {d for d in (r.recur_days or "").split(",") if d in DAY_ABBR}
        if hm is None or not days:
            continue
        due, sent = 0, []
        day = start.replace(tzinfo=timezone.utc).astimezone(tz).date()
        last = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
        slots = []
        while day <= last:
            if DAY_ABBR[day.weekday()] in days:
                slot = datetime(day.year, day.month, day.day, hm[0], hm[1], tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
                if start <= slot <= now:
                    due += 1
                    slots.append(slot)
            day += timedelta(days=1)
        for slot in slots:
            hit = [t for t, kind in out_texts if kind == "reminder" and slot <= t <= slot + timedelta(minutes=SENT_WITHIN_MIN)]
            if hit:
                sent.append(min(hit))
        f.update(due=due, went=len(sent), food_after=followed(sent, meals), workout_after=followed(sent, workouts),
                 texts_after=followed(sent, theirs),
                 food_before=sum(1 for s in sent if any(s - before <= e <= s for e in meals)))
        out.append(f)
    return out


def _line(f: dict) -> str:
    head = f"- [id {f['id']}] '{f['text'][:70]}': {f['what']}. Set {f['set'].strftime('%b %-d')}, sent {_n(f['sent_in_all'])} in all."
    if f["interval"]:
        return (f"{head} Last {DAYS} days: went {_n(f['went'])}; a text from them came within {AFTER_MIN} minutes "
                f"after {_n(f['texts_after'])}.")
    tail = (f" Last {DAYS} days: due {_n(f['due'])}, went at its time {_n(f['went'])}. In the {AFTER_MIN} minutes after "
            f"it: food logged {_n(f['food_after'])}, a workout logged {_n(f['workout_after'])}, a text from them "
            f"{_n(f['texts_after'])}. Food was already logged in the {BEFORE_MIN // 60} hours before it {_n(f['food_before'])}.")
    if f["program"]:
        tail += " (The program's gym ping: its days and time follow their program.)"
    return head + tail


def block(user, session, now: datetime | None = None) -> str | None:
    """For a reply turn while the Sunday sit-down is open. None when off for them or they have no standing reminder."""
    if session is None or not enabled(user):
        return None
    try:
        got = facts(user, session, now)
        if not got:
            return None
        return ("## THEIR STANDING REMINDERS, AND WHAT HAPPENED AFTER EACH (counts from the log, for the sit-down)\n"
                + "\n".join(_line(f) for f in got) + "\n"
                "A reminder that went and was followed by nothing, or that keeps going out after they have already "
                "done the thing, may be spent or at the wrong time. A reply is not the point of every reminder: read "
                "the count that fits what that reminder is for. If one or two of these look spent, bring it up in this "
                "sit-down, once. The week comes first: how it went, what got in the way and what you change are "
                "gone over before any reminder is mentioned, and the reminder question is the last thing before next "
                "week's target. They cannot see this list, so name the reminder the way they know it (what it says "
                "and when it comes), say what you see in a few plain words, and ask whether to keep it, move it or "
                "drop it. At most two, one question at a time. If they do not answer it, leave it as it is and do not "
                "ask again. Do not pause, move, reword or cancel one on your own: change it only once they have told "
                "you what they want (update_reminder, cancel_reminder). If they all look like they are doing their "
                "job, say nothing about them.")
    except Exception as e:  # noqa: BLE001 — the sit-down runs without it
        logger.warning("REMINDER_REVIEW_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
