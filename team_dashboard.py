"""The team dashboard (2026-12-22; founder: "a separate admin dashboard for the cued team … more
cued branded … only important metrics alongside some of the general metrics and metrics from
the website … they shouldnt be able to see any of the texts or interact with the users. build a
login page for it as well").

{base} below is config.TEAM_DASHBOARD_PATH: /greenroom, not /team, because the founder does not want
people outside the team stumbling on it. The login is what keeps them out; the name keeps it quiet.

  {base}           Overview: today so far, the handful of numbers that say how cued is doing
                   (people engaged, people with an account, new sign-ups, setup finished, back
                   in week two), engaged people by day, sign-up to first use, the website in brief
  {base}/product    What people do with it: texts, meals and workouts by day, logged vs showed
                   up, who comes back by sign-up week, habits, reply time, what's connected
  {base}/website    Who is finding cued.fit: visitors, pages, where they came from, where the
                   sign-up loses people (from Umami, umami.py), and new accounts by button
  {base}/login      email + password (team_auth.py) · {base}/logout
  {base}/join/<t>   a teammate's one-time link from the founder: set a password, signed in

What the team can't do is a property of the code, not of a setting:
  * every page is built from team_metrics.snapshot() and umami.site_report(), which hold
    counts and day-by-day series and no row about any one person
  * the only POSTs here sign someone in or out or set their own password; nothing
    here writes to a user, sends a text or links into /admin
  * a team login is a different thing from the /admin password and opens nothing there

Pages are no-store and noindex, allow no framing, send no referrer (the join link carries a
token), and a POST from another site is refused.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from functools import wraps
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, g, make_response, redirect, request, send_from_directory
from markupsafe import Markup

import config
import team_auth
import team_metrics
import team_ui as ui
import umami
from models import get_session
from request_ip import client_ip

team_bp = Blueprint("team", __name__)
PT = ZoneInfo("America/Los_Angeles")
_FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")
_FONTS = {"outfit.ttf": "Outfit.ttf", "hedvig.ttf": "HedvigLettersSerif.ttf"}
BASE = config.TEAM_DASHBOARD_PATH          # "/greenroom" unless TEAM_DASHBOARD_PATH says otherwise
_NEXT = re.compile("^" + re.escape(BASE) + r"(/product|/website)?(\?days=\d{1,3})?$")
_WRONG = "That email and password don't match."
_SLOW_DOWN = "Too many tries. Wait a few minutes, then try again."


# ── the gate ──────────────────────────────────────────────────────────────────

def _same_origin() -> bool:
    """A form post has to come from this site. Browsers send Origin on POST; an older one sends
    Referer. Neither present = not a browser form from another site, so it passes."""
    src = request.headers.get("Origin") or request.headers.get("Referer")
    if not src or src == "null":
        return not src
    return urlparse(src).netloc == request.host


@team_bp.before_request
def _gate():
    if not config.TEAM_DASHBOARD_ENABLED:
        abort(404)
    if request.method == "POST" and not _same_origin():
        abort(403)


@team_bp.after_request
def _headers(resp):
    resp.headers.setdefault("Cache-Control", "no-store")
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:; "
        "font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    return resp


def _signed_in() -> dict | None:
    token = request.cookies.get(team_auth.COOKIE)
    if not token:
        return None
    session = get_session()
    try:
        m = team_auth.member_for_token(session, token)
        return {"id": m.id, "name": m.name, "email": m.email} if m else None
    finally:
        session.close()


def team_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        member = _signed_in()
        if member is None:
            nxt = request.full_path.rstrip("?")
            return redirect(f"{BASE}/login" + (f"?next={nxt}" if _NEXT.match(nxt) and nxt != BASE else ""))
        g.team_member = member
        return view(*args, **kwargs)
    return wrapped


def _set_cookie(resp, token: str):
    resp.set_cookie(team_auth.COOKIE, token, max_age=config.TEAM_SESSION_DAYS * 86400, httponly=True,
                    secure=request.is_secure, samesite="Lax", path=BASE)
    return resp


# ── signing in ────────────────────────────────────────────────────────────────

def _login_page(error: str = "", email: str = "", nxt: str = "", status: int = 200):
    action = f"{BASE}/login" + (f"?next={nxt}" if nxt else "")
    fields = (ui.field("Email", "email", "email", value=email, autocomplete="username", autofocus=not email)
              + ui.field("Password", "password", "password", autocomplete="current-password", autofocus=bool(email)))
    html = ui.auth_page("Sign in", "team only.", "Sign in to see how cued is doing.", fields, "Sign in", action=action,
                        error=error, small="No login yet, or forgot your password? Ask whoever added you for a fresh link.")
    return Response(html, status, mimetype="text/html")


@team_bp.route(f"{BASE}/login", methods=["GET", "POST"])
def login():
    nxt = request.args.get("next", "")
    nxt = nxt if _NEXT.match(nxt) else ""
    if request.method == "GET":
        return redirect(nxt or BASE) if _signed_in() else _login_page(nxt=nxt)
    email_raw = (request.form.get("email") or "").strip()[:200]
    email = team_auth.normalize_email(email_raw)
    keys = ("ip:" + client_ip(), "email:" + email if email else "")
    if team_auth.throttled(*keys):
        return _login_page(_SLOW_DOWN, email_raw, nxt, 429)
    session = get_session()
    try:
        member = team_auth.check_login(session, email, request.form.get("password") or "")
        if member is None:
            team_auth.note_failure(*keys)
            return _login_page(_WRONG, email_raw, nxt, 401)
        team_auth.clear_failures(keys[1])
        token = team_auth.start_session(session, member)
    finally:
        session.close()
    return _set_cookie(redirect(nxt or BASE), token)


@team_bp.route(f"{BASE}/logout", methods=["POST"])
def logout():
    session = get_session()
    try:
        team_auth.end_session(session, request.cookies.get(team_auth.COOKIE))
    finally:
        session.close()
    resp = redirect(f"{BASE}/login")
    resp.delete_cookie(team_auth.COOKIE, path=BASE)
    return resp


@team_bp.route(f"{BASE}/join/<token>", methods=["GET", "POST"])
def join(token):
    # No wrong-try limit here, and a dead link is not counted as a wrong try. The first teammate
    # to join (2026-12-23) was locked out by it: she opened a link that a newer one had replaced,
    # each load of the "run out" page was counted as a guess, four sign-in tries on top made ten,
    # and then her good link answered "slow down" too. A link's code is 256 random bits, so there
    # is nothing to guess; the limit on the sign-in form (a password can be guessed) stays.
    session = get_session()
    try:
        member = team_auth.member_for_invite(session, token)
        if member is None:
            html = ui.auth_page("Link not working", "this link has stopped working.",
                                "Only the newest link works. This one was replaced by a newer one, was already used, "
                                f"or is more than {config.TEAM_INVITE_DAYS} days old. Ask whoever sent it for the latest link.",
                                "", "", action="", small="Already set your password? Sign in with your email.")
            return Response(html, 404, mimetype="text/html")
        name, email = member.name, member.email

        def form(error="", status=200):
            fields = (ui.field("New password", "password", "password", autocomplete="new-password", autofocus=True)
                      + ui.field("Type it again", "confirm", "password", autocomplete="new-password"))
            html = ui.auth_page("Set your password", f"welcome, {name.split()[0].lower()}.",
                                f"Pick a password for {email}. You'll sign in with that email from now on.",
                                fields, "Save and sign in", action=f"{BASE}/join/{token}", error=error,
                                small=f"At least {team_auth.MIN_PASSWORD} characters. This link works once.")
            return Response(html, status, mimetype="text/html")

        if request.method == "GET":
            return form()
        password = request.form.get("password") or ""
        if password != (request.form.get("confirm") or ""):
            return form("Those two didn't match. Type the same password twice.", 400)
        member, problem = team_auth.accept_invite(session, token, password)
        if member is None:
            return form(problem, 400)
        session_token = team_auth.start_session(session, member)
    finally:
        session.close()
    return _set_cookie(redirect(BASE), session_token)


@team_bp.route(f"{BASE}/font/<name>")
def font(name):
    if name not in _FONTS:
        abort(404)
    resp = make_response(send_from_directory(_FONT_DIR, _FONTS[name], mimetype="font/ttf", max_age=30 * 86400))
    resp.headers["Cache-Control"] = "public, max-age=2592000, immutable"
    return resp


# ── the pages ─────────────────────────────────────────────────────────────────

def _days() -> int:
    return team_metrics.clamp_range(request.args.get("days"))


def _stamp(s) -> str:
    at = s["now"].replace(tzinfo=timezone.utc).astimezone(PT).strftime("%-I:%M %p").lower()
    return f"Numbers as of {at} Pacific; reload the page for newer ones. Counts only: nothing here names a person or shows a message."


def _render(active, headline, lede, body, s, path):
    html = ui.page(g.team_member["name"], active, headline, lede, body, days=s["days"],
                   default_days=team_metrics.DEFAULT_RANGE, path=path, stamp=_stamp(s))
    return Response(html, mimetype="text/html")


def _today_band(s) -> str:
    t = s["today"]
    items = (("people engaged", t["engaged"]), ("people texted", t["texted"]), ("new sign-ups", t["signups"]),
             ("meals logged", t["meals"]), ("workouts tracked", t["workouts"]))
    cells = "".join(f"<div><dt>{ui.escape(label)}</dt><dd>{ui.escape(ui.num(v))}</dd></div>" for label, v in items)
    return ('<section class="today" aria-label="Today so far"><h2>Today so far</h2>'
            f'<dl>{cells}</dl><img src="/static/team/cued-week.jpg" width="1100" height="869" alt=""></section>')


def _site_funnel(s, site) -> list[dict]:
    ev = site.get("events") or {}
    return [{"step": "Visitors", "count": site.get("visitors", 0)},
            {"step": "Opened the sign-up", "count": ev.get("signup-open", 0)},
            {"step": "Sent the form", "count": ev.get("signup-submit", 0)},
            {"step": "New accounts", "count": s["signups"]["n"]}]


@team_bp.route(BASE)
@team_required
def overview():
    days = _days()
    s = team_metrics.snapshot(days)
    site = umami.site_report(days)
    words = ui.span_words(days)
    e, p, f = s["engaged"], s["people"], s["funnel"]

    lead = ui.hero(
        f"People engaged, last {words}", ui.num(e["n"]),
        of=f'of {ui.num(e["of"])} people with an account ({ui.pct(e["n"], e["of"])})',
        change=ui.delta(e["n"], e["prev"], days), spark=e["series"],
        note="Engaged means they logged a meal, a set or a weigh-in, or texted us first. Answering one of our check-ins doesn't count on its own.")
    wk = s["week1"]
    waiting = f', {p["waitlist"]} on the waitlist' if p["waitlist"] else ""
    tiles = '<div class="tiles c7">' + "".join((
        ui.stat("People with an account", ui.num(p["live"]),
                note=f'{p["active"]} active, {p["quiet"]} quiet, {p["setup"]} still in setup{waiting}'),
        ui.stat(f"New sign-ups, last {words}", ui.num(s["signups"]["n"]),
                change=ui.delta(s["signups"]["n"], s["signups"]["prev"], days), spark=s["signups"]["series"]),
        ui.stat("Finished setup", ui.pct(f[2]["count"], f[0]["count"]),
                note=f'{f[2]["count"]} of the {f[0]["count"]} who signed up in these days' if f[0]["count"] else "No one signed up in these days"),
        ui.stat("Back in their second week", ui.pct(wk["engaged"], wk["of"]) if wk else "—",
                note=(f'{wk["engaged"]} of {wk["of"]} people who have had a second week, all time' if wk
                      else "No one has had a second week yet")),
    )) + "</div>"

    engaged_chart = ui.card(
        "People engaged each day", ui.line_chart(
            [{"name": "Engaged", "color": "s1", "values": e["series"]},
             {"name": "Logged something", "color": "s2", "values": e["logged_series"]}], s["day_keys"], what="people engaged"),
        hint="Everyone engaged that day, and how many of them logged a meal, a set or a weigh-in.", span="c8",
        more=("more on what people do", ui._with_days(f"{BASE}/product", days, team_metrics.DEFAULT_RANGE)))
    funnel = ui.card("From sign-up to using it", ui.funnel(f, callout=True),
                     hint="People who signed up in these days, and how far they have got so far.", span="c4")
    signup_chart = ui.card(
        "New sign-ups each day", ui.column_chart([{"name": "Sign-ups", "color": "s1", "values": s["signups"]["series"]}],
                                                 s["day_keys"], what="new sign-ups"), span="c6")
    site_link = ("more on the website", ui._with_days(f"{BASE}/website", days, team_metrics.DEFAULT_RANGE))
    if site.get("ok"):
        site_card = ui.card("From the website", ui.funnel(_site_funnel(s, site), empty="No visits in these days."),
                            hint="cued.fit in these days: visitors, the sign-up being opened and sent, and the accounts that came out.",
                            span="c6", more=site_link)
    else:
        site_card = ui.card("Where sign-ups came from", ui.bar_list(s["signups"]["sources"], share_of=s["signups"]["n"],
                                                                   empty="No one signed up in these days."),
                            hint="The button on cued.fit each new person signed up from.", span="c6", more=site_link)

    body = _today_band(s) + ui.grid(lead, tiles) + ui.grid(engaged_chart, funnel) + ui.grid(signup_chart, site_card)
    posters = umami.posters(site, limit=4)
    if posters:
        rows = [{**r, "note": f'{r["signups"]} signed up' if r["signups"] else "no sign-ups"} for r in posters]
        body += ui.grid(ui.card(
            "Posters", ui.bar_list(rows, limit=4, two_columns=True),
            hint="The printed posters, by how many times their QR code was scanned in these days, and how many of "
                 "those people sent the sign-up. The top four; the rest are on the website page.",
            span="c12", more=site_link))
    today = s["now"].replace(tzinfo=timezone.utc).astimezone(PT).strftime("%A, %B %-d")
    return _render("overview", "how cued is doing.", f"{today}. The numbers that matter most, then the detail on the other two pages.",
                   body, s, BASE)


@team_bp.route(f"{BASE}/product")
@team_required
def product():
    days = _days()
    s = team_metrics.snapshot(days)
    words = ui.span_words(days)
    e, p, h, r = s["engaged"], s["people"], s["habits"], s["reply"]

    def total(key, label, note):
        d = s[key]
        return ui.stat(f"{label}, last {words}", ui.num(d["n"]), change=ui.delta(d["n"], d["prev"], days),
                       note=note, spark=d["series"], span="c3")

    tiles = ui.grid(
        total("texts_in", "Texts from people", "Tapbacks not counted"),
        total("texts_out", "Texts from the coach", "Replies and check-ins that were delivered"),
        total("meals", "Meals logged", "By text or photo"),
        total("workouts", "Workouts tracked", "From the workout card or a text"))

    showed = [max(0, a - b) for a, b in zip(e["series"], e["logged_series"])]
    mix = ui.card(
        "Logged something or just showed up", ui.column_chart(
            [{"name": "Logged a meal, a set or a weigh-in", "color": "s1", "values": e["logged_series"]},
             {"name": "Showed up without logging", "color": "s2", "values": showed}], s["day_keys"], what="people engaged"),
        hint="People engaged each day, split by whether they logged anything. Showing up means texting first, opening a card or reacting.",
        span="c8")
    quiet_days = team_metrics.admin_console.QUIET_AFTER_D
    here = ui.card(
        "Who has an account right now", ui.segmented(
            [{"label": "Active", "count": p["active"], "color": "s1"},
             {"label": "Quiet", "count": p["quiet"], "color": "quiet"},
             {"label": "Still in setup", "count": p["setup"], "color": "s2"}])
        + f'<div class="defs"><p><b>Active</b> texted us in the last {quiet_days} days.</p>'
          f'<p><b>Quiet</b> finished setup but has not texted for longer than that.</p>'
          '<p><b>Still in setup</b> signed up and has not finished the first questions.</p></div>',
        hint=f'{ui.num(p["live"])} people today' + (f', plus {p["waitlist"]} on the waitlist' if p["waitlist"] else "") + ".", span="c4")

    texts = ui.card(
        "Texts each day", ui.line_chart(
            [{"name": "From people", "color": "s1", "values": s["texts_in"]["series"]},
             {"name": "From the coach", "color": "s2", "values": s["texts_out"]["series"]}], s["day_keys"], what="texts"),
        hint="How many, never what they say.", span="c6")
    logs = ui.card(
        "Meals and workouts each day", ui.column_chart(
            [{"name": "Meals", "color": "s1", "values": s["meals"]["series"]},
             {"name": "Workouts", "color": "s3", "values": s["workouts"]["series"]}], s["day_keys"], what="meals and workouts logged"),
        span="c6")

    weeks = s["cohort_weeks"]
    names = {"W0": "First week", "W1": "Week 2", "W2": "Week 3", "W4": "Week 5"}

    def cell(text):
        got = team_metrics._ratio(text)
        if not got or not got[1]:
            return "—"
        return Markup(f"{ui.pct(got[0], got[1])}<small>{got[0]} of {got[1]}</small>")

    def week_of(label):
        if label == "all activated":
            return "Everyone, all time"
        try:
            return datetime.strptime(label.replace("wk of ", "") + " 2000", "%b %d %Y").strftime("%b %-d")
        except ValueError:
            return label

    rows = [[week_of(c["label"]), c["users"]] + [cell(c.get(w.lower())) for w in weeks] for c in s["cohorts"]]
    back = ui.card(
        "Who comes back", ui.table(["Signed up the week of", "People"] + [names.get(w, w) for w in weeks], rows) if rows
        else '<p class="empty">No one has signed up yet.</p>',
        hint="Of the people who signed up each week, the share who were engaged in their first week and in the weeks after. "
             "A dash means that week hasn't finished for them yet. Always all time, whatever range is picked.", span="c7")
    answered = ui.pct(h["pings_answered"], h["pings"])
    habit_rows = [
        ["Days a week an engaged person is engaged (typical)", h["days_per_week"]],
        ["Engaged days that started with them, not us", h["unprompted"]],
        [f'Check-ins answered within {h["reply_min"]} minutes', answered],
        ["Coach's reply time, typical", ui.seconds(r["median"])],
        ["Coach's reply time, slowest 1 in 10", ui.seconds(r["p90"])],
    ]
    habits = ui.card(
        "Habits and speed", ui.table(None, habit_rows),
        hint=f'The first three look at the last {h["window_days"]} days; reply time covers the {ui.num(r["count"])} replies in the range picked.',
        span="")
    conn = ui.card("What people have connected", ui.bar_list(s["connections"], share_of=p["live"], empty="Nothing connected yet."),
                   hint="People with each one connected, and the share of everyone with an account.", span="")
    channel_parts = [{"label": c["label"], "count": c["count"], "color": ("s1" if c["label"] == "iMessage" else "s3" if c["label"] == "SMS" else "quiet")}
                     for c in s["channels"]]
    chan = ui.card("How the coach's texts went out", ui.segmented(channel_parts, empty="No texts sent in these days."),
                   hint=f"Delivered texts in the last {words}, by channel.", span="")
    side = f'<div class="stack c5">{habits}{conn}{chan}</div>'

    body = tiles + ui.grid(mix, here) + ui.grid(texts, logs) + ui.grid(back, side)
    return _render("product", "what people do with it.", "Texts, meals, workouts and who keeps coming back.", body, s, f"{BASE}/product")


@team_bp.route(f"{BASE}/website")
@team_required
def website():
    days = _days()
    s = team_metrics.snapshot(days)
    site = umami.site_report(days)
    words = ui.span_words(days)
    su = s["signups"]

    accounts = ui.card(
        "New accounts each day", ui.column_chart([{"name": "New accounts", "color": "s1", "values": su["series"]}],
                                                 s["day_keys"], what="new accounts"),
        hint=f'{ui.num(su["n"])} in the last {words}. {ui.num(su["referred"])} of them used a friend\'s code.', span="c7")
    buttons = ui.card("Which button they signed up from", ui.bar_list(su["sources"], share_of=su["n"], empty="No one signed up in these days."),
                      hint="Recorded by the backend when the sign-up arrives.", span="c5")
    lede = "Visits to cued.fit and how many turn into accounts."

    if not site.get("connected") or not site.get("ok"):
        if not site.get("connected"):
            title, text = "site traffic isn't connected yet.", (
                "Visits, where they came from and where the sign-up loses people are counted by Umami, the site's "
                "cookieless analytics. They will show here once it is connected to the backend. Until then this page "
                "shows what the backend sees itself: new accounts, and the button each one came from.")
        else:
            title, text = "couldn't reach the site's analytics.", (
                "Umami didn't answer just now, so visits and referrers are missing. This page tries again in a minute. "
                "New accounts below come from the backend and are up to date.")
        notice = (f'<section class="note-card"><div><h2>{ui.escape(title)}</h2><p>{ui.escape(text)}</p></div></section>')
        return _render("website", "who's finding cued.fit.", lede, notice + ui.grid(accounts, buttons), s, f"{BASE}/website")

    prev = site["prev"]
    flag = ""
    if site.get("stale"):
        flag = '<p class="flag">Umami could not be reached just now. These are the numbers from the last good read.</p>'
    elif site.get("errors"):
        flag = '<p class="flag">Part of the site data did not load this time, so a block or two may be empty.</p>'
    per_visit = (site["views"] / site["visits"]) if site["visits"] else None
    tiles = ui.grid(
        ui.stat(f"Visitors, last {words}", ui.num(site["visitors"]), change=ui.delta(site["visitors"], prev["visitors"], days),
                note="Different people, as best a cookieless count can tell", spark=site["visits_by_day"], span="c3"),
        ui.stat("Page views", ui.num(site["views"]), change=ui.delta(site["views"], prev["views"], days),
                note=f"{per_visit:.1f} pages a visit" if per_visit else "", spark=site["views_by_day"], span="c3"),
        ui.stat("Left after one page", f'{site["bounce_rate"]}%' if site["bounce_rate"] is not None else "—",
                change=ui.delta(site["bounce_rate"], prev["bounce_rate"], days, good="down", unit="pts"),
                note="Visits that saw one page and did nothing else", span="c3"),
        ui.stat("Time on the site, per visit", ui.seconds(site["visit_seconds"]),
                change=ui.delta(site["visit_seconds"], prev["visit_seconds"], days, unit="s"), span="c3"))
    visits = ui.card(
        "Visits each day", (ui.line_chart(
            [{"name": "Visits", "color": "s1", "values": site["visits_by_day"]},
             {"name": "Page views", "color": "s2", "values": site["views_by_day"]}], site["day_keys"], what="visits and page views")
            if site.get("has_series") else '<p class="empty">The day-by-day numbers did not load this time.</p>'), span="c8")
    to_signup = ui.card("From a visit to an account", ui.funnel(_site_funnel(s, site), empty="No visits in these days.", callout=True),
                        hint="Visitors are people; opening and sending are counted each time it happens. New accounts come from the backend.",
                        span="c4")
    lists = ui.grid(
        ui.card("Pages people looked at", ui.bar_list(site["pages"]), span="c6"),
        ui.card("Where visitors came from", ui.bar_list(site["referrers"], empty="No referring sites in these days."),
                hint="The site they were on before. Typed-in and in-app visits have none.", span="c6"))
    lists2 = ui.grid(
        ui.card("Countries", ui.bar_list(site["countries"], share_of=site["visitors"]), span="c6"),
        ui.card("Devices", ui.bar_list(site["devices"], share_of=site["visitors"]), span="c6"))
    first = site["steps"][0]["count"] if site["steps"] else 0
    step_rows = [{**r, "note": "" if i == 0 else ui.pct(r["count"], first)} for i, r in enumerate(site["steps"])]
    steps = ui.card("Where the sign-up loses people",
                    ui.bar_list(step_rows, limit=30, cls="steps", two_columns=True,
                                empty="No sign-up answers were recorded in these days."),
                    hint="How many times each question on the sign-up was answered, most answered first, with its share of the first one. "
                         "The drop from one bar to the next is where people stop.", span="c12")
    opened = ui.card("Which button opened the sign-up", ui.bar_list(site["sources"], empty="The sign-up wasn't opened in these days."), span="c6")
    labels = ui.card("Flyers and shared links", ui.bar_list(site["labels"], empty="No labelled links were opened in these days."),
                     hint="Visits that arrived with a label on the link, like the code on a printed flyer.", span="c6")

    body = flag + tiles + ui.grid(visits, to_signup) + lists + lists2 + ui.grid(steps) + ui.grid(opened, labels) + ui.grid(accounts, buttons)
    return _render("website", "who's finding cued.fit.", lede, body, s, f"{BASE}/website")
