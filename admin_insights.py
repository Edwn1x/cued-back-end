"""Product metrics for the admin console (founder, 2026-12-13: "average metrics for single
individuals … drop offs? response time?").

Pure read. Three readers:

  person_averages(session, user_id)   one person's numbers over their last 28 days, each
                                      beside the median of everyone who finished setup, has
                                      been around ≥ 7 days and was active in the window
                                      (logged something or texted) — the "typical user"
  insights(session, days=30)          the /admin/insights page:
      drop-off   who went quiet and the last thing we said; the setup funnel; time to first
                 value; who is fading (this week ≤ half their first two weeks)
      speed      our reply time (turn_latencies) overall, by path, slowest turns
      pings      every proactive message type: answered within an hour / a day, how fast,
                 STOP after it, and how often it was the last thing before a silence
      quality    meals corrected or deleted after logging, per source
      features   what each active person actually uses
      delivery   failed sends per channel
      cost       per engaged user-day, and the most expensive people

Definitions match admin_engagement (engaged day = they logged something or came to us
unprompted; a proactive message = an outbound with no inbound in the 30 min before it).
Medians, not means: with ~100 people, two heavy users would drag a mean.
"""
from __future__ import annotations

import math
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median
from types import SimpleNamespace

from sqlalchemy import func

from activity_days import local_day
from admin_engagement import UNPROMPTED_GAP_MIN, _collect, _naive
from models import (
    ActivityDay,
    Integration,
    Meal,
    Message,
    Reminder,
    TokenUsage,
    TurnLatency,
    User,
    WeightLog,
    Workout,
)

AVG_DAYS = 28                 # per-person window
PEER_MIN_DAYS = 7             # a "typical user" has been around at least this long
QUIET_DAYS = 7                # no text from them for this long = gone quiet
REPLY_CAP_H = 24              # an inbound later than this after our message isn't "a reply to it"
ANSWER_WINDOW_MIN = 60
STOP_WORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}   # carrier opt-out keywords
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CONNECTED_CALENDARS = ("gcal", "bcourses", "canvas")
CONNECTED_WEARABLES = ("google_health",)


# ─── helpers ────────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _pct(num, den) -> str:
    return f"{(100.0 * num / den):.0f}%" if den else "—"


def _p(values: list[float], q: float):
    """Nearest-rank percentile; None on empty."""
    if not values:
        return None
    vals = sorted(values)
    return vals[max(0, math.ceil(q * len(vals)) - 1)]


def dur(seconds) -> str:
    """42s · 12 min · 3.1 h · 2.4 d"""
    if seconds is None:
        return "—"
    s = float(seconds)
    if s < 90:
        return f"{s:.0f}s"
    if s < 90 * 60:
        return f"{s / 60:.0f} min"
    if s < 48 * 3600:
        return f"{s / 3600:.1f} h"
    return f"{s / 86400:.1f} d"


def _snip(text, n=140) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _start(u) -> datetime | None:
    return _naive(u.activated_at) or _naive(u.created_at)


def _live_users(session):
    return [u for u in session.query(User).all() if u.waitlist_status is None and not u.archived_at]


def _planned_days(u) -> float | None:
    """Training days per week they told us. Either field may hold day names ("mon,wed,fri")
    or a count ("3", "4-5"); the confirmed one is sometimes a single day picked mid-thread
    while the sign-up said 3. Take the largest plan either field states."""
    import re
    best = None
    for raw in (u.confirmed_training_days, u.workout_days):
        raw = (raw or "").lower()
        days = {d.strip()[:3] for d in re.split(r"[,;\s]+", raw)} & set(DAY_NAMES)
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", raw) if 0 < float(x) <= 7]
        n = len(days) or (sum(nums) / len(nums) if nums else 0)
        if n and (best is None or n > best):
            best = n
    return best


