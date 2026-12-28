"""Google Calendar provider (Part 1).

Two layers:
  1. GCalProvider — the OAuth half, plugged into the Part 0 framework (authorize →
     exchange → refresh). Scope is calendar.events.readonly ONLY (narrowest that
     lists events); access_type=offline + prompt=consent so a refresh token comes
     back. external_id = the primary calendar id (the userinfo endpoint is NOT
     authorized by the calendar scopes — it 401s on every connect).
  2. Thin Calendar API client — list_calendars + list_events (incremental via
     syncToken, 410 → caller does a full resync). The sync ORCHESTRATION (upsert
     into the event store, the 30-min job) lives in the sync layer (§1.2), not here.
  3. Write client (behind CALENDAR_WRITE_ENABLED): create_event, update_event,
     delete_event — one event at a time, always after the coach tool has reflected it
     back and the user said yes (agent_tools enforces the confirm in code).

Verified against current Google docs at build time (2026-09-18): auth endpoint
accounts.google.com/o/oauth2/v2/auth, token oauth2.googleapis.com/token, events.list
syncToken is incompatible with timeMin/timeMax and 410s on expiry.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from urllib.parse import urlencode, quote
from zoneinfo import ZoneInfo

import requests

import config
from integrations import base
from integrations.base import Provider, TokenBundle

logger = logging.getLogger("cued.integrations.gcal")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CAL_API = "https://www.googleapis.com/calendar/v3"
# events.readonly alone can read events but NOT list calendars — calendarList.list
# 403'd live (2026-09-24). calendarlist.readonly is the narrowest scope that lists them;
# still no write, no calendar.readonly (that one exposes ACLs/settings).
SCOPE = ("https://www.googleapis.com/auth/calendar.events.readonly "
         "https://www.googleapis.com/auth/calendar.calendarlist.readonly")
# Read/WRITE events scope — a SUPERSET of calendar.events.readonly. Requested ONLY
# when CALENDAR_WRITE_ENABLED (see authorize_url): it's a Google "sensitive" scope that
# has to be on the consent screen or the whole consent 400s, so we never ask for it
# until the founder has wired it up. It is ADDED to (never replaces) the readonly scopes,
# so read keeps working; existing readonly-only grants are untouched and still sync.
WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events"


def _timeout() -> int:
    return getattr(config, "INTEGRATIONS_HTTP_TIMEOUT_S", 15)


def _expires_at(expires_in) -> datetime | None:
    try:
        return (datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


class GCalProvider(Provider):
    name = "gcal"
    label = "calendar"
    scopes = SCOPE

    def enabled(self) -> bool:
        return bool(config.GCAL_ENABLED)

    def _requested_scope(self) -> str:
        """The scope string this connect asks for. Read scopes always; the read/WRITE
        events scope is appended only when CALENDAR_WRITE_ENABLED so a NEW/re-consented
        grant can create events. Flag off → exactly the readonly scopes (unchanged)."""
        if getattr(config, "CALENDAR_WRITE_ENABLED", False):
            # calendar.events is a strict superset of calendar.events.readonly — asking for
            # both lists a redundant scope on the consent screen and in the verification
            # review ("request only the narrowest scopes needed"). Write mode = exactly
            # {events, calendarlist.readonly}. Existing readonly grants keep syncing.
            return f"{WRITE_SCOPE} https://www.googleapis.com/auth/calendar.calendarlist.readonly"
        return self.scopes

    def authorize_url(self, *, state: str, redirect_uri: str) -> str:
        params = {
            "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": self._requested_scope(),
            "access_type": "offline",   # get a refresh token
            "prompt": "consent",        # ensure the refresh token comes every time
            # deliberately NO include_granted_scopes (same lesson as google_health.py): it
            # unions this request with scopes the account granted before — a Google Health
            # grant (restricted, unverified) turned the calendar request into Google's
            # "401. That's an error. The server cannot process the request because it is
            # malformed" (live 2026-10-13, founder's main personal account); the account
            # with no prior grant got the normal consent screen. Tokens are per provider.
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, code: str, *, redirect_uri: str) -> TokenBundle:
        resp = requests.post(TOKEN_URL, data={
            "code": code,
            "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": config.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }, timeout=_timeout())
        resp.raise_for_status()
        tok = resp.json()
        return TokenBundle(
            access_token=tok.get("access_token"),
            refresh_token=tok.get("refresh_token"),
            expires_at=_expires_at(tok.get("expires_in")),
            scopes=tok.get("scope") or self.scopes,
            external_id=self._account_sub(tok.get("access_token")),
        )

    def refresh(self, refresh_token: str) -> TokenBundle:
        resp = requests.post(TOKEN_URL, data={
            "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": config.GOOGLE_OAUTH_CLIENT_SECRET,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }, timeout=_timeout())
        resp.raise_for_status()
        tok = resp.json()
        # Google does NOT return a new refresh_token on refresh — keep the existing
        # one (base only overwrites when refresh_token is non-None).
        return TokenBundle(
            access_token=tok.get("access_token"),
            refresh_token=tok.get("refresh_token"),   # normally None → base keeps old
            expires_at=_expires_at(tok.get("expires_in")),
            scopes=tok.get("scope"),
        )

    def _account_sub(self, access_token: str | None) -> str | None:
        """Stable per-account id for external_id. The userinfo endpoint is NOT
        authorized by the calendar scopes — it 401s on every connect (noisy, and
        leaves external_id blank), so derive the id from the primary calendar
        instead: calendarList/primary's `id` is the account's calendar address,
        which the calendar scope DOES authorize. Best-effort — a miss just leaves
        external_id blank (non-fatal; the connect still succeeds)."""
        if not access_token:
            return None
        try:
            r = requests.get(f"{CAL_API}/users/me/calendarList/primary",
                             headers={"Authorization": f"Bearer {access_token}"},
                             timeout=_timeout())
            r.raise_for_status()
            return (str(r.json().get("id") or "") or None)
        except Exception:
            logger.warning("GCAL_ACCOUNT_ID_FAILED", exc_info=True)
            return None

    def connected_message(self, integ) -> str:
        return "Connected. I'll pull your calendar in and plan around it"

    def sync_now(self, user_id: int):
        """Immediate first pull on connect — otherwise the user waits up to the 30-min
        sync_all tick before any event shows (they ask 'what's on it?' right away)."""
        from integrations import gcal_sync
        result = gcal_sync.sync_user(user_id)
        try:
            import calendar_use
            calendar_use.ask_if_due(user_id)      # calendars they keep switched off that hold events: ask, once
        except Exception:  # noqa: BLE001 — the connect itself is done
            logger.warning("GCAL_CALENDAR_ASK_FAILED user=%s", user_id, exc_info=True)
        return result


# ─── Calendar API client (read) — used by the §1.2 sync layer ─────────────────

class SyncTokenExpired(Exception):
    """410 GONE — the caller must drop the stored syncToken and do a full resync."""


def list_calendars(access_token: str) -> list[dict]:
    """Every calendar on the account the user hasn't hidden (calendarList.list).
    Returns the raw items (id, summary, selected, primary, ...)."""
    out, page = [], None
    while True:
        params = {"maxResults": 250, "showHidden": False}
        if page:
            params["pageToken"] = page
        r = requests.get(f"{CAL_API}/users/me/calendarList",
                         headers={"Authorization": f"Bearer {access_token}"},
                         params=params, timeout=_timeout())
        r.raise_for_status()
        body = r.json()
        out.extend(body.get("items", []))
        page = body.get("nextPageToken")
        if not page:
            return out


def list_events(access_token: str, calendar_id: str, *, sync_token: str | None = None,
                time_min: str | None = None, time_max: str | None = None) -> tuple[list[dict], str | None]:
    """One incremental (or full) pull for a calendar. Returns (events, next_sync_token).

    With a sync_token: incremental — do NOT pass timeMin/timeMax (Google rejects the
    combination). Without one: a full pull, pass time_min/time_max (RFC3339). A 410
    GONE raises SyncTokenExpired so the caller drops the token and re-pulls in full.
    singleEvents=true expands recurring events into instances."""
    out, page, next_sync = [], None, None
    while True:
        params = {"singleEvents": "true", "maxResults": 2500, "showDeleted": True}
        if sync_token:
            params["syncToken"] = sync_token
        else:
            params["orderBy"] = "startTime"
            if time_min:
                params["timeMin"] = time_min
            if time_max:
                params["timeMax"] = time_max
        if page:
            params["pageToken"] = page
        # quote(): a calendar id can carry '#' (en.usa#holiday@group.v.calendar.google.com,
        # contacts birthdays, week numbers) — unquoted, the '#' became a URL fragment and the
        # request went to /calendars/en.usa → 403 on every tick (live, user 48).
        r = requests.get(f"{CAL_API}/calendars/{quote(calendar_id, safe='')}/events",
                         headers={"Authorization": f"Bearer {access_token}"},
                         params=params, timeout=_timeout())
        if r.status_code == 410:
            raise SyncTokenExpired(calendar_id)
        r.raise_for_status()
        body = r.json()
        out.extend(body.get("items", []))
        page = body.get("nextPageToken")
        if page:
            continue
        next_sync = body.get("nextSyncToken")
        return out, next_sync


# ─── Calendar API client (WRITE) — create / update / delete, behind CALENDAR_WRITE_ENABLED ──

class NotConnected(Exception):
    """No connected gcal for this user (or the token refresh failed) — nothing to write to."""


class WriteAccessDenied(Exception):
    """403 / insufficient scope on a write — the grant is readonly (never granted
    calendar.events write). The user must RE-CONNECT to add write; we surface this as an
    honest 'reconnect to let me' rather than a silent failure or a fake success."""


class WriteForbidden(Exception):
    """403 on update/delete WITH a write-capable grant: the event sits on a calendar the
    user can't edit (a shared course calendar, an event they're only invited to). Not a
    reconnect problem — the coach says so and leaves it alone."""


class NotAnInvitation(Exception):
    """RSVP on an event the user isn't a guest of — nothing to answer."""


class EventGone(Exception):
    """404/410 on update/delete — the event is no longer on Google (deleted from the
    phone, or on a calendar this token can't see). The local mirror should drop it too."""


def _scope_problem(resp) -> bool:
    """Is this 401/403 a missing-scope problem (readonly grant) rather than a
    per-event permission one? Google says 'insufficient authentication scopes' /
    reason=insufficientPermissions for the former; ACL denials read 'forbidden'."""
    if resp.status_code == 401:
        return True
    try:
        err = (resp.json() or {}).get("error") or {}
    except Exception:  # noqa: BLE001 — no JSON body; treat as scope (the create path's rule)
        return True
    msg = str(err.get("message") or "").lower()
    reasons = {str(e.get("reason") or "") for e in (err.get("errors") or [])}
    if "scope" in msg or reasons & {"insufficientPermissions", "insufficientScopes", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        return True
    for d in err.get("details") or []:
        if str(d.get("reason") or "") == "ACCESS_TOKEN_SCOPE_INSUFFICIENT":
            return True
    return False


def _rfc3339_utc(dt: datetime) -> str:
    """A datetime -> RFC3339 in UTC with a 'Z' suffix (what events.insert wants).
    Naive datetimes are treated as UTC (our whole event store is naive UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _time_nodes(start_dt: datetime, end_dt: datetime, *, all_day: bool, tz: str | None,
                recurring: bool) -> tuple[dict, dict]:
    """Google start/end nodes. All-day = {date} with an EXCLUSIVE end date. A repeating
    event MUST carry timeZone on both nodes (Google rejects it otherwise, and the series
    has to follow the user's wall clock across DST — 5pm stays 5pm in November). One-off
    timed events keep the plain UTC 'Z' form."""
    if all_day:
        s = start_dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).date() if tz else start_dt.date()
        e = end_dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).date() if tz else end_dt.date()
        if e <= s:
            e = s + timedelta(days=1)
        return {"date": s.isoformat()}, {"date": e.isoformat()}
    if recurring and tz:
        z = ZoneInfo(tz)
        return ({"dateTime": start_dt.replace(tzinfo=timezone.utc).astimezone(z).isoformat(), "timeZone": tz},
                {"dateTime": end_dt.replace(tzinfo=timezone.utc).astimezone(z).isoformat(), "timeZone": tz})
    return {"dateTime": _rfc3339_utc(start_dt)}, {"dateTime": _rfc3339_utc(end_dt)}


def _detail_fields(body: dict, *, reminders=None, busy=None, visibility=None, guests=None, meet=False) -> dict:
    """Event-detail fields shared by create/update. reminders = minutes-before list ([] = none,
    None = leave as is); busy True/False → transparency opaque/transparent; visibility
    default/private/public; guests = attendee emails; meet = request a Google Meet link.
    Returns the query params the write needs (conferenceDataVersion, sendUpdates)."""
    params: dict = {}
    if reminders is not None:
        body["reminders"] = {"useDefault": False,
                             "overrides": [{"method": "popup", "minutes": int(m)} for m in reminders][:5]}
    if busy is not None:
        body["transparency"] = "opaque" if busy else "transparent"
    if visibility:
        body["visibility"] = visibility
    if guests is not None:
        body["attendees"] = [{"email": e} for e in guests]
        params["sendUpdates"] = "all"
    if meet:
        import uuid
        body["conferenceData"] = {"createRequest": {"requestId": uuid.uuid4().hex,
                                                    "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
        params["conferenceDataVersion"] = 1
    return params


def create_event(user_id: int, summary: str, start_dt: datetime, end_dt: datetime,
                 description: str | None = None, *, all_day: bool = False, tz: str | None = None,
                 recurrence: list[str] | None = None, location: str | None = None,
                 calendar_id: str = "primary", color_id: str | None = None,
                 reminders: list[int] | None = None, busy: bool | None = None, visibility: str | None = None,
                 guests: list[str] | None = None, meet: bool = False) -> dict:
    """Create ONE event (events.insert) on `calendar_id` (default the primary; any calendar
    the user can write to, picked by name in the tool): timed or all-day, one-off or repeating
    (`recurrence` = RRULE/EXDATE lines — start_dt is then the FIRST occurrence), optional
    Google colour (colorId 1–11). Updates and deletes of existing events go through
    update_event / delete_event below — each touches exactly one event (or one whole series)
    the coach resolved from the local mirror and the user confirmed.

    Raises NotConnected if the user has no usable token, WriteAccessDenied on a 403/
    insufficient-scope (readonly grant), WriteForbidden when the calendar isn't writable.
    Returns the created event JSON (with `id`)."""
    token = base.get_valid_access_token(user_id, "gcal")
    if not token:
        raise NotConnected(user_id)
    start_node, end_node = _time_nodes(start_dt, end_dt, all_day=all_day, tz=tz, recurring=bool(recurrence))
    body = {"summary": summary, "start": start_node, "end": end_node}
    if description:
        body["description"] = description
    if location:
        body["location"] = location
    if recurrence:
        body["recurrence"] = list(recurrence)
    if color_id:
        body["colorId"] = str(color_id)
    params = _detail_fields(body, reminders=reminders, busy=busy, visibility=visibility, guests=guests, meet=meet)
    r = requests.post(f"{CAL_API}/calendars/{quote(calendar_id or 'primary', safe='')}/events",
                      headers={"Authorization": f"Bearer {token}"},
                      params=params or None, json=body, timeout=_timeout())
    if r.status_code in (401, 403):
        if calendar_id not in (None, "", "primary") and not _scope_problem(r):
            logger.warning("GCAL_CREATE_EVENT_FORBIDDEN user=%s cal=%s", user_id, calendar_id)
            raise WriteForbidden(r.status_code)
        # 403 insufficient permission (readonly grant) — and 401 with a valid token here
        # means the same missing-write-scope class of problem. Either way: reconnect.
        logger.warning("GCAL_CREATE_EVENT_DENIED user=%s status=%s", user_id, r.status_code)
        raise WriteAccessDenied(r.status_code)
    r.raise_for_status()
    return r.json()


def writable_calendars(user_id: int, *, integration_id: int | None = None) -> list[dict]:
    """The user's calendars they can ADD to (calendarList, accessRole owner/writer), as
    [{id, name, primary}]. Raises NotConnected; a calendarList 403 (events.readonly-only
    grant) → just the primary."""
    token = _write_token(user_id, integration_id)
    try:
        cals = list_calendars(token)
    except Exception as e:  # noqa: BLE001
        logger.warning("GCAL_WRITABLE_CALENDARS_FAILED user=%s err=%s", user_id, e)
        return [{"id": "primary", "name": "primary", "primary": True}]
    out = []
    for c in cals:
        if c.get("accessRole") not in ("owner", "writer") or c.get("hidden"):
            continue
        out.append({"id": c.get("id"), "name": (c.get("summaryOverride") or c.get("summary") or c.get("id") or "").strip(),
                    "primary": bool(c.get("primary"))})
    out.sort(key=lambda c: (not c["primary"], c["name"].lower()))
    return out


def move_event_calendar(user_id: int, calendar_id: str, event_id: str, destination_id: str, *,
                        integration_id: int | None = None) -> dict:
    """events.move — put an existing event (or a repeating event's MASTER = the whole
    series) on another of the user's calendars. The event keeps its id. Raises
    NotConnected / WriteAccessDenied / WriteForbidden / EventGone."""
    token = _write_token(user_id, integration_id)
    r = requests.post(f"{_event_url(calendar_id, event_id)}/move",
                      headers={"Authorization": f"Bearer {token}"},
                      params={"destination": destination_id}, timeout=_timeout())
    _raise_for_write(user_id, "MOVE", r)
    return r.json()


def get_event(user_id: int, calendar_id: str, event_id: str, *, integration_id: int | None = None) -> dict:
    """events.get — used to read a repeating event's MASTER (its first-occurrence start and
    its RRULE) before a series move. Raises NotConnected / EventGone / WriteAccessDenied."""
    token = _write_token(user_id, integration_id)
    r = requests.get(_event_url(calendar_id, event_id),
                     headers={"Authorization": f"Bearer {token}"}, timeout=_timeout())
    _raise_for_write(user_id, "GET", r)
    return r.json()


def list_instances(user_id: int, calendar_id: str, master_id: str, *, time_min: str, time_max: str,
                   integration_id: int | None = None) -> list[dict]:
    """events.instances — the REAL expanded occurrences of a repeating event in a window,
    with the exact ids the 30-min sync will see ('<master>_<UTC start>'). The coach's
    series writes mirror from this instead of expanding RRULEs locally, so a later sync
    updates the same rows rather than adding copies."""
    token = _write_token(user_id, integration_id)
    out, page = [], None
    while True:
        params = {"maxResults": 250, "timeMin": time_min, "timeMax": time_max, "showDeleted": False}
        if page:
            params["pageToken"] = page
        r = requests.get(f"{_event_url(calendar_id, master_id)}/instances",
                         headers={"Authorization": f"Bearer {token}"}, params=params, timeout=_timeout())
        _raise_for_write(user_id, "INSTANCES", r)
        body = r.json()
        out.extend(body.get("items", []))
        page = body.get("nextPageToken")
        if not page or len(out) >= 500:
            return out


def _event_url(calendar_id: str, event_id: str) -> str:
    return f"{CAL_API}/calendars/{quote(calendar_id or 'primary', safe='')}/events/{quote(event_id, safe='')}"


def _write_token(user_id: int, integration_id: int | None) -> str:
    token = base.get_valid_access_token(user_id, "gcal", integration_id=integration_id)
    if not token:
        raise NotConnected(user_id)
    return token


def _raise_for_write(user_id: int, verb: str, r) -> None:
    """Map a write response to the honest signals the coach tool relays."""
    if r.status_code in (404, 410):
        raise EventGone(r.status_code)
    if r.status_code in (401, 403):
        if _scope_problem(r):
            logger.warning("GCAL_%s_EVENT_DENIED user=%s status=%s", verb, user_id, r.status_code)
            raise WriteAccessDenied(r.status_code)
        logger.warning("GCAL_%s_EVENT_FORBIDDEN user=%s status=%s", verb, user_id, r.status_code)
        raise WriteForbidden(r.status_code)
    r.raise_for_status()


def update_event(user_id: int, calendar_id: str, event_id: str, *, summary: str | None = None,
                 start_dt: datetime | None = None, end_dt: datetime | None = None,
                 description: str | None = None, integration_id: int | None = None,
                 all_day: bool = False, tz: str | None = None, recurrence: list[str] | None = None,
                 location: str | None = None, color_id: str | None = None,
                 reminders: list[int] | None = None, busy: bool | None = None, visibility: str | None = None,
                 attendees: list[dict] | None = None, meet: bool = False, notify_guests: bool = True) -> dict:
    """PATCH one existing event (events.patch): only the fields given change. Start and
    end are sent together (a moved start with the old end would make Google reject or
    silently stretch it). Patching a repeating event's MASTER id (with tz + its recurrence)
    moves every occurrence. Raises NotConnected / WriteAccessDenied (readonly grant) /
    WriteForbidden (not editable by this user) / EventGone (404). Returns the event JSON."""
    token = _write_token(user_id, integration_id)
    body: dict = {}
    if summary is not None:
        body["summary"] = summary
    if start_dt is not None and end_dt is not None:
        body["start"], body["end"] = _time_nodes(start_dt, end_dt, all_day=all_day, tz=tz,
                                                 recurring=bool(recurrence) or bool(tz))
    elif start_dt is not None or end_dt is not None:
        raise ValueError("start_dt and end_dt go together")
    if description is not None:
        body["description"] = description
    if location is not None:
        body["location"] = location
    if recurrence is not None:
        body["recurrence"] = list(recurrence)
    if color_id is not None:
        body["colorId"] = str(color_id)
    params = _detail_fields(body, reminders=reminders, busy=busy, visibility=visibility, meet=meet)
    if attendees is not None:
        body["attendees"] = attendees          # the FULL list (Google replaces it) — caller merges
    if not body:
        raise ValueError("nothing to update")
    if notify_guests:
        # What the Calendar UI does by default on "send update to guests?" — a no-op for an
        # event with no guests; for a meeting it's how everyone learns the time changed.
        params["sendUpdates"] = "all"
    r = requests.patch(_event_url(calendar_id, event_id),
                       headers={"Authorization": f"Bearer {token}"},
                       params=params or None, json=body, timeout=_timeout())
    _raise_for_write(user_id, "UPDATE", r)
    return r.json()


def rsvp_event(user_id: int, calendar_id: str, event_id: str, response: str, *,
               integration_id: int | None = None) -> dict:
    """Answer an invitation: set OUR attendee row's responseStatus (accepted / declined /
    tentative) and let the organizer know (sendUpdates=all). events.get first — the attendee
    list must be sent whole. Raises NotAnInvitation if we're not on the guest list (it's the
    user's own event, or a calendar they merely subscribe to)."""
    if response not in ("accepted", "declined", "tentative"):
        raise ValueError(response)
    ev = get_event(user_id, calendar_id, event_id, integration_id=integration_id)
    attendees = list(ev.get("attendees") or [])
    mine = [a for a in attendees if a.get("self")]
    if not mine:
        raise NotAnInvitation(event_id)
    for a in mine:
        a["responseStatus"] = response
    token = _write_token(user_id, integration_id)
    r = requests.patch(_event_url(calendar_id, event_id),
                       headers={"Authorization": f"Bearer {token}"},
                       params={"sendUpdates": "all"}, json={"attendees": attendees}, timeout=_timeout())
    _raise_for_write(user_id, "RSVP", r)
    out = r.json()
    out["_organizer"] = (ev.get("organizer") or {}).get("displayName") or (ev.get("organizer") or {}).get("email")
    return out


def delete_event(user_id: int, calendar_id: str, event_id: str, *, integration_id: int | None = None) -> bool:
    """DELETE one existing event (events.delete, 204). Raises NotConnected /
    WriteAccessDenied / WriteForbidden / EventGone (already gone — the caller treats that
    as done and drops the mirror). Returns True on a real delete."""
    token = _write_token(user_id, integration_id)
    r = requests.delete(_event_url(calendar_id, event_id),
                        headers={"Authorization": f"Bearer {token}"},
                        params={"sendUpdates": "all"},      # guests get the cancellation, like the UI
                        timeout=_timeout())
    _raise_for_write(user_id, "DELETE", r)
    return True


base.register(GCalProvider())
