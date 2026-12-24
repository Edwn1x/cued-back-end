"""Logins for the team dashboard (2026-12-22).

The founder's console (/admin) is one shared password over HTTP Basic and can read every
thread and text anyone. The team gets neither: each teammate has their own login here, and
that login opens only the team dashboard's numbers.

  invite()         the founder adds a teammate at /admin/team and gets a one-time link to pass
                   on (good for config.TEAM_INVITE_DAYS). The same call on someone already on
                   file makes a fresh link, which is also how a forgotten password is reset.
  accept_invite()  the teammate opens the link and sets their own password, so the founder
                   never knows it. Using the link ends any older sign-ins.
  check_login()    email + password. A wrong email costs the same time as a wrong password and
                   gets the same answer, so the form can't be used to find who has a login.
  start_session()  a random token in an HttpOnly cookie; the table keeps its sha256. Removing
                   someone's access deletes their sessions, so it takes effect at once.
  throttled()      config.ADMIN_AUTH_MAX_FAILS wrong tries per address, or per email, inside
                   config.ADMIN_AUTH_FAIL_WINDOW_S stops further tries until the window drains.

Only hashes are stored: the password (pbkdf2-sha256), the unused link and the session token.
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from werkzeug.security import check_password_hash, generate_password_hash

import config
from models import TeamMember, TeamSession

logger = logging.getLogger(__name__)

COOKIE = "cued_team"
MIN_PASSWORD = 10
MAX_PASSWORD = 200
HASH_METHOD = "pbkdf2:sha256:600000"
_SEEN_EVERY = timedelta(minutes=5)       # how often a session's last_seen_at is rewritten
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_FAILS: dict[str, deque] = {}
_dummy_hash = None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _sha(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def normalize_email(raw) -> str | None:
    email = str(raw or "").strip().lower()
    return email if len(email) <= 200 and _EMAIL.match(email) else None


def password_problem(password: str, email: str = "") -> str | None:
    """Why this password can't be used, in words for the form; None when it can."""
    if len(password or "") < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"Keep it under {MAX_PASSWORD} characters."
    if email and password.strip().lower() == email:
        return "Pick something other than your email."
    return None


# ── wrong-try throttle (in memory; one process, like the /admin gate) ───────────────

def _fails(key: str, now: float) -> deque:
    q = _FAILS.setdefault(key, deque())
    cutoff = now - config.ADMIN_AUTH_FAIL_WINDOW_S
    while q and q[0] < cutoff:
        q.popleft()
    if not q:
        _FAILS.pop(key, None)
        q = deque()
    return q


def throttled(*keys: str) -> bool:
    now = time.monotonic()
    return any(len(_fails(k, now)) >= config.ADMIN_AUTH_MAX_FAILS for k in keys if k)


def note_failure(*keys: str) -> None:
    now = time.monotonic()
    for k in keys:
        if k:
            q = _fails(k, now)
            q.append(now)
            _FAILS[k] = q


def clear_failures(*keys: str) -> None:
    for k in keys:
        _FAILS.pop(k, None)


# ── members and invite links ───────────────────────────────────────────────────

def invite(session, email, name: str = "") -> tuple[TeamMember | None, str | None]:
    """Add a teammate, or make a fresh link for one already on file. → (member, the link's
    token) or (None, None) for an email that isn't one. The token is returned once and never
    stored; a fresh link replaces the last one. Their password, if they have one, keeps
    working until the link is used."""
    email = normalize_email(email)
    if not email:
        return None, None
    member = session.query(TeamMember).filter(TeamMember.email == email).first()
    if member is None:
        member = TeamMember(email=email, name=(name or "").strip()[:100] or email.split("@")[0])
        session.add(member)
    elif (name or "").strip():
        member.name = name.strip()[:100]
    token = secrets.token_urlsafe(32)
    member.invite_token_hash = _sha(token)
    member.invite_expires_at = _now() + timedelta(days=config.TEAM_INVITE_DAYS)
    session.commit()
    logger.warning("TEAM_INVITE member=%s", member.id)
    return member, token