def _load_messages(session, uids, since=None):
    """Light rows (no ORM objects), oldest first per user. Reactions are not conversation."""
    q = (session.query(Message.user_id, Message.direction, Message.message_type, Message.created_at,
                       Message.delivery_status, Message.channel, Message.body)
         .filter(Message.user_id.in_(uids)))
    if since is not None:
        q = q.filter(Message.created_at >= since)
    by_user = defaultdict(list)
    for uid, d, mt, at, st, ch, body in q.all():
        if at is None:
            continue
        by_user[uid].append(SimpleNamespace(user_id=uid, direction=d, message_type=mt, created_at=_naive(at),
                                            delivery_status=st, channel=ch, body=body or ""))
    for rows in by_user.values():
        rows.sort(key=lambda m: m.created_at)
    return by_user


def _convo(rows):
    return [m for m in rows if m.message_type != "reaction"]


def _proactive(rows):
    """Outbounds that were not a reply: no inbound in the UNPROMPTED_GAP_MIN before them.
    Yields (message, the inbound times after it) — failed sends never count."""
    gap = timedelta(minutes=UNPROMPTED_GAP_MIN)
    last_in = None
    out = []
    for m in rows:
        if m.direction == "in":
            last_in = m.created_at
        elif m.delivery_status != "failed" and (last_in is None or m.created_at - last_in > gap):
            out.append(m)
    return out


class _Inbounds:
    """Their texts in time order, for 'the first text after t' by binary search."""
    def __init__(self, rows):
        self.msgs = [m for m in rows if m.direction == "in"]
        self.times = [m.created_at for m in self.msgs]

    def after(self, t: datetime):
        i = bisect_right(self.times, t)
        return self.msgs[i] if i < len(self.msgs) else None


def _their_reply_delays(rows, since):
    """Seconds from our message to their next text, for each inbound that answers an outbound
    (the message right before it is ours) within REPLY_CAP_H."""
    out, prev = [], None
    cap = REPLY_CAP_H * 3600
    for m in rows:
        if m.direction == "in" and prev is not None and prev.direction == "out" and m.created_at >= since:
            d = (m.created_at - prev.created_at).total_seconds()
            if 0 <= d <= cap:
                out.append(d)
        prev = m
    return out


# ─── per-person stats ───────────────────────────────────────────────────────

def _stats_for(users, now, *, msgs, sigs, meals, workouts, weighins, latencies, cost):
    """uid → metric values over each person's last AVG_DAYS (or since they started)."""
    window_start = now - timedelta(days=AVG_DAYS)
    out = {}
    for u in users:
        st = _start(u)
        start = max(window_start, st) if st else window_start
        span = (now - start).total_seconds() / 86400
        if span < 1:
            out[u.id] = {"span_days": span}
            continue
        weeks = span / 7
        tz = u.user_timezone
        rows = _convo(msgs.get(u.id, []))
        recent = [m for m in rows if m.created_at >= start]
        inbound = [m for m in recent if m.direction == "in"]
        in_days = {local_day(m.created_at, tz) for m in inbound}
        sig = sigs.get(u.id)
        engaged_days = len(sig.days_since("engaged", start)) if sig else 0

        u_meals = [m for m in meals.get(u.id, []) if m[0] >= start]
        meal_days = defaultdict(int)
        for at, cal in u_meals:
            meal_days[local_day(at, tz)] += cal or 0
        cal_ratio = None
        if u.calorie_target and meal_days:
            cal_ratio = median(v / u.calorie_target for v in meal_days.values())

        wk = len({local_day(t, tz) for t in workouts.get(u.id, []) if t >= start}) / weeks   # days, not rows
        planned = _planned_days(u)

        proactive = [m for m in _proactive(rows) if m.created_at >= start and m.created_at <= now - timedelta(minutes=ANSWER_WINDOW_MIN)]
        nxt_in = _Inbounds(rows)
        answered = sum(1 for m in proactive
                       if (n := nxt_in.after(m.created_at)) and n.created_at <= m.created_at + timedelta(minutes=ANSWER_WINDOW_MIN))
        lat = [s for at, s in latencies.get(u.id, []) if at >= start]

        out[u.id] = {
            "span_days": span,
            "active": bool(engaged_days or inbound),
            "engaged_per_wk": engaged_days / weeks,
            "texts_per_active_day": (len(inbound) / len(in_days)) if in_days else None,
            "meals_per_day": len(u_meals) / span,
            "meal_day_share": min(1.0, len(meal_days) / max(1.0, span)),
            "cal_vs_target": cal_ratio,
            "workouts_per_wk": wk,
            "workout_adherence": (wk / planned) if planned else None,
            "planned_per_wk": planned,
            "weighins_per_wk": len([t for t in weighins.get(u.id, []) if t >= start]) / weeks,
            "their_reply_s": (median(d) if (d := _their_reply_delays(rows, start)) else None),
            "our_reply_p50_s": median(lat) if lat else None,
            "our_reply_p90_s": _p(lat, 0.9),
            "ping_answer_rate": (answered / len(proactive)) if proactive else None,
            "pings_per_wk": len(proactive) / weeks,
            "cost_per_day": sum(c for at, c in cost.get(u.id, []) if at >= start) / span,
        }
    return out


