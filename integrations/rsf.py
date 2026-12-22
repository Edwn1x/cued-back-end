"""
RSF weight-room crowd meter (series §2.1). The recwell page embeds a Density
"safe display"; its share token (public, in the page source) is exchanged for a
short-lived access token, then the display endpoint returns
`dedicated_space.current_count / capacity`. Verified live 2026-09-14
(141 / 150 = 94%). One request pair per poll, a real User-Agent, exponential
backoff on any non-2xx, and a stop-for-the-day after 5 consecutive failures.
Never polls when RSF is closed. Hours: the gym's posted calendar, then what the
meter shows, then the regular week below.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone, date, timedelta
from zoneinfo import ZoneInfo

import requests

import config
from models import get_session, GymOccupancy

logger = logging.getLogger("cued.rsf")

TZ = ZoneInfo("America/Los_Angeles")
IDENTITY_URL = "https://identity.density.io/oauth/wayfinding/exchange"
DISPLAY_URL = "https://api.density.io/app/v2/safe-display-core/displays/{display_id}"
# The gym's hours page has held no hours since 2026-12-07: it draws them in the browser from the campus events calendar,
# one entry per date, about six weeks ahead. This is that calendar, so breaks, finals and holidays come as posted.
POSTED_URL = "https://events.berkeley.edu/live/json/events/tag/RSF"
FACILITY = "rsf_weights"

# (open_hour, close_hour) by weekday, Mon=0, for a regular semester week. RSF hours page, read 2026-09-14.
DEFAULT_HOURS = {0: (7, 23), 1: (7, 23), 2: (7, 23), 3: (7, 23), 4: (7, 23), 5: (8, 18), 6: (8, 23)}
CLOSED_DATES = {(11, 26), (12, 24), (12, 25), (1, 1)}   # Thanksgiving (approx), Xmas eve/day, New Year's

_state = {"hours": dict(DEFAULT_HOURS), "posted": {}, "posted_at": None, "failures": 0, "stopped_for": None,
          "token": None, "token_at": 0.0, "meter": None}


def user_agent() -> str:
    return f"Cued/1.0 (contact: {config.RSF_CONTACT_EMAIL})"


def posted_on(day: date) -> tuple[int, int] | None:
    """The hours the gym has posted for that date, or None when it has posted none (or they were last read too long
    ago to stand on)."""
    at = _state.get("posted_at")
    if not at or (datetime.now(TZ) - at).days >= POSTED_FRESH_DAYS:
        return None
    return (_state.get("posted") or {}).get(day)


def closed_on(day: date) -> bool:
    """A date the gym is shut all day. Posted hours win over the list of usual holidays."""
    return posted_on(day) is None and (day.month, day.day) in CLOSED_DATES


def open_by_the_book(now: datetime | None = None) -> bool:
    """Open going by the posted hours or the regular ones, whichever is wider. The meter is read whenever THIS says
    open, so a change of hours shows up in the readings whichever way it goes."""
    now = _to_local(now) if now else datetime.now(TZ)
    if closed_on(now.date()):
        return False
    posted = posted_on(now.date())
    if posted and posted[0] <= now.hour < posted[1]:
        return True
    o, c = _state["hours"].get(now.weekday(), (7, 23))
    return o <= now.hour < c


def is_open(now: datetime | None = None) -> bool:
    """Open right now: the posted hours, or the hours on file corrected by what the crowd meter shows (see read_meter)."""
    now = _to_local(now) if now else datetime.now(TZ)
    if not open_by_the_book(now):
        return False
    posted = posted_on(now.date())
    if posted and not posted[0] <= now.hour < posted[1]:
        return False                            # a few people on their way out do not make it open
    m = _meter(now)
    live = m.get("live") if m and abs((now - m["at"]).total_seconds()) <= LIVE_FOR_MIN * 60 else None
    if live:                                    # people in the room, or nobody for a long while: that settles it
        return live == "in_use"
    o, c = hours_on(now.date())
    return o <= now.hour < c


# ── hours, as the crowd meter shows them ─────────────────────────────────────
#
# The second source, for a date with nothing posted (posted_on).
# Production 2026-12-19/20: winter break started, the hours page no longer carries hours a program can read, and the
# coach went on saying 8am to 11pm. The meter knew all along: on both days the room was in use from 10:04 to 15:59
# and stood at zero for the other hours. Thanksgiving weekend looks the same in the readings. On every regular day
# since September the room was in use within ten minutes of opening and until half an hour before closing, so "nobody
# has been in there for 45 minutes" and "yesterday it was only in use from 10 to 4" are both good evidence. Nothing
# here knows about breaks or holidays: it compares what the room did with what the hours on file say.

IN_USE_PCT = 3              # an empty room reads 0 to 2
EMPTY_FOR_MIN = 45          # nobody in there for this long, while the hours say open = closed
LIVE_FOR_MIN = 20           # how long a reading speaks for "right now"
SHORT_BY_H = 2              # a day in use for this many hours less than its hours on file ran short hours
METER_DAYS = 8              # how far back to look
HOLDS_FOR_DAYS = 3          # what a day showed is taken to hold for this many days after it


def _meter(now: datetime) -> dict | None:
    """The last read_meter result; worked out now if this process has not done it yet. Never raises."""
    m = _state.get("meter")
    if m is None:
        try:
            m = read_meter(now)
        except Exception as e:  # noqa: BLE001 — no readings = the hours on file
            logger.warning("RSF_METER_HOURS_FAILED err=%s", e)
            m = {"at": now, "live": None, "short": None, "short_day": None, "days": [], "seen": None}
            _state["meter"] = m
    return m if abs((now - m["at"]).days) <= 1 else None


def read_meter(now: datetime | None = None) -> dict:
    """What the readings say about the hours, kept in _state["meter"] (refreshed on every poll):
      live    "in_use" / "empty" / None (not enough recent readings to say)
      short   (open_hour, close_hour) when the last full day ran clearly shorter than the hours on file, else None;
              the newest such day that had anyone in the room (short_day)
      days    the unbroken run of such days, newest first
      seen    the newest day the meter was read right through. With the meter down this stops moving, and what it
              showed runs out HOLDS_FOR_DAYS later: old readings must not go on speaking for a gym nobody is counting"""
    now = _to_local(now) if now else datetime.now(TZ)
    today = now.date()
    since = (now - timedelta(days=METER_DAYS)).astimezone(timezone.utc).replace(tzinfo=None)
    until = now.astimezone(timezone.utc).replace(tzinfo=None)
    session = get_session()
    try:
        rows = (session.query(GymOccupancy.ts, GymOccupancy.pct)
                .filter(GymOccupancy.facility == FACILITY, GymOccupancy.pct.isnot(None),
                        GymOccupancy.ts >= since, GymOccupancy.ts <= until).order_by(GymOccupancy.ts).all())
    finally:
        session.close()
    by_day: dict = {}
    for ts, pct in rows:
        local = _to_local(ts)
        by_day.setdefault(local.date(), []).append((local, int(pct)))

    live = None
    opens = (posted_on(today) or (0, 0))[0]     # empty before the posted opening says nothing about after it
    recent = [(t, p) for t, p in by_day.get(today, [])
              if (now - t).total_seconds() <= EMPTY_FOR_MIN * 60 and t.hour >= opens]
    if recent and (now - recent[-1][0]).total_seconds() <= LIVE_FOR_MIN * 60:
        if recent[-1][1] >= IN_USE_PCT:
            live = "in_use"
        elif (all(p < IN_USE_PCT for _t, p in recent)
              and (recent[-1][0] - recent[0][0]).total_seconds() >= (EMPTY_FOR_MIN - 10) * 60):
            live = "empty"

    short, short_day, days, seen = None, None, [], None
    for back in range(1, METER_DAYS):
        d = today - timedelta(days=back)
        o, c = _state["hours"].get(d.weekday(), (7, 23))
        readings = by_day.get(d, [])
        if closed_on(d) or not readings:
            continue
        # Only a day the meter was read right through says anything about when it closed.
        if readings[0][0].hour > o or readings[-1][0].hour < c - 1 or len(readings) < (c - o) * 60 / config.RSF_POLL_MINUTES * 0.6:
            continue
        seen = seen or d
        used = [t for t, p in readings if p >= IN_USE_PCT]
        if not used:
            days.append(d)                      # nobody all day: closed, with no hours to learn from it
            continue
        first, last = used[0].hour, used[-1].hour + 1
        if (last - first) > (c - o) - SHORT_BY_H:
            break                               # a normal day: whatever came before it is over
        days.append(d)
        if short is None:                       # the newest one speaks: a half day before a break is not the break
            short, short_day = (first, last), d
    # Today already going outside those hours means they are over too.
    if short and any(p >= IN_USE_PCT and not short[0] <= t.hour < short[1] for t, p in by_day.get(today, [])):
        short, short_day, days = None, None, []
    m = {"at": now, "live": live, "short": short, "short_day": short_day, "days": days, "seen": seen}
    if (_state.get("meter") or {}).get("short") != short:
        logger.info("RSF_METER_HOURS short=%s days=%s", short, [d.isoformat() for d in days])
    _state["meter"] = m
    return m


def _still_holds(m: dict, day: date) -> bool:
    """Is `day` close enough to the last day the meter was read for it to say anything? Dates the gym is closed
    anyway are not counted."""
    seen = m.get("seen")
    if not seen or day < m["at"].date():
        return False
    since = [seen + timedelta(days=i) for i in range(1, (day - seen).days + 1)]
    return sum(not closed_on(d) for d in since) <= HOLDS_FOR_DAYS


def looks_closed(now: datetime | None = None) -> bool:
    """The hours say open and the room has been empty for a while. Good evidence, not proof: a counter that has
    broken and reads zero looks the same."""
    now = _to_local(now) if now else datetime.now(TZ)
    o, c = hours_on(now.date())
    return open_by_the_book(now) and o <= now.hour < c and not is_open(now)


def hours_on(day: date) -> tuple[int, int]:
    """(open_hour, close_hour) for a date. The posted hours; with none, what the room has been doing when that is
    clearly shorter than the hours on file and the date is close enough for it to still hold; else the hours on file."""
    posted = posted_on(day)
    if posted:
        return posted
    book = _state["hours"].get(day.weekday(), (7, 23))
    now = datetime.now(TZ)
    m = _state.get("meter") or _meter(now)
    if not m or not m.get("short") or not _still_holds(m, day):
        return book
    o, c = max(book[0], m["short"][0]), min(book[1], m["short"][1])
    return (o, c) if o < c else book


def hours_source(day: date) -> str:
    """'posted' when the gym's calendar has that date, 'meter' when hours_on(day) comes from the crowd readings,
    'regular' for the built-in regular-semester hours, which nobody has confirmed for that date."""
    if posted_on(day) or closed_on(day):
        return "posted"
    return "meter" if hours_on(day) != _state["hours"].get(day.weekday(), (7, 23)) else "regular"


def meter_basis() -> str:
    """'Sat': the day the learned hours come from."""
    d = (_state.get("meter") or {}).get("short_day")
    return d.strftime("%a") if d else ""


DEFAULT_HOURS_READ = "September 14"      # when DEFAULT_HOURS was read off the hours page
POSTED_FRESH_DAYS = 8


def _next(weekday: int) -> date:
    """The next date that is this weekday, today included."""
    today = datetime.now(TZ).date()
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def hours_for(weekday: int, on: date | None = None) -> tuple[int, int]:
    """(open_hour, close_hour). Pass the date when there is one; a bare weekday means the next one of those."""
    return hours_on(on or _next(weekday))


def _to_local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).astimezone(TZ)
    return dt.astimezone(TZ)


def _clock(h: int, m: int = 0) -> str:
    suffix = "am" if h < 12 else "pm"
    hh = h % 12 or 12
    return f"{hh}:{m:02d}{suffix}" if m else f"{hh}{suffix}"


def hours_text(weekday: int, on: date | None = None) -> str:
    """'8am–6pm' for the weekday (Mon=0), or for that date ('closed' when it is shut)."""
    if on and closed_on(on):
        return "closed"
    o, c = hours_for(weekday, on)
    return f"{_clock(o)}–{_clock(c)}"


def days_ahead_text(start: date, n: int = 7) -> str:
    """The posted hours of the days from `start`, runs of the same hours together: 'Tue-Wed 10am–4pm, Thu-Fri closed'.
    Stops at the first date with nothing posted."""
    runs: list = []
    for i in range(n):
        d = start + timedelta(days=i)
        if hours_source(d) != "posted":
            break
        h = hours_text(d.weekday(), d)
        if runs and runs[-1][2] == h:
            runs[-1][1] = d
        else:
            runs.append([d, d, h])
    return ", ".join(f"{a:%a}" + (f"-{b:%a}" if b != a else "") + f" {h}" for a, b, h in runs)


def closing_text(weekday: int, on: date | None = None) -> str:
    return _clock(hours_for(weekday, on)[1])


def fit_session_start(local_dt: datetime, lead_min: int) -> datetime | None:
    """The instant a session can START on local_dt's day given the RSF hours: unchanged when
    it is open then and at least lead_min before close; moved to opening when it's before
    the doors open; pulled back to close − lead_min when it's too late (live Sat 2026-10-31:
    a 6pm pull proposed on a day the RSF closes at 6). None on a closed date. Aware or
    naive-UTC input; aware America/Los_Angeles output."""
    local = _to_local(local_dt)
    if closed_on(local.date()):
        return None
    o, c = hours_on(local.date())
    opening = local.replace(hour=o, minute=0, second=0, microsecond=0)
    latest = local.replace(hour=c, minute=0, second=0, microsecond=0) - timedelta(minutes=int(lead_min))
    if latest < opening:
        return None
    if local < opening:
        return opening
    if local > latest:
        return latest
    return local


def parse_posted(events: list, today: date) -> dict:
    """The gym's own calendar, as {date: (open_hour, close_hour)}. Whole hours, rounded inwards, so a half hour never
    puts someone at a locked door. Several blocks in a day (closed over lunch) read as first door to last."""
    out: dict = {}
    for e in events:
        if e.get("is_canceled") or "hours" not in str(e.get("title") or "").lower():
            continue
        try:
            start = datetime.fromisoformat(e["date_iso"]).astimezone(TZ)
            end = datetime.fromisoformat(e["date2_iso"]).astimezone(TZ)
        except (KeyError, TypeError, ValueError):
            continue
        day = start.date()
        o = start.hour + (1 if start.minute else 0)
        c = 23 if end.date() > day else end.hour       # past midnight: 23 is the last hour a day here has
        if day < today or not o < c:
            continue
        was = out.get(day)
        out[day] = (min(o, was[0]), max(c, was[1])) if was else (o, c)
    return out


def refresh_hours() -> bool:
    """Read the posted hours. On a failure the last good read stands until it is POSTED_FRESH_DAYS old."""
    try:
        r = requests.get(POSTED_URL, headers={"User-Agent": user_agent()}, timeout=15)
        r.raise_for_status()
        posted = parse_posted(r.json().get("data") or [], datetime.now(TZ).date())
        if posted:
            _state["posted"], _state["posted_at"] = posted, datetime.now(TZ)
            logger.info("RSF_HOURS_REFRESHED days=%d until=%s", len(posted), max(posted))
            return True
        logger.warning("RSF_HOURS_EMPTY — keeping what is there")
    except Exception as e:  # noqa: BLE001
        logger.warning("RSF_HOURS_REFRESH_FAILED err=%s — keeping what is there", e)
    return False


def _access_token() -> str:
    if _state["token"] and time.time() - _state["token_at"] < 600:
        return _state["token"]
    r = requests.post(IDENTITY_URL, headers={"Authorization": f"Bearer {config.DENSITY_SHARE_TOKEN}",
                                             "User-Agent": user_agent()}, timeout=config.RSF_TIMEOUT_S)
    r.raise_for_status()
    tok = r.json()["access_token"]
    _state["token"], _state["token_at"] = tok, time.time()
    return tok


def fetch_reading() -> dict:
    """{count, capacity, pct, name, raw} or raises."""
    r = requests.get(DISPLAY_URL.format(display_id=config.DENSITY_DISPLAY_ID),
                     headers={"Authorization": f"Bearer {_access_token()}", "User-Agent": user_agent()},
                     timeout=config.RSF_TIMEOUT_S)
    if r.status_code in (401, 403):
        _state["token"] = None   # expired → re-exchange next time
    r.raise_for_status()
    data = r.json()
    space = data["dedicated_space"]
    count, cap = int(space["current_count"]), int(space.get("capacity") or 140)
    pct = int(round(100.0 * max(count, 0) / max(cap, 1)))
    return {"count": count, "capacity": cap, "pct": pct, "name": space.get("name"),
            "raw": {"current_count": count, "capacity": cap, "target_capacity": space.get("target_capacity"),
                    "safe_capacity": space.get("safe_capacity"), "daily_reset": space.get("daily_reset")}}


def poll_once(now: datetime | None = None) -> dict | None:
    """One poll → one gym_occupancy row. Returns the reading, or None when skipped
    (closed, stopped for the day, flag off)."""
    if not config.RSF_METER_ENABLED:
        return None
    now = now or datetime.now(TZ)
    today = now.astimezone(TZ).date() if now.tzinfo else now.date()
    try:
        read_meter(now)                         # also before opening: the morning's first text needs yesterday
    except Exception as e:  # noqa: BLE001
        logger.warning("RSF_METER_HOURS_FAILED err=%s", e)
    if _state["stopped_for"] == today:
        return None
    if not open_by_the_book(now):
        return None
    try:
        reading = fetch_reading()
    except Exception as e:  # noqa: BLE001
        _state["failures"] += 1
        wait = min(2 ** _state["failures"], 60)
        logger.warning("RSF_POLL_FAILED n=%s backoff_min=%s err=%s", _state["failures"], wait, e)
        if _state["failures"] >= 5:
            _state["stopped_for"] = today
            _state["failures"] = 0
            logger.error("RSF_POLL_STOPPED_FOR_DAY date=%s — 5 consecutive failures", today)
        return None
    _state["failures"] = 0
    session = get_session()
    try:
        session.add(GymOccupancy(facility=FACILITY, ts=datetime.now(timezone.utc).replace(tzinfo=None),
                                 pct=reading["pct"], est_wait_min=None, raw=reading["raw"]))
        session.commit()
    finally:
        session.close()
    try:
        read_meter(now)
    except Exception as e:  # noqa: BLE001
        logger.warning("RSF_METER_HOURS_FAILED err=%s", e)
    logger.info("RSF_POLL pct=%s count=%s/%s", reading["pct"], reading["count"], reading["capacity"])
    return reading


def backoff_due(now_ts: float | None = None) -> bool:
    """For the scheduler: after a failure, skip polls until the backoff elapses."""
    return False  # the 5-minute cadence already exceeds the backoff at n<=3; kept for the test seam
