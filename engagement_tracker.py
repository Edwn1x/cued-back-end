"""
Engagement Tracker — Cued
==========================
Manages decay logic for unresponsive users.

Tiers based on unanswered_count:
  0-1  FULL       — all touchpoints, all questions
  2-3  QUIET      — all touchpoints, no questions (drop post_workout check-in)
  4-5  MINIMAL    — morning_briefing + one meal + evening_wrap only
  6+   NUDGE      — one low-pressure message per day, no schedule

Content (meals, workouts) keeps coming in FULL and QUIET.
What decays is questions and check-in frequency.
"""

from datetime import datetime, timezone

from sqlalchemy import or_, and_

from models import get_session, User, Message


def _landed():
    """Filter: outbound rows that actually reached the user. A `failed` row is
    invisible to every silence gate in this module — the keystone's rule
    (increment_unanswered) applied to the gates that decide whether the coach
    stays quiet. Without it a sidecar outage mutes the coach for every
    iMessage user. NULL (legacy) counts as landed; only an explicit 'failed'
    (never landed) or 'held' (not landed YET — waiting out a Photon outage in
    held_outbound; flips to 'sent' on delivery) is excluded."""
    return and_(
        or_(Message.delivery_status.is_(None), Message.delivery_status.notin_(("failed", "held"))),
        _not_reaction(),
    )


def _not_reaction():
    """A tapback is closure, not a question. Rule 1 of reactions exists to close
    loops ("Right right" → 👍); if a silence gate saw the 👍 as an outbound the
    user never replied to, closure would become a strike and a user who thumbs-
    ups back and forth with the coach would read as churning (founder, 2026-09-11).
    Excluded by message_type in EVERY place that counts silence."""
    return or_(Message.message_type.is_(None), Message.message_type != "reaction")


def has_unanswered_outbound(user_id: int) -> bool:
    """
    Return True if the last outbound message sent TODAY has not received a reply.
    Prevents back-to-back unsolicited messages when the user hasn't responded.
    Only looks at today's window — a stale unanswered message from yesterday
    shouldn't block today's scheduled touchpoints.

    Lives here (a coach-free outbound-gating helper) rather than in scheduler.py so
    the proactive path — the heartbeat — can use it without the single-agent brain's
    import closure reaching the legacy templated scheduler (and through it, coach.py).
    See rewrite/phase-6/INVESTIGATION.md (new-path isolation).
    """
    session = get_session()
    try:
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        last_out_today = (
            session.query(Message)
            .filter(
                Message.user_id == user_id,
                Message.direction == "out",
                Message.created_at >= today_start,
                _landed(),
            )
            .order_by(Message.created_at.desc())
            .first()
        )
        if not last_out_today:
            return False  # nothing sent today, no block

        last_in_today = (
            session.query(Message)
            .filter(
                Message.user_id == user_id,
                Message.direction == "in",
                Message.created_at >= today_start,
            )
            .order_by(Message.created_at.desc())
            .first()
        )
        if not last_in_today:
            return True  # sent today, no reply today
        return last_out_today.created_at > last_in_today.created_at
    finally:
        session.close()


# message_types that count as PROACTIVE (coach-initiated) for anti-stack. The
# heartbeat is the only proactive system during burn-in; legacy briefings are
# deliberately excluded so a legacy outbound can never wedge the heartbeat silent
# (Item 1 point 4). Reactive replies (freeform/meal/workout/…) are never here.
# A fired reminder, the water offer and the other code-sent setup steps (a connect offer +
# its link, the first-card ask) count: don't stack a nudge on them. Live 2026-10-10 16:25
# (user 49): "u eat yet today?" landed as the 13th unanswered proactive text in a row — the
# most recent outbound was a card_setup ask, which this set didn't know.
# A poll (polls.POLL_MESSAGE_TYPE) counts too: it is an ask sitting in the thread, whoever
# sent it — a heartbeat tick, a reminder that went out as a poll, the coach. Without it a
# nudge could land on top of an untapped poll (2026-11-26, before polls opened to everyone).
# The list itself now lives in went_out.py (LEGACY_PROACTIVE), beside the one view every "should we text now?" check
# reads. With SENT_VIEW_GATES_ENABLED on for someone the rule counts every text the coach started on its own
# (went_out.counts_for_stack): the nightly recap and the card after it, the Sunday review, a gym beat, a workout
# review, a setup step, a poll's question bubble... which this list did not know.
from went_out import LEGACY_PROACTIVE as PROACTIVE_MESSAGE_TYPES  # noqa: E402  (heartbeat, reminder, water_offer,
#   task, connect_offer, connect_link, card_setup, poll, follow_up — commitments.py: a due commitment's follow-up)

# A standing interval ping — "drink water" every N hours (reminders.every_hours) — goes
# out as WATER_REMINDER_TYPE and is deliberately NOT proactive here. It fires on its own
# clock for as long as they want it and is never meant to be answered, so counting it
# armed the anti-stack gate every time: a 3h cadence inside the 180-min window meant the
# heartbeat never spoke (live 2026-10-13→14, users 53 + 33: zero proactive texts since
# sign-up, every tick `guardrail:proactive_stack`). A one-off reminder they asked for
# ("remind me at 7") still counts — the coach shouldn't pile on right after it.
WATER_REMINDER_TYPE = "water_reminder"
REMINDER_TYPES = ("reminder", WATER_REMINDER_TYPE)


