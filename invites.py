"""
The invite flow (spec 2026-12-11): a personal link that carries the referral code.

Live 2026-12-10, user 128, twenty minutes after setup: "Send me a link to cued that I can send
to a friend so he can join too". She got a sentence naming the site and a code to pass on by
hand, and a link sent manually twelve minutes later. The friend then has to remember the code
until the last question of the sign-up form.

An invite is a nicer way in and nothing more (founder, 2026-12-11): no cap, no "you have N
invites", no reward. Those wait for pricing. Crediting is unchanged (referrals.credit_signup).

  GET /i/<code>            The link the coach sends: app.cued.fit/i/KATE1263. Served here, not by
                           the static site, because Messages builds the preview card from the
                           og: tags in the HTML it fetches, and those name the inviter. The page
                           then forwards to the site's invite screens (INVITE_SITE_URL?ref=CODE).
                           A code nobody has still forwards: the site says the invite isn't
                           active and shows the normal sign-up.
  GET /i/<code>/card.png   The card picture (invite_card.py), one per first name.
  GET /invite/<code>       JSON for the site's invite screens: whether the code is live and the
                           inviter's FIRST NAME. Nothing else about them leaves here.

  link_for_user            What the send_invite_link tool sends (agent_tools).
  inviter_first_name       Who invited this person, for their first text and setup context.
  notify_joined_sweep      One line to the inviter when a friend finishes setup, held through
                           their quiet hours, a workout and a hold, dropped when it is old.

INVITE_FLOW_ENABLED gates what the coach does (the tool, the name in the first text, the join
line). The three routes are always served, so a link that was sent keeps working.
"""
from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from flask import Blueprint, Response, jsonify, redirect, request

import config

logger = logging.getLogger("cued.invites")

invite_bp = Blueprint("invites", __name__)

LINK_MESSAGE_TYPE = "invite_link"
JOINED_MESSAGE_TYPE = "invite_joined"
SIGNUP_SOURCE = "invite"          # what the site's invite page posts as `source` on /waitlist

OG_DESCRIPTION = "A coach that texts you. No app, it lives in iMessage."
_MAX_NAME = 20


def _naive_utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def enabled() -> bool:
    """What the coach does with invites: the link tool, the inviter's name, the join line."""
    import referrals
    return referrals.enabled() and bool(getattr(config, "INVITE_FLOW_ENABLED", False))


# ─── names and links ───────────────────────────────────────────────────────────

def first_name(name: str | None) -> str | None:
    """The one name an invite ever shows: the first word, capitalised if they typed it flat.
    None when there is nothing name-like to show (the card and screens then say it plainly)."""
    parts = (name or "").strip().split()
    if not parts:
        return None
    first = parts[0].strip(",.;:!?\"'()")[:_MAX_NAME]
    if not any(ch.isalpha() for ch in first):
        return None
    return first.capitalize() if (first.islower() or first.isupper()) else first


def base_url() -> str:
    for attr in ("INVITE_LINK_BASE_URL", "CONNECT_LINK_BASE_URL", "INTEGRATIONS_BASE_URL"):
        v = (getattr(config, attr, "") or "").strip().rstrip("/")
        if v:
            return v
    return ""


def link_for_code(code: str) -> str:
    return f"{base_url()}/i/{code}"


def link_for_user(user_id: int) -> str | None:
    """This person's invite link, making their code if they have none. None for an unknown user."""
    import referrals
    code = referrals.ensure_code(user_id)
    return link_for_code(code) if code else None


def card_url(code: str) -> str:
    import invite_card
    return f"{base_url()}/i/{code}/card.png?v={invite_card.CARD_VERSION}"


def site_url(code: str | None) -> str:
    """Where the link forwards: the site's invite screens, carrying the code."""
    site = (getattr(config, "INVITE_SITE_URL", "") or "https://cued.fit/invite").strip()
    if not code:
        return site
    return f"{site}{'&' if '?' in site else '?'}ref={quote(code, safe='')}"


def inviter_for_code(raw_code: str | None) -> dict | None:
    """{"user_id", "code", "first_name"} for a code that belongs to a live account, else None.
    An archived or switched-off account's code is not an active invite."""
    import referrals
    from models import get_session, User
    code = referrals.normalize(raw_code)
    if not code:
        return None
    session = get_session()
    try:
        u = session.query(User).filter(User.referral_code == code).first()
        if u is None or u.archived_at is not None or u.active is False:
            return None
        return {"user_id": u.id, "code": code, "first_name": first_name(u.name)}
    finally:
        session.close()