def _load_person_inputs(session, users, now):
    uids = [u.id for u in users]
    since = now - timedelta(days=AVG_DAYS)
    msgs = _load_messages(session, uids, since=since - timedelta(days=1))
    flat = [m for rows in msgs.values() for m in rows]
    sigs, _, _ = _collect(session, users, flat, now)
    meals = defaultdict(list)
    for uid, at, cal in (session.query(Meal.user_id, Meal.eaten_at, Meal.calories)
                         .filter(Meal.user_id.in_(uids), Meal.deleted_at.is_(None), Meal.eaten_at >= since).all()):
        meals[uid].append((_naive(at), cal))
    workouts = defaultdict(list)
    for uid, at in (session.query(Workout.user_id, Workout.date)
                    .filter(Workout.user_id.in_(uids), Workout.deleted_at.is_(None), Workout.date >= since).all()):
        workouts[uid].append(_naive(at))
    weighins = defaultdict(list)
    for uid, at in (session.query(WeightLog.user_id, WeightLog.weighed_at)
                    .filter(WeightLog.user_id.in_(uids), WeightLog.weighed_at >= since).all()):
        weighins[uid].append(_naive(at))
    latencies = defaultdict(list)
    for uid, at, total in (session.query(TurnLatency.user_id, TurnLatency.created_at, TurnLatency.total_s)
                           .filter(TurnLatency.user_id.in_(uids), TurnLatency.created_at >= since,
                                   TurnLatency.path != "reaction_only").all()):
        if total is not None:
            latencies[uid].append((_naive(at), total))
    cost = defaultdict(list)
    for uid, at, c in (session.query(TokenUsage.user_id, TokenUsage.created_at, TokenUsage.cost_usd)
                       .filter(TokenUsage.user_id.in_(uids), TokenUsage.created_at >= since).all()):
        cost[uid].append((_naive(at), c or 0.0))
    return dict(msgs=msgs, sigs=sigs, meals=meals, workouts=workouts, weighins=weighins,
                latencies=latencies, cost=cost)


# label, key, formatter, which way is good ("high" | "low" | None), what it means
_AVG_ROWS = (
    ("Engaged days / week", "engaged_per_wk", lambda v: f"{v:.1f}", "high",
     "days they logged something or texted us unprompted"),
    ("Texts on a day they text", "texts_per_active_day", lambda v: f"{v:.1f}", None, "how chatty"),
    ("Meals logged / day", "meals_per_day", lambda v: f"{v:.1f}", "high", "active meals, by when eaten"),
    ("Days with a meal logged", "meal_day_share", lambda v: f"{v * 100:.0f}%", "high", "is logging a habit"),
    ("Logged calories ÷ target", "cal_vs_target", lambda v: f"{v * 100:.0f}%", None,
     "median logged day; well under 100% usually means meals go unlogged"),
    ("Workout days / week", "workouts_per_wk", lambda v: f"{v:.1f}", "high", "days with a logged workout"),
    ("Workouts ÷ planned days", "workout_adherence", lambda v: f"{v * 100:.0f}%", "high",
     "against their training days"),
    ("Weigh-ins / week", "weighins_per_wk", lambda v: f"{v:.1f}", None, ""),
    ("Their reply time", "their_reply_s", dur, "low", "our message → their next text, within a day"),
    ("Our reply time (median)", "our_reply_p50_s", dur, "low", "their text → our reply sent"),
    ("Our reply time (slowest 10%)", "our_reply_p90_s", dur, "low", ""),
    ("Pings answered within 1 h", "ping_answer_rate", lambda v: f"{v * 100:.0f}%", "high",
     "proactive messages they answered"),
    ("Pings / week", "pings_per_wk", lambda v: f"{v:.1f}", None, "proactive messages we sent"),
    ("Cost / day", "cost_per_day", lambda v: f"${v:.2f}", "low", "model spend"),
)


