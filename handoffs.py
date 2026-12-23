"""
Things the coach hands them that live outside the thread: a page, an email draft, a calendar event.

A text thread is the wrong place for three things a college assistant gets asked for all the time:

  - a long answer they will keep or copy (a study plan, a script, a grocery list): it went out as six bubbles
  - an email to a TA or a professor: the coach drafted it in the thread and they had to copy it out by hand
    (production 2026-12-03, user 56: "message ur TA rn" … "okay wait so can u help me draft a google doc")
  - a date on their calendar when they have not connected one: there was no way to give them the event at all

Each becomes ONE link in the thread, opened where they already are:

  make_page       a clean page with the content and a copy button
  draft_email     the draft, with "Open in Mail" (their own mail app, their own address) and a copy button
  calendar_link   the event, with "Add to Calendar" (an .ics file: Apple Calendar, Outlook) and a Google link

Nothing here sends anything for them or touches an account: they tap, their own app opens, they decide.
The link is an unguessable token (not their user id), the page is marked not-for-indexing, and what is stored is
only what the coach wrote. HANDOFFS_ENABLED off = no tools, and the routes answer 404.
"""
from __future__ import annotations

import html
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, jsonify

import config
from models import Handoff, User, get_session

logger = logging.getLogger("cued.handoffs")
handoff_bp = Blueprint("handoffs", __name__)

KINDS = ("page", "email", "event")
PAGE_MESSAGE_TYPE = "handoff_page"
FILE_MESSAGE_TYPE = "calendar_file"
DATES_MAX = 12                  # in one calendar file: a finals week or a season of appointments, not a semester
TITLE_MAX = 120
CONTENT_MAX = 12000             # a long study plan fits; a book does not
PER_DAY_MAX = 12                # per person: a runaway loop cannot fill the table
_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