def _not_reminder():
    """Filter: a fired reminder is a delivery the user scheduled, not the coach talking.
    The morning briefing's "talked since they woke" and the evening check-in's "spoke
    since 5pm" gates use it, so an 8am or 5pm water ping can't cancel the day's rhythm
    (same live users: the only outbounds all day were water pings, no briefing ever)."""
    return or_(Message.message_type.is_(None), Message.message_type.notin_(REMINDER_TYPES))


def has_unanswered_proactive(user_id: int, window_minutes: int) -> bool:
    """Anti-STACK gate for the heartbeat: return True only when the MOST RECENT
    outbound is a proactive nudge that is (a) still unanswered and (b) within
    `window_minutes` of now — i.e. sending again would stack a second unanswered
    proactive message on top of a fresh first.

    Distinct from `has_unanswered_outbound` (the legacy scheduler's type-blind,
    stay-mute-until-spoken-to gate). Here the clear condition is TIME-ELAPSE: past
    the window a fresh opening is allowed with no user reply required — that is the
    fix for the unanswered_gap deadlock. A reactive reply or a legacy briefing as
    the most-recent outbound never blocks (they aren't PROACTIVE_MESSAGE_TYPES), so
    the coach answering the user can't mute its own initiation."""
    import went_out
    session = get_session()
    try:
        last_out = went_out.latest(session, user_id)
        if not last_out:
            return False
        if went_out.gates_on(user_id):
            # The one view: any text the coach started on its own, by its type or by the job that sent it.
            if not went_out.counts_for_stack(last_out):
                return False
        elif last_out.message_type not in PROACTIVE_MESSAGE_TYPES:
            return False
        # answered? any inbound after this proactive outbound clears the stack
        reply = (
            session.query(Message)
            .filter(Message.user_id == user_id, Message.direction == "in",
                    Message.created_at > last_out.created_at)
            .first()
        )
        if reply:
            return False
        # within the anti-stack window? (naive-UTC column; mirror heartbeat's convention)
        age_min = ((datetime.now(timezone.utc)
                    - last_out.created_at.replace(tzinfo=timezone.utc)).total_seconds() / 60)
        return age_min < window_minutes
    finally:
        session.close()


# Which touchpoints are allowed per tier
TIER_TOUCHPOINTS = {
    "FULL":    {"morning_briefing", "breakfast", "meal_suggestion", "pre_workout",
                "workout_request", "post_workout", "evening_wrap"},
    "QUIET":   {"morning_briefing", "breakfast", "meal_suggestion", "pre_workout",
                "workout_request", "evening_wrap"},  # post_workout dropped
    "MINIMAL": {"morning_briefing", "meal_suggestion", "evening_wrap"},
    "NUDGE":   {"nudge"},  # custom single daily message
}

# Scheduler job names that map to touchpoint names (from scheduler.py)
SCHEDULER_TO_TOUCHPOINT = {
    "morning":      "morning_briefing",
    "breakfast":    "breakfast",
    "lunch":        "meal_suggestion",
    "pre_workout":  "pre_workout",
    "post_workout": "post_workout",
    "dinner":       "meal_suggestion",
    "evening":      "evening_wrap",
}


def get_tier(unanswered_count: int) -> str:
    if unanswered_count >= 6:
        return "NUDGE"
    elif unanswered_count >= 4:
        return "MINIMAL"
    elif unanswered_count >= 2:
        return "QUIET"
    return "FULL"


def should_send(user: User, message_type: str) -> bool:
    """Return True if this message_type is allowed to fire for this user's current tier."""
    tier = get_tier(user.unanswered_count or 0)
    touchpoint = SCHEDULER_TO_TOUCHPOINT.get(message_type, message_type)
    return touchpoint in TIER_TOUCHPOINTS[tier]


def is_question_type(message_type: str) -> bool:
    """Return True if this message type involves asking the user something."""
    return message_type in ("post_workout", "evening_wrap", "freeform")


def increment_unanswered(user_id: int):
    """Increment unanswered_count if no reply came in since the last outbound message.

    KEYSTONE (Photon migration, Phase 2 item 4): if that last outbound is known to
    have NOT landed (`delivery_status == 'failed'`), it is not a strike. Silence
    after a message the user never received says nothing about the user. Without
    this exemption a relay outage decays the engagement tier for people who never
    left. Only an explicit 'failed' is exempt; NULL/legacy rows count as sent."""
    session = get_session()
    try:
        user = session.query(User).get(user_id)
        if not user:
            return

        # Find the last outbound message — a tapback is not one (see _not_reaction)
        last_out = (
            session.query(Message)
            .filter(Message.user_id == user_id, Message.direction == "out", _not_reaction())
            .order_by(Message.created_at.desc())
            .first()
        )
        if not last_out:
            return
        if last_out.delivery_status in ("failed", "held"):
            return  # keystone: we know it didn't land (yet) — not the user's silence

        # Check if any inbound reply came after it
        reply = (
            session.query(Message)
            .filter(
                Message.user_id == user_id,
                Message.direction == "in",
                Message.created_at > last_out.created_at,
            )
            .first()
        )

        if not reply:
            user.unanswered_count = (user.unanswered_count or 0) + 1
            session.commit()

    finally:
        session.close()


def reset_unanswered(user_id: int):
    """Reset unanswered_count to 0 when user sends any reply."""
    session = get_session()
    try:
        user = session.query(User).get(user_id)
        if user and (user.unanswered_count or 0) > 0:
            user.unanswered_count = 0
            session.commit()
    finally:
        session.close()