def inviter_first_name(user) -> str | None:
    """The first name of whoever invited this person (credited at sign-up), or None. For their
    first text and their setup context: first name only, nothing else about the inviter."""
    rid = getattr(user, "referred_by_user_id", None)
    if not rid or not enabled():
        return None
    from models import get_session, User
    session = get_session()
    try:
        row = session.query(User.name, User.archived_at).filter(User.id == rid).first()
    finally:
        session.close()
    if not row or row[1] is not None:
        return None
    return first_name(row[0])


def opening_text(referral: dict | None, source: str | None) -> str | None:
    """What Messages opens pre-filled with on the invite page's last screen: "hey kate sent me".
    Only for a sign-up that came through the invite page AND was credited to someone with a
    name; everyone else keeps the default opener (None). No comma: Photon's link rejects one
    (photon.imessage_link)."""
    if not enabled() or (source or "") != SIGNUP_SOURCE or not (referral or {}).get("credited"):
        return None
    name = first_name((referral or {}).get("referrer"))
    return f"hey {name.lower()} sent me" if name else None


_OPENING_RE = re.compile(r"^hey,? [a-z][a-z'\-]{0,19} sent me[.!]?$")


def is_opening_text(text: str | None) -> bool:
    """True for the pre-filled opener above: a tap, not something they chose to say."""
    return bool(_OPENING_RE.match((text or "").strip().lower()))


def setup_context_line(user) -> str | None:
    """One line for the setup context of someone who came in off an invite."""
    try:
        name = inviter_first_name(user)
    except Exception as e:  # noqa: BLE001 — a context line must never break a turn
        logger.warning("INVITE_CONTEXT_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    if not name:
        return None
    return (f"Invited by: {name} (a friend who uses cued sent them the invite; your first text already said so. "
            f"The first name is all you know about {name}: say nothing else about them, and don't bring them up "
            f"again unless they do)")


# ─── the routes ────────────────────────────────────────────────────────────────

def _fetcher(user_agent: str | None) -> str:
    """'preview' for a link-preview fetch (Messages fetches the page as facebookexternalhit /
    Twitterbot to build the card), 'bot' for other crawlers, else 'browser' (someone tapped it)."""
    ua = (user_agent or "").lower()
    if "facebookexternalhit" in ua or "twitterbot" in ua or "facebot" in ua:
        return "preview"
    if any(k in ua for k in ("bot", "crawler", "spider", "slack", "whatsapp", "preview")) or not ua:
        return "bot"
    return "browser"


def _landing_page(code: str, inviter: dict | None) -> str:
    import invite_card
    name = inviter["first_name"] if inviter else None
    title = html.escape(invite_card.headline(name), quote=True)
    desc = html.escape(OG_DESCRIPTION, quote=True)
    dest = site_url(code)
    href = html.escape(dest, quote=True)
    image = html.escape(card_url(code), quote=True)
    url = html.escape(link_for_code(code), quote=True)
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{title}</title>"
        f"<meta property='og:title' content='{title}'>"
        f"<meta property='og:description' content='{desc}'>"
        "<meta property='og:site_name' content='Cued'>"
        "<meta property='og:type' content='website'>"
        f"<meta property='og:url' content='{url}'>"
        f"<meta property='og:image' content='{image}'>"
        f"<meta property='og:image:width' content='{invite_card.W}'>"
        f"<meta property='og:image:height' content='{invite_card.H}'>"
        "<meta name='twitter:card' content='summary_large_image'>"
        "<meta name=robots content=noindex>"
        f"<meta http-equiv=refresh content='0;url={href}'>"
        "<style>body{font:16px -apple-system,system-ui,sans-serif;margin:14vh auto;max-width:20rem;"
        "text-align:center;color:#0B0B0C;background:#F5EAE0;padding:0 1.5rem}h1{font-size:1.1rem;font-weight:600}"
        "a{color:#006EFD}</style>"
        f"<script>location.replace({json.dumps(dest)})</script></head><body>"
        f"<h1>{title}</h1><p><a href='{href}'>tap here if nothing happens</a></p></body></html>"
    )