def enabled() -> bool:
    return bool(getattr(config, "HANDOFFS_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _base() -> str:
    return (getattr(config, "HANDOFFS_BASE_URL", "") or config.STAT_CARD_BASE_URL or config.INTEGRATIONS_BASE_URL).rstrip("/")


def url_for(token: str) -> str:
    return f"{_base()}/h/{token}"


def _tz(user) -> ZoneInfo:
    try:
        return ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    except Exception:  # noqa: BLE001
        return ZoneInfo("America/Los_Angeles")


# ── create ───────────────────────────────────────────────────────────────────

def create(user_id: int, kind: str, title: str, payload: dict) -> dict:
    """Store one and return {"url", "token"} or {"error"}. Never raises on bad input."""
    if kind not in KINDS:
        return {"error": f"kind must be one of {', '.join(KINDS)}"}
    title = " ".join((title or "").split())[:TITLE_MAX]
    if not title:
        return {"error": "a title is required: a few words saying what this is"}
    session = get_session()
    try:
        if session.get(User, user_id) is None:
            return {"error": "user not found"}
        today = (session.query(Handoff.id)
                 .filter(Handoff.user_id == user_id, Handoff.created_at >= _utcnow() - timedelta(hours=24)).count())
        if today >= PER_DAY_MAX:
            return {"error": f"{PER_DAY_MAX} links already made for them in the last day: put this one in the thread instead"}
        row = Handoff(user_id=user_id, kind=kind, token=secrets.token_urlsafe(12), title=title, payload=payload)
        session.add(row)
        session.commit()
        logger.info("HANDOFF_CREATED user=%s kind=%s id=%s", user_id, kind, row.id)
        return {"url": url_for(row.token), "token": row.token}
    finally:
        session.close()


# ── tools ────────────────────────────────────────────────────────────────────

MAKE_PAGE_TOOL = {
    "name": "make_page",
    "description": (
        "Put a LONG answer on its own page and get one link for it, instead of sending it as a wall of bubbles. Use "
        "it when what they asked for is something they will keep, follow or copy: a study plan, a week of meals, a "
        "grocery list, a script, a packing list, a set of notes, a draft of anything longer than a few lines. Write "
        "the whole thing in `content` (plain text; a line starting with '# ' is a heading, '- ' is a list item). "
        "Then send ONE short line with the link from the result. Do not also paste the content into the thread. "
        "Not for a short answer, a workout (that is the card), or their numbers (that is a stat card). "
        "When what is on the page comes with ONE dated thing they should not lose (the exam you looked up, the "
        "deadline, the appointment), pass it as `event` and the page gets an add-to-calendar button under the "
        "content; the result tells you what that button does for them, so say only that. Then do not also ask "
        "about the calendar in the thread: the button is the ask. No `event` for a page with no date in it."),
    "input_schema": {"type": "object", "properties": {
        "title": {"type": "string", "description": "a few words: what this is ('Finals week study plan')"},
        "content": {"type": "string", "description": "the full text of the page"},
        "event": {"type": "object", "description": "optional: the one dated thing this page is about, for its add-to-calendar button",
                  "properties": {
                      "title": {"type": "string", "description": "the event's name, as it should read on a calendar"},
                      "start_local": {"type": "string", "description": "YYYY-MM-DDTHH:MM in their local time, or YYYY-MM-DD for an all-day item (a due date)"},
                      "end_local": {"type": "string", "description": "same format; left out, a timed event is one hour"},
                      "location": {"type": "string"},
                      "notes": {"type": "string"}},
                  "required": ["title", "start_local"]}},
        "required": ["title", "content"]},
}
DRAFT_EMAIL_TOOL = {
    "name": "draft_email",
    "description": (
        "Write an email FOR them to send, and get one link that opens it in their own mail app with the subject and "
        "body filled in. Use it whenever the next step is an email they need to write: to a TA or professor "
        "(missed class, extension, regrade), an advisor, a recruiter, a landlord, a gym. You never send it and you "
        "cannot see their inbox: they tap, read it, and press send themselves. Write it the way THEY would write to "
        "that person: polite, short, specific, no filler. Leave `to` out when you do not know the address; they add "
        "it. Then send ONE short line with the link from the result; do not paste the draft into the thread."),
    "input_schema": {"type": "object", "properties": {
        "to": {"type": "string", "description": "the recipient's address, only if they gave it or it is on a page you read"},
        "subject": {"type": "string"},
        "body": {"type": "string", "description": "the full email, greeting to sign-off, with their first name at the end"}},
        "required": ["subject", "body"]},
}
CALENDAR_LINK_TOOL = {
    "name": "calendar_link",
    "description": (
        "Get a dated thing onto their OWN calendar app (Apple Calendar, Google, Outlook) with a tap. In iMessage it "
        "goes out as the calendar file itself, right after your reply; otherwise you get a link to send. The result "
        "says which. Use it for someone whose calendar is NOT connected, when a dated thing comes up they should not "
        "lose: an exam, a due date, an appointment, office hours, a session they planned. Several at once (a finals "
        "week) go in one call, the rest in `also`. If their Google Calendar IS connected, use create_calendar_event "
        "instead. Times are in THEIR local time; a bare hour with no am or pm is a question to ask first."),
    "input_schema": {"type": "object", "properties": {
        "title": {"type": "string", "description": "the event's name, as it should read on a calendar"},
        "start_local": {"type": "string", "description": "YYYY-MM-DDTHH:MM in their local time, or YYYY-MM-DD for an all-day item (a due date)"},
        "end_local": {"type": "string", "description": "same format; left out, a timed event is one hour"},
        "location": {"type": "string"},
        "notes": {"type": "string", "description": "anything worth having on the event: the room, what to bring"},
        "also": {"type": "array", "maxItems": DATES_MAX - 1, "description": "more dates for the same file, each with its own title and start_local",
                 "items": {"type": "object", "properties": {
                     "title": {"type": "string"}, "start_local": {"type": "string"}, "end_local": {"type": "string"},
                     "location": {"type": "string"}, "notes": {"type": "string"}}, "required": ["title", "start_local"]}}},
        "required": ["title", "start_local"]},
}


def tools() -> list[dict]:
    return [MAKE_PAGE_TOOL, DRAFT_EMAIL_TOOL, CALENDAR_LINK_TOOL] if enabled() else []


_SEND_IT = "Send them that link in your reply with ONE short line saying what it is. Do not paste the content into the thread as well."


def handle_make_page(user_id: int, tool_input: dict, **_kw) -> str:
    if not enabled():
        return "error: not switched on"
    ti = tool_input or {}
    content = (ti.get("content") or "").strip()
    if len(content) < 40:
        return "error: that is short enough to just text: send it in the thread"
    if len(content) > CONTENT_MAX:
        return f"error: too long for one page ({len(content)} characters; {CONTENT_MAX} at most). Cut it down or split it by topic"
    payload, event_note = {"content": content}, ""
    if ti.get("event"):
        session = get_session()
        try:
            user = session.get(User, user_id)
            if user is None:
                return "error: user not found"
            tz = _tz(user)
        finally:
            session.close()
        ev = _event_payload(ti["event"] if isinstance(ti["event"], dict) else {}, tz)
        if isinstance(ev, str):
            return f"error: the page's event: {ev}"
        payload["event"] = ev
        event_note = " " + _button_fact(user_id)
    r = create(user_id, "page", ti.get("title"), payload)
    if "error" in r:
        return f"error: {r['error']}"
    # With the extension on iMessage the page goes as a card right after the reply and opens IN the
    # thread (in_thread.py); otherwise the coach pastes the link, as before.
    if config.PAGE_CARDS_ENABLED:
        import in_thread
        session = get_session()
        try:
            user = session.get(User, user_id)
            ready = bool(user) and (user.onboarding_step or 0) >= 3 and in_thread.extension_ready(user)
            title = " ".join((ti.get("title") or "").split())[:TITLE_MAX]
        finally:
            session.close()
        if ready and in_thread.queue_page(user_id, r["url"], caption=title or "your page", subcaption="tap to open",
                                          message_type=PAGE_MESSAGE_TYPE):
            logger.info("HANDOFF_PAGE_QUEUED_AS_CARD user=%s", user_id)
            return ("ok: the page is ready and goes out as its own bubble right after your reply, a card that opens "
                    "it right inside the thread. ONE short line saying what it is; no link, and don't paste the content."
                    + event_note)
    return f"ok: the page is ready at {r['url']} . {_SEND_IT}{event_note}"


def handle_draft_email(user_id: int, tool_input: dict, **_kw) -> str:
    if not enabled():
        return "error: not switched on"
    ti = tool_input or {}
    subject = " ".join((ti.get("subject") or "").split())[:TITLE_MAX]
    body = (ti.get("body") or "").strip()
    to = (ti.get("to") or "").strip()
    if not subject or len(body) < 20:
        return "error: an email needs a subject and a body"
    if len(body) > 4000:
        return "error: too long for an email they will actually send (4000 characters at most). Cut it down"
    if to and not _EMAIL_RE.match(to):
        return f"error: {to!r} is not an email address. Leave `to` out and they will add it"
    r = create(user_id, "email", subject, {"to": to or None, "subject": subject, "body": body})
    if "error" in r:
        return f"error: {r['error']}"
    who = f" to {to}" if to else " (no address on it: they add the recipient)"
    return (f"ok: the draft{who} is ready at {r['url']} . It opens in their own mail app; you have not sent anything "
            f"and cannot. {_SEND_IT}")


def _parse_when(value: str, tz: ZoneInfo):
    """('date', date) for YYYY-MM-DD, ('time', naive UTC datetime) for a local date and time, or None."""
    s = (value or "").strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return "date", datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return "time", datetime.strptime(s, fmt).replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            continue
    return None


def _event_payload(ti: dict, tz: ZoneInfo):
    """One event as stored: {title, all_day, start, end, tz, location, notes} — or an error string. Timed
    events keep naive UTC; an all-day one keeps dates with an EXCLUSIVE end (what .ics and Google both take)."""
    title = " ".join((ti.get("title") or "").split())[:TITLE_MAX]
    if not title:
        return "the event needs a title"
    start = _parse_when(ti.get("start_local"), tz)
    if start is None:
        return "start_local must be YYYY-MM-DDTHH:MM (their local time) or YYYY-MM-DD for an all-day item"
    end = _parse_when(ti.get("end_local"), tz) if ti.get("end_local") else None
    if ti.get("end_local") and (end is None or end[0] != start[0]):
        return "end_local must be in the same format as start_local"
    if start[0] == "date":
        last = end[1] if end else start[1]
        if last < start[1]:
            return "the end is before the start"
        payload = {"all_day": True, "start": start[1].isoformat(), "end": (last + timedelta(days=1)).isoformat()}
    else:
        stop = end[1] if end else start[1] + timedelta(hours=1)
        if stop <= start[1]:
            return "the end is not after the start"
        if stop - start[1] > timedelta(days=14):
            return "that event is longer than two weeks: check the dates"
        payload = {"all_day": False, "start": start[1].isoformat(), "end": stop.isoformat()}
    payload.update(title=title, tz=str(tz), location=" ".join((ti.get("location") or "").split())[:200] or None,
                   notes=(ti.get("notes") or "").strip()[:1000] or None)
    return payload


# ── the add-to-calendar button: what it does depends on one fact ─────────────
# Their Google Calendar connected with add access → the button adds the event itself (their tap is the
# yes; handoff_add below). Otherwise it is the hand-off it always was: an .ics for their own calendar app
# and a Google link. The coach is told which, so it never promises the wrong one.

def can_add_direct(user_id: int) -> bool:
    if not getattr(config, "CALENDAR_WRITE_ENABLED", False):
        return False
    from integrations import base, gcal
    session = get_session()
    try:
        integ = base.get_integration(session, user_id, "gcal")
        return bool(integ and integ.status == "connected" and gcal.WRITE_SCOPE in (integ.scopes or "").split())
    finally:
        session.close()


def _button_fact(user_id: int) -> str:
    if can_add_direct(user_id):
        return ("Its 'Add to my calendar' button adds it to their google calendar in one tap. Nothing is on their "
                "calendar until they tap it, so do not say it is added and do not add it yourself as well.")
    return ("Its 'Add to Calendar' button opens their own calendar app with the event filled in. Nothing is on "
            "their calendar until they tap it and confirm there.")


def _event_of(row):
    """(title, event payload) for a row that carries an event — an event link, or a page with one — else None."""
    p = row.payload or {}
    if row.kind == "event":
        return row.title or "", p
    if row.kind == "page" and isinstance(p.get("event"), dict):
        return p["event"].get("title") or row.title or "", p["event"]
    return None


def _events_of(row) -> list[tuple[str, dict]]:
    """Every (title, event) on the row: the one it is for, then the others that share its file."""
    title, p = _event_of(row)
    return [(title, p)] + [(x.get("title") or "", x) for x in p.get("also") or []]


def handle_calendar_link(user_id: int, tool_input: dict, **_kw) -> str:
    if not enabled():
        return "error: not switched on"
    ti = tool_input or {}
    title = " ".join((ti.get("title") or "").split())[:TITLE_MAX]
    if not title:
        return "error: the event needs a title"
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return "error: user not found"
        tz = _tz(user)
    finally:
        session.close()
    payload = _event_payload(ti, tz)
    if isinstance(payload, str):
        return f"error: {payload}"
    payload.pop("title", None)                       # an event row's title is the row's own
    also = [x for x in (ti.get("also") or []) if isinstance(x, dict)][:DATES_MAX - 1]
    if also:
        if can_add_direct(user_id):
            return "error: their Google Calendar is connected: add each one with create_calendar_event"
        payload["also"] = [_event_payload(x, tz) for x in also]
        for x, got in zip(also, payload["also"]):
            if isinstance(got, str):
                return f"error: '{x.get('title') or 'one of the dates'}': {got}. Nothing was made: fix it and call again with all of them"
    r = create(user_id, "event", title, payload)
    if "error" in r:
        return f"error: {r['error']}"
    if _as_file(user_id):
        from agent_tools import _TURN_STATE
        st = _TURN_STATE.setdefault(user_id, {"reacted": False, "reply_to": None})
        st.setdefault("after_reply", []).append((r["token"], FILE_MESSAGE_TYPE))
        dates = "; ".join(f"{t}, {_when(p)}" for t, p in [(title, payload)] + [(p["title"], p) for p in payload.get("also") or []])
        if not _easier(user_id):
            return (f"ok: a calendar file goes out as its own bubble right after your reply, with: {dates}. They tap it and "
                    "choose Add. Nothing is on their calendar until they do, so don't say it is added. Your reply is one "
                    "short line saying what it is; no link")
        return (f"ok: a calendar file goes out as its own bubble right after your reply, with: {dates}. Nothing is on "
                "their calendar until they add it, so don't say it is added. Your reply is one short line saying what "
                "it is and how to add it: tap the file, then Add. No link." + _connect_offer(user_id))
    return (f"ok: the add-to-calendar link is ready at {r['url']} . {_button_fact(user_id)} {_SEND_IT}"
            + _connect_offer(user_id))


CONNECT_OFFER_KEY = "calendar_connect_offered"


def _easier(user_id) -> bool:
    """The 2026-12-22 calendar-file changes (the wording, the file's name, the connect offer) are on for them:
    CALENDAR_CONNECT_OFFER_ENABLED for everyone, or the trial list (trial.py)."""
    import trial
    return trial.on("CALENDAR_CONNECT_OFFER_ENABLED", user_id)


def _connect_offer(user_id: int) -> str:
    """Once per person, the first time they want something on a calendar the coach can't write to: the offer to
    connect Google Calendar, after which it adds things itself, no file and no tap (founder 2026-12-22: a file they
    have to open and add is the fallback; the connection is the easy way). Nothing when Google Calendar is off,
    when a calendar of theirs is already connected, or when it was offered before."""
    if not _easier(user_id) or not getattr(config, "GCAL_ENABLED", False):
        return ""
    from sqlalchemy.orm.attributes import flag_modified
    from integrations import base
    session = get_session()
    try:
        user = session.get(User, user_id)
        integ = base.get_integration(session, user_id, "gcal")
        seen = dict(getattr(user, "features_introduced", None) or {}) if user is not None else {}
        if user is None or (integ is not None and integ.status == "connected") or seen.get(CONNECT_OFFER_KEY):
            return ""
        seen[CONNECT_OFFER_KEY] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        user.features_introduced = seen
        flag_modified(user, "features_introduced")
        session.commit()
    finally:
        session.close()
    return (" This is the first time they've wanted something on a calendar. In the same reply, ask once in a few "
            "words whether they use Google Calendar: if they connect it, you can put things straight on it from now "
            "on, nothing to tap. If they say yes, send_connect_link with gcal. Don't ask again.")


# ── the calendar file, in the thread ─────────────────────────────────────────
# Founder, 2026-12-20: frictionless. A link was three steps (open the page, tap the button, tap Add) and in the two
# weeks it existed nobody got one. In iMessage the file itself is the bubble: tap, Add.

def _as_file(user_id: int) -> bool:
    """The file, when their thread can carry one and their own calendar is the only way in. Mid-setup nothing is
    queued behind a reply (app.py sends setup turns on their own path), so there it stays a link."""
    if not config.CALENDAR_FILE_ENABLED or can_add_direct(user_id):
        return False
    import sms
    session = get_session()
    try:
        user = session.get(User, user_id)
        ready = user is not None and (user.onboarding_step or 0) >= 3
    finally:
        session.close()
    return ready and sms._resolve_channel(user_id) == "imessage"


def send_calendar_file(user_id: int, token: str) -> bool:
    """The file as its own bubble; the link in words when the file can't go (the reply already said one is coming)."""
    import sms
    session = get_session()
    try:
        row = session.query(Handoff).filter(Handoff.token == token, Handoff.user_id == user_id).first()
        user = session.get(User, user_id)
        if row is None or user is None or not user.phone:
            return False
        phone, data, events = user.phone, ics_for(row).encode("utf-8"), _events_of(row)
    finally:
        session.close()
    name = (file_name([t for t, _p in events]) if _easier(user_id)
            else (re.sub(r"[^A-Za-z0-9]+", "-", events[0][0]).strip("-")[:40] or "event") + ".ics")
    try:
        sid = sms._send_imessage_attachment(phone, data, name, "text/calendar")
    except Exception as e:  # noqa: BLE001
        if "dispatch may have completed" not in str(e).lower():
            logger.warning("CALENDAR_FILE_SEND_FAILED user=%s err=%s — link instead", user_id, e)
            sms.send_sms(phone, url_for(token), user_id=user_id, message_type=PAGE_MESSAGE_TYPE)
            return False
        sid = None                                   # it usually landed: a second copy is worse
    sms._log_message(user_id, "[sent calendar file: " + "; ".join(f"{t}, {_when(p)}" for t, p in events) + "]",
                     FILE_MESSAGE_TYPE, channel="imessage", provider_sid=sid, delivery_status="sent")
    logger.info("CALENDAR_FILE_SENT user=%s dates=%d", user_id, len(events))
    return True


# ── the .ics file ────────────────────────────────────────────────────────────

def file_name(titles: list[str]) -> str:
    """What the bubble is called, in words: "Dentist.ics"; several dates, "Dentist and 2 more.ics". Before
    2026-12-22 it was "Cued-test-first-date.ics", which read like a document, not an event to add."""
    first = " ".join(re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", (titles or [""])[0]).split())
    if len(first) > 40:                              # a long title ends at a whole word
        first = first[:41].rsplit(" ", 1)[0] if " " in first[20:41] else first[:40]
    first = first.strip(" .") or "Event"
    more = len(titles) - 1
    return f"{first} and {more} more.ics" if more > 0 else f"{first}.ics"


def _ics_text(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: lines over 75 octets are folded with CRLF + a space."""
    raw, out, cur = line.encode("utf-8"), [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > (75 if not out else 74):
            out.append(cur)
            cur = b""
        cur += b
    out.append(cur)
    return "\r\n ".join(x.decode("utf-8") for x in out) if len(raw) > 75 else line


def ics_for(row) -> str:
    stamp = (row.created_at or _utcnow()).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Cued//Coach//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for i, (title, p) in enumerate(_events_of(row)):
        lines += _vevent(row.token + (f"-{i}" if i else ""), stamp, title, p)
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"


def _vevent(uid: str, stamp: str, title: str, p: dict) -> list[str]:
    lines = ["BEGIN:VEVENT", f"UID:{uid}@cued.fit", f"DTSTAMP:{stamp}"]
    if p.get("all_day"):
        lines += [f"DTSTART;VALUE=DATE:{p['start'].replace('-', '')}", f"DTEND;VALUE=DATE:{p['end'].replace('-', '')}"]
    else:
        s, e = datetime.fromisoformat(p["start"]), datetime.fromisoformat(p["end"])
        lines += [f"DTSTART:{s.strftime('%Y%m%dT%H%M%SZ')}", f"DTEND:{e.strftime('%Y%m%dT%H%M%SZ')}"]
    lines.append(f"SUMMARY:{_ics_text(title)}")
    if p.get("location"):
        lines.append(f"LOCATION:{_ics_text(p['location'])}")
    if p.get("notes"):
        lines.append(f"DESCRIPTION:{_ics_text(p['notes'])}")
    return lines + ["END:VEVENT"]


def google_link(row) -> str:
    title, p = _event_of(row)
    if p.get("all_day"):
        dates = f"{p['start'].replace('-', '')}/{p['end'].replace('-', '')}"
    else:
        s, e = datetime.fromisoformat(p["start"]), datetime.fromisoformat(p["end"])
        dates = f"{s.strftime('%Y%m%dT%H%M%SZ')}/{e.strftime('%Y%m%dT%H%M%SZ')}"
    q = f"action=TEMPLATE&text={quote(title)}&dates={dates}"
    if p.get("location"):
        q += f"&location={quote(p['location'])}"
    if p.get("notes"):
        q += f"&details={quote(p['notes'])}"
    return "https://calendar.google.com/calendar/render?" + q


def mailto_link(payload: dict) -> str:
    to = quote(payload.get("to") or "", safe="@.")
    return f"mailto:{to}?subject={quote(payload.get('subject') or '')}&body={quote(payload.get('body') or '')}"


def when_text(row) -> str:
    return _when(_event_of(row)[1])


def _when(p: dict) -> str:
    if p.get("all_day"):
        from datetime import date
        s, e = date.fromisoformat(p["start"]), date.fromisoformat(p["end"]) - timedelta(days=1)
        one = s.strftime("%A, %B %-d")
        return one if e == s else f"{one} to {e.strftime('%A, %B %-d')}"
    try:
        tz = ZoneInfo(p.get("tz") or "America/Los_Angeles")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("America/Los_Angeles")
    s = datetime.fromisoformat(p["start"]).replace(tzinfo=timezone.utc).astimezone(tz)
    e = datetime.fromisoformat(p["end"]).replace(tzinfo=timezone.utc).astimezone(tz)

    def clock(d):
        return d.strftime("%-I:%M %p").replace(":00 ", " ").lower()
    day = s.strftime("%A, %B %-d")
    return f"{day}, {clock(s)} to {clock(e)}" if e.date() == s.date() else f"{day}, {clock(s)} to {e.strftime('%A, %B %-d')}, {clock(e)}"


# ── the page ─────────────────────────────────────────────────────────────────

_CSS = """
:root{color-scheme:light dark}
body{margin:0;font:17px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#f6f5f2;color:#1c1c1a}
main{max-width:640px;margin:0 auto;padding:28px 20px 64px}
h1{font-size:24px;line-height:1.25;margin:0 0 4px}
h2{font-size:19px;margin:26px 0 6px}
p{margin:10px 0;white-space:pre-wrap}
ul{margin:8px 0 8px 22px;padding:0}
li{margin:4px 0}
.meta{color:#6b6a65;font-size:14px;margin:0 0 20px}
.field{color:#6b6a65;font-size:14px;margin:14px 0 2px}
.box{background:#fff;border:1px solid #e3e1da;border-radius:12px;padding:14px 16px;white-space:pre-wrap}
.row{display:flex;gap:10px;flex-wrap:wrap;margin:22px 0 0}
a.btn,button.btn{appearance:none;border:0;border-radius:12px;padding:13px 18px;font:inherit;font-weight:600;text-decoration:none;cursor:pointer}
h2.ev{font-size:19px;margin:30px 0 10px}
.added{font-weight:600;margin:16px 0 0}
.primary{background:#1c1c1a;color:#fff}
.plain{background:#e6e3db;color:#1c1c1a}
@media (prefers-color-scheme:dark){body{background:#161615;color:#f1f0ec}.box{background:#1f1f1d;border-color:#33322f}
.primary{background:#f1f0ec;color:#161615}.plain{background:#2c2b28;color:#f1f0ec}.meta,.field{color:#a3a29c}}
"""
_COPY_JS = """
function cp(id,btn){var t=document.getElementById(id).innerText;
(navigator.clipboard?navigator.clipboard.writeText(t):Promise.reject()).then(function(){btn.innerText='Copied'},
function(){var r=document.createRange();r.selectNodeContents(document.getElementById(id));var s=getSelection();s.removeAllRanges();s.addRange(r);btn.innerText='Selected: copy it'})}
"""
_ADD_JS = """
function addCal(btn,u){btn.disabled=true;btn.innerText='Adding…';
function fb(){btn.style.display='none';document.getElementById('calfb').style.display='';
document.getElementById('calnote').innerText="Couldn't add it from here. Use one of these instead."}
fetch(u,{method:'POST'}).then(function(r){return r.json()}).then(function(d){
if(d&&d.ok){btn.innerText='Added to your calendar ✓';document.getElementById('calnote').innerText='It is on your Google Calendar.'}
else{fb()}},fb)}
"""


def render_content(text: str) -> str:
    """Plain text → HTML. '# ' is a heading, '- ' / '* ' a list item, everything else a paragraph. All escaped."""
    out, para, items = [], [], []

    def flush():
        if para:
            out.append("<p>" + html.escape("\n".join(para)) + "</p>")
            para.clear()
        if items:
            out.append("<ul>" + "".join(f"<li>{html.escape(i)}</li>" for i in items) + "</ul>")
            items.clear()
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            flush()
        elif re.match(r"^#{1,3}\s+\S", line):
            flush()
            out.append("<h2>" + html.escape(re.sub(r"^#{1,3}\s+", "", line)) + "</h2>")
        elif re.match(r"^\s*[-*•]\s+\S", line):
            if para:
                flush()
            items.append(re.sub(r"^\s*[-*•]\s+", "", line))
        else:
            if items:
                flush()
            para.append(line)
    flush()
    return "\n".join(out)


def _shell(title: str, body: str, *, script: str = "") -> str:
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<meta name=\"robots\" content=\"noindex,nofollow\">"
            f"<title>{html.escape(title)}</title><style>{_CSS}</style></head>"
            f"<body><main>{body}</main><script>{_COPY_JS}{script}</script></body></html>")


def _event_html(row) -> str:
    """The event's box and its button(s). One fact picks the button (can_add_direct); a row already added
    says so instead."""
    _title, p = _event_of(row)
    box = (f"<div class=\"box\">{html.escape(when_text(row))}"
           + (f"\n{html.escape(p['location'])}" if p.get("location") else "")
           + (f"\n\n{html.escape(p['notes'])}" if p.get("notes") else "")
           + "".join(f"\n\n{html.escape(t)}\n{html.escape(_when(x))}" for t, x in _events_of(row)[1:]) + "</div>")
    handoff = (f"<a class=\"btn primary\" href=\"{html.escape(url_for(row.token), quote=True)}.ics\">Add to Calendar</a>"
               + ("" if p.get("also") else f"<a class=\"btn plain\" href=\"{html.escape(google_link(row), quote=True)}\">Google Calendar</a>"))
    if (p.get("added") or {}).get("id"):
        return box + "<p class=\"added\">Added to your calendar ✓</p>"
    if can_add_direct(row.user_id):
        return (box + f"<div class=\"row\"><button class=\"btn primary\" onclick=\"addCal(this,'/h/{row.token}/add')\">"
                "Add to my calendar</button></div>"
                f"<div class=\"row\" id=\"calfb\" style=\"display:none\">{handoff}</div>"
                "<p class=\"meta\" id=\"calnote\" style=\"margin-top:18px\">Nothing is added until you tap.</p>")
    return (box + f"<div class=\"row\">{handoff}</div>"
            "<p class=\"meta\" style=\"margin-top:18px\">Nothing is added until you tap one of these.</p>")


def page_html(row) -> str:
    p, title = row.payload or {}, row.title or ""
    head = f"<h1>{html.escape(title)}</h1><p class=\"meta\">From your Cued coach</p>"
    if row.kind == "page":
        body = (head + f"<div id=\"c\">{render_content(p.get('content') or '')}</div>"
                "<div class=\"row\"><button class=\"btn plain\" onclick=\"cp('c',this)\">Copy</button></div>")
        ev = _event_of(row)
        if ev:
            body += f"<h2 class=\"ev\">{html.escape(ev[0])}</h2>" + _event_html(row)
    elif row.kind == "email":
        to = p.get("to")
        body = (head
                + (f"<p class=\"field\">To</p><div class=\"box\">{html.escape(to)}</div>" if to else
                   "<p class=\"field\">To</p><div class=\"box\">(you add the address)</div>")
                + f"<p class=\"field\">Subject</p><div class=\"box\">{html.escape(p.get('subject') or '')}</div>"
                + f"<p class=\"field\">Message</p><div class=\"box\" id=\"c\">{html.escape(p.get('body') or '')}</div>"
                + f"<div class=\"row\"><a class=\"btn primary\" href=\"{html.escape(mailto_link(p), quote=True)}\">Open in Mail</a>"
                  "<button class=\"btn plain\" onclick=\"cp('c',this)\">Copy message</button></div>"
                + "<p class=\"meta\" style=\"margin-top:18px\">Nothing is sent until you press send in your own mail app.</p>")
    else:
        body = head + _event_html(row)
    return _shell(title, body, script=_ADD_JS if "addCal(" in body else "")


def _row(token: str):
    if not enabled() or not token or not re.fullmatch(r"[A-Za-z0-9_-]{8,40}", token):
        return None, None
    session = get_session()
    row = session.query(Handoff).filter(Handoff.token == token).first()
    return session, row


@handoff_bp.route("/h/<token>", methods=["GET"])
def handoff_page(token):
    session, row = _row(token)
    if row is None:
        if session is not None:
            session.close()
        abort(404)
    try:
        row.opens = (row.opens or 0) + 1
        if row.opened_at is None:
            row.opened_at = _utcnow()
            logger.info("HANDOFF_OPENED user=%s kind=%s id=%s", row.user_id, row.kind, row.id)
        session.commit()
        resp = Response(page_html(row), mimetype="text/html")
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers["Cache-Control"] = "private, no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp
    finally:
        session.close()


@handoff_bp.route("/h/<token>.ics", methods=["GET"])
def handoff_ics(token):
    session, row = _row(token)
    if row is None or _event_of(row) is None:
        if session is not None:
            session.close()
        abort(404)
    try:
        resp = Response(ics_for(row), mimetype="text/calendar")
        resp.headers["Content-Disposition"] = 'attachment; filename="event.ics"'
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers["Cache-Control"] = "private, no-store"
        return resp
    finally:
        session.close()


@handoff_bp.route("/h/<token>/add", methods=["POST"])
def handoff_add(token):
    """The page's 'Add to my calendar' button: put this row's event on their connected Google Calendar. Their
    tap is the yes. Once only (a second tap answers `already`); with no add access, or Google refusing, it
    answers `fallback` and the page shows the .ics / Google buttons instead. Never a fake success."""
    session, row = _row(token)
    if row is None or _event_of(row) is None:
        if session is not None:
            session.close()
        abort(404)
    try:
        row = session.query(Handoff).filter(Handoff.id == row.id).with_for_update().first()   # two taps, one event
        title, p = _event_of(row)
        if (p.get("added") or {}).get("id"):
            return jsonify({"ok": True, "already": True})
        user_id = row.user_id
        if not can_add_direct(user_id):
            return jsonify({"ok": False, "fallback": True}), 409
        from integrations import gcal
        tz_name = p.get("tz") or "America/Los_Angeles"
        if p.get("all_day"):
            from datetime import date
            z = ZoneInfo(tz_name)

            def midnight(d: str) -> datetime:
                x = date.fromisoformat(d)
                return datetime(x.year, x.month, x.day, tzinfo=z).astimezone(timezone.utc).replace(tzinfo=None)
            start, end = midnight(p["start"]), midnight(p["end"])
        else:
            start, end = datetime.fromisoformat(p["start"]), datetime.fromisoformat(p["end"])
        try:
            made = gcal.create_event(user_id, title, start, end, description=p.get("notes"), all_day=bool(p.get("all_day")),
                                     tz=tz_name, location=p.get("location"))
        except Exception as e:  # noqa: BLE001 — not connected, read-only, Google down: the hand-off buttons take over
            logger.warning("HANDOFF_EVENT_ADD_REFUSED user=%s id=%s err=%s", user_id, row.id, type(e).__name__)
            return jsonify({"ok": False, "fallback": True}), 409
        added = {"id": made.get("id"), "at": _utcnow().isoformat()}
        full = dict(row.payload or {})
        if row.kind == "event":
            full["added"] = added
        else:
            full["event"] = {**full["event"], "added": added}
        row.payload = full
        session.commit()
        logger.info("HANDOFF_EVENT_ADDED user=%s id=%s", user_id, row.id)
        try:      # the coach sees it on their calendar right away, keyed where the next sync will find it
            from agent_tools import _primary_calendar_key
            from events import upsert_external_event
            from agent_tools import _mark_coach_added
            _mark_coach_added(upsert_external_event(
                user_id, source="gcal", external_id=f"{_primary_calendar_key(user_id)}:{made.get('id')}",
                title=title, occurred_at=start, ends_at=end, all_day=bool(p.get("all_day"))))   # the coach's own: "delete it" needs no read-back
        except Exception as e:  # noqa: BLE001 — the write succeeded; the mirror is best-effort
            logger.warning("HANDOFF_EVENT_MIRROR_FAILED user=%s id=%s err=%s", user_id, row.id, e)
        return jsonify({"ok": True})
    finally:
        session.close()
