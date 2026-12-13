"""
Photon / Spectrum Cloud — user provisioning (migration handoff v2, Phase 4C).

On Free/Pro shared-pool plans a phone number must exist in the project's Users
list before any outbound to it succeeds ("Target not allowed for this project").
Flask registers the user here at signup, BEFORE the first outbound, so the
onboarding hook can go blue. Failure — including the Free-tier user cap — is
logged and the user stays on SMS; onboarding never blocks on Photon.

Endpoint pinned to https://spectrum.photon.codes/openapi/json (fetched 2026-09-10,
not guessed):
    POST /projects/{projectId}/users/
    Authorization: Basic base64(projectId:projectSecret)
    body {type: "shared", phoneNumber (E.164), firstName?, lastName?, email?}
    200 → {succeed: true, data: {id, phoneNumber, assignedPhoneNumber, type, ...}}
    GET  /projects/{projectId}/users/?search=<phone>&limit=N
    200 → {succeed: true, data: {users: [{id, phoneNumber, ...}], total}}
Per the spec, re-POSTing an existing active phoneNumber returns the same user
AND overwrites firstName/lastName/email with whatever was supplied. That is why
add_user is get-or-create BY PHONE: look the number up first and link the
existing row untouched (a returning user, or the project owner's own row —
which must never be renamed or recreated); only POST when nothing matches. A
409 on the POST (a race, or a stricter future API) falls back to the same
lookup, so a churned-and-returned user never silently lands on SMS.
`type: "dedicated"` (Business plan) also needs assignedPhoneNumber — not wired;
add when the Business-tier trigger fires.
"""

import base64
import logging
from urllib.parse import quote

import requests

import config
from models import get_session, User

logger = logging.getLogger("cued.photon")


class PhotonError(Exception):
    """The users API rejected the call or answered with an unusable body."""


def _auth_header() -> dict:
    token = base64.b64encode(
        f"{config.SPECTRUM_PROJECT_ID}:{config.SPECTRUM_PROJECT_SECRET}".encode()
    ).decode()
    return {"Authorization": f"Basic {token}"}


def _users_url() -> str:
    return f"{config.SPECTRUM_API_URL.rstrip('/')}/projects/{config.SPECTRUM_PROJECT_ID}/users/"


