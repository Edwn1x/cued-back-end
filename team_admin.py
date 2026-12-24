"""/admin/team: who can sign in to the team dashboard (2026-12-22).

The founder's side of team_auth.py, inside the admin console and behind its password like
every other /admin page. Add a teammate by name and email and the page shows a one-time link
to pass on; they set their own password with it. "New link" makes another (a forgotten
password, or a link that ran out). "Remove access" signs them out everywhere at once and
"Give access back" undoes it. Links are shown once, here, and never stored or logged.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, redirect, request
from markupsafe import escape

import config
import team_auth
from admin_shell import explain, page
from models import TeamMember, TeamSession, get_session

logger = logging.getLogger(__name__)
team_admin_bp = Blueprint("team_admin", __name__)
PT = ZoneInfo("America/Los_Angeles")

CSS = """
.newlink{background:var(--accent-soft);border:1px solid color-mix(in srgb,var(--accent) 30%,transparent);border-radius:12px;padding:16px 20px;margin-bottom:24px}
.newlink h3{font-size:15px;font-weight:600;margin-bottom:6px}
.newlink p{font-size:13.5px;color:var(--text2);margin-bottom:10px;max-width:720px;line-height:1.5}
.newlink .row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.newlink input{flex:1;min-width:280px;height:36px;border:1px solid var(--border);background:var(--card);border-radius:8px;padding:0 12px;font-family:var(--mono);font-size:12.5px}
.add{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px}
.add input{height:36px;border:1px solid var(--border);background:var(--card);border-radius:8px;padding:0 12px;min-width:220px}
.add input:focus{outline:none;border-color:var(--accent)}
td .acts{display:flex;gap:6px;justify-content:flex-end}
td form{display:inline}
"""


def _pt(dt) -> str:
    return dt.replace(tzinfo=timezone.utc).astimezone(PT).strftime("%b %-d, %-I:%M %p") if dt else "never"


def _same_origin() -> bool:
    src = request.headers.get("Origin") or request.headers.get("Referer")
    if not src or src == "null":
        return not src
    return urlparse(src).netloc == request.host


def _live_link(m, now) -> bool:
    return bool(m.invite_token_hash and m.invite_expires_at and m.invite_expires_at > now)


def _render(session, *, link: tuple | None = None, error: str = "") -> str:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    # In the order they were added, and a row never moves. It used to put removed people last,
    # so "Give access back" swapped two rows under the cursor, and the next click, meant for
    # the teammate, made a password-reset link for the founder's own login (2026-12-23).
    members = session.query(TeamMember).order_by(TeamMember.created_at, TeamMember.id).all()
    signed_in = {mid for (mid,) in session.query(TeamSession.member_id).filter(TeamSession.expires_at > now).distinct().all()}

    top = ""
    if link:
        name, url = link
        top = (f'<div class="newlink"><h3>Link for {escape(name)}</h3>'
               f'<p>Send this to {escape(name)} yourself. It opens a page where they pick their own password, works once, and runs out in '
               f'{config.TEAM_INVITE_DAYS} days. <b>It is the only link that works for {escape(name)} now:</b> any link made for them before '
               'this one has stopped working, and making another will stop this one. It is shown only now, so copy it before you leave this page.</p>'
               f'<div class="row"><input id="tl" readonly value="{escape(url)}" aria-label="One-time link" onfocus="this.select()">'
               '<button class="btn primary" type="button" onclick="navigator.clipboard.writeText(document.getElementById(\'tl\').value);this.textContent=\'Copied\'">Copy link</button></div></div>')
    if error:
        top += f'<div class="notice">{escape(error)}</div>'
    if not config.TEAM_DASHBOARD_ENABLED:
        top += '<div class="notice">The team dashboard is switched off (TEAM_DASHBOARD_ENABLED). Logins stay on file, but its pages are a 404 for everyone.</div>'

    add = ('<div class="section"><div class="section-title">Add a teammate</div>'
           + explain("They get a login for the team dashboard only: numbers, no names, no messages, nothing they can send or change. "
                     "It does not open this console.")
           + '<form class="add" method="post" action="/admin/team/invite">'
             '<input name="name" placeholder="First name" required maxlength="100" aria-label="Name">'
             '<input name="email" type="email" placeholder="Email they will sign in with" required maxlength="200" aria-label="Email">'
             '<button class="btn primary" type="submit">Make their link</button></form></div>')

    def status(m):
        if m.disabled_at:
            return '<span class="badge badge-gray">access removed</span>'
        if not m.password_hash:
            if _live_link(m, now):
                return '<span class="badge badge-yellow">link made, not used yet</span>'
            return ('<span class="badge badge-red">link ran out</span>' if m.invite_expires_at
                    else '<span class="badge badge-red">needs a link</span>')
        has = ('<span class="badge badge-green">signed in</span>' if m.id in signed_in
               else '<span class="badge badge-blue">has a login</span>')
        # A reset link that is out but unused lets whoever opens it into this login: show it.
        return has + (' <span class="badge badge-yellow">reset link not used yet</span>' if _live_link(m, now) else "")

    def actions(m):
        def post(path, label, cls="", ask=""):
            # `ask` = a yes/no the browser puts first. Its text goes through json and then the
            # attribute escape, so a name can't break out of either.
            check = f' onsubmit="return confirm({escape(json.dumps(ask))})"' if ask else ""
            return (f'<form method="post" action="/admin/team/{m.id}/{path}"{check}>'
                    f'<button class="btn btn-mini {cls}" type="submit">{label}</button></form>')
        if m.disabled_at:
            return post("restore", "Give access back")
        # A new link stops the last one working, even if they have it open (how the first
        # teammate got stuck, 2026-12-23): say so before it happens, and say whose login it is.
        if m.password_hash:
            link = post("link", "Reset password link",
                        ask=f"Make a link that sets a new password for {m.name} ({m.email})? Whoever opens it gets into that login.")
        elif _live_link(m, now):
            link = post("link", "Replace their link",
                        ask=f"{m.name} already has a link that still works. Making a new one stops that one working, "
                            "even if they have it open right now. Make a new one anyway?")
        else:
            link = post("link", "New link")
        cancel = post("unlink", "Cancel link") if _live_link(m, now) else ""
        return link + cancel + post("remove", "Remove access", "warn")

    rows = "".join(
        f'<tr><td><b>{escape(m.name)}</b></td><td>{escape(m.email)}</td><td>{status(m)}</td>'
        f'<td class="nowrap">{escape(_pt(m.last_login_at))}</td><td class="nowrap">{escape(_pt(m.created_at))}</td>'
        f'<td><div class="acts">{actions(m)}</div></td></tr>' for m in members)
    table = (f'<div class="table-wrap"><table><tr><th>Who</th><th>Email</th><th>Status</th><th>Last signed in</th><th>Added</th><th></th></tr>{rows}</table></div>'
             if members else '<div class="empty">No one has a team login yet.</div>')
    people = ('<div class="section"><div class="section-title">Team logins'
              f'<span class="hint">{len([m for m in members if not m.disabled_at])} with access · '
              '<a href="' + config.TEAM_DASHBOARD_PATH + '" target="_blank" rel="noopener">open the team dashboard →</a></span></div>' + table + "</div>")
    return page("Team access", "team", top + add + people,
                subtitle=f"Who can sign in to the team dashboard at {config.TEAM_DASHBOARD_PATH}, which shows counts and charts and nothing about any one person",
                extra_css=CSS + ".nowrap{white-space:nowrap}")


@team_admin_bp.before_request
def _gate():
    if request.method == "POST" and not _same_origin():
        abort(403)


@team_admin_bp.route("/admin/team")
def team_access():
    session = get_session()
    try:
        return _render(session)
    finally:
        session.close()


def _link_response(session, member, token):
    url = f"{request.host_url.rstrip('/')}{config.TEAM_DASHBOARD_PATH}/join/{token}"
    resp = Response(_render(session, link=(member.name, url)), mimetype="text/html")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@team_admin_bp.route("/admin/team/invite", methods=["POST"])
def invite():
    session = get_session()
    try:
        member, token = team_auth.invite(session, request.form.get("email"), request.form.get("name") or "")
        if member is None:
            return Response(_render(session, error="That doesn't look like an email address."), 400, mimetype="text/html")
        if member.disabled_at:
            team_auth.set_disabled(session, member.id, False)
        logger.warning("ADMIN_ACTION team_invite member=%s", member.id)
        return _link_response(session, member, token)
    finally:
        session.close()


@team_admin_bp.route("/admin/team/<int:member_id>/link", methods=["POST"])
def new_link(member_id):
    session = get_session()
    try:
        existing = session.get(TeamMember, member_id)
        if existing is None or existing.disabled_at:
            abort(404)
        member, token = team_auth.invite(session, existing.email)
        logger.warning("ADMIN_ACTION team_new_link member=%s", member_id)
        return _link_response(session, member, token)
    finally:
        session.close()


@team_admin_bp.route("/admin/team/<int:member_id>/<any(remove, restore, unlink):what>", methods=["POST"])
def access(member_id, what):
    session = get_session()
    try:
        done = (team_auth.cancel_invite(session, member_id) if what == "unlink"
                else team_auth.set_disabled(session, member_id, what == "remove"))
        if done is None:
            abort(404)
        logger.warning("ADMIN_ACTION team_%s member=%s", what, member_id)
    finally:
        session.close()
    return redirect("/admin/team")