@invite_bp.route("/i/<code>", methods=["GET"])
def invite_link(code: str):
    """The link itself: the preview-card tags for Messages, then on to the site's invite screens."""
    import referrals
    norm = referrals.normalize(code)
    if not norm:
        logger.info("INVITE_LINK_OPENED code=%r known=False shape=bad fetcher=%s", (code or "")[:32],
                    _fetcher(request.headers.get("User-Agent")))
        return redirect(site_url(None), code=302)
    inviter = None
    try:
        inviter = inviter_for_code(norm)
    except Exception as e:  # noqa: BLE001 — the link still forwards; the site shows the plain sign-up
        logger.warning("INVITE_LINK_LOOKUP_FAILED code=%s err=%s", norm, e)
    logger.info("INVITE_LINK_OPENED code=%s known=%s inviter=%s fetcher=%s", norm, inviter is not None,
                inviter["user_id"] if inviter else None, _fetcher(request.headers.get("User-Agent")))
    return Response(_landing_page(norm, inviter), mimetype="text/html",
                    headers={"Cache-Control": "no-store"})


@invite_bp.route("/i/<code>/card.png", methods=["GET"])
def invite_card_image(code: str):
    """The preview picture. A code nobody has gets the plain "You're invited" card, not a 404:
    a broken picture in someone's thread is worse than a generic one."""
    import invite_card
    name = None
    try:
        inviter = inviter_for_code(code)
        name = inviter["first_name"] if inviter else None
    except Exception as e:  # noqa: BLE001
        logger.warning("INVITE_CARD_LOOKUP_FAILED code=%r err=%s", (code or "")[:32], e)
    try:
        png = invite_card.render_png(name)
    except Exception as e:  # noqa: BLE001
        logger.error("INVITE_CARD_RENDER_FAILED code=%r err=%s", (code or "")[:32], e, exc_info=True)
        return Response("", status=404)
    return Response(png, mimetype="image/png", headers={"Cache-Control": "public, max-age=86400"})


@invite_bp.route("/invite/<code>", methods=["GET"])
def invite_lookup(code: str):
    """For the site's invite screens: is this code live, and the inviter's first name. That is
    all it says about anyone. An unknown code is a 200 with active=false (the site shows the
    normal sign-up with "this invite isn't active")."""
    try:
        inviter = inviter_for_code(code)
    except Exception as e:  # noqa: BLE001
        logger.error("INVITE_LOOKUP_FAILED code=%r err=%s", (code or "")[:32], e, exc_info=True)
        return jsonify({"status": "error", "message": "Couldn't check that invite right now."}), 500
    if inviter is None:
        resp = jsonify({"status": "ok", "active": False, "inviter": None, "code": None})
    else:
        resp = jsonify({"status": "ok", "active": True, "inviter": inviter["first_name"], "code": inviter["code"]})
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ─── telling the inviter a friend joined ───────────────────────────────────────

def _hold_reason(inviter, session, now: datetime) -> tuple[str, str] | None:
    """("drop" | "wait", why) when the join line must not go to this inviter now, else None."""
    if inviter is None or inviter.archived_at is not None or inviter.active is False:
        return "drop", "inviter_gone"
    if getattr(config, "STOP_OPTOUT_ENABLED", False) and getattr(inviter, "opted_out", False):
        return "drop", "opted_out"
    if (getattr(inviter, "waitlist_status", None) or "") == "pending":
        return "drop", "waitlisted"
    if (inviter.onboarding_step or 0) < 3:
        return "wait", "inviter_in_setup"      # a line here would land in their own setup
    try:
        import gone_quiet
        if gone_quiet.is_silent(inviter):
            return "wait", "gone_quiet"
    except Exception as e:  # noqa: BLE001 — a guard must never break the sweep
        logger.warning("INVITE_JOIN_GUARD_FAILED guard=gone_quiet user=%s err=%s", inviter.id, e)
    try:
        import ping_control
        if ping_control.active_hold(inviter, now):
            return "wait", "texts_on_hold"
    except Exception as e:  # noqa: BLE001
        logger.warning("INVITE_JOIN_GUARD_FAILED guard=hold user=%s err=%s", inviter.id, e)
    try:
        from heartbeat import _in_standing_quiet_hours
        if _in_standing_quiet_hours(inviter, now=now, session=session):
            return "wait", "quiet_hours"
    except Exception as e:  # noqa: BLE001
        logger.warning("INVITE_JOIN_GUARD_FAILED guard=quiet user=%s err=%s", inviter.id, e)
    if inviter.quiet_until and now < inviter.quiet_until:
        return "wait", "quiet_until"
    try:
        from workouts.session_ops import session_in_progress
        if session_in_progress(inviter.id, session=session, now=now):
            return "wait", "workout_in_progress"
    except Exception as e:  # noqa: BLE001
        logger.warning("INVITE_JOIN_GUARD_FAILED guard=workout user=%s err=%s", inviter.id, e)
    return None


