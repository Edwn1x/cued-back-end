"""The practice session's clock.

Simulated time is a plain local date and time with no timezone: it only ever moves when
something happens. A session starts at the moment of the person's first text and runs 14 days.
The dates are made up (the week of Monday 4 January 2027); the weekday and time of day of the
first text are the real ones, so mornings, gym days and Sundays fall where theirs did.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

DAYS = 14
EPOCH_MONDAY = date(2027, 1, 4)
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
FMT = "%Y-%m-%dT%H:%M"


def parse(s: str) -> datetime:
    return datetime.strptime(s[:16], FMT)


def fmt(t: datetime) -> str:
    return t.strftime(FMT)


def start_time(first_text_local: str | None) -> datetime:
    """The real weekday and clock time of their first text, moved onto the made-up week."""
    real = parse(first_text_local) if first_text_local else datetime(2027, 1, 4, 12, 0)
    return datetime.combine(EPOCH_MONDAY + timedelta(days=real.weekday()), time(real.hour, real.minute))


def end_time(start: datetime) -> datetime:
    return datetime.combine(start.date() + timedelta(days=DAYS), time(0, 0))


def day_index(start: datetime, t: datetime) -> int:
    """0 on the day of the first text."""
    return (t.date() - start.date()).days


def weekday(t: datetime) -> str:
    return WEEKDAYS[t.weekday()]


def clock_label(t: datetime) -> str:
    hour = t.strftime("%I").lstrip("0") or "12"
    return f"{hour}:{t.strftime('%M')} {t.strftime('%p').lower()}"


def label(t: datetime) -> str:
    """'Tue Jan 5, 3:10 pm'"""
    return f"{t.strftime('%a %b')} {t.day}, {clock_label(t)}"


def day_label(start: datetime, t: datetime) -> str:
    return f"{t.strftime('%A, %B')} {t.day} · day {day_index(start, t) + 1}"


def hhmm(s: str | None, default: tuple[int, int] = (18, 0)) -> tuple[int, int]:
    try:
        h, m = str(s).split(":")[:2]
        return int(h) % 24, int(m) % 60
    except (ValueError, TypeError):
        return default


def is_awake(awake: list[int], t: datetime) -> bool:
    """awake = [wake hour, sleep hour]; the sleep hour runs past 24 for someone up after midnight."""
    wake, sleep = awake
    h = t.hour + t.minute / 60
    return wake <= h < sleep or wake <= h + 24 < sleep


def next_awake(awake: list[int], t: datetime, rng) -> datetime:
    """t if they are up; otherwise a little after they next wake."""
    if is_awake(awake, t):
        return t
    wake_at = datetime.combine(t.date(), time(awake[0] % 24, 0))
    if wake_at <= t:
        wake_at += timedelta(days=1)
    return wake_at + timedelta(minutes=rng.randint(5, 45))


def prompts(start: datetime, awake: list[int], training_days: list[str], usual_time: str | None) -> list[dict]:
    """The moments the clock stops at on its own: each morning a little after they wake, half an hour
    before their usual gym time on a planned day, and Sunday evening."""
    out, end = [], end_time(start)
    gh, gm = hhmm(usual_time)
    for d in range(DAYS):
        day = start.date() + timedelta(days=d)
        morning = datetime.combine(day, time(awake[0] % 24, 20))
        gym = datetime.combine(day, time(gh, gm)) - timedelta(minutes=30)
        stops = [("morning", morning)]
        if WEEKDAYS[day.weekday()] in training_days:
            if timedelta(0) <= gym - morning <= timedelta(minutes=90):
                stops = [("morning_gym", morning)]                 # one stop, not two a few minutes apart
            else:
                stops.append(("gym", gym))
        if day.weekday() == 6:
            stops.append(("sunday", datetime.combine(day, time(19, 0))))
        out += [{"kind": k, "t": fmt(t)} for k, t in sorted(stops, key=lambda x: x[1]) if start < t < end]
    return out


def push(queue: list[dict], event: dict) -> None:
    """Keep the queue in time order; an event added later goes after others at the same minute."""
    i = len(queue)
    while i and queue[i - 1]["t"] > event["t"]:
        i -= 1
    queue.insert(i, event)
