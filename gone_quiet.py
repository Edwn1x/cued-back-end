"""
One last message, then silence (LAST_MESSAGE_THEN_SILENCE_ENABLED).

Production 2026-12-08: six people who had not texted in three to eight weeks were still being checked in on, with
13 to 25 unanswered texts each. The coach slowed down by itself but never stopped. The founder: "one last message
and then silence".

  due      they finished setup, their last text is GONE_QUIET_AFTER_DAYS or more ago, and at least
           GONE_QUIET_MIN_UNANSWERED texts the coach started have gone out since.
  the text the coach writes it, once, at a moment a check-in could go anyway (the heartbeat's own guardrails).
  silence  from then on nothing goes out: no check-ins, briefings, recaps, Sunday sit-downs, follow-ups, gym
           pings, and no reminders either, the ones they set up included (founder 2026-12-09: "silence this
           too unless the user responds"). Recurring reminders are re-armed, not lost.
  back     any text from them lifts it, in code, before the turn runs.

State lives in users.features_introduced["gone_quiet"] = {"at": iso, "last_in": iso, "unanswered": n}.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

MESSAGE_TYPE = "last_message"
KEY = "gone_quiet"
# Texts they set up themselves are not the coach reaching out.
_THEIR_OWN_TYPES = ("reminder", "water_reminder", "reminder_checkin", "pings_stopped")
FALLBACK = "I'll stop texting so I'm not filling up your phone. Nothing's lost. Text me anytime and we'll pick up from there."


def enabled() -> bool:
    return bool(getattr(config, "LAST_MESSAGE_THEN_SILENCE_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _state(user) -> dict | None:
    feats = getattr(user, "features_introduced", None)
    st = feats.get(KEY) if isinstance(feats, dict) else None
    return st if isinstance(st, dict) and st.get("at") else None


def is_silent(user) -> bool:
    """The last message went and they have not texted since. Read by every sender the coach owns."""
    return enabled() and _state(user) is not None


def facts(session, user, now: datetime | None = None) -> dict | None:
    """{'last_in', 'days', 'unanswered'} for someone who has texted at least once, else None."""
    from models import Message
    now = now or _utcnow()
    last_in = (session.query(Message.created_at).filter(Message.user_id == user.id, Message.direction == "in")
               .order_by(Message.created_at.desc()).first())
    if not last_in or not last_in[0]:
        return None
    unanswered = (session.query(Message.id)
                  .filter(Message.user_id == user.id, Message.direction == "out", Message.created_at > last_in[0],
                          Message.message_type.notin_(_THEIR_OWN_TYPES)).count())
    f = {"last_in": last_in[0], "days": (now - last_in[0]).total_seconds() / 86400.0, "unanswered": unanswered}
    import went_out
    if went_out.gates_on(user):
        # What decides whether the last message is due, from the one view (went_out.py): texts that reached them. A
        # tapback is not a text (engagement_tracker's rule for every count of silence), and a text that failed or is
        # still held never reached them. The count the message is written from ("unanswered") stays as it was.
        _, sent = went_out.since_last_inbound(session, user.id)
        f["unanswered_landed"] = sum(1 for s in sent if (s.message_type or "") not in _THEIR_OWN_TYPES)
    return f


def due(session, user, now: datetime | None = None) -> dict | None:
    """The facts when tonight's the night for the last message, else None."""
    if not enabled() or user is None or _state(user) is not None:
        return None
    if (getattr(user, "onboarding_step", 0) or 0) < 3 or not user.active or getattr(user, "opted_out", False):
        return None
    f = facts(session, user, now)
    if not f:
        return None
    need = int(config.GONE_QUIET_MIN_UNANSWERED)
    try:
        import checkin_person
        need = checkin_person.last_message_after(need, user)     # one text at most per stretch of silence: six never pile up
    except Exception:  # noqa: BLE001
        pass
    if f["days"] < float(config.GONE_QUIET_AFTER_DAYS) or f.get("unanswered_landed", f["unanswered"]) < need:
        return None
    return f


def write(user, f: dict) -> str:
    """The coach's own last message. The fallback goes when the model gives nothing usable."""
    try:
        from workouts.review import _call, _system
        weeks = max(1, round(f["days"] / 7))
        instruction = (
            f"They have not texted in about {weeks} week{'' if weeks == 1 else 's'}, and {f['unanswered']} of your "
            "texts have gone unanswered since. This is the LAST text you send until they text you: after it you go "
            "quiet, completely.\n\nWrite it. One or two short sentences. Say plainly that you'll stop texting so "
            "you're not noise on their phone, that nothing is lost, and that a text from them anytime picks it back "
            "up. Warm, no guilt, no question, no pitch, no list of what they could do, no 'last chance'. Do not "
            "mention how many texts went unanswered. Use their first name at most once.")
        text = _call(user.id, "gone_quiet.last_message", _system(user.name or "them", getattr(user, "user_timezone", None)),
                     instruction, max_tokens=500)
        text = " ".join((text or "").replace("---", " ").split())
        if 20 <= len(text) <= 320 and "?" not in text:
            return text
        logger.info("GONE_QUIET_LINE_REFUSED user=%s len=%s", user.id, len(text))
    except Exception as e:  # noqa: BLE001
        logger.warning("GONE_QUIET_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)
    return FALLBACK


def say_it(user_id: int, now: datetime | None = None) -> str | None:
    """Send the last message and go silent. The text that went, or None when it is not due. Called by the
    heartbeat tick after its guardrails pass, so it lands when a check-in could have."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    now = now or _utcnow()
    session = get_session()
    try:
        user = session.get(User, user_id)
        f = due(session, user, now)
        if not f:
            return None
        phone = user.phone
        text = write(user, f)
        # Silent first: if the send fails they simply get nothing more, which is the point.
        feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        feats[KEY] = {"at": now.replace(microsecond=0).isoformat(), "last_in": f["last_in"].isoformat(),
                      "unanswered": f["unanswered"]}
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
    finally:
        session.close()
    from sms import send_sms
    send_sms(phone, text, user_id=user_id, message_type=MESSAGE_TYPE)
    logger.info("GONE_QUIET_LAST_MESSAGE user=%s days=%.0f unanswered=%s text=%r", user_id, f["days"], f["unanswered"],
                text[:120])
    return text


def lift(user, session) -> bool:
    """They texted. Whatever the switch says now, the state goes: silence never outlives their own text."""
    from sqlalchemy.orm.attributes import flag_modified
    st = _state(user)
    if st is None:
        return False
    feats = dict(user.features_introduced)
    feats.pop(KEY, None)
    feats["came_back_at"] = _utcnow().replace(microsecond=0).isoformat()
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()
    logger.info("GONE_QUIET_LIFTED user=%s silent_since=%s", user.id, st.get("at"))
    return True