def _compare(v, med, better):
    """'up' / 'down' / 'same' vs the median, and whether that's good / bad / neutral."""
    if v is None or med is None:
        return None, None
    if med == 0:
        direction = "same" if v == 0 else "up"
    else:
        r = v / med
        direction = "same" if 0.85 <= r <= 1.15 else ("up" if r > 1 else "down")
    if direction == "same" or better is None:
        return direction, "neutral"
    good = (direction == "up") == (better == "high")
    return direction, "good" if good else "bad"


def person_averages(session, user_id: int, *, now: datetime | None = None) -> dict:
    now = _naive(now) or _now()
    users = _live_users(session)
    person = session.get(User, user_id)
    if person is None:
        return {"rows": [], "peers": 0, "days": 0}
    if person not in users:
        users = users + [person]
    inputs = _load_person_inputs(session, users, now)
    stats = _stats_for(users, now, **inputs)
    # The typical user = people who finished setup, have been around a week, and did
    # something in the window. Counting the ones who've gone quiet makes most medians 0.
    peers = [u.id for u in users
             if u.id != user_id and (u.onboarding_step or 0) >= 3
             and stats.get(u.id, {}).get("span_days", 0) >= PEER_MIN_DAYS
             and stats[u.id].get("active")]
    mine = stats.get(user_id, {})
    rows = []
    for label, key, fmt, better, note in _AVG_ROWS:
        v = mine.get(key)
        peer_vals = [stats[p][key] for p in peers if stats[p].get(key) is not None]
        med = median(peer_vals) if peer_vals else None
        direction, tone = _compare(v, med, better)
        extra = note
        if key == "workout_adherence" and mine.get("planned_per_wk"):
            extra = f"against {mine['planned_per_wk']:g} planned days / week"
        rows.append({"label": label, "value": fmt(v) if v is not None else "—",
                     "median": fmt(med) if med is not None else "—", "n": len(peer_vals),
                     "direction": direction, "tone": tone, "note": extra})
    span = mine.get("span_days", 0)
    return {"rows": rows, "peers": len(peers), "days": round(min(AVG_DAYS, span), 1),
            "short": span < PEER_MIN_DAYS}


# ─── /admin/insights ────────────────────────────────────────────────────────