def member_for_invite(session, token: str) -> TeamMember | None:
    if not token:
        return None
    member = session.query(TeamMember).filter(TeamMember.invite_token_hash == _sha(token)).first()
    if member is None or member.disabled_at or not member.invite_expires_at or member.invite_expires_at < _now():
        return None
    return member


def accept_invite(session, token: str, password: str) -> tuple[TeamMember | None, str | None]:
    """Set the password from a live link. → (member, None) or (None, why not)."""
    member = member_for_invite(session, token)
    if member is None:
        return None, "This link has expired or was already used. Ask for a fresh one."
    problem = password_problem(password, member.email)
    if problem:
        return None, problem
    member.password_hash = generate_password_hash(password, method=HASH_METHOD)
    member.invite_token_hash = None
    member.invite_expires_at = None
    session.query(TeamSession).filter(TeamSession.member_id == member.id).delete()
    session.commit()
    logger.warning("TEAM_PASSWORD_SET member=%s", member.id)
    return member, None


def cancel_invite(session, member_id: int) -> TeamMember | None:
    """Stop someone's unused link working, and change nothing else: their password, if they
    have one, and their sign-ins stay."""
    member = session.get(TeamMember, member_id)
    if member is None:
        return None
    member.invite_token_hash = None
    member.invite_expires_at = None
    session.commit()
    logger.warning("TEAM_LINK_CANCELLED member=%s", member.id)
    return member


def set_disabled(session, member_id: int, disabled: bool) -> TeamMember | None:
    """Remove (or give back) someone's access. Removing ends their sign-ins and kills an unused link."""
    member = session.get(TeamMember, member_id)
    if member is None:
        return None
    member.disabled_at = _now() if disabled else None
    if disabled:
        member.invite_token_hash = None
        member.invite_expires_at = None
        session.query(TeamSession).filter(TeamSession.member_id == member.id).delete()
    session.commit()
    logger.warning("TEAM_ACCESS member=%s disabled=%s", member.id, disabled)
    return member


# ── signing in ────────────────────────────────────────────────────────────────

def check_login(session, email, password: str) -> TeamMember | None:
    global _dummy_hash
    email = normalize_email(email)
    member = session.query(TeamMember).filter(TeamMember.email == email).first() if email else None
    usable = member is not None and not member.disabled_at and bool(member.password_hash)
    if not usable:
        if _dummy_hash is None or not _dummy_hash.startswith(HASH_METHOD):
            _dummy_hash = generate_password_hash(secrets.token_urlsafe(16), method=HASH_METHOD)
        check_password_hash(_dummy_hash, password or "")       # same work as a real check
        return None
    return member if check_password_hash(member.password_hash, password or "") else None


def start_session(session, member: TeamMember) -> str:
    now = _now()
    session.query(TeamSession).filter(TeamSession.expires_at < now).delete()     # sweep the expired, anyone's
    token = secrets.token_urlsafe(32)
    session.add(TeamSession(member_id=member.id, token_hash=_sha(token), created_at=now, last_seen_at=now,
                            expires_at=now + timedelta(days=config.TEAM_SESSION_DAYS)))
    member.last_login_at = now
    session.commit()
    return token


def member_for_token(session, token: str | None) -> TeamMember | None:
    if not token:
        return None
    row = session.query(TeamSession).filter(TeamSession.token_hash == _sha(token)).first()
    now = _now()
    if row is None or row.expires_at < now:
        return None
    member = session.get(TeamMember, row.member_id)
    if member is None or member.disabled_at:
        return None
    if not row.last_seen_at or now - row.last_seen_at > _SEEN_EVERY:
        row.last_seen_at = now
        session.commit()
    return member


def end_session(session, token: str | None) -> None:
    if token:
        session.query(TeamSession).filter(TeamSession.token_hash == _sha(token)).delete()
        session.commit()
