"""The admin console's front door (2026-12-16 redesign; founder: "optimize it so much more …
make it actually helpful"; the console is opened for checking on people, growth numbers and
fixing things).

  /admin           Home: what needs a human right now (people waiting on a reply, sends that
                   failed, setup stalls, people going quiet, waitlist, unhealthy jobs), the
                   growth numbers, and today's activity.
  /admin/people    Everyone in one fast table (live / active / quiet / in setup / waitlist /
                   archived as filters), with the waitlist's Activate / Remove and the
                   archive's Restore on the row.
  /admin/hours     By hour: when people text, log and answer our pings (their local hour),
                   today hour by hour against a typical day, our reply time by hour.
  /admin/search    JSON for the shell's person search.

The old single-page dashboard lives on at /admin/classic (app.admin) untouched; Retention, Costs,
Messages and Meals were rebuilt in the shell on 2026-12-17 (admin_pages.py).

Every query here is bounded: grouped counts or a time window, never "load every message and
loop in Python" (the classic page's cost on each 60-second reload).
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request
from markupsafe import escape
from sqlalchemy import func, or_

from admin_shell import explain, kpi, page
from models import Meal, Message, TokenUsage, User, Workout, active, get_session

logger = logging.getLogger(__name__)
admin_console_bp = Blueprint("admin_console", __name__)
PT = ZoneInfo("America/Los_Angeles")

WAITING_AFTER_MIN = 3        # their text, no reply from us for this long → "waiting on a reply"
WAITING_LOOKBACK_D = 7       # older than this is "gone quiet", not "waiting"
QUIET_AFTER_D = 3            # setup done, no text from them for this long → "going quiet"
QUIET_UNTIL_D = 14           # past this they're gone, not going (Insights' drop-off owns them)
SETUP_STALL_H = 24           # signed up this long ago and still in setup
FEED_ROWS = 40


# ── small helpers ───────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt):
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _pt(dt, fmt="%b %-d, %-I:%M %p"):
    dt = _naive(dt)
    return dt.replace(tzinfo=timezone.utc).astimezone(PT).strftime(fmt) if dt else "—"


def _pt_day_start(now):
    local = now.replace(tzinfo=timezone.utc).astimezone(PT)
    start = datetime(local.year, local.month, local.day, tzinfo=PT)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def _ago(dt, now):
    dt = _naive(dt)
    if not dt:
        return "never"
    s = max(0, int((now - dt).total_seconds()))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def _first(u):
    """The name as the coach knows it (users.name: usually the first name; full names on the person page)."""
    return (u.name or "").strip() or f"#{u.id}"


def _snip(text, n=110):
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _status(u, last_in, now):
    if u.archived_at:
        return "archived"
    if u.waitlist_status == "pending":
        return "waitlist"
    if (u.onboarding_step or 0) < 3:
        return "setup"
    if last_in and now - last_in <= timedelta(days=QUIET_AFTER_D):
        return "active"
    return "quiet"


STATUS_BADGE = {"active": "green", "quiet": "yellow", "setup": "blue", "waitlist": "gray", "archived": "gray"}


def _live(q):
    return q.filter(User.archived_at.is_(None), User.waitlist_status.is_(None))


def _counts(session):
    """Sidebar counts: waitlist and archived."""
    wl = session.query(func.count(User.id)).filter(User.waitlist_status == "pending", User.archived_at.is_(None)).scalar() or 0
    ar = session.query(func.count(User.id)).filter(User.archived_at.isnot(None)).scalar() or 0
    return {"waitlist": wl, "archived": ar}


# ── data ────────────────────────────────────────────────────────────────────────

def home_data(session, now: datetime | None = None) -> dict:
    now = now or _now()
    day_start = _pt_day_start(now)
    users = _live(session.query(User)).all()
    by_id = {u.id: u for u in users}
    since = now - timedelta(days=35)
    rows = (session.query(Message.id, Message.user_id, Message.direction, Message.created_at, Message.body,
                          Message.message_type, Message.delivery_status, Message.channel)
            .filter(Message.created_at >= since).order_by(Message.created_at.asc()).all())

    last_in, last_out_ok, last_any = {}, {}, {}
    out_since_in = defaultdict(int)
    for r in rows:
        # their tapbacks aren't texts that need an answer; OUR tapback is an answer
        if r.user_id not in by_id or (r.message_type == "reaction" and r.direction == "in"):
            continue
        at = _naive(r.created_at)
        if r.direction == "in":
            last_in[r.user_id] = (at, r.body)
            out_since_in[r.user_id] = 0
        elif r.delivery_status != "failed":
            last_out_ok[r.user_id] = at
            out_since_in[r.user_id] += 1
        last_any[r.user_id] = at

    # waiting on a reply: their newest text is newer than our newest message that landed
    waiting = []
    for uid, (at, body) in last_in.items():
        u = by_id[uid]
        out_at = last_out_ok.get(uid)
        if (out_at is None or out_at < at) and timedelta(minutes=WAITING_AFTER_MIN) <= now - at <= timedelta(days=WAITING_LOOKBACK_D):
            waiting.append({"id": uid, "name": _first(u), "text": _snip(body), "at": at, "ago": _ago(at, now),
                            "active": bool(u.active)})
    waiting.sort(key=lambda w: w["at"])

    # sends that failed in the last 24 h, per person
    failed = defaultdict(list)
    for r in rows:
        if r.direction == "out" and r.delivery_status == "failed" and _naive(r.created_at) >= now - timedelta(hours=24):
            failed[r.user_id].append(r)
    failed_list = []
    for uid, rs in failed.items():
        u = by_id.get(uid) or session.get(User, uid)
        failed_list.append({"id": uid, "name": _first(u) if u else f"#{uid}", "n": len(rs),
                            "text": _snip(rs[-1].body), "channel": rs[-1].channel or "—", "ago": _ago(rs[-1].created_at, now)})
    failed_list.sort(key=lambda f: -f["n"])

    # setup stalls: signed up a day+ ago, still in setup
    stalls = []
    for u in users:
        created = _naive(u.activated_at) or _naive(u.created_at)
        if (u.onboarding_step or 0) < 3 and created and now - created >= timedelta(hours=SETUP_STALL_H) and now - created <= timedelta(days=30):
            li = last_in.get(u.id)
            stalls.append({"id": u.id, "name": _first(u), "step": u.onboarding_step or 0, "since": _ago(created, now),
                           "last": _ago(li[0], now) if li else "never texted", "created": created})
    stalls.sort(key=lambda s: s["created"], reverse=True)

    # going quiet: set up, texted within the window before, nothing for QUIET_AFTER_D days
    quiet = []
    waiting_ids = {w["id"] for w in waiting}
    for u in users:
        li = last_in.get(u.id)
        if u.id not in waiting_ids and (u.onboarding_step or 0) >= 3 and li and timedelta(days=QUIET_AFTER_D) <= now - li[0] <= timedelta(days=QUIET_UNTIL_D):
            quiet.append({"id": u.id, "name": _first(u), "days": (now - li[0]).days, "sent": out_since_in.get(u.id, 0),
                          "text": _snip(li[1], 80)})
    quiet.sort(key=lambda q: q["days"])

    waitlist = (session.query(User).filter(User.waitlist_status == "pending", User.archived_at.is_(None))
                .order_by(User.created_at.desc()).all())

    jobs = []
    try:
        from admin_system import _job_health
        jobs = [j for j in _job_health(session, now) if j.get("health_color") in ("red", "yellow")]
    except Exception as e:  # noqa: BLE001 - a broken health probe must not take the home page down
        logger.warning("ADMIN_HOME_JOBS_FAILED err=%s", e)

    # growth numbers
    eng = None
    try:
        from admin_engagement import engagement

        class _M:  # engagement() reads these attributes off message rows
            __slots__ = ("user_id", "direction", "created_at", "message_type", "delivery_status")

            def __init__(self, r):
                self.user_id, self.direction, self.created_at = r.user_id, r.direction, r.created_at
                self.message_type, self.delivery_status = r.message_type, r.delivery_status
        eng = engagement(session, users, [_M(r) for r in rows], now=now)
    except Exception as e:  # noqa: BLE001
        logger.warning("ADMIN_HOME_ENGAGEMENT_FAILED err=%s", e)
    windows = {w["days"]: w for w in (eng or {}).get("windows", [])}

    texted_today = sorted({r.user_id for r in rows if r.direction == "in" and r.user_id in by_id
                           and r.message_type != "reaction" and _naive(r.created_at) >= day_start})
    signups_7d = session.query(func.count(User.id)).filter(User.created_at >= now - timedelta(days=7), User.archived_at.is_(None)).scalar() or 0
    signups_prev = session.query(func.count(User.id)).filter(User.created_at >= now - timedelta(days=14),
                                                             User.created_at < now - timedelta(days=7), User.archived_at.is_(None)).scalar() or 0
    meals_today = session.query(func.count(Meal.id)).filter(Meal.deleted_at.is_(None), Meal.logged_at >= day_start).scalar() or 0
    meals_7d = session.query(func.count(Meal.id)).filter(Meal.deleted_at.is_(None), Meal.logged_at >= now - timedelta(days=7)).scalar() or 0
    workouts_7d = active(session, Workout).filter(Workout.date >= now - timedelta(days=7)).count()
    states = defaultdict(int)
    for u in users:
        li = last_in.get(u.id)
        states[_status(u, li[0] if li else None, now)] += 1
    workouts_today = active(session, Workout).filter(Workout.date >= day_start).count()
    cost_today = session.query(func.coalesce(func.sum(TokenUsage.cost_usd), 0.0)).filter(TokenUsage.created_at >= day_start).scalar() or 0.0
    cost_7d = session.query(func.coalesce(func.sum(TokenUsage.cost_usd), 0.0)).filter(TokenUsage.created_at >= now - timedelta(days=7)).scalar() or 0.0
    live_count = len(users)
    setup_done = sum(1 for u in users if (u.onboarding_step or 0) >= 3)

    numbers = {
        "engaged_today": (eng or {}).get("today", {}).get("engaged", 0),
        "texted_today": len(texted_today),
        "engaged_7d": windows.get(7, {}), "engaged_30d": windows.get(30, {}),
        "signups_7d": signups_7d, "signups_prev": signups_prev,
        "live": live_count, "setup_done": setup_done,
        "meals_today": meals_today, "workouts_today": workouts_today, "meals_7d": meals_7d, "workouts_7d": workouts_7d,
        "active": states["active"], "quiet": states["quiet"], "setup": states["setup"],
        "cost_today": cost_today, "cost_7d": cost_7d,
        "daily": [d for d in (eng or {}).get("daily", [])][-14:],
    }

    # today's feed (newest first), the people behind it
    feed = []
    for r in reversed(rows):
        if _naive(r.created_at) < day_start or len(feed) >= FEED_ROWS:
            break
        u = by_id.get(r.user_id)
        feed.append({"id": r.user_id, "name": _first(u) if u else f"#{r.user_id}", "dir": r.direction,
                     "text": _snip(r.body, 160), "type": r.message_type or "", "failed": r.delivery_status == "failed",
                     "time": _pt(r.created_at, "%-I:%M %p").lower()})
    today_people = [{"id": uid, "name": _first(by_id[uid])} for uid in texted_today]

    return {"waiting": waiting, "failed": failed_list, "stalls": stalls, "quiet": quiet, "waitlist": waitlist,
            "jobs": jobs, "numbers": numbers, "feed": feed, "today_people": today_people}


def _answered(user_id):
    """The mark on the people list for someone whose replies an OpenAI model writes (openai_bridge.py); None for
    everyone else."""
    import openai_bridge
    return openai_bridge.answers(user_id) if openai_bridge.listed(user_id) else None


def people_data(session, now: datetime | None = None) -> list[dict]:
    now = now or _now()
    users = session.query(User).all()
    agg = defaultdict(lambda: {"in": 0, "out": 0, "last_in": None, "last_out": None, "in7": 0, "fails7": 0})
    for uid, d, n, last in (session.query(Message.user_id, Message.direction, func.count(Message.id), func.max(Message.created_at))
                            .group_by(Message.user_id, Message.direction).all()):
        a = agg[uid]
        a[d] = n
        a["last_" + d] = _naive(last)
    for uid, n in (session.query(Message.user_id, func.count(Message.id))
                   .filter(Message.direction == "in", Message.created_at >= now - timedelta(days=7))
                   .group_by(Message.user_id).all()):
        agg[uid]["in7"] = n
    for uid, n in (session.query(Message.user_id, func.count(Message.id))
                   .filter(Message.direction == "out", Message.delivery_status == "failed", Message.created_at >= now - timedelta(days=7))
                   .group_by(Message.user_id).all()):
        agg[uid]["fails7"] = n
    meals7 = dict(session.query(Meal.user_id, func.count(Meal.id))
                  .filter(Meal.deleted_at.is_(None), Meal.logged_at >= now - timedelta(days=7)).group_by(Meal.user_id).all())
    wk7 = dict(active(session, Workout).with_entities(Workout.user_id, func.count(Workout.id))
               .filter(Workout.date >= now - timedelta(days=7)).group_by(Workout.user_id).all())
    spend = dict(session.query(TokenUsage.user_id, func.sum(TokenUsage.cost_usd))
                 .filter(TokenUsage.created_at >= now - timedelta(days=30), TokenUsage.user_id.isnot(None))
                 .group_by(TokenUsage.user_id).all())
    out = []
    for u in users:
        a = agg[u.id]
        st = _status(u, a["last_in"], now)
        phone = u.archived_phone if u.archived_at else u.phone
        out.append({
            "id": u.id, "name": u.name or f"#{u.id}",
            "full_name": u.full_name if (u.full_name and u.full_name != u.name) else "",
            "last4": (phone or "")[-4:] or "—", "status": st, "badge": STATUS_BADGE[st],
            "label": f"setup {u.onboarding_step or 0}/3" if st == "setup" else st,
            "step": u.onboarding_step or 0,
            "signed_up": _pt(u.created_at, "%b %-d"), "signed_ts": int(_naive(u.created_at).timestamp()) if u.created_at else 0,
            "last_in": _ago(a["last_in"], now), "last_in_ts": int(a["last_in"].timestamp()) if a["last_in"] else 0,
            "last_out": _ago(a["last_out"], now),
            "texts": a["in"], "sent": a["out"], "in7": a["in7"], "fails7": a["fails7"],
            "meals7": meals7.get(u.id, 0), "workouts7": wk7.get(u.id, 0),
            "spend30": round(float(spend.get(u.id) or 0), 2),
            "answered": _answered(u.id),
            "email": u.email or "", "source": u.signup_source or "",
        })
    return out


# ── pages ───────────────────────────────────────────────────────────────────────

def _pill_link(p, extra=""):
    return f'<a class="chip" href="/admin/user/{p["id"]}{extra}">{escape(p["name"])}</a>'


def _render_home(d, now):
    n = d["numbers"]
    e7, e30 = n["engaged_7d"], n["engaged_30d"]

    def stat(label, val, sub="", cls=""):
        return (f'<div class="stat-card"><div class="stat-label">{escape(label)}</div>'
                f'<div class="stat-val {cls}">{escape(val)}</div>' + (f'<div class="stat-sub">{sub}</div>' if sub else "") + "</div>")

    delta = n["signups_7d"] - n["signups_prev"]
    spark = ""
    if n["daily"]:
        vals = [int(x.get("engaged", 0)) for x in n["daily"]]
        mx = max(vals) or 1
        w = 14 * 9
        bars = "".join(f'<rect x="{i * 9}" y="{28 - max(2, v / mx * 28):.1f}" width="6" height="{max(2, v / mx * 28):.1f}" rx="1.5"/>' for i, v in enumerate(vals))
        spark = f'<svg class="spark" viewBox="0 0 {w} 28" width="{w}" height="28" aria-label="engaged people per day, last 14 days">{bars}</svg>'

    e7r = e7.get("engaged_rate", "—")
    pings = n.get("pings") or {}
    p_rate = (f'{round(pings["answered"] / pings["sent"] * 100)}' if pings.get("sent") else "—")
    stuck = len(d["stalls"])
    numbers = ('<div class="kpis">'
        + kpi("Live people", n["live"], tone="accent",
              sub=f'{n["active"]} active · {n["quiet"]} quiet · {n["setup"]} in setup',
              why="everyone with a working account; every rate on this page is out of them",
              link=("see everyone", "/admin/people"))
        + kpi("Engaged, last 7 days", e7r.rstrip("%") if e7r != "—" else "—", unit="%" if e7r != "—" else "", tone="green",
              sub=f'{e7.get("engaged", 0)} of {e7.get("eligible", 0)} people logged something or texted us unprompted',
              why="the number to grow: real use, not just answering our texts",
              link=("retention", "/admin/retention"))
        + kpi("Engaged today", n["engaged_today"], tone="green",
              sub=f'{n["texted_today"]} texted today (Pacific day)' + spark,
              why="today's pulse; the bars are the last 14 days")
        + kpi("Sign-ups, last 7 days", n["signups_7d"], tone="accent",
              sub=f'{"+" if delta >= 0 else ""}{delta} vs the week before',
              why="new people coming in; compare with how many finish setup")
        + kpi("Stuck in setup", stuck, tone="yellow" if stuck else "plain",
              sub="signed up a day or more ago and never finished setup",
              why="they wanted a coach and never got coached; the easiest people to win back")
        + kpi("Pings answered within an hour", p_rate, unit="%" if p_rate != "—" else "", tone="accent",
              sub=f'{pings.get("answered", 0)} of {pings.get("sent", 0)} texts we started, last 30 days',
              why="whether the texts we start land; low means bad timing or too many",
              link=("by hour", "/admin/hours"))
        + kpi("Meals logged today", n["meals_today"], tone="green",
              sub=f'{n["meals_7d"]} in 7 days · {n["workouts_today"]} workouts today, {n["workouts_7d"]} in 7 days',
              why="logging is the habit that keeps people coming back",
              link=("meals", "/admin/meals"))
        + kpi("API cost today", f'${n["cost_today"]:.2f}', tone="plain",
              sub=f'${n["cost_7d"]:.2f} in 7 days',
              why="what the coach costs to run; watch it next to engaged people",
              link=("costs", "/admin/costs"))
        + "</div>")

    # needs attention
    blocks = []
    if d["waiting"]:
        rows = "".join(
            f'<tr class="clickable" onclick="location.href=\'/admin/user/{w["id"]}#conversation\'"><td><a href="/admin/user/{w["id"]}#conversation"><b>{escape(w["name"])}</b></a>'
            + ("" if w["active"] else ' <span class="badge badge-gray">paused</span>')
            + f'</td><td class="prewrap">{escape(w["text"])}</td><td class="num nowrap">{escape(w["ago"])}</td></tr>'
            for w in d["waiting"])
        blocks.append(("Waiting on a reply", f'their last text has had no answer for {WAITING_AFTER_MIN}+ minutes; usually a stuck turn or a failed send, so answer from their page',
                       f'<div class="table-wrap"><table><tr><th>Who</th><th>Their last text</th><th>Waiting</th></tr>{rows}</table></div>', "red"))
    if d["failed"]:
        rows = "".join(
            f'<tr class="clickable" onclick="location.href=\'/admin/user/{f["id"]}#conversation\'"><td><a href="/admin/user/{f["id"]}#conversation"><b>{escape(f["name"])}</b></a></td>'
            f'<td class="num">{f["n"]}</td><td class="prewrap">{escape(f["text"])}</td><td>{escape(f["channel"])}</td><td class="num nowrap">{escape(f["ago"])}</td></tr>'
            for f in d["failed"])
        blocks.append(("Sends that failed", "last 24 hours; these never reached the person, so check the channel on their page",
                       f'<div class="table-wrap"><table><tr><th>Who</th><th>Failed</th><th>Latest</th><th>Channel</th><th>When</th></tr>{rows}</table></div>', "red"))
    if d["jobs"]:
        rows = "".join(
            f'<tr><td><b>{escape(j["name"])}</b></td><td><span class="badge badge-{escape(j["health_color"])}">{escape(j["health"].lower())}</span></td>'
            f'<td>{escape(j["last"])} <span class="muted">{escape(j["ago"])}</span></td><td class="muted">{escape(j["notes"])}</td></tr>'
            for j in d["jobs"])
        blocks.append(("Background jobs", 'a job that stopped running means texts, syncs or memory stop too · <a href="/admin/system">open system →</a>',
                       f'<div class="table-wrap"><table><tr><th>Job</th><th>Health</th><th>Last ran</th><th>Notes</th></tr>{rows}</table></div>', "yellow"))
    if d["stalls"]:
        rows = "".join(
            f'<tr class="clickable" onclick="location.href=\'/admin/user/{s["id"]}#conversation\'"><td><a href="/admin/user/{s["id"]}#conversation"><b>{escape(s["name"])}</b></a></td>'
            f'<td>step {s["step"]} of 3</td><td class="nowrap">signed up {escape(s["since"])}</td><td class="nowrap">last text {escape(s["last"])}</td></tr>'
            for s in d["stalls"][:10])
        blocks.append(("Stuck in setup", f'{len(d["stalls"])} signed up a day or more ago and never finished; a nudge here is the cheapest win',
                       f'<div class="table-wrap"><table><tr><th>Who</th><th>Setup</th><th>Signed up</th><th>Last heard</th></tr>{rows}</table></div>', "yellow"))
    if d["quiet"]:
        rows = "".join(
            f'<tr class="clickable" onclick="location.href=\'/admin/user/{q["id"]}#conversation\'"><td><a href="/admin/user/{q["id"]}#conversation"><b>{escape(q["name"])}</b></a></td>'
            f'<td class="num">{q["days"]} days</td><td class="num">{q["sent"]}</td><td class="prewrap muted">{escape(q["text"])}</td></tr>'
            for q in d["quiet"][:10])
        blocks.append(("Going quiet", f'{len(d["quiet"])} set up but silent for {QUIET_AFTER_D}+ days; catch them before they\'re gone · <a href="/admin/insights">drop-off in insights →</a>',
                       f'<div class="table-wrap"><table><tr><th>Who</th><th>Quiet for</th><th>We sent since</th><th>Their last text</th></tr>{rows}</table></div>', "yellow"))
    if d["waitlist"]:
        names = ", ".join(escape(_first(u)) for u in d["waitlist"][:6]) + ("…" if len(d["waitlist"]) > 6 else "")
        blocks.append(("Waitlist", f'{len(d["waitlist"])} waiting to be activated',
                       f'<div class="info-card">{names} · <a href="/admin/people?status=waitlist">review and activate →</a></div>', "gray"))

    if blocks:
        attention = "".join(
            f'<div class="section att att-{tone}"><div class="section-title">{escape(t)}<span class="hint">{hint}</span></div>{body}</div>'
            for t, hint, body, tone in blocks)
    else:
        attention = '<div class="section"><div class="info-card allclear">Nothing needs you right now. No one is waiting on a reply, nothing failed to send, and every job looks healthy.</div></div>'

    feed_rows = "".join(
        f'<div class="fd {f["dir"]}{" failed" if f["failed"] else ""}"><span class="t">{escape(f["time"])}</span>'
        f'<a class="who" href="/admin/user/{f["id"]}#conversation">{escape(f["name"])}</a>'
        f'<span class="dir">{"→ them" if f["dir"] == "out" else "← them"}</span>'
        f'<span class="body">{escape(f["text"])}</span>'
        + (f'<span class="badge badge-red">failed</span>' if f["failed"] else (f'<span class="badge badge-gray">{escape(f["type"])}</span>' if f["dir"] == "out" and f["type"] and f["type"] not in ("freeform", "reply") else ""))
        + "</div>" for f in d["feed"])
    people = " ".join(_pill_link(p, "#conversation") for p in d["today_people"]) or '<span class="muted">no one yet today</span>'
    today = (f'<div class="section">{d["hourly"]}</div>'
             f'<div class="section"><div class="section-title">Texted today<span class="hint">{len(d["today_people"])}</span></div><div class="chips">{people}</div></div>'
             f'<div class="section"><div class="section-title">Today\'s messages<span class="hint">newest first · <a href="/admin/messages">all messages →</a></span></div>'
             + (f'<div class="table-wrap feed">{feed_rows}</div>' if feed_rows else '<div class="empty">No messages yet today.</div>') + "</div>")

    return (numbers
            + '<div class="section"><div class="section-title">Needs attention<span class="hint">things a person should look at, most urgent first</span></div></div>'
            + f'{attention}{today}')


HOME_CSS = """
.att .section-title{font-size:14px}
.att-red .section-title::before{content:'';width:8px;height:8px;border-radius:50%;background:var(--red);align-self:center}
.att-yellow .section-title::before{content:'';width:8px;height:8px;border-radius:50%;background:var(--yellow);align-self:center}
.att-gray .section-title::before{content:'';width:8px;height:8px;border-radius:50%;background:var(--text3);align-self:center}
.allclear{color:var(--green);background:var(--green-soft);border-color:transparent}
.nowrap{white-space:nowrap}
.spark{display:block;margin-top:8px;fill:var(--accent);opacity:.85}
.feed{padding:4px 0}
.fd{display:grid;grid-template-columns:64px 110px 56px 1fr auto;gap:12px;align-items:baseline;padding:8px 16px;border-bottom:1px solid var(--border);font-size:13.5px}
.fd:last-child{border-bottom:0}
.fd .t{color:var(--text3);font-variant-numeric:tabular-nums}
.fd .who{font-weight:600;color:var(--text)}
.fd .dir{color:var(--text3);font-size:12px}
.fd.out .body{color:var(--text2)}
.fd.in .body{color:var(--text)}
.fd.failed .body{color:var(--red);text-decoration:line-through;text-decoration-color:color-mix(in srgb,var(--red) 50%,transparent)}
@media(max-width:900px){.fd{grid-template-columns:52px 1fr;}.fd .dir{display:none}.fd .body{grid-column:1/-1}}
"""


@admin_console_bp.route("/admin")
def home():
    session = get_session()
    try:
        now = _now()
        d = home_data(session, now)
        try:
            hd = hours_data(session, days=30, now=now)
            d["numbers"]["pings"] = {"sent": hd["total_pings"], "answered": hd["total_answered"]}
        except Exception as e:  # noqa: BLE001
            logger.warning("ADMIN_HOME_PINGS_FAILED err=%s", e)
        d["hourly"] = _today_chart(today_by_hour(session, now)) + '<p class="muted" style="font-size:12.5px;margin-top:8px"><a href="/admin/hours">every hour pattern →</a></p>'
        body = _render_home(d, now)
        return page("Home", "home", body, subtitle=f'{_pt(now, "%A, %B %-d")} · what needs you, then the numbers',
                    stamp=f'updated {_pt(now, "%-I:%M %p").lower()} · refreshes every minute', counts=_counts(session), extra_css=HOME_CSS + HOURS_CSS, refresh=60)
    finally:
        session.close()


PEOPLE_FILTERS = (("live", "Everyone live"), ("active", "Active"), ("quiet", "Quiet"), ("setup", "In setup"),
                  ("waitlist", "Waitlist"), ("archived", "Archived"))

PEOPLE_CSS = """
.tools{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:16px}
.tools input{height:34px;border:1px solid var(--border);background:var(--card);border-radius:8px;padding:0 12px;min-width:260px}
.tools input:focus{outline:none;border-color:var(--accent)}
th.s{cursor:pointer;user-select:none}th.s:hover{color:var(--text)}
th.s.asc::after{content:' ↑'}th.s.desc::after{content:' ↓'}
td.name a{font-weight:600;color:var(--text)}
td.name .fn{display:block;font-size:12px;color:var(--text3)}
td.r,th.r{text-align:right}
.zero{color:var(--text3)}
.acts{display:flex;gap:6px;justify-content:flex-end}
"""


@admin_console_bp.route("/admin/people")
def people():
    status = request.args.get("status", "live")
    if status not in dict(PEOPLE_FILTERS):
        status = "live"
    session = get_session()
    try:
        now = _now()
        rows = people_data(session, now)
        live_states = ("active", "quiet", "setup")
        count = {k: sum(1 for r in rows if (r["status"] in live_states if k == "live" else r["status"] == k)) for k, _ in PEOPLE_FILTERS}
        shown = [r for r in rows if (r["status"] in live_states if status == "live" else r["status"] == status)]
        shown.sort(key=lambda r: (r["last_in_ts"], r["signed_ts"]), reverse=True)
        chips = "".join(f'<a class="chip{" on" if k == status else ""}" href="/admin/people?status={k}">{escape(lbl)} <span class="ct">{count[k]}</span></a>'
                        for k, lbl in PEOPLE_FILTERS)

        def z(v, fmt="{}"):
            return f'<span class="zero">0</span>' if not v else escape(fmt.format(v))

        def acts(r):
            if r["status"] == "waitlist":
                return (f'<div class="acts"><button class="btn btn-mini primary" onclick="act(event,{r["id"]},\'activate-waitlist\',\'Activate {escape(r["name"])}? They get their first text now.\')">Activate</button>'
                        f'<button class="btn btn-mini warn" onclick="act(event,{r["id"]},\'remove-waitlist\',\'Remove {escape(r["name"])} from the waitlist for good?\')">Remove</button></div>')
            if r["status"] == "archived":
                return f'<div class="acts"><button class="btn btn-mini" onclick="act(event,{r["id"]},\'restore\',\'Restore {escape(r["name"])}? Their number goes back on this account.\')">Restore</button></div>'
            return ""

        body_rows = "".join(
            f'<tr class="clickable" data-q="{escape((r["name"] + " " + r["full_name"] + " " + r["last4"] + " " + r["email"] + " #" + str(r["id"])).lower())}" '
            f'data-last="{r["last_in_ts"]}" data-signed="{r["signed_ts"]}" data-texts="{r["in7"]}" data-meals="{r["meals7"]}" data-workouts="{r["workouts7"]}" data-spend="{r["spend30"]}" '
            f'onclick="if(!event.target.closest(\'button,a\'))location.href=\'/admin/user/{r["id"]}\'">'
            f'<td class="name"><a href="/admin/user/{r["id"]}">{escape(r["name"])}</a>' + (f'<span class="fn">{escape(r["full_name"])}</span>' if r["full_name"] else "") + "</td>"
            f'<td><span class="badge badge-{r["badge"]}">{escape(r["label"])}</span>'
            + (f' <span class="badge badge-red" title="failed sends, last 7 days">{r["fails7"]} failed</span>' if r["fails7"] else "")
            + (f' <span class="badge badge-{r["answered"]["tone"]}" title="{escape(r["answered"]["line"])}">{escape(r["answered"]["badge"])}</span>' if r.get("answered") else "") + "</td>"
            f'<td class="mono">···{escape(r["last4"])}</td>'
            f'<td class="nowrap">{escape(r["last_in"])}</td>'
            f'<td class="r">{z(r["in7"])}</td><td class="r">{z(r["meals7"])}</td><td class="r">{z(r["workouts7"])}</td>'
            f'<td class="r">{z(r["spend30"], "${:.2f}")}</td>'
            f'<td class="nowrap">{escape(r["signed_up"])}</td><td>{acts(r)}</td></tr>'
            for r in shown)
        table = ('<div class="table-wrap"><table id="ppl"><thead><tr>'
                 '<th>Name</th><th>Status</th><th>Number</th>'
                 '<th class="s desc" data-k="last">Last texted</th><th class="s r" data-k="texts">Texts 7d</th>'
                 '<th class="s r" data-k="meals">Meals 7d</th><th class="s r" data-k="workouts">Workouts 7d</th>'
                 '<th class="s r" data-k="spend">API 30d</th><th class="s" data-k="signed">Signed up</th><th></th>'
                 f'</tr></thead><tbody>{body_rows}</tbody></table></div>'
                 if shown else '<div class="table-wrap"><div class="empty">No one here.</div></div>')
        js = """<script>