def _dropoff(users, msgs, sigs, now, days, firsts):
    quiet_cut = now - timedelta(days=QUIET_DAYS)
    quiet, ended_on = [], Counter()
    sent_into_silence = []
    for u in users:
        rows = _convo(msgs.get(u.id, []))
        ins = [m for m in rows if m.direction == "in"]
        if not ins or ins[-1].created_at > quiet_cut:
            continue
        last_in = ins[-1]
        after = [m for m in rows if m.direction == "out" and m.created_at > last_in.created_at]
        our_reply = after[0] if after else None
        ended_key = (our_reply.message_type or "freeform") if our_reply else "(we never answered)"
        ended_on[ended_key] += 1
        sent_into_silence.append(len(after))
        pings_after = after[1:]
        quiet.append({
            "id": u.id, "name": u.name, "days_quiet": (now - last_in.created_at).days,
            "opted_out": bool(u.opted_out), "last_in": _snip(last_in.body), "last_in_at": last_in.created_at,
            "our_reply": _snip(our_reply.body) if our_reply else "—",
            "our_reply_type": (our_reply.message_type or "freeform") if our_reply else "—",
            "sent_after": len(after),
            "sent_after_types": ", ".join(f"{t} ×{n}" for t, n in Counter(m.message_type or "freeform" for m in pings_after).most_common(4)),
        })
    quiet.sort(key=lambda r: r["days_quiet"])

    # setup funnel — people who started inside the window
    since = now - timedelta(days=days)
    cohort = [u for u in users if (_start(u) or now) >= since]
    first_in = {u.id: next((m.created_at for m in _convo(msgs.get(u.id, [])) if m.direction == "in"), None) for u in cohort}
    first_meal = {u.id: firsts["meal"].get(u.id) for u in cohort}
    wk2_eligible = [u for u in cohort if _start(u) and _start(u) <= now - timedelta(days=14)]
    wk2 = [u for u in wk2_eligible
           if sigs.get(u.id) and sigs[u.id].any_between("engaged", _start(u) + timedelta(days=7), _start(u) + timedelta(days=14))]
    n = len(cohort)
    funnel = [
        {"step": "started (activated)", "count": n, "of": n},
        {"step": "texted back", "count": sum(1 for u in cohort if first_in[u.id]), "of": n},
        {"step": "finished setup", "count": sum(1 for u in cohort if (u.onboarding_step or 0) >= 3), "of": n},
        {"step": "logged a first meal", "count": sum(1 for u in cohort if first_meal[u.id]), "of": n},
        {"step": "built a first card", "count": sum(1 for u in cohort if u.card_setup_at), "of": n},
        {"step": "engaged in week 2 (days 8–14)", "count": len(wk2), "of": len(wk2_eligible)},
    ]
    for r in funnel:
        r["rate"] = _pct(r["count"], r["of"])

    def ttv(pairs):
        d = [(b - a).total_seconds() for a, b in pairs if a and b and b >= a]
        return {"median": dur(median(d)) if d else "—", "n": len(d)}

    first_workout = {u.id: firsts["set"].get(u.id) for u in cohort}
    time_to = [
        {"step": "first text back", **ttv([(_start(u), first_in[u.id]) for u in cohort])},
        {"step": "setup finished", **ttv([(_start(u), _naive(u.onboarding_completed_at)) for u in cohort])},
        {"step": "first meal logged", **ttv([(_start(u), first_meal[u.id]) for u in cohort])},
        {"step": "first card built", **ttv([(_start(u), _naive(u.card_setup_at)) for u in cohort])},
        {"step": "first set done", **ttv([(_start(u), first_workout[u.id]) for u in cohort])},
    ]

    # fading: this week ≤ half their first two weeks' pace, still texting within QUIET_DAYS
    fading = []
    quiet_ids = {r["id"] for r in quiet}
    for u in users:
        st, sig = _start(u), sigs.get(u.id)
        if not st or not sig or st > now - timedelta(days=21) or u.id in quiet_ids:
            continue
        # engaged days per week over their first two weeks
        base = len({local_day(t, u.user_timezone) for t in sig.engaged if st <= t < st + timedelta(days=14)}) / 2
        if base < 1.5:
            continue
        this_wk = len(sig.days_since("engaged", now - timedelta(days=7)))
        prev_wk = len({local_day(t, u.user_timezone) for t in sig.engaged
                       if now - timedelta(days=14) <= t < now - timedelta(days=7)})
        if this_wk <= base / 2:
            ins = [m for m in msgs.get(u.id, []) if m.direction == "in"]
            fading.append({"id": u.id, "name": u.name, "baseline": f"{base:.1f}", "prev_wk": prev_wk,
                           "this_wk": this_wk, "last_in_at": ins[-1].created_at if ins else None})
    fading.sort(key=lambda r: r["this_wk"])

    return {"quiet": quiet[:60], "quiet_total": len(quiet),
            "ended_on": ended_on.most_common(),
            "sent_into_silence_median": (median(sent_into_silence) if sent_into_silence else None),
            "funnel": funnel, "cohort": n, "time_to": time_to, "fading": fading}


