"""
What went out to a person, when, which part of Cued sent it, and whether they answered: one view.

About a dozen parts of Cued text people on their own (the check-in, the nightly recap, follow-ups, reminders, the
Sunday review, lookups, gym beats, setup steps...), and each "should we text now?" check used to keep its own partial
list of which outbound message types count. The anti-stack rule ("not a second text the coach started while the last
one is unanswered") did not know the nightly recap, the Sunday review, a gym beat or a workout review; so a check-in
or a follow-up could land minutes after one of them. This module is the one place that says, for an outbound row:

  kind(row)              the part that sent it: 'reply', 'check-in', 'recap', 'follow-up', 'reminder', ...
  started_by_coach(row)  the coach started it on its own (not a reply to their text, not a tapback)
  their_own(row)         a delivery they set up themselves (a reminder, a lookup they asked for)
  landed(row)            it reached them: not 'failed', not 'held' (waiting out an outage)

and gives the texts themselves:

  outbound(session, user_id, since, until)   every text sent in a window, oldest first, each with when it went (in
                                             their time), its kind, and whether they texted after it
  outbound_today(user, now)                  the same for their local day (timefmt.local_day_bounds)
  latest(session, user_id)                   the last text that reached them (tapbacks are not texts)

Who sent a row. The message type says it for most rows ('heartbeat', 'nightly_recap', 'follow_up'...). A few types
are sent by several parts: a stat card goes after a nightly recap, after the Sunday review, or when they ask for one;
a poll is a check-in's, a reminder's or a reply's. So a job that sends texts runs inside sent_by(<its type>), and every
row it writes carries that in messages.sender (sms._log_message reads current_sender()). A row with no sender (the
reply path does not set one, and rows from before this) is read by its type.

The checks that read this view, and what each counts, are listed in tests/tier1/test_went_out.py. The ones whose
count changes do so only with SENT_VIEW_GATES_ENABLED (trial.py: off for everyone, on for the trial list); with it off
each counts exactly what it counted before.
"""
from __future__ import annotations

import contextvars
import functools
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

SWITCH = "SENT_VIEW_GATES_ENABLED"

REPLY = "reply"

# message_type -> the part that sent it, for texts the coach starts on its own. Anything not here is part of a
# conversation turn (a reply, a card or picture a reply sent, a hand-typed text, the answer to a yes/no in code) or a
# direct answer to something they did (connecting an account, finishing a workout card).
_STARTED = {
    "heartbeat": "check-in",
    "nightly_recap": "recap",
    "follow_up": "follow-up",
    "sunday_review": "Sunday review",
    "workout_review": "workout review",
    "task": "lookup",
    "last_message": "last message",
    "pings_stopped": "pings stopped",
    "reminder": "reminder",
    "water_reminder": "water reminder",
    "reminder_checkin": "reminders check",
    "reminders_held": "reminders held",
    "water_offer": "offer",
    "connect_offer": "offer",
    "connect_link": "offer",
    "card_setup": "setup",
    "setup_menu": "setup",
    "program_brief": "setup",
    "onboarding_nudge": "setup nudge",
    "onboarding_nudge_more": "setup nudge",
    "poll": "poll",
    "poll_question": "poll",
}
# Every gym_* type is a gym beat (gym_beats.py) except the answer to their yes/no.
_GYM_PREFIX, _GYM_NOT_STARTED = "gym_", frozenset({"gym_reply"})

# Deliveries they set up themselves: the coach did not decide to text them. A standing water ping never asks for an
# answer; a reminder they asked for, its "still want these?" ask, the notice that they stopped, and a lookup they
# asked for are theirs.
THEIR_OWN = frozenset({"reminder", "water_reminder", "reminder_checkin", "pings_stopped", "reminders_held", "task"})