def _names(names: list[str]) -> str:
    low = [n.lower() for n in names]
    if len(low) <= 2:
        return " and ".join(low)
    return ", ".join(low[:-1]) + " and " + low[-1]


def joined_text(friends: list[dict], now: datetime) -> str:
    """The one line: who joined, and how (off the link, or with the code they typed). No count,
    no reward, no "invites left"."""
    names = _names([f["name"] for f in friends])
    how = "off your link" if all(f["via_link"] for f in friends) else "with your code"
    fresh = all((now - f["completed_at"]) <= timedelta(minutes=90) for f in friends)
    return f"{names} {'just ' if fresh else ''}joined {how} \U0001F525"


def notify_joined_sweep(now: datetime | None = None) -> int:
    """Tell each inviter, once, that a friend finished setup. One line per inviter per sweep
    (two friends at once share it). Held while the inviter is asleep, mid-workout, on a hold or
    gone quiet; dropped once the news is INVITE_JOIN_NOTICE_MAX_AGE_HOURS old. Returns lines sent."""
    if not enabled():
        return 0
    from models import get_session, User
    from sms import send_sms
    now = now or _naive_utcnow()
    max_age = timedelta(hours=getattr(config, "INVITE_JOIN_NOTICE_MAX_AGE_HOURS", 36))
    session = get_session()
    sends: list[tuple[int, str, str, list[int]]] = []
    try:
        friends = (session.query(User)
                   .filter(User.referred_by_user_id.isnot(None), User.onboarding_step >= 3,
                           User.onboarding_completed_at.isnot(None),
                           User.invite_join_notified_at.is_(None), User.archived_at.is_(None))
                   .order_by(User.id).all())
        by_inviter: dict[int, list] = {}
        for f in friends:
            if now - f.onboarding_completed_at > max_age:
                f.invite_join_notified_at = now          # too old to be news; never announced late
                logger.info("INVITE_JOIN_NOTICE_DROPPED friend=%s inviter=%s reason=stale", f.id, f.referred_by_user_id)
                continue
            by_inviter.setdefault(f.referred_by_user_id, []).append(f)
        for inviter_id, group in by_inviter.items():
            inviter = session.get(User, inviter_id)
            held = _hold_reason(inviter, session, now)
            if held and held[0] == "drop":
                for f in group:
                    f.invite_join_notified_at = now
                logger.info("INVITE_JOIN_NOTICE_DROPPED friends=%s inviter=%s reason=%s",
                            [f.id for f in group], inviter_id, held[1])
                continue
            if held:
                logger.info("INVITE_JOIN_NOTICE_WAITING friends=%s inviter=%s reason=%s",
                            [f.id for f in group], inviter_id, held[1])
                continue
            named = [{"name": first_name(f.name), "via_link": (f.signup_source or "") == SIGNUP_SOURCE,
                      "completed_at": f.onboarding_completed_at, "id": f.id} for f in group]
            named = [n for n in named if n["name"]]
            for f in group:                              # stamped BEFORE the send: never said twice
                f.invite_join_notified_at = now
            if named and inviter.phone:
                sends.append((inviter.id, inviter.phone, joined_text(named, now), [n["id"] for n in named]))
        session.commit()
    except Exception as e:  # noqa: BLE001 — the sweep runs again in a few minutes
        session.rollback()
        logger.error("INVITE_JOIN_SWEEP_FAILED err=%s", e, exc_info=True)
        return 0
    finally:
        session.close()
    sent = 0
    for inviter_id, phone, text, friend_ids in sends:
        try:
            send_sms(phone, text, user_id=inviter_id, message_type=JOINED_MESSAGE_TYPE)
            sent += 1
            logger.info("INVITE_JOIN_NOTICE_SENT inviter=%s friends=%s", inviter_id, friend_ids)
        except Exception as e:  # noqa: BLE001
            logger.warning("INVITE_JOIN_NOTICE_SEND_FAILED inviter=%s friends=%s err=%s", inviter_id, friend_ids, e)
    return sent