def _speed(session, now, days, names):
    since = now - timedelta(days=days)
    rows = (session.query(TurnLatency).filter(TurnLatency.created_at >= since).all())
    replies = [r for r in rows if r.path != "reaction_only" and r.total_s is not None]
    first = session.query(func.min(TurnLatency.created_at)).scalar()
    totals = [r.total_s for r in replies]

    def summary(rs):
        t = [r.total_s for r in rs]
        return {"count": len(rs), "p50": dur(median(t)) if t else "—", "p90": dur(_p(t, 0.9)),
                "wait": dur(median([r.wait_s or 0 for r in rs])) if rs else "—",
                "prelude": dur(median([r.prelude_s or 0 for r in rs])) if rs else "—",
                "loop": dur(median([r.loop_s or 0 for r in rs])) if rs else "—",
                "send": dur(median([r.send_s or 0 for r in rs])) if rs else "—"}

    by_path = defaultdict(list)
    for r in replies:
        by_path[r.path or "model"].append(r)
    by_day = defaultdict(list)
    for r in replies:
        by_day[local_day(_naive(r.created_at), "America/Los_Angeles")].append(r.total_s)
    daily = [{"day": d, "count": len(v), "p50": dur(median(v)), "p90": dur(_p(v, 0.9))}
             for d, v in sorted(by_day.items(), reverse=True)[:14]]
    slow = sorted(replies, key=lambda r: r.total_s, reverse=True)[:12]
    return {
        "since": _naive(first), "overall": summary(replies),
        "max": dur(max(totals)) if totals else "—",
        "over_60s": _pct(sum(1 for t in totals if t > 60), len(totals)),
        "by_path": [{"path": p, **summary(rs)} for p, rs in sorted(by_path.items(), key=lambda kv: -len(kv[1]))],
        "daily": daily,
        "slowest": [{"user_id": r.user_id, "name": names.get(r.user_id, f"u{r.user_id}"), "at": _naive(r.created_at),
                     "path": r.path, "messages": r.messages, "total": dur(r.total_s), "wait": dur(r.wait_s),
                     "prelude": dur(r.prelude_s), "loop": dur(r.loop_s), "send": dur(r.send_s),
                     "calls": r.model_calls, "model": dur(r.model_s), "tools": dur(r.tool_s)} for r in slow],
    }


def _pings(users, msgs, now, days):
    since = now - timedelta(days=days)
    agg = defaultdict(lambda: {"sent": 0, "hour": 0, "day": 0, "delays": [], "stop": 0, "last_word": 0, "eligible_last": 0})
    for u in users:
        rows = _convo(msgs.get(u.id, []))
        nxt_in = _Inbounds(rows)
        for m in _proactive(rows):
            if m.created_at < since or m.created_at > now - timedelta(minutes=ANSWER_WINDOW_MIN):
                continue
            a = agg[m.message_type or "freeform"]
            a["sent"] += 1
            nxt = nxt_in.after(m.created_at)
            delay = (nxt.created_at - m.created_at).total_seconds() if nxt else None
            if delay is not None and delay <= ANSWER_WINDOW_MIN * 60:
                a["hour"] += 1
            if delay is not None and delay <= REPLY_CAP_H * 3600:
                a["day"] += 1
                a["delays"].append(delay)
                if (nxt.body or "").strip().lower().strip(".!") in STOP_WORDS:
                    a["stop"] += 1
            if m.created_at <= now - timedelta(days=QUIET_DAYS):
                a["eligible_last"] += 1
                if nxt is None or delay > QUIET_DAYS * 86400:
                    a["last_word"] += 1
    out = []
    for t, a in agg.items():
        out.append({"type": t, "sent": a["sent"], "hour": _pct(a["hour"], a["sent"]), "day": _pct(a["day"], a["sent"]),
                    "median": dur(median(a["delays"])) if a["delays"] else "—", "stop": a["stop"],
                    "last_word": a["last_word"], "last_word_rate": _pct(a["last_word"], a["eligible_last"])})
    out.sort(key=lambda r: -r["sent"])
    all_d = [d for a in agg.values() for d in a["delays"]]
    tot = sum(a["sent"] for a in agg.values())
    return {"rows": out, "total": tot, "hour": _pct(sum(a["hour"] for a in agg.values()), tot),
            "median": dur(median(all_d)) if all_d else "—"}