# The anti-stack rule's list before this module (engagement_tracker.PROACTIVE_MESSAGE_TYPES), kept as it was: with
# SENT_VIEW_GATES_ENABLED off for someone, the rule counts exactly these.
LEGACY_PROACTIVE = frozenset({"heartbeat", "reminder", "water_offer", "task", "connect_offer", "connect_link",
                              "card_setup", "poll", "follow_up"})
# A standing interval ping fires on its own clock and is never meant to be answered: it never arms the anti-stack
# rule (engagement_tracker.WATER_REMINDER_TYPE, live 2026-10-13).
_NOT_A_STACK = frozenset({"water_reminder"})

_sender: contextvars.ContextVar[str | None] = contextvars.ContextVar("went_out_sender", default=None)


def gates_on(user=None) -> bool:
    """The checks read the whole view (on for everyone, or for this person: trial.py)."""
    import trial
    return trial.on(SWITCH, user)


# ── who is sending ─────────────────────────────────────────────────────────────

class sent_by:
    """`with sent_by("nightly_recap"):` or `@sent_by("nightly_recap")`: every text written inside is stamped with
    this sender (messages.sender). The innermost one wins."""

    def __init__(self, sender: str):
        self.sender = sender
        self._token = None

    def __enter__(self):
        self._token = _sender.set(self.sender)
        return self

    def __exit__(self, *exc):
        _sender.reset(self._token)
        return False

    def __call__(self, fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            with sent_by(self.sender):
                return fn(*a, **kw)
        return wrapper


def current_sender() -> str | None:
    return _sender.get()


# ── what a row is ──────────────────────────────────────────────────────────────

def _type_kind(message_type: str | None) -> str | None:
    t = message_type or ""
    if t in _STARTED:
        return _STARTED[t]
    if t.startswith(_GYM_PREFIX) and t not in _GYM_NOT_STARTED:
        return "gym"
    return None


# Types that say what a row is but not who sent it: a poll is a check-in's, a reminder's or a reply's.
_GENERIC = frozenset({"poll", "poll_question"})


def kind(row) -> str:
    """The part that sent an outbound row. A type that names its sender wins ('last_message' sent during a check-in
    tick is the last message); otherwise who stamped it (a poll, a card); otherwise a reply."""
    mtype = getattr(row, "message_type", None)
    own = _type_kind(mtype)
    if own and mtype not in _GENERIC:
        return own
    sender = getattr(row, "sender", None)
    if sender:
        return REPLY if sender == REPLY else (_type_kind(sender) or sender)
    return own or REPLY


def started_by_coach(row) -> bool:
    """The coach started it on its own: by its sender, or by its type. A reply turn never is."""
    sender = getattr(row, "sender", None)
    if sender and sender != REPLY and _type_kind(sender):
        return True
    return _type_kind(getattr(row, "message_type", None)) is not None


def their_own(row) -> bool:
    """A delivery they set up themselves (THEIR_OWN), by its type or its sender."""
    return (getattr(row, "message_type", None) in THEIR_OWN) or (getattr(row, "sender", None) in THEIR_OWN)


def counts_for_stack(row) -> bool:
    """Arms the anti-stack rule: a text the coach started that is waiting on them. Not a standing water ping."""
    return started_by_coach(row) and getattr(row, "message_type", None) not in _NOT_A_STACK


def landed(row) -> bool:
    """Reached them. NULL (legacy) counts as landed; 'failed' never did, 'held' has not yet."""
    return getattr(row, "delivery_status", None) not in ("failed", "held")


def is_tapback(row) -> bool:
    return getattr(row, "message_type", None) == "reaction"


# ── how a text the coach started reads in the conversation ────────────────────

LABELS_SWITCH = "CONVERSATION_WHO_SENT_ENABLED"


def labels_on(user=None) -> bool:
    """RECENT CONVERSATION says which part sent each text the coach started, and when (trial.py)."""
    import trial
    return trial.on(LABELS_SWITCH, user)


def label(row, user) -> str:
    """' (recap, Mon Dec 29 9:06pm)' for a text the coach started; '' for a reply, a hand-typed text or a tapback.
    The day is always named, so the same text reads the same on every turn, today or a week on."""
    k = kind(row)
    at = getattr(row, "created_at", None)
    if k == REPLY or not at:
        return ""
    from timefmt import resolve_tz
    local = at.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))
    return f" ({k}, {local:%a %b} {local.day} {local.strftime('%I:%M%p').lstrip('0').lower()})"