(function(){
  var q=document.getElementById('pq'), tb=document.querySelector('#ppl tbody');
  if(q&&tb) q.addEventListener('input',function(){var v=q.value.trim().toLowerCase();
    tb.querySelectorAll('tr').forEach(function(r){r.style.display=!v||r.dataset.q.indexOf(v)>-1?'':'none';});});
  document.querySelectorAll('#ppl th.s').forEach(function(th){th.addEventListener('click',function(){
    var k=th.dataset.k, desc=!th.classList.contains('desc');
    document.querySelectorAll('#ppl th.s').forEach(function(x){x.classList.remove('asc','desc');});
    th.classList.add(desc?'desc':'asc');
    var rows=[].slice.call(tb.querySelectorAll('tr'));
    rows.sort(function(a,b){var x=parseFloat(a.dataset[k])||0,y=parseFloat(b.dataset[k])||0;return desc?y-x:x-y;});
    rows.forEach(function(r){tb.appendChild(r);});
  });});
})();
async function act(e,id,what,msg){
  e.stopPropagation(); if(!confirm(msg)) return;
  var b=e.target; b.disabled=true;
  var r=await fetch('/admin/user/'+id+'/'+what,{method:'POST'}); var d=await r.json().catch(function(){return {};});
  if(r.ok) location.reload(); else {alert(d.message||'That didn\\'t work.'); b.disabled=false;}
}
</script>"""
        body = (f'<div class="tools"><div class="chips">{chips}</div>'
                f'<input id="pq" type="search" placeholder="Filter this list" autocomplete="off" aria-label="Filter this list"></div>'
                f'{table}{js}')
        sub = {"waitlist": "signed up while sign-ups were paused; activate sends their first text",
               "archived": "kept rows, released numbers; restore puts the number back"}.get(status, "newest activity first · click a column to sort")
        if status not in ("waitlist", "archived"):
            body = explain(f"Active = texted us in the last {QUIET_AFTER_D} days. Quiet = finished setup but silent longer than that. "
                           "Setup = still answering the setup questions (step of 3). Texts, meals and workouts are the last 7 days; "
                           "API is what the coach cost to run for them over 30 days.") + body
        return page("People", "waitlist" if status == "waitlist" else "archived" if status == "archived" else "people",
                    body, subtitle=sub, counts=_counts(session), extra_css=PEOPLE_CSS)
    finally:
        session.close()


@admin_console_bp.route("/admin/search")
def search():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"results": []})
    session = get_session()
    try:
        digits = "".join(ch for ch in q if ch.isdigit())
        like = f"%{q.lower()}%"
        conds = [func.lower(User.name).like(like), func.lower(User.full_name).like(like), func.lower(User.email).like(like)]
        if digits:
            conds += [User.phone.like(f"%{digits}%"), User.archived_phone.like(f"%{digits}%")]
            if digits == q.lstrip("#"):
                conds.append(User.id == int(digits))
        us = session.query(User).filter(or_(*conds)).order_by(User.archived_at.isnot(None), User.created_at.desc()).limit(8).all()
        now = _now()
        out = []
        for u in us:
            st = _status(u, None, now) if (u.archived_at or u.waitlist_status == "pending" or (u.onboarding_step or 0) < 3) else "live"
            phone = u.archived_phone if u.archived_at else u.phone
            out.append({"id": u.id, "name": u.name or f"#{u.id}",
                        "full_name": u.full_name if (u.full_name and u.full_name != u.name) else "",
                        "last4": (phone or "")[-4:], "status": st, "url": f"/admin/user/{u.id}"})
        return jsonify({"results": out})
    finally:
        session.close()


# ── by hour (2026-12-16, founder: "can we also have a by hours metrics") ────────────────────
# When things happen in a day. Patterns use each person's OWN local hour (a 7 am texter in New
# York is a 7 am texter); "today" uses the console's Pacific clock, same as the rest of Home.
# Pings = outbounds that weren't a reply (admin_insights._proactive: no text from them in the
# UNPROMPTED_GAP_MIN before), failed sends never count; answered = a text back within an hour.

HOURS = list(range(24))
HOUR_TICKS = {0: "12a", 3: "3a", 6: "6a", 9: "9a", 12: "12p", 15: "3p", 18: "6p", 21: "9p"}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
PING_MIN_FOR_BEST = 8      # an hour needs this many pings before it can be "the best hour"


def _hlabel(h):
    return f"{h % 12 or 12}{'a' if h < 12 else 'p'}"


def _zone(u, cache={}):
    tz = (getattr(u, "user_timezone", None) or "America/Los_Angeles") if u else "America/Los_Angeles"
    if tz not in cache:
        try:
            cache[tz] = ZoneInfo(tz)
        except Exception:  # noqa: BLE001
            cache[tz] = PT
    return cache[tz]


def _local(dt, zone):
    return _naive(dt).replace(tzinfo=timezone.utc).astimezone(zone)


def _median(vals):
    v = sorted(vals)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def today_by_hour(session, now, window_days=14):
    """Pacific hours today: their texts, our texts, people who texted; plus the typical count of
    their texts in that hour over the last `window_days` days (same Pacific hour)."""
    day_start = _pt_day_start(now)
    since = day_start - timedelta(days=window_days)
    live = {u.id for u in _live(session.query(User.id)).all()}
    rows = (session.query(Message.user_id, Message.direction, Message.created_at, Message.message_type)
            .filter(Message.created_at >= since).all())
    theirs, ours, ppl = [0] * 24, [0] * 24, [set() for _ in HOURS]
    past = [0] * 24
    for uid, d, at, mt in rows:
        if uid not in live or mt == "reaction":
            continue
        at = _naive(at)
        h = at.replace(tzinfo=timezone.utc).astimezone(PT).hour
        if at >= day_start:
            if d == "in":
                theirs[h] += 1
                ppl[h].add(uid)
            else:
                ours[h] += 1
        elif d == "in":
            past[h] += 1
    typical = [round(p / window_days, 1) for p in past]
    now_h = now.replace(tzinfo=timezone.utc).astimezone(PT).hour
    return {"theirs": theirs, "ours": ours, "people": [len(s) for s in ppl], "typical": typical, "now_h": now_h,
            "window": window_days}


def hours_data(session, *, days=30, now=None):
    now = now or _now()
    since = now - timedelta(days=days)
    users = {u.id: u for u in _live(session.query(User)).all()}
    rows = (session.query(Message.user_id, Message.direction, Message.created_at, Message.message_type, Message.delivery_status)
            .filter(Message.created_at >= since - timedelta(hours=2)).order_by(Message.user_id, Message.created_at).all())

    texts, people = [0] * 24, [set() for _ in HOURS]
    grid = [[0] * 24 for _ in range(7)]
    per_user = defaultdict(list)
    for r in rows:
        if r.user_id not in users or r.message_type == "reaction":
            continue
        per_user[r.user_id].append(r)
        if r.direction == "in" and _naive(r.created_at) >= since:
            loc = _local(r.created_at, _zone(users[r.user_id]))
            texts[loc.hour] += 1
            people[loc.hour].add(r.user_id)
            grid[loc.weekday()][loc.hour] += 1

    # pings by the hour they went out (their local hour), answered within an hour
    from admin_engagement import UNPROMPTED_GAP_MIN
    gap, hour = timedelta(minutes=UNPROMPTED_GAP_MIN), timedelta(hours=1)
    sent, answered = [0] * 24, [0] * 24
    for uid, rs in per_user.items():
        zone = _zone(users[uid])
        ins = [_naive(r.created_at) for r in rs if r.direction == "in"]
        last_in = None
        for r in rs:
            at = _naive(r.created_at)
            if r.direction == "in":
                last_in = at
                continue
            if r.delivery_status == "failed" or at < since or (last_in is not None and at - last_in <= gap):
                continue
            h = _local(at, zone).hour
            sent[h] += 1
            if any(at < t <= at + hour for t in ins):
                answered[h] += 1

    meals, workouts = [0] * 24, [0] * 24
    for uid, at in (session.query(Meal.user_id, Meal.logged_at).filter(Meal.deleted_at.is_(None), Meal.logged_at >= since).all()):
        if uid in users and at:
            meals[_local(at, _zone(users[uid])).hour] += 1
    for uid, at in active(session, Workout).with_entities(Workout.user_id, Workout.date).filter(Workout.date >= since).all():
        if uid in users and at:
            workouts[_local(at, _zone(users[uid])).hour] += 1

    reply = [[] for _ in HOURS]
    try:
        from models import TurnLatency
        for uid, at, total in (session.query(TurnLatency.user_id, TurnLatency.created_at, TurnLatency.total_s)
                               .filter(TurnLatency.created_at >= since, TurnLatency.total_s.isnot(None)).all()):
            reply[_local(at, _zone(users.get(uid))).hour].append(total)
    except Exception as e:  # noqa: BLE001
        logger.warning("ADMIN_HOURS_LATENCY_FAILED err=%s", e)
    reply_med = [_median(v) for v in reply]

    busiest = max(HOURS, key=lambda h: texts[h]) if any(texts) else None
    rated = [h for h in HOURS if sent[h] >= PING_MIN_FOR_BEST]
    best_ping = max(rated, key=lambda h: answered[h] / sent[h]) if rated else None
    return {"days": days, "texts": texts, "people": [len(p) for p in people], "grid": grid,
            "sent": sent, "answered": answered, "meals": meals, "workouts": workouts,
            "reply_med": reply_med, "reply_n": [len(v) for v in reply],
            "busiest": busiest, "best_ping": best_ping,
            "total_texts": sum(texts), "total_pings": sum(sent), "total_answered": sum(answered)}


def _bars(values, *, h=120, w=720, fmt=lambda v: str(v), title=lambda i, v: "", mark=None, second=None, ticks=True, cls=""):
    """One series per hour as an SVG column chart (+ an optional faint `second` series as
    ticks, e.g. 'typical'). `mark` = the hour to outline (now / the best)."""
    vals = [v or 0 for v in values]
    mx = max(vals + [x or 0 for x in (second or [])]) or 1
    slot = w / 24
    bw = slot * .62
    top, base = 8, h - 2
    out = []
    for i, v in enumerate(vals):
        bh = (v / mx) * (base - top)
        x = i * slot + (slot - bw) / 2
        y = base - max(bh, 1.5 if v else 0)
        c = "bar" + (" mark" if mark == i else "") + ("" if v else " zero")
        out.append(f'<rect class="{c}" x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{max(bh, 1.5 if v else 1):.1f}" rx="2">'
                   f'<title>{escape(title(i, values[i]))}</title></rect>')
        if second is not None and second[i]:
            ty = base - (second[i] / mx) * (base - top)
            out.append(f'<line class="typ" x1="{i * slot + 2:.1f}" x2="{(i + 1) * slot - 2:.1f}" y1="{ty:.1f}" y2="{ty:.1f}"/>')
    # the hour labels are HTML under the chart: SVG text would stretch with preserveAspectRatio="none"
    labels = ('<div class="hx">' + "".join(f'<span>{HOUR_TICKS.get(i, "")}</span>' for i in HOURS) + "</div>") if ticks else ""
    return (f'<svg class="hbars {cls}" viewBox="0 0 {w} {h}" preserveAspectRatio="none" style="height:{h}px" role="img">'
            f'{"".join(out)}</svg>{labels}')


HOURS_CSS = """
.hbars{display:block;width:100%;overflow:visible}
.hx{display:grid;grid-template-columns:repeat(24,1fr);font-size:11px;color:var(--text3);margin:4px 0 6px;font-variant-numeric:tabular-nums}
.hx span{text-align:center;white-space:nowrap;overflow:visible}
.hbars .bar{fill:var(--accent)}
.hbars .bar.zero{fill:var(--border)}
.hbars .bar.mark{fill:var(--accent);stroke:var(--text);stroke-width:1.5}
.hbars.ours .bar{fill:var(--text3);opacity:.55}
.hbars.ours .bar.zero{fill:var(--border);opacity:1}
.hbars.soft .bar{opacity:.75}
.hbars .typ{stroke:var(--text);stroke-width:2;opacity:.45;vector-effect:non-scaling-stroke}
.hbars .bar.mark{vector-effect:non-scaling-stroke}
.hbars .tk{fill:var(--text3);font-size:11px;font-family:var(--font)}
.chart-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px 18px 10px;box-shadow:var(--shadow)}
.chart-card h3{font-size:14px;font-weight:600;margin-bottom:2px}
.chart-card .cap{font-size:12.5px;color:var(--text3);margin-bottom:12px}
.legend{display:flex;gap:16px;font-size:12px;color:var(--text3);margin:2px 0 10px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px;background:var(--accent)}
.legend i.o{background:var(--text3);opacity:.55}.legend i.t{height:2px;background:var(--text);opacity:.5;vertical-align:3px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.heat{display:grid;grid-template-columns:40px repeat(24,1fr);gap:3px;font-size:11px;color:var(--text3)}
.heat .c{aspect-ratio:1.6;border-radius:3px;background:var(--accent)}
.heat .c.z{background:var(--surface);box-shadow:inset 0 0 0 1px var(--border)}
.heat .d{display:flex;align-items:center}
.heat .hl{text-align:center}
.win{display:flex;gap:6px;margin:-12px 0 24px}
.pings td.r,.pings th.r{text-align:right}
.pings tr.best td{background:var(--accent-soft)}
@media(max-width:900px){.two{grid-template-columns:1fr}.heat{grid-template-columns:32px repeat(24,1fr);gap:2px}.heat .hl{font-size:9px}}
"""


def _today_chart(t):
    title_t = lambda i, v: f"{_hlabel(i)}: {v} texts from people · typical {t['typical'][i]}"
    title_o = lambda i, v: f"{_hlabel(i)}: {v} texts from us"
    return ('<div class="chart-card"><h3>Today, hour by hour</h3>'
            f'<div class="cap">Pacific time · the line is a typical day (average of the last {t["window"]} days) · outlined = this hour</div>'
            '<div class="legend"><span><i></i>their texts</span><span><i class="t"></i>typical</span><span><i class="o"></i>our texts</span></div>'
            + _bars(t["theirs"], h=110, second=t["typical"], mark=t["now_h"], title=title_t, ticks=False)
            + _bars(t["ours"], h=58, cls="ours", mark=None, title=title_o) + "</div>")


def _render_hours(d, t):
    days = d["days"]
    rate = lambda h: (d["answered"][h] / d["sent"][h]) if d["sent"][h] else 0
    pct = lambda a, b: f"{round(a / b * 100)}%" if b else "—"

    b, bp = d["busiest"], d["best_ping"]
    peak_reply = d["reply_med"][b] if b is not None else None
    tr = pct(d["total_answered"], d["total_pings"])
    cards = ('<div class="kpis">'
             + kpi("Busiest hour for texts", _hlabel(b) if b is not None else "—", tone="accent",
                   sub=f'{d["texts"][b]} texts from {d["people"][b]} people, in their own time zone' if b is not None else "no texts yet",
                   why="when people are already on their phones and thinking about us")
             + kpi("Best hour to ping", _hlabel(bp) if bp is not None else "—", tone="green",
                   sub=f'{pct(d["answered"][bp], d["sent"][bp])} answered within an hour ({d["sent"][bp]} sent)' if bp is not None else f'an hour needs {PING_MIN_FOR_BEST}+ pings to count',
                   why="send check-ins when they get answered, not when it's convenient for us")
             + kpi("Pings answered within an hour", tr.rstrip("%") if tr != "—" else "—", unit="%" if tr != "—" else "", tone="accent",
                   sub=f'{d["total_answered"]} of {d["total_pings"]} texts we started, last {days} days',
                   why="the baseline the best hour is compared against")
             + kpi("Our reply time at the busiest hour", f"{peak_reply:.0f}" if peak_reply is not None else "—", unit="s" if peak_reply is not None else "",
                   tone="green", sub="median, their text → our reply sent",
                   why="the busiest hour is when slow replies hurt most")
             + "</div>")

    texts = ('<div class="chart-card"><h3>When people text us</h3>'
             f'<div class="cap">each person\'s local time · {d["total_texts"]} texts in the last {days} days · outlined = busiest</div>'
             + _bars(d["texts"], mark=b, title=lambda i, v: f'{_hlabel(i)}: {v} texts from {d["people"][i]} people') + "</div>")
    mx = max(max(r) for r in d["grid"]) or 1
    heat = ['<div class="heat"><span></span>' + "".join(f'<span class="hl">{HOUR_TICKS.get(h, "")}</span>' for h in HOURS)]
    for wd, row in enumerate(d["grid"]):
        heat.append(f'<span class="d">{WEEKDAYS[wd]}</span>' + "".join(
            f'<span class="c{" z" if not v else ""}" style="opacity:{(.18 + .82 * v / mx) if v else 1:.2f}" title="{WEEKDAYS[wd]} {_hlabel(h)}: {v} texts"></span>'
            for h, v in enumerate(row)))
    heat.append("</div>")
    week = ('<div class="chart-card"><h3>Day of the week × hour</h3><div class="cap">their texts, darker = more</div>'
            + "".join(heat) + "</div>")

    logs = ('<div class="two">'
            '<div class="chart-card"><h3>Meals logged</h3>' f'<div class="cap">{sum(d["meals"])} in {days} days, by when they logged them</div>'
            + _bars(d["meals"], h=100, cls="soft", title=lambda i, v: f"{_hlabel(i)}: {v} meals") + "</div>"
            '<div class="chart-card"><h3>Workouts</h3>' f'<div class="cap">{sum(d["workouts"])} in {days} days, by the workout\'s time</div>'
            + _bars(d["workouts"], h=100, cls="soft", title=lambda i, v: f"{_hlabel(i)}: {v} workouts") + "</div></div>")

    rates = [round(rate(h) * 100) if d["sent"][h] else 0 for h in HOURS]
    pings_chart = ('<div class="chart-card"><h3>Our pings, answered within an hour</h3>'
                   f'<div class="cap">by the hour they went out (their local time) · outlined = best hour with {PING_MIN_FOR_BEST}+ pings</div>'
                   + _bars(rates, mark=bp, title=lambda i, v: f'{_hlabel(i)}: {v}% of {d["sent"][i]} pings answered') + "</div>")
    rows = "".join(
        f'<tr class="{"best" if h == bp else ""}"><td>{_hlabel(h)}</td><td class="r">{d["sent"][h]}</td><td class="r">{d["answered"][h]}</td>'
        f'<td class="r">{pct(d["answered"][h], d["sent"][h])}</td><td class="r">{d["texts"][h]}</td>'
        f'<td class="r">{(str(round(d["reply_med"][h])) + "s") if d["reply_med"][h] is not None else "—"}</td><td class="r">{d["reply_n"][h] or ""}</td></tr>'
        for h in HOURS if d["sent"][h] or d["texts"][h])
    table = ('<div class="table-wrap pings"><table><tr><th>Hour</th><th class="r">Pings sent</th><th class="r">Answered ≤1h</th><th class="r">Rate</th>'
             '<th class="r">Their texts</th><th class="r">Our reply (median)</th><th class="r">Replies timed</th></tr>'
             + (rows or '<tr><td colspan="7" class="empty">Nothing in this window.</td></tr>') + "</table></div>")
    win = '<div class="win">' + "".join(f'<a class="chip{" on" if days == n else ""}" href="/admin/hours?days={n}">{n} days</a>' for n in (7, 30, 90)) + "</div>"
    return (win + cards
            + f'<div class="section">{_today_chart(t)}</div>'
            + f'<div class="section"><div class="two">{texts}{week}</div></div>'
            + f'<div class="section">{logs}</div>'
            + f'<div class="section">{pings_chart}</div>'
            + f'<div class="section"><div class="section-title">Hour by hour<span class="hint">their local time; rows with nothing are hidden</span></div>{table}</div>')


@admin_console_bp.route("/admin/hours")
def hours():
    try:
        days = int(request.args.get("days", 30))
    except ValueError:
        days = 30
    days = days if days in (7, 30, 90) else 30
    session = get_session()
    try:
        now = _now()
        body = _render_hours(hours_data(session, days=days, now=now), today_by_hour(session, now))
        return page("By hour", "hours", body, subtitle="when people text, log and answer us, so pings can go out when they land",
                    stamp=f'updated {_pt(now, "%-I:%M %p").lower()} · refreshes every minute', counts=_counts(session), extra_css=HOURS_CSS, refresh=60)
    finally:
        session.close()