def _meal_quality(session, uids, now, days):
    since = now - timedelta(days=days)
    rows = (session.query(Meal.source, Meal.edits, Meal.deleted_at)
            .filter(Meal.user_id.in_(uids), Meal.logged_at >= since).all())
    by = defaultdict(lambda: [0, 0, 0])
    for src, edits, deleted in rows:
        for key in (src or "text", "all"):
            by[key][0] += 1
            by[key][1] += 1 if edits else 0
            by[key][2] += 1 if deleted else 0
    order = ["all"] + sorted(k for k in by if k != "all")
    return [{"source": k, "logged": by[k][0], "edited": by[k][1], "edited_rate": _pct(by[k][1], by[k][0]),
             "deleted": by[k][2], "deleted_rate": _pct(by[k][2], by[k][0])} for k in order if k in by]


def _features(session, users, sigs, msgs, now, days):
    since = now - timedelta(days=days)
    uids = [u.id for u in users]
    meal_src = defaultdict(Counter)
    for uid, src in (session.query(Meal.user_id, Meal.source)
                     .filter(Meal.user_id.in_(uids), Meal.deleted_at.is_(None), Meal.logged_at >= since).all()):
        meal_src[uid][src or "text"] += 1
    tzs = {u.id: u.user_timezone for u in users}
    workouts = Counter(uid for uid, day in {(uid, local_day(_naive(at), tzs.get(uid)))
                                            for uid, at in session.query(Workout.user_id, Workout.date)
                                            .filter(Workout.user_id.in_(uids), Workout.deleted_at.is_(None),
                                                    Workout.date >= since).all() if at})
    weigh = Counter(uid for (uid,) in session.query(WeightLog.user_id)
                    .filter(WeightLog.user_id.in_(uids), WeightLog.weighed_at >= since).all())
    reminders = Counter(uid for (uid,) in session.query(Reminder.user_id)
                        .filter(Reminder.user_id.in_(uids), Reminder.created_at >= since).all())
    presence = defaultdict(Counter)
    for uid, signal, cnt in (session.query(ActivityDay.user_id, ActivityDay.signal, ActivityDay.count)
                             .filter(ActivityDay.user_id.in_(uids), ActivityDay.last_at >= since).all()):
        presence[uid][signal] += cnt or 1
    connected = defaultdict(set)
    for uid, prov in (session.query(Integration.user_id, Integration.provider)
                      .filter(Integration.user_id.in_(uids), Integration.status == "connected").all()):
        connected[uid].add(prov)

    cols = ("meals", "photos", "workouts", "card_opens", "stat_cards", "weigh_ins", "reminders", "calendar", "wearable")
    rows = []
    for u in users:
        sig = sigs.get(u.id)
        engaged = len(sig.days_since("engaged", since)) if sig else 0
        texted = sum(1 for m in msgs.get(u.id, []) if m.direction == "in" and m.created_at >= since)
        if not engaged and not texted:
            continue
        r = {"id": u.id, "name": u.name, "engaged_days": engaged, "texts": texted,
             "meals": meal_src[u.id]["text"], "photos": meal_src[u.id]["photo"] + meal_src[u.id]["app"],
             "workouts": workouts[u.id], "card_opens": presence[u.id]["card_open"],
             "stat_cards": presence[u.id]["stat_card_view"], "weigh_ins": weigh[u.id],
             "reminders": reminders[u.id],
             "calendar": bool(connected[u.id] & set(CONNECTED_CALENDARS)),
             "wearable": bool(connected[u.id] & set(CONNECTED_WEARABLES))}
        rows.append(r)
    rows.sort(key=lambda r: (-r["engaged_days"], -r["texts"]))
    n = len(rows)
    share = {c: _pct(sum(1 for r in rows if r[c]), n) for c in cols}
    return {"rows": rows, "active": n, "share": share}


