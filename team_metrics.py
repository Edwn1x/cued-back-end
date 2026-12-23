"""The numbers behind the team dashboard (2026-12-22). Counts only.

The founder's rule for this surface: the team sees how cued is doing and nothing about any
one person. So this module never selects a message body, a name, a phone number or an email:
every query names its columns, and the people the engagement maths walks are `_Person` rows
that carry an id, a time zone and dates. What comes out is counts, rates and day-by-day
series; there is no per-person row to render by mistake.

Definitions are the admin console's own, so the team's numbers and the founder's agree:
engaged / logged / texted come from admin_engagement (a person is engaged on a day they
logged something or came to us unprompted; answering a ping alone doesn't count), active /
quiet / in setup from admin_console's thresholds, sign-ups from users.created_at.

A range is the last N whole Pacific days (ending yesterday), compared with the N days before;
today is partial, so it gets its own "today so far" block instead of a cliff at the right
edge of every chart. Each person's day is their own local day.

snapshot() is cached for CACHE_S: the page is a pulse, not a live feed, and one read walks
every message row (five small columns of it).
"""
from __future__ import annotations

import re
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median

import admin_console
from activity_days import local_day
from admin_engagement import _collect, engagement
from models import Integration, Meal, Message, TurnLatency, User, Workout, active, get_session

RANGES = (7, 30, 84)          # days; 84 = twelve weeks, the engagement charts' own horizon
DEFAULT_RANGE = 30
CACHE_S = 120
_cache: dict = {}
_lock = threading.Lock()

CONNECTIONS = (("gcal", "Google Calendar"), ("bcourses", "bCourses"), ("canvas", "Canvas"),
               ("google_health", "Fitbit or Pixel Watch"), ("strava", "Strava"))
CHANNELS = {"imessage": "iMessage", "sms": "SMS"}