# ── the texts ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Sent:
    id: int
    at: datetime                 # naive UTC, as stored
    local: str                   # when it went, in their time: "9:06pm"
    kind: str                    # REPLY, or the part that started it
    message_type: str | None
    sender: str | None
    body: str
    started: bool                # the coach started it on its own
    stack: bool                  # arms the anti-stack rule (counts_for_stack)
    their_own: bool
    landed: bool
    answered: bool               # they texted after it
    tapback: str | None          # the tapback they put on it, if any


def _clock(at: datetime, tz) -> str:
    return at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%I:%M%p").lstrip("0").lower()


def outbound(session, user_id: int, since: datetime, until: datetime | None = None, *,
             landed_only: bool = True, tz=None) -> list[Sent]:
    """Every text sent to them in [since, until), oldest first. Tapbacks are not texts and are left out; with
    `landed_only` (the default) neither is a text that failed or is still held."""
    from models import Message
    q = session.query(Message).filter(Message.user_id == user_id, Message.direction == "out",
                                      Message.created_at >= since)
    if until is not None:
        q = q.filter(Message.created_at < until)
    rows = [r for r in q.order_by(Message.created_at, Message.id).all()
            if not is_tapback(r) and (landed(r) or not landed_only)]
    if not rows:
        return []
    ins = [t for (t,) in session.query(Message.created_at)
           .filter(Message.user_id == user_id, Message.direction == "in", Message.created_at > rows[0].created_at)
           .all() if t]
    if tz is None:
        from models import User
        from timefmt import resolve_tz
        tz = resolve_tz(session.get(User, user_id))
    out = []
    for r in rows:
        out.append(Sent(id=r.id, at=r.created_at, local=_clock(r.created_at, tz), kind=kind(r),
                        message_type=r.message_type, sender=getattr(r, "sender", None), body=r.body or "",
                        started=started_by_coach(r), stack=counts_for_stack(r), their_own=their_own(r),
                        landed=landed(r), answered=any(t > r.created_at for t in ins), tapback=r.tapback))
    return out


def outbound_today(user, now: datetime | None = None, session=None, *, landed_only: bool = True) -> list[Sent]:
    """Every text that went to them today (their local day), oldest first."""
    from models import get_session
    from timefmt import local_day_bounds, resolve_tz
    d0, d1 = local_day_bounds(user, now=now)
    own = session is None
    session = session or get_session()
    try:
        return outbound(session, user.id, d0, d1, landed_only=landed_only, tz=resolve_tz(user))
    finally:
        if own:
            session.close()


def latest(session, user_id: int):
    """The last outbound row that reached them, tapbacks aside (a Message row), or None."""
    from models import Message
    from sqlalchemy import and_, or_
    return (session.query(Message)
            .filter(Message.user_id == user_id, Message.direction == "out",
                    or_(Message.delivery_status.is_(None), Message.delivery_status.notin_(("failed", "held"))),
                    or_(Message.message_type.is_(None), Message.message_type != "reaction"))
            .order_by(Message.created_at.desc(), Message.id.desc())
            .first())


def since_last_inbound(session, user_id: int):
    """(when they last texted, every text that reached them since, oldest first), or (None, []) if they never have."""
    from models import Message
    last_in = (session.query(Message.created_at).filter(Message.user_id == user_id, Message.direction == "in")
               .order_by(Message.created_at.desc()).first())
    if not last_in or not last_in[0]:
        return None, []
    return last_in[0], [s for s in outbound(session, user_id, last_in[0], tz=timezone.utc) if s.at > last_in[0]]