def _delivery(session, uids, now, days):
    since = now - timedelta(days=days)
    rows = (session.query(Message.channel, Message.delivery_status, func.count())
            .filter(Message.user_id.in_(uids), Message.direction == "out", Message.created_at >= since)
            .group_by(Message.channel, Message.delivery_status).all())
    by = defaultdict(lambda: [0, 0])
    for ch, st, n in rows:
        by[ch or "sms"][0] += n
        if st == "failed":
            by[ch or "sms"][1] += n
    return [{"channel": ch, "sent": v[0], "failed": v[1], "rate": _pct(v[1], v[0])}
            for ch, v in sorted(by.items(), key=lambda kv: -kv[1][0])]


def _cost(session, users, sigs, now, days):
    since = now - timedelta(days=days)
    per_user = dict(session.query(TokenUsage.user_id, func.sum(TokenUsage.cost_usd))
                    .filter(TokenUsage.created_at >= since).group_by(TokenUsage.user_id).all())
    total = sum(v or 0 for v in per_user.values())
    system = per_user.get(None) or 0.0
    names = {u.id: u.name for u in users}
    engaged_days = {u.id: len(sigs[u.id].days_since("engaged", since)) if sigs.get(u.id) else 0 for u in users}
    user_days = sum(engaged_days.values())
    live_cost = sum(v or 0 for k, v in per_user.items() if k in names)
    top = []
    for uid, c in sorted(((k, v or 0) for k, v in per_user.items() if k in names), key=lambda kv: -kv[1])[:12]:
        e = engaged_days.get(uid, 0)
        top.append({"id": uid, "name": names[uid], "cost": f"${c:.2f}", "per_day": f"${c / days:.2f}",
                    "engaged_days": e, "per_engaged_day": f"${c / e:.2f}" if e else "—"})
    return {"total": f"${total:.2f}", "system": f"${system:.2f}", "per_day": f"${total / days:.2f}",
            "engaged_user_days": user_days,
            "per_engaged_user_day": f"${live_cost / user_days:.2f}" if user_days else "—",
            "top": top}


def insights(session, *, days: int = 30, now: datetime | None = None) -> dict:
    now = _naive(now) or _now()
    users = _live_users(session)
    uids = [u.id for u in users]
    names = {u.id: u.name for u in users}
    if not uids:
        return {"days": days, "empty": True}
    msgs = _load_messages(session, uids)
    flat = [m for rows in msgs.values() for m in rows]
    sigs, _, _ = _collect(session, users, flat, now)
    firsts = _firsts(session, uids)
    return {
        "days": days, "empty": False, "now": now, "users": len(users),
        "dropoff": _dropoff(users, msgs, sigs, now, days, firsts),
        "speed": _speed(session, now, days, names),
        "pings": _pings(users, msgs, now, days),
        "meals": _meal_quality(session, uids, now, days),
        "features": _features(session, users, sigs, msgs, now, days),
        "delivery": _delivery(session, uids, now, days),
        "cost": _cost(session, users, sigs, now, days),
    }


def _firsts(session, uids):
    """Each person's first logged meal and first done set (the funnel and time-to-value)."""
    from models import SetLog, WorkoutSession
    meal = dict(session.query(Meal.user_id, func.min(Meal.logged_at))
                .filter(Meal.user_id.in_(uids), Meal.deleted_at.is_(None)).group_by(Meal.user_id).all())
    sets = dict(session.query(WorkoutSession.user_id, func.min(func.coalesce(SetLog.done_at, WorkoutSession.date)))
                .join(SetLog, SetLog.session_id == WorkoutSession.id)
                .filter(WorkoutSession.user_id.in_(uids), SetLog.done.is_(True), WorkoutSession.status != "deleted")
                .group_by(WorkoutSession.user_id).all())
    return {"meal": {k: _naive(v) for k, v in meal.items() if v},
            "set": {k: _naive(v) for k, v in sets.items() if v}}
