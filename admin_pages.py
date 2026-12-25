"""The rest of the old dashboard, rebuilt in the console shell (2026-12-17, founder: "go ahead and do
the builds for the new pages … put small explanatory labels on things").

  /admin/retention   engaged vs texted, depth, pull, nudge replies, daily + weekly charts, cohorts
                     (admin_engagement.engagement: the same reader the classic Retention tab used)
  /admin/costs       API spend today / 7d / 30d, run rate, per active person, cache, a daily chart,
                     by call site, top spenders, an SMS estimate
  /admin/messages    every message, newest first, filterable (from people / from us / failed /
                     proactive / a type) and searchable, plus the outbound mix by type
  /admin/meals       meals today / 7d, who logs, photo share, a daily chart, recent meals by day

Every number box says what it counts and why it matters (admin_shell.kpi). Pacific days, the
console's clock, unless a reader says otherwise.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from flask import Blueprint, request
from markupsafe import escape
from sqlalchemy import func, or_

import config
from admin_console import PT, _ago, _counts, _live, _naive, _now, _pt, _pt_day_start, _snip
from admin_shell import explain, kpi, page
from models import Meal, Message, TokenUsage, User, get_session

logger = logging.getLogger(__name__)
admin_pages_bp = Blueprint("admin_pages", __name__)

PAGE_CSS = """
.vbars{display:block;width:100%;overflow:visible}
.vbars .b{fill:var(--accent)}.vbars .b2{fill:var(--accent);opacity:.35}.vbars .z{fill:var(--border)}
.vbars .t{stroke:var(--text);stroke-width:2;opacity:.45;vector-effect:non-scaling-stroke}
.vx{display:flex;justify-content:space-between;font-size:11px;color:var(--text3);margin:4px 0 2px;font-variant-numeric:tabular-nums}
.chart-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px 18px 12px;box-shadow:var(--shadow)}
.chart-card h3{font-size:14px;font-weight:600;margin-bottom:2px}
.chart-card .cap{font-size:12.5px;color:var(--text3);margin-bottom:12px;line-height:1.45}
.legend{display:flex;gap:16px;font-size:12px;color:var(--text3);margin:0 0 10px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px;background:var(--accent)}
.legend i.p{opacity:.35}.legend i.t{height:2px;background:var(--text);opacity:.5;vertical-align:3px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:12px}
td.r,th.r{text-align:right}
.nowrap{white-space:nowrap}
.tools{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:16px}
.tools input,.tools select{height:34px;border:1px solid var(--border);background:var(--card);border-radius:8px;padding:0 12px}
.tools input{min-width:260px}
.feed .row{display:grid;grid-template-columns:118px 140px 70px 1fr auto;gap:12px;align-items:baseline;padding:9px 16px;border-bottom:1px solid var(--border);font-size:13.5px}
.feed .row:last-child{border-bottom:0}
.feed .t{color:var(--text3);font-variant-numeric:tabular-nums}
.feed .who{font-weight:600;color:var(--text)}
.feed .dir{font-size:12px;color:var(--text3)}
.feed .in .body{color:var(--text)}.feed .out .body{color:var(--text2)}
.feed .failed .body{color:var(--red);text-decoration:line-through}
.mix{display:flex;height:10px;border-radius:5px;overflow:hidden;margin:6px 0 4px;background:var(--border)}
.mix span{display:block;height:100%}
.share{display:inline-block;height:6px;border-radius:3px;background:var(--accent);opacity:.7;vertical-align:middle;margin-right:8px}
.day-h{display:flex;justify-content:space-between;align-items:baseline;padding:12px 16px;background:var(--surface);border-bottom:1px solid var(--border);font-size:13px}
.day-h b{font-size:14px;color:var(--text)}
.pager{display:flex;justify-content:flex-end;gap:8px;margin-top:12px}
@media(max-width:900px){.two{grid-template-columns:1fr}.feed .row{grid-template-columns:70px 1fr}.feed .dir,.feed .who{grid-column:auto}.feed .body{grid-column:1/-1}}
"""


def _vbars(values, labels, *, h=140, second=None, stacked=None, title=lambda i: "", every=7):
    """Generic column chart. `second` = a faint comparison drawn as ticks; `stacked` = a second
    series stacked on top in the lighter tone. Labels are HTML (first, every `every`-th, last)."""
    n = len(values)
    if not n:
        return '<div class="empty">Nothing in this window.</div>'
    tops = [(values[i] or 0) + ((stacked[i] or 0) if stacked else 0) for i in range(n)]
    mx = max(tops + [x or 0 for x in (second or [])]) or 1
    w, slot = 1000, 1000 / n
    bw = slot * .66
    out = []
    for i in range(n):
        x = i * slot + (slot - bw) / 2
        v = values[i] or 0
        bh = v / mx * (h - 6)
        if v:
            out.append(f'<rect class="b" x="{x:.1f}" y="{h - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="1.5"><title>{escape(title(i))}</title></rect>')
        if stacked and stacked[i]:
            sh = stacked[i] / mx * (h - 6)
            out.append(f'<rect class="b2" x="{x:.1f}" y="{h - bh - sh:.1f}" width="{bw:.1f}" height="{sh:.1f}" rx="1.5"><title>{escape(title(i))}</title></rect>')
        if not v and not (stacked and stacked[i]):
            out.append(f'<rect class="z" x="{x:.1f}" y="{h - 1.5:.1f}" width="{bw:.1f}" height="1.5"><title>{escape(title(i))}</title></rect>')
        if second is not None and second[i]:
            ty = h - second[i] / mx * (h - 6)
            out.append(f'<line class="t" x1="{i * slot + 1:.1f}" x2="{(i + 1) * slot - 1:.1f}" y1="{ty:.1f}" y2="{ty:.1f}"/>')
    picks = sorted({0, n - 1, *range(0, n, every)})
    ticks = "".join(f"<span>{escape(labels[i])}</span>" for i in picks)
    return (f'<svg class="vbars" viewBox="0 0 {w} {h}" preserveAspectRatio="none" style="height:{h}px" role="img">{"".join(out)}</svg>'
            f'<div class="vx">{ticks}</div>')


def _day_label(key):
    return datetime.strptime(key, "%Y-%m-%d").strftime("%b %-d")


def _windows(days, default):
    try:
        d = int(request.args.get("days", default))
    except ValueError:
        d = default
    return d if d in days else default


def _win_chips(path, days, current, extra=""):
    return '<div class="chips" style="margin:-12px 0 24px">' + "".join(
        f'<a class="chip{" on" if current == n else ""}" href="{path}?days={n}{extra}">{n} days</a>' for n in days) + "</div>"


# ── retention ───────────────────────────────────────────────────────────────────

@admin_pages_bp.route("/admin/retention")
def retention():
    session = get_session()
    try:
        now = _now()
        users = _live(session.query(User)).all()
        rows = session.query(Message.user_id, Message.direction, Message.created_at, Message.message_type, Message.delivery_status).all()

        class _M:
            __slots__ = ("user_id", "direction", "created_at", "message_type", "delivery_status")

            def __init__(self, r):
                self.user_id, self.direction, self.created_at, self.message_type, self.delivery_status = r
        from admin_engagement import engagement
        eng = engagement(session, users, [_M(r) for r in rows], now=now)
        win = {w["days"]: w for w in eng["windows"]}

        def rate(w, k):
            v = w.get(f"{k}_rate", "—") if w else "—"
            return (v.rstrip("%"), "%") if v not in ("—", None) else ("—", "")

        boxes = '<div class="kpis">'
        for n_days, tone in ((7, "green"), (14, "green"), (30, "green")):
            w = win.get(n_days, {})
            v, u = rate(w, "engaged")
            boxes += kpi(f"Engaged, last {n_days} days", v, unit=u, tone=tone,
                         sub=f'{w.get("engaged", 0)} of {w.get("eligible", 0)} · just texting: {w.get("texted_rate", "—")}',
                         why="people who logged something or came to us on their own; the gap to 'just texting' is replies to our pings")
        boxes += kpi("Depth", eng["depth_days_per_week"], unit="days / wk", tone="accent",
                     sub=f'median engaged days a week, last {eng["window_days"]} days, across {eng["depth_users"]} people',
                     why="how much the people who stay actually use it; 3+ is a habit")
        boxes += kpi("Came to us unprompted", eng["pull_rate"].rstrip("%") if eng["pull_rate"] != "—" else "—", unit="%" if eng["pull_rate"] != "—" else "", tone="accent",
                     sub=f'{eng["pull_days"]} of {eng["engaged_days"]} engaged days had a text or card open with no ping first',
                     why="pull means they want it, not just that we reminded them")
        boxes += kpi("Pings answered", eng["nudge_rate"].rstrip("%") if eng["nudge_rate"] != "—" else "—", unit="%" if eng["nudge_rate"] != "—" else "", tone="accent",
                     sub=f'{eng["nudges_answered"]} of {eng["nudges"]} texts we started got a reply within {eng["reply_min"]} min',
                     why="if this falls, our proactive texts are becoming noise", link=("by hour", "/admin/hours"))
        today = eng["today"]
        boxes += kpi("Engaged today", today["engaged"], tone="green",
                     sub=f'{today["core"]} logged something · {today["pull"]} came to us · {today["texted"]} texted (their local day)',
                     why="today so far; it fills in through the evening")
        boxes += "</div>"

        daily = eng["daily"]
        labels = [_day_label(d["day"]) for d in daily]
        daily_chart = ('<div class="chart-card"><h3>Engaged people per day</h3>'
                       f'<div class="cap">last {len(daily)} complete days · bars = engaged, line = everyone who texted (engaged or just replying)</div>'
                       '<div class="legend"><span><i></i>engaged</span><span><i class="t"></i>texted</span></div>'
                       + _vbars([d["engaged"] for d in daily], labels, second=[d["texted"] for d in daily], every=14,
                                title=lambda i: f'{labels[i]}: {daily[i]["engaged"]} engaged · {daily[i]["core"]} logged · {daily[i]["texted"]} texted')
                       + "</div>")
        weekly = eng["weekly"]
        wl = [("wk of " + _day_label(w["week"])) + (" (so far)" if w["partial"] else "") for w in weekly]
        weekly_chart = ('<div class="chart-card"><h3>Engaged people per week</h3>'
                        '<div class="cap">dark = logged something (a meal, a set, a weigh-in) · light = only came to us without logging</div>'
                        '<div class="legend"><span><i></i>logged something</span><span><i class="p"></i>showed up only</span></div>'
                        + _vbars([w["core"] for w in weekly], wl, stacked=[w["pull_only"] for w in weekly], every=3,
                                 title=lambda i: f'{wl[i]}: {weekly[i]["core"]} logged · {weekly[i]["pull_only"]} showed up only')
                        + "</div>")

        wrows = "".join(
            f'<tr><td>last {w["days"]} days</td><td class="r">{w["eligible"]}</td><td class="r">{w["texted"]} <span class="muted">({escape(w["texted_rate"])})</span></td>'
            f'<td class="r"><b>{w["engaged"]}</b> <span class="muted">({escape(w["engaged_rate"])})</span></td><td class="r">{w["core"]} <span class="muted">({escape(w["core_rate"])})</span></td></tr>'
            for w in eng["windows"])
        windows_tbl = ('<div class="table-wrap"><table><tr><th>Window</th><th class="r">People old enough</th><th class="r">Texted</th>'
                       '<th class="r">Engaged</th><th class="r">Logged something</th></tr>' + wrows + "</table></div>")
        ch = eng["cohort_weeks"]
        crows = "".join(
            f'<tr><td>{escape(c["label"])}</td><td class="r">{c["users"]}</td>' + "".join(f'<td class="r">{escape(c[f"w{k[1:]}"])}</td>' for k in ch) + "</tr>"
            for c in eng["cohorts"])
        cohorts_tbl = ('<div class="table-wrap"><table><tr><th>Started</th><th class="r">People</th>'
                       + "".join(f'<th class="r">{escape(k.replace("W", "week "))}</th>' for k in ch) + "</tr>"
                       + (crows or '<tr><td colspan="6" class="empty">No activated people yet.</td></tr>') + "</table></div>")

        body = (boxes
                + f'<div class="section">{daily_chart}</div><div class="section">{weekly_chart}</div>'
                + '<div class="section"><div class="section-title">Engaged vs just texting</div>'
                + explain("Texting counts any reply, even an 'ok' to our ping. Engaged counts the days someone logged a meal, a set or a weigh-in, or texted us without being pinged first. People count only once they've been around for the whole window.")
                + windows_tbl + "</div>"
                + '<div class="section"><div class="section-title">Cohorts</div>'
                + explain("People grouped by the week they started. Each column is the share engaged in that week after starting (week 0 = their first week). Only weeks that have fully passed count, so new cohorts fill in over time.")
                + cohorts_tbl + "</div>")
        return page("Retention", "retention", body, subtitle="are people still getting value a week, a month in?",
                    counts=_counts(session), extra_css=PAGE_CSS)
    finally:
        session.close()


# ── costs ───────────────────────────────────────────────────────────────────────

@admin_pages_bp.route("/admin/costs")
def costs():
    session = get_session()
    try:
        now = _now()
        day_start = _pt_day_start(now)

        def spend(since):
            return float(session.query(func.coalesce(func.sum(TokenUsage.cost_usd), 0.0)).filter(TokenUsage.created_at >= since).scalar() or 0)
        today, d7, d30 = spend(day_start), spend(now - timedelta(days=7)), spend(now - timedelta(days=30))
        run_rate = d7 / 7 * 30
        people_7d = session.query(func.count(func.distinct(TokenUsage.user_id))).filter(
            TokenUsage.created_at >= now - timedelta(days=7), TokenUsage.user_id.isnot(None)).scalar() or 0
        per_person_day = d7 / people_7d / 7 if people_7d else 0
        inp, cc, cr = (int(x or 0) for x in session.query(
            func.coalesce(func.sum(TokenUsage.input_tokens), 0), func.coalesce(func.sum(TokenUsage.cache_creation_input_tokens), 0),
            func.coalesce(func.sum(TokenUsage.cache_read_input_tokens), 0)).filter(TokenUsage.created_at >= now - timedelta(days=7)).one())
        cache_ratio = cr / (inp + cc + cr) * 100 if (inp + cc + cr) else 0
        saved = 0.0
        for m, toks in (session.query(TokenUsage.model, func.coalesce(func.sum(TokenUsage.cache_read_input_tokens), 0))
                        .filter(TokenUsage.created_at >= now - timedelta(days=7)).group_by(TokenUsage.model).all()):
            price = getattr(config, "MODEL_PRICING", {}).get(m or "", {})
            # each model's own price for a stored read (5% of fresh on the newer ones), not one rate for all
            saved += int(toks or 0) * price.get("input", 0.0) * (1 - price.get("cache_read", getattr(config, "CACHE_READ_MULTIPLIER", 0.1))) / 1_000_000
        sms_out = session.query(func.count(Message.id)).filter(Message.created_at >= now - timedelta(days=30), Message.channel == "sms").scalar() or 0
        sms_cost = sms_out * float(getattr(config, "TWILIO_COST_PER_SEGMENT", 0.0079))

        # daily, Pacific days
        rows = session.query(TokenUsage.created_at, TokenUsage.cost_usd).filter(TokenUsage.created_at >= day_start - timedelta(days=29)).all()
        by_day = defaultdict(float)
        for at, c in rows:
            by_day[_naive(at).replace(tzinfo=timezone.utc).astimezone(PT).date().isoformat()] += float(c or 0)
        # noon of each day, so a daylight-saving change can't push a key onto the day before
        keys = sorted({(day_start - timedelta(days=29 - i) + timedelta(hours=12)).replace(tzinfo=timezone.utc).astimezone(PT).date().isoformat()
                       for i in range(30)})
        vals = [round(by_day.get(k, 0), 2) for k in keys]
        labels = [_day_label(k) for k in keys]

        sites = (session.query(TokenUsage.site, func.count(TokenUsage.id), func.coalesce(func.sum(TokenUsage.cost_usd), 0.0))
                 .filter(TokenUsage.created_at >= now - timedelta(days=7)).group_by(TokenUsage.site).all())
        sites = sorted(((s or "(unknown)", n, float(c)) for s, n, c in sites), key=lambda r: -r[2])
        models = dict((m or "?", float(c or 0)) for m, c in session.query(TokenUsage.model, func.coalesce(func.sum(TokenUsage.cost_usd), 0.0))
                      .filter(TokenUsage.created_at >= now - timedelta(days=7)).group_by(TokenUsage.model).all())
        # Who we pay. Since 2026-12-24 the people in OPENAI_USER_IDS have their replies and check-in decisions
        # written by an OpenAI model, paid from credits (openai_bridge.py); everything else is Anthropic.
        import openai_bridge
        from cost_tracking import model_label, provider

        def by_company(since=None):
            out = defaultdict(lambda: [0, 0.0])
            q = session.query(TokenUsage.model, func.count(TokenUsage.id), func.coalesce(func.sum(TokenUsage.cost_usd), 0.0))
            for m, n, c in (q.filter(TokenUsage.created_at >= since) if since else q).group_by(TokenUsage.model).all():
                out[provider(m)][0] += int(n or 0)
                out[provider(m)][1] += float(c or 0)
            return out
        co7, co30, co_all = by_company(now - timedelta(days=7)), by_company(now - timedelta(days=30)), by_company()
        credits = float(getattr(config, "OPENAI_CREDITS_USD", 0) or 0)
        openai_used = co_all["OpenAI"][1]
        listed_ids = sorted(getattr(config, "OPENAI_USER_IDS", None) or ())
        listed_names = {u.id: u.name for u in session.query(User).filter(User.id.in_(listed_ids or [0])).all()}
        listed_calls = defaultdict(dict)        # person -> model -> calls on the two sites OpenAI can answer, 7 days
        for uid, m, n in (session.query(TokenUsage.user_id, TokenUsage.model, func.count(TokenUsage.id))
                          .filter(TokenUsage.created_at >= now - timedelta(days=7), TokenUsage.user_id.in_(listed_ids or [0]),
                                  TokenUsage.site.in_(("agent_loop.run", "heartbeat.decide")))
                          .group_by(TokenUsage.user_id, TokenUsage.model).all()):
            listed_calls[uid][m] = int(n or 0)
        top = (session.query(TokenUsage.user_id, func.coalesce(func.sum(TokenUsage.cost_usd), 0.0), func.count(TokenUsage.id))
               .filter(TokenUsage.created_at >= now - timedelta(days=30), TokenUsage.user_id.isnot(None))
               .group_by(TokenUsage.user_id).order_by(func.sum(TokenUsage.cost_usd).desc()).limit(15).all())
        names = {u.id: u.name for u in session.query(User).filter(User.id.in_([t[0] for t in top] or [0])).all()}

        boxes = ('<div class="kpis">'
                 + kpi("API cost today", f"${today:.2f}", tone="plain", sub="since midnight Pacific",
                       why="a spike here is usually a loop or one chatty person; check the call sites below")
                 + kpi("Last 7 days", f"${d7:.2f}", tone="plain",
                       sub=f"${d7 / 7:.2f} a day on average" + (f' · ${co7["OpenAI"][1]:.2f} of it from OpenAI credits' if co7["OpenAI"][1] else ""),
                       why="the steadiest read on spend; one day is noisy")
                 + kpi("Last 30 days", f"${d30:.2f}", tone="plain", sub=f"30-day run rate from this week: ${run_rate:.0f}",
                       why="what a month of the coach costs at today's pace")
                 + kpi("Per active person, per day", f"${per_person_day:.2f}", tone="accent",
                       sub=f"7 days ÷ {people_7d} people the coach worked for ÷ 7",
                       why="the unit cost to compare with what we'd charge")
                 + kpi("Cache hit", f"{cache_ratio:.0f}", unit="%", tone="green", sub=f"${saved:.2f} saved in 7 days",
                       why="a stored prompt read costs 5 to 10% of a fresh one; higher means cheaper turns")
                 + (kpi("OpenAI credits left", f"${max(0.0, credits - openai_used):,.2f}", tone="accent",
                        sub=f"${openai_used:.2f} used of ${credits:,.0f}, by our count",
                        why="what the coach has spent from the credits; OpenAI's own usage page is the bill")
                    if (openai_used or listed_ids) and credits else "")
                 + kpi("SMS estimate", f"${sms_cost:.2f}", tone="plain", sub=f"{sms_out} SMS rows in 30 days × carrier rate (iMessage is free)",
                       why="the part of the bill that isn't the model")
                 + "</div>")
        chart = ('<div class="chart-card"><h3>API spend per day</h3><div class="cap">last 30 Pacific days, every model call the backend makes (Anthropic and OpenAI)</div>'
                 + _vbars(vals, labels, every=7, title=lambda i: f"{labels[i]}: ${vals[i]:.2f}") + "</div>")
        total7 = sum(c for _, _, c in sites) or 1
        site_rows = "".join(
            f'<tr><td class="mono">{escape(s)}</td><td class="r">{n:,}</td><td class="r">${c:.2f}</td><td class="r">${(c / n if n else 0):.4f}</td>'
            f'<td><span class="share" style="width:{max(2, round(c / total7 * 120))}px"></span>{round(c / total7 * 100)}%</td></tr>'
            for s, n, c in sites)
        sites_tbl = ('<div class="table-wrap"><table><tr><th>Call site</th><th class="r">Calls</th><th class="r">Cost</th><th class="r">Per call</th><th>Share</th></tr>'
                     + (site_rows or '<tr><td colspan="5" class="empty">No calls in 7 days.</td></tr>') + "</table></div>")
        top_rows = "".join(
            f'<tr class="clickable" onclick="location.href=\'/admin/user/{uid}\'"><td><a href="/admin/user/{uid}">{escape(names.get(uid) or f"#{uid}")}</a></td>'
            f'<td class="r">{n:,}</td><td class="r">${float(c):.2f}</td><td class="r">${float(c) / 30:.2f}</td></tr>'
            for uid, c, n in top)
        top_tbl = ('<div class="table-wrap"><table><tr><th>Person</th><th class="r">Calls</th><th class="r">30 days</th><th class="r">Per day</th></tr>'
                   + (top_rows or '<tr><td colspan="4" class="empty">No spend yet.</td></tr>') + "</table></div>")
        mtotal = sum(models.values()) or 1
        model_line = " · ".join(f"{escape(model_label(m))} ${c:.2f} ({round(c / mtotal * 100)}%)" for m, c in sorted(models.items(), key=lambda kv: -kv[1]))

        def who(uid):
            state = openai_bridge.status(uid)
            calls = ", ".join(f"{n:,} on {escape(model_label(m))}" for m, n in sorted(listed_calls.get(uid, {}).items(), key=lambda kv: -kv[1]))
            note = {"no_key": " (no OpenAI key on this server, so Claude is answering)",
                    "cooling": " (OpenAI refused a call a moment ago, so Claude is answering for a few minutes)"}.get(state, "")
            return (f'<a href="/admin/user/{uid}">{escape(listed_names.get(uid) or f"#{uid}")}</a>{note}'
                    + (f'<div style="color:var(--text3);font-size:12px">replies and check-ins, 7 days: {calls}</div>' if calls else ""))
        openai_for = "<br>".join(who(uid) for uid in listed_ids) or "nobody"
        left = max(0.0, credits - openai_used)
        pay_rows = (
            f'<tr><td>Anthropic</td><td>everyone\'s coach; memory, summaries, reminders and the rest for all</td>'
            f'<td class="r">{co7["Anthropic"][0]:,}</td><td class="r">${co7["Anthropic"][1]:.2f}</td><td class="r">${co30["Anthropic"][1]:.2f}</td><td>the card</td></tr>'
            f'<tr><td>OpenAI</td><td>replies and check-in decisions for: {openai_for}</td>'
            f'<td class="r">{co7["OpenAI"][0]:,}</td><td class="r">${co7["OpenAI"][1]:.2f}</td><td class="r">${co30["OpenAI"][1]:.2f}</td>'
            f'<td>credits: ${openai_used:.2f} used of ${credits:,.0f}, ${left:,.2f} left</td></tr>')
        pay_tbl = ('<div class="table-wrap"><table><tr><th>Company</th><th>Writes</th><th class="r">Calls, 7 days</th><th class="r">Cost, 7 days</th>'
                   '<th class="r">Cost, 30 days</th><th>Paid from</th></tr>' + pay_rows + "</table></div>")
        body = (boxes + f'<div class="section">{chart}</div>'
                + '<div class="section"><div class="section-title">Who we pay</div>'
                + explain("Two companies write for the coach. For the people named on the OpenAI row, replies and check-in decisions come from OpenAI's model and are paid from its credits; if OpenAI cannot answer, Claude does, and that call shows on Claude's count. Everything else is Claude, for them and for everyone. The credit figure is every call priced at the listed rates: OpenAI's own usage page is the bill, and test runs made outside production are on it too.")
                + pay_tbl + "</div>"
                + '<div class="section"><div class="section-title">Where it goes<span class="hint">last 7 days · ' + (model_line or "no calls") + '</span></div>'
                + explain("Each call site is one place in the code that calls the model. The coach's reply turn should lead; anything else near the top is worth a look.")
                + sites_tbl + "</div>"
                + '<div class="section"><div class="section-title">Top spenders<span class="hint">last 30 days</span></div>'
                + explain("The people the coach costs the most to run. A heavy user is fine; one far above everyone else can mean a loop or a stuck conversation.")
                + top_tbl + "</div>")
        return page("Costs", "costs", body, subtitle="what the coach costs to run, and where the money goes",
                    counts=_counts(session), extra_css=PAGE_CSS)
    finally:
        session.close()


# ── messages ────────────────────────────────────────────────────────────────────

MSG_FILTERS = (("all", "Everything"), ("in", "From people"), ("out", "From us"), ("failed", "Failed sends"))
MSG_PAGE = 100


@admin_pages_bp.route("/admin/messages")
def messages():
    who = request.args.get("who", "all")
    who = who if who in dict(MSG_FILTERS) else "all"
    mtype = (request.args.get("type") or "").strip()[:30]
    q = (request.args.get("q") or "").strip()[:120]
    try:
        before = int(request.args.get("before", 0)) or None
    except ValueError:
        before = None
    session = get_session()
    try:
        now = _now()
        day_start = _pt_day_start(now)
        qry = session.query(Message)
        if who in ("in", "out"):
            qry = qry.filter(Message.direction == who)
        elif who == "failed":
            qry = qry.filter(Message.delivery_status == "failed")
        if mtype:
            qry = qry.filter(Message.message_type == mtype)
        if q:
            qry = qry.filter(Message.body.ilike(f"%{q}%"))
        if before:
            qry = qry.filter(Message.id < before)
        rows = qry.order_by(Message.id.desc()).limit(MSG_PAGE + 1).all()
        more = len(rows) > MSG_PAGE
        rows = rows[:MSG_PAGE]
        names = {u.id: u.name for u in session.query(User.id, User.name).filter(User.id.in_({r.user_id for r in rows} or {0})).all()}

        sent_today = session.query(func.count(Message.id)).filter(Message.direction == "out", Message.created_at >= day_start).scalar() or 0
        got_today = session.query(func.count(Message.id)).filter(Message.direction == "in", Message.created_at >= day_start).scalar() or 0
        failed_7 = session.query(func.count(Message.id)).filter(Message.delivery_status == "failed", Message.created_at >= now - timedelta(days=7)).scalar() or 0
        out_7 = session.query(func.count(Message.id)).filter(Message.direction == "out", Message.created_at >= now - timedelta(days=7)).scalar() or 0
        reply_med = None
        try:
            from models import TurnLatency
            vals = sorted(v for (v,) in session.query(TurnLatency.total_s).filter(
                TurnLatency.created_at >= now - timedelta(days=7), TurnLatency.total_s.isnot(None)).all())
            reply_med = vals[len(vals) // 2] if vals else None
        except Exception as e:  # noqa: BLE001
            logger.warning("ADMIN_MESSAGES_LATENCY_FAILED err=%s", e)
        types = (session.query(Message.message_type, func.count(Message.id))
                 .filter(Message.direction == "out", Message.created_at >= now - timedelta(days=30))
                 .group_by(Message.message_type).order_by(func.count(Message.id).desc()).all())
        tot_types = sum(n for _, n in types) or 1

        boxes = ('<div class="kpis">'
                 + kpi("From people today", got_today, tone="accent", sub="texts people sent us since midnight Pacific",
                       why="how much people are talking to the coach today")
                 + kpi("From us today", sent_today, tone="plain", sub="replies and texts we started",
                       why="far above 'from people' means we're doing most of the talking")
                 + kpi("Failed sends, 7 days", failed_7, tone="red" if failed_7 else "plain",
                       sub=f"{(failed_7 / out_7 * 100) if out_7 else 0:.1f}% of {out_7} texts we sent",
                       why="each one is a text the person never got", link=("show them", "/admin/messages?who=failed"))
                 + kpi("Our reply time", f"{reply_med:.0f}" if reply_med is not None else "—", unit="s" if reply_med is not None else "",
                       tone="green", sub="median, their text → our reply sent, last 7 days",
                       why="slow replies feel broken in a text thread; under ~20s feels live")
                 + "</div>")

        def link(**kw):
            args = {"who": who, "type": mtype, "q": q}
            args.update(kw)
            return "/admin/messages?" + "&".join(f"{k}={escape(v)}" for k, v in args.items() if v not in ("", None, "all"))

        chips = "".join(f'<a class="chip{" on" if k == who else ""}" href="{link(who=k, before=None)}">{escape(lbl)}</a>' for k, lbl in MSG_FILTERS)
        type_opts = '<option value="">every type</option>' + "".join(
            f'<option value="{escape(t or "")}"{" selected" if (t or "") == mtype else ""}>{escape(t or "untyped")} ({n})</option>' for t, n in types)
        tools = (f'<form class="tools" method="get" action="/admin/messages"><div class="chips">{chips}</div>'
                 f'<input type="hidden" name="who" value="{escape(who)}"><select name="type" onchange="this.form.submit()" aria-label="Message type">{type_opts}</select>'
                 f'<input type="search" name="q" value="{escape(q)}" placeholder="Search the text" aria-label="Search messages"></form>')
        feed = "".join(
            f'<div class="row {m.direction}{" failed" if m.delivery_status == "failed" else ""}"><span class="t">{escape(_pt(m.created_at, "%b %-d, %-I:%M %p"))}</span>'
            f'<a class="who" href="/admin/user/{m.user_id}#conversation">{escape(names.get(m.user_id) or f"#{m.user_id}")}</a>'
            f'<span class="dir">{"from them" if m.direction == "in" else "from us"}</span><span class="body">{escape(_snip(m.body, 240))}</span>'
            + (f'<span class="badge badge-red">failed</span>' if m.delivery_status == "failed" else
               (f'<span class="badge badge-gray">{escape(m.message_type)}</span>' if m.direction == "out" and m.message_type else ""))
            + "</div>" for m in rows)
        btns = []
        if before:
            btns.append(f'<a class="btn" href="{link(before=None)}">← newest</a>')
        if more:
            btns.append(f'<a class="btn" href="{link(before=rows[-1].id)}">older →</a>')
        pager = f'<div class="pager">{"".join(btns)}</div>' if btns else ""
        type_rows = "".join(
            f'<tr class="clickable" onclick="location.href=\'{link(type=t or "", who="out", before=None)}\'"><td>{escape(t or "untyped")}</td>'
            f'<td class="r">{n:,}</td><td><span class="share" style="width:{max(2, round(n / tot_types * 160))}px"></span>{round(n / tot_types * 100)}%</td></tr>'
            for t, n in types[:14])
        body = (boxes
                + '<div class="section"><div class="section-title">Every message<span class="hint">newest first, 100 at a time</span></div>'
                + tools + (f'<div class="table-wrap feed">{feed}</div>' if feed else '<div class="table-wrap"><div class="empty">Nothing matches.</div></div>') + pager + "</div>"
                + '<div class="section"><div class="section-title">What we send<span class="hint">texts from us by type, last 30 days</span></div>'
                + explain("Every text we send carries a type: a reply, the heartbeat's check-ins, reminders, setup steps. If check-ins and reminders outweigh replies, the coach is talking more than listening. Click a type to read them.")
                + '<div class="table-wrap"><table><tr><th>Type</th><th class="r">Sent</th><th>Share</th></tr>'
                + (type_rows or '<tr><td colspan="3" class="empty">Nothing sent yet.</td></tr>') + "</table></div></div>")
        # newest page only: an older page or a search shouldn't shift under you
        live = not before and not q
        return page("Messages", "messages", body, subtitle="every text, both ways; filter, search, and see what we send most",
                    counts=_counts(session), extra_css=PAGE_CSS, refresh=60 if live else 0,
                    stamp=f'updated {_pt(now, "%-I:%M %p").lower()}' + (" · refreshes every minute" if live else ""))
    finally:
        session.close()


# ── meals ───────────────────────────────────────────────────────────────────────

@admin_pages_bp.route("/admin/meals")
def meals():
    session = get_session()
    try:
        now = _now()
        day_start = _pt_day_start(now)
        live = {u.id: u for u in _live(session.query(User)).all()}
        base = session.query(Meal).filter(Meal.deleted_at.is_(None))
        today = base.filter(Meal.logged_at >= day_start).count()
        wk = base.filter(Meal.logged_at >= now - timedelta(days=7)).all()
        loggers = {m.user_id for m in wk}
        photo = sum(1 for m in wk if (m.source or "") == "photo")
        removed = session.query(func.count(Meal.id)).filter(Meal.deleted_at.isnot(None), Meal.logged_at >= now - timedelta(days=30)).scalar() or 0
        total30 = session.query(func.count(Meal.id)).filter(Meal.logged_at >= now - timedelta(days=30)).scalar() or 0
        set_up = sum(1 for u in live.values() if (u.onboarding_step or 0) >= 3)

        rows30 = session.query(Meal.logged_at).filter(Meal.deleted_at.is_(None), Meal.logged_at >= day_start - timedelta(days=29)).all()
        by_day = defaultdict(int)
        for (at,) in rows30:
            if at:
                by_day[_naive(at).replace(tzinfo=timezone.utc).astimezone(PT).date().isoformat()] += 1
        keys = sorted({(day_start - timedelta(days=29 - i) + timedelta(hours=12)).replace(tzinfo=timezone.utc).astimezone(PT).date().isoformat() for i in range(30)})
        vals = [by_day.get(k, 0) for k in keys]
        labels = [_day_label(k) for k in keys]

        boxes = ('<div class="kpis">'
                 + kpi("Meals logged today", today, tone="green", sub="since midnight Pacific, deleted ones left out",
                       why="logging food is the habit most tied to people sticking around")
                 + kpi("Last 7 days", len(wk), tone="green", sub=f"{len(wk) / 7:.1f} a day",
                       why="the trend to watch; one day swings with weekends")
                 + kpi("People logging", len(loggers), tone="accent", sub=f"logged at least one meal in 7 days, of {set_up} set up",
                       why="breadth: is logging a few people's thing or everyone's?")
                 + kpi("By photo", f"{round(photo / len(wk) * 100) if wk else 0}", unit="%", tone="accent", sub=f"{photo} of {len(wk)} this week were a photo",
                       why="photos are easier for people but our estimates are rougher")
                 + "</div>")
        chart = ('<div class="chart-card"><h3>Meals logged per day</h3>'
                 f'<div class="cap">last 30 Pacific days · {removed} of {total30} logged in 30 days were later deleted (a wrong guess or a duplicate)</div>'
                 + _vbars(vals, labels, every=7, title=lambda i: f"{labels[i]}: {vals[i]} meals") + "</div>")

        recent = base.order_by(Meal.logged_at.desc()).limit(120).all()
        names = {u.id: u.name for u in session.query(User.id, User.name).filter(User.id.in_({m.user_id for m in recent} or {0})).all()}
        groups = defaultdict(list)
        for m in recent:
            groups[_pt(m.logged_at, "%A, %b %-d")].append(m)
        blocks = []
        for day, ms in groups.items():
            cal = sum(m.calories or 0 for m in ms)
            blocks.append(f'<div class="day-h"><b>{escape(day)}</b><span class="muted">{len(ms)} meals · {cal:,} cal total</span></div>' + "".join(
                f'<div class="row"><span class="t">{escape(_pt(m.eaten_at or m.logged_at, "%-I:%M %p").lower())}</span>'
                f'<a class="who" href="/admin/user/{m.user_id}">{escape(names.get(m.user_id) or f"#{m.user_id}")}</a>'
                f'<span class="dir">{escape(m.source or "text")}</span><span class="body">{escape(_snip(m.description, 160))}</span>'
                f'<span class="muted nowrap">{(m.calories or 0):,} cal · {round(m.protein_g or 0)}g p</span></div>' for m in ms))
        listing = ('<div class="table-wrap feed">' + "".join(blocks) + "</div>") if blocks else '<div class="table-wrap"><div class="empty">No meals yet.</div></div>'
        body = (boxes + f'<div class="section">{chart}</div>'
                + '<div class="section"><div class="section-title">Recent meals<span class="hint">newest first · the 120 most recent</span></div>'
                + explain("What people logged and what we estimated. Calories and protein are the coach's guesses from the text or photo; people can correct them by texting.")
                + listing + "</div>")
        return page("Meals", "meals", body, subtitle="what people eat and log, and how logging is trending",
                    counts=_counts(session), extra_css=PAGE_CSS, refresh=60,
                    stamp=f'updated {_pt(now, "%-I:%M %p").lower()} · refreshes every minute')
    finally:
        session.close()