class _Person:
    """What the engagement maths needs of a user, and no more. `name` is blank on purpose:
    admin_engagement reads it for the founder's who-was-here list, which this module drops."""
    __slots__ = ("id", "user_timezone", "created_at", "activated_at", "onboarding_step", "card_setup_at",
                 "signup_source", "referred_by_user_id", "waitlist_status")
    name = ""

    def __init__(self, row):
        for k in self.__slots__:
            setattr(self, k, getattr(row, k))


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt):
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _percentile(values: list[float], q: float):
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def _ratio(text: str):
    """admin_engagement's cohort cell ("3 / 5 (60%)") → (3, 5); None for "—"."""
    m = re.match(r"\s*(\d+)\s*/\s*(\d+)", str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def clamp_range(raw) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_RANGE
    return n if n in RANGES else DEFAULT_RANGE


def snapshot(days: int = DEFAULT_RANGE, now: datetime | None = None) -> dict:
    days = clamp_range(days)
    if now is None:
        t = time.monotonic()
        with _lock:
            hit = _cache.get(days)
            if hit and hit[0] > t:
                return hit[1]
    session = get_session()
    try:
        data = _build(session, days, _naive(now) or _now())
    finally:
        session.close()
    if now is None:
        with _lock:
            _cache[days] = (time.monotonic() + CACHE_S, data)
    return data


def _build(session, days: int, now: datetime) -> dict:
    today = local_day(now, None)
    base = datetime.strptime(today, "%Y-%m-%d")
    keys = [(base - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days, 0, -1)]
    prev_keys = [(base - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(2 * days, days, -1)]
    period, prior = set(keys), set(prev_keys)
    since = now - timedelta(days=2 * days + 2)        # covers both runs of days in any time zone

    def day_of(dt):
        return local_day(_naive(dt), None) if dt is not None else None

    # ── people: dates and steps only ──
    rows = (session.query(User.id, User.user_timezone, User.created_at, User.activated_at, User.onboarding_step,
                          User.card_setup_at, User.signup_source, User.referred_by_user_id, User.waitlist_status)
            .filter(User.archived_at.is_(None)).all())
    everyone = [_Person(r) for r in rows]                         # every account that isn't archived
    live = [p for p in everyone if p.waitlist_status is None]     # … and isn't waiting on the waitlist
    everyone_ids = {p.id for p in everyone}
    live_ids = {p.id for p in live}

    # ── messages: who, which way, when, what kind. Never the words. ──
    msgs = (session.query(Message.user_id, Message.direction, Message.created_at, Message.message_type,
                          Message.delivery_status, Message.channel).all())
    texts_in, texts_out, channels = Counter(), Counter(), Counter()
    last_in: dict[int, datetime] = {}
    texted_ever: set[int] = set()
    live_msgs = []
    for m in msgs:
        if m.user_id not in everyone_ids or m.created_at is None:
            continue
        if m.user_id in live_ids:
            live_msgs.append(m)
        if m.message_type == "reaction":          # a tapback is not a text
            continue
        at = _naive(m.created_at)
        if m.direction == "in":
            texted_ever.add(m.user_id)
            if m.user_id not in last_in or at > last_in[m.user_id]:
                last_in[m.user_id] = at
            if at >= since:
                texts_in[day_of(at)] += 1
        elif m.delivery_status != "failed" and at >= since:
            d = day_of(at)
            texts_out[d] += 1
            if d in period:
                channels[m.channel or "sms"] += 1

    # ── engagement, by the admin console's definitions ──
    collected = _collect(session, live, live_msgs, now)
    eng = engagement(session, live, live_msgs, now=now, collected=collected)
    sigs = collected[0]
    by_day = {k: {"engaged": 0, "logged": 0} for k in keys}
    engaged_now, engaged_before, logged_now = set(), set(), set()
    for p in live:
        sig = sigs[p.id]
        engaged_days, logged_days = sig.days("engaged"), sig.days("core")
        for d in engaged_days:
            if d in by_day:
                by_day[d]["engaged"] += 1
        for d in logged_days:
            if d in by_day:
                by_day[d]["logged"] += 1
        if engaged_days & period:
            engaged_now.add(p.id)
        if engaged_days & prior:
            engaged_before.add(p.id)
        if logged_days & period:
            logged_now.add(p.id)

    # ── who is here ──
    states = Counter()
    for p in live:
        if (p.onboarding_step or 0) < 3:
            states["setup"] += 1
        elif p.id in last_in and now - last_in[p.id] <= timedelta(days=admin_console.QUIET_AFTER_D):
            states["active"] += 1
        else:
            states["quiet"] += 1

    # ── sign-ups ──
    signups = Counter(day_of(p.created_at) for p in everyone if p.created_at is not None)
    new_people = [p for p in everyone if p.created_at is not None and day_of(p.created_at) in period]
    sources = Counter((p.signup_source or "").strip() or "not recorded" for p in new_people)
    referred = sum(1 for p in new_people if p.referred_by_user_id)

    # ── from sign-up to using it: people who started inside the range ──
    has_meal = {uid for (uid,) in session.query(Meal.user_id).filter(Meal.deleted_at.is_(None)).distinct().all()}
    cohort = [p for p in everyone if day_of(p.activated_at or p.created_at) in period]
    funnel = [
        {"step": "Signed up", "count": len(cohort)},
        {"step": "Texted the coach", "count": sum(1 for p in cohort if p.id in texted_ever)},
        {"step": "Finished setup", "count": sum(1 for p in cohort if (p.onboarding_step or 0) >= 3)},
        {"step": "Logged a first meal", "count": sum(1 for p in cohort if p.id in has_meal)},
        {"step": "Built a workout card", "count": sum(1 for p in cohort if p.card_setup_at)},
    ]

    # ── what people log ──
    meals = Counter(day_of(at) for (at,) in session.query(Meal.logged_at)
                    .filter(Meal.deleted_at.is_(None), Meal.logged_at >= since).all() if at is not None)
    workouts = Counter(day_of(at) for (at,) in active(session, Workout).with_entities(Workout.date)
                       .filter(Workout.date >= since).all() if at is not None)

    # ── how fast the coach answers ──
    reply_now, reply_before = [], []
    for at, total, path in (session.query(TurnLatency.created_at, TurnLatency.total_s, TurnLatency.path)
                            .filter(TurnLatency.created_at >= since).all()):
        if total is None or path == "reaction_only":
            continue
        d = day_of(at)
        (reply_now if d in period else reply_before if d in prior else []).append(float(total))

    # ── what people have connected ──
    connected = defaultdict(set)
    for uid, provider in (session.query(Integration.user_id, Integration.provider)
                          .filter(Integration.status == "connected").all()):
        if uid in live_ids:
            connected[provider].add(uid)
    known = dict(CONNECTIONS)
    connections = [{"label": label, "count": len(connected[key])} for key, label in CONNECTIONS if connected.get(key)]
    connections += [{"label": key.replace("_", " ").capitalize(), "count": len(ids)}
                    for key, ids in sorted(connected.items()) if key not in known and ids]

    def total(counter, days_set):
        return sum(n for d, n in counter.items() if d in days_set)

    def pair(counter):
        return {"n": total(counter, period), "prev": total(counter, prior), "series": [counter.get(k, 0) for k in keys]}

    all_row = next((c for c in eng.get("cohorts", []) if c.get("label") == "all activated"), None)
    week1 = _ratio(all_row.get("w1")) if all_row else None
    todays = eng.get("today", {})
    return {
        "days": days, "day_keys": keys, "now": now, "today_key": today,
        "today": {"engaged": todays.get("engaged", 0), "texted": todays.get("texted", 0), "logged": todays.get("core", 0),
                  "signups": signups.get(today, 0), "meals": meals.get(today, 0), "workouts": workouts.get(today, 0),
                  "texts_in": texts_in.get(today, 0), "texts_out": texts_out.get(today, 0)},
        "people": {"live": len(live), "active": states["active"], "quiet": states["quiet"], "setup": states["setup"],
                   "waitlist": len(everyone) - len(live)},
        "engaged": {"n": len(engaged_now), "prev": len(engaged_before), "of": len(live), "logged": len(logged_now),
                    "series": [by_day[k]["engaged"] for k in keys],
                    "logged_series": [by_day[k]["logged"] for k in keys]},
        "signups": {**pair(signups), "sources": [{"label": s, "count": n} for s, n in sources.most_common()],
                    "referred": referred},
        "funnel": funnel,
        "week1": {"engaged": week1[0], "of": week1[1]} if week1 else None,
        "cohorts": [c for c in eng.get("cohorts", [])], "cohort_weeks": eng.get("cohort_weeks", []),
        "texts_in": pair(texts_in), "texts_out": pair(texts_out), "meals": pair(meals), "workouts": pair(workouts),
        "habits": {"days_per_week": eng.get("depth_days_per_week", "—"), "people": eng.get("depth_users", 0),
                   "unprompted": eng.get("pull_rate", "—"), "window_days": eng.get("window_days", 28),
                   "pings": eng.get("nudges", 0), "pings_answered": eng.get("nudges_answered", 0),
                   "reply_min": eng.get("reply_min", 60)},
        "reply": {"median": median(reply_now) if reply_now else None, "p90": _percentile(reply_now, 0.9),
                  "count": len(reply_now), "prev_median": median(reply_before) if reply_before else None},
        "connections": connections,
        "channels": [{"label": CHANNELS.get(k, k), "count": n} for k, n in channels.most_common()],
    }