def find_user(phone: str) -> str | None:
    """Return the id of the project user whose phoneNumber is exactly `phone`,
    or None. `search` is the API's own filter; the exact-match check here is what
    makes the answer trustworthy. Raises PhotonError on a non-2xx / unusable body."""
    resp = requests.get(_users_url(), params={"search": phone, "limit": 50},
                        headers=_auth_header(), timeout=config.PHOTON_TIMEOUT_S)
    if resp.status_code >= 300:
        raise PhotonError(f"photon users list {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
    except ValueError as e:
        raise PhotonError(f"photon users list non-JSON 2xx: {resp.text[:200]}") from e
    users = ((data.get("data") or {}).get("users") if isinstance(data, dict) else None) or []
    for u in users:
        if isinstance(u, dict) and u.get("phoneNumber") == phone and u.get("id"):
            return u["id"]
    return None


def add_user(phone: str, name: str | None = None) -> str:
    """Get-or-create the shared Photon user for `phone`; return its id.

    1. Lookup by phone → link the existing row as-is (no rename, no re-create).
    2. Otherwise POST. On 409, re-run the lookup (someone created it between
       steps 1 and 2, or the API grew a conflict response) and link that.
    Raises PhotonError on any other non-2xx or a 2xx without `succeed`/`data.id`.
    A lookup *failure* (not a miss) is logged and falls through to the POST —
    the create path must not depend on the list endpoint being healthy."""
    try:
        existing = find_user(phone)
    except PhotonError as e:
        logger.warning("PHOTON_LOOKUP_FAILED phone_last4=%s err=%s — trying create", phone[-4:], e)
        existing = None
    if existing:
        logger.info("PHOTON_USER_LINKED phone_last4=%s photon_user_id=%s via=lookup", phone[-4:], existing)
        return existing

    url = _users_url()
    body = {"type": "shared", "phoneNumber": phone}
    if name and name.strip():
        first, *rest = name.strip().split(" ", 1)
        body["firstName"] = first
        if rest and rest[0].strip():
            body["lastName"] = rest[0].strip()

    resp = requests.post(url, json=body,
                         headers={**_auth_header(), "Content-Type": "application/json"},
                         timeout=config.PHOTON_TIMEOUT_S)
    if resp.status_code == 409:
        existing = find_user(phone)  # a lookup failure here IS a provisioning failure
        if existing:
            logger.info("PHOTON_USER_LINKED phone_last4=%s photon_user_id=%s via=409-lookup",
                        phone[-4:], existing)
            return existing
        raise PhotonError(f"photon users API 409 but no user matches phone: {resp.text[:200]}")
    if resp.status_code >= 300:
        raise PhotonError(f"photon users API {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
    except ValueError as e:
        raise PhotonError(f"photon users API non-JSON 2xx: {resp.text[:200]}") from e
    uid = (data.get("data") or {}).get("id") if isinstance(data, dict) else None
    if not data.get("succeed") or not uid:
        raise PhotonError(f"photon users API unusable body: {resp.text[:200]}")
    logger.info("PHOTON_USER_LINKED phone_last4=%s photon_user_id=%s via=create", phone[-4:], uid)
    return uid


def provision_user(user_id: int) -> bool:
    """Register `user_id` with Photon and flip preferred_channel to imessage.
    Returns True when the user is (or already was) provisioned, False otherwise.
    Never raises — a Photon problem must not block onboarding over SMS."""
    if not config.PHOTON_PROVISIONING_ENABLED:
        return False
    if not (config.SPECTRUM_PROJECT_ID and config.SPECTRUM_PROJECT_SECRET):
        logger.warning("PHOTON_PROVISION_SKIPPED user=%s reason=missing_project_creds", user_id)
        return False

    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return False
        if user.photon_user_id:
            return True  # idempotent: already on the allowlist
        try:
            photon_id = add_user(user.phone, user.name)
        except Exception as e:  # noqa: BLE001 — includes the Free-tier cap (4xx)
            logger.warning("PHOTON_PROVISION_FAILED user=%s err=%s — staying on sms", user_id, e)
            return False
        user.photon_user_id = photon_id
        user.preferred_channel = "imessage"
        session.commit()
        logger.info("PHOTON_PROVISIONED user=%s photon_user_id=%s", user_id, photon_id)
        return True
    finally:
        session.close()


def remove_user(photon_user_id: str) -> None:
    """DELETE the shared Photon user by its Photon id, freeing the pool seat
    (DELETE /projects/{projectId}/users/{userId}). A 404 means the seat is already
    gone → treated as success. Raises PhotonError on any other non-2xx."""
    url = _users_url() + quote(str(photon_user_id), safe="")
    resp = requests.delete(url, headers=_auth_header(), timeout=config.PHOTON_TIMEOUT_S)
    if resp.status_code == 404:
        return  # already absent; the seat is free either way
    if resp.status_code >= 300:
        raise PhotonError(f"photon users delete {resp.status_code}: {resp.text[:200]}")


def deprovision_user(photon_user_id: str | None) -> bool:
    """Best-effort release of a user's shared-pool Photon seat on account delete.

    The pool is small; a deleted/removed user's seat must not linger. Never raises
    — a Photon problem must NOT block the local delete (the seat can still be freed
    manually via the API). Returns True when the seat was released (or there was
    nothing to release), False when the call was skipped or failed."""
    if not photon_user_id:
        return True  # never provisioned → nothing to free
    if not (config.SPECTRUM_PROJECT_ID and config.SPECTRUM_PROJECT_SECRET):
        logger.warning("PHOTON_DEPROVISION_SKIPPED reason=missing_project_creds photon_user_id=%s",
                       photon_user_id)
        return False
    try:
        remove_user(photon_user_id)
    except Exception as e:  # noqa: BLE001 — a Photon failure must not block the delete
        logger.warning("PHOTON_DEPROVISION_FAILED photon_user_id=%s err=%s — seat left in pool",
                       photon_user_id, e)
        return False
    logger.info("PHOTON_DEPROVISIONED photon_user_id=%s", photon_user_id)
    return True


# ─── Shared-pool consent gate: the deep link ─────────────────────────────────
# A shared Photon user can't be MESSAGED until they text their assigned line
# once ("Target not allowed for this project"; live 2026-09-12, user 28). Photon
# publishes a per-user redirect that opens Messages pre-addressed to that line:
#   GET /users/{photon_user_id}/redirect?msg=…  → 302 sms:+1628…&body=…
# (openapi/json; verified live 2026-09-14 against the founder's row). One tap
# on an iPhone = opted in; their inbound iMessage then resets the breaker.
DEFAULT_INVITE_MSG = "hey cued"


def imessage_link(photon_user_id: str | None, msg: str = DEFAULT_INVITE_MSG) -> str | None:
    """Public opt-in link for a provisioned user, or None if they aren't one."""
    if not photon_user_id:
        return None
    # No comma reaches the link: Photon's redirect reads one in ?msg= as a list separator, even
    # percent-encoded, and answers 422 instead of opening Messages. Production 2026-12-12 (user 131,
    # the first sign-up off the invite page): "hey, ed sent me" made the page's button a dead link.
    msg = " ".join((msg or DEFAULT_INVITE_MSG).replace(",", " ").split())
    return (f"{config.SPECTRUM_API_URL.rstrip('/')}/users/{photon_user_id}/redirect"
            f"?msg={quote(msg, safe='')}")


def imessage_link_for_user(user_id: int, msg: str | None = None) -> str | None:
    """`msg`: the text Messages opens pre-filled with, when it isn't the default "hey cued"
    (invites.opening_text: "hey kate sent me" for someone who came in off an invite)."""
    session = get_session()
    try:
        row = session.query(User.photon_user_id).filter(User.id == user_id).first()
    finally:
        session.close()
    return imessage_link(row[0], msg or DEFAULT_INVITE_MSG) if row else None
