"""
Someone who went quiet has their repeating pings stopped, and is told (QUIET_PINGS_STOP_ENABLED).

Production 2026-12-11: 60% of the texts sent on a clock in seven days went to people who had not texted in two days
or more. One person, silent since 11-30, got 80 in a week (53 water stickers, 20 reminders) and had been asked
"still want the water pings?" twice without answering. The 11-04 rule was "ask, and keep sending". The founder,
12-12: "it should stop them and tell them that".

  ask      past REMINDER_MAX_QUIET_DAYS of silence (3) one occurrence becomes "still want these?"
           (reminders._quiet_checkin_due). A thumbs-up, a text, a tap on a card: they stay.
  stop     still nothing QUIET_PINGS_STOP_AFTER_ASK_DAYS (1) after that ask: the next occurrence becomes one text, written
           by the coach, saying the pings are stopped and that a text brings them back. With QUIET_PINGS_ASK_FIRST
           off there is no ask: they are stopped and told at the limit.
  what     every reminder that repeats (water rhythm, the program's gym ping, ones they set up). Each occurrence
           is skipped and the row re-armed, so nothing is lost. A one-time reminder they asked for still goes.
  back     anything from them: a text lifts it before the turn runs (app._process_inbound), and the gate reads the
           record itself, so a tapback, a poll tap or a card open lifts it too, on whatever path it arrived.
  coach    the REMINDERS block says so while they are stopped and on the day they come back.

This is only about pings on a clock. The coach's own check-ins follow their own rules (gone_quiet.py: one last
message at GONE_QUIET_AFTER_DAYS, then silence).

State: users.features_introduced["pings_stopped"] = {"at": iso, "names": [...], "quiet_days": n}, and after they
come back ["pings_back"] = {"at": iso, "stopped_at": iso, "names": [...]}.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

MESSAGE_TYPE = "pings_stopped"
KEY = "pings_stopped"
BACK_KEY = "pings_back"
BACK_SHOWN_HOURS = 24
_NAME_WORDS = 4


def enabled() -> bool:
    return bool(getattr(config, "QUIET_PINGS_STOP_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _feat(user, key) -> dict | None:
    feats = getattr(user, "features_introduced", None)
    st = feats.get(key) if isinstance(feats, dict) else None
    return st if isinstance(st, dict) and st.get("at") else None


def _at(st: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(str(st.get("at"))).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def is_stopped(user) -> bool:
    return enabled() and _feat(user, KEY) is not None


def covers(row) -> bool:
    """A ping that repeats. A one-time reminder is a thing they asked for once, and it goes."""
    return bool(getattr(row, "recur_days", None) or getattr(row, "every_hours", None))


# ── what to call them ─────────────────────────────────────────────────────────

def _name(row) -> str:
    text = " ".join(str(getattr(row, "text", "") or "").split())
    if getattr(row, "every_hours", None):
        try:
            from water_gif import is_water_row
            if is_water_row(row):
                return "water"
        except Exception:  # noqa: BLE001
            pass
    if getattr(row, "source", None) == "program":
        return "gym"
    head = text.split(":", 1)[0] if ":" in text[:40] else text
    return " ".join(head.split()[:_NAME_WORDS]).strip(" .,;") or "reminder"


def names(rows) -> list[str]:
    out: list[str] = []
    for r in rows:
        n = _name(r)
        if n not in out:
            out.append(n)
    return out


def said(names_: list[str]) -> str:
    """['water', 'gym'] → 'the water and gym pings'."""
    ns = [n for n in (names_ or []) if n]
    if not ns:
        return "the pings"
    return f"the {ns[0]} pings" if len(ns) == 1 else f"the {', '.join(ns[:-1])} and {ns[-1]} pings"


def _repeating(user_id: int, session) -> list:
    from models import Reminder
    rows = (session.query(Reminder).filter(Reminder.user_id == user_id, Reminder.active.is_(True))
            .order_by(Reminder.id).all())
    return [r for r in rows if covers(r)]


# ── when ──────────────────────────────────────────────────────────────────────

def _quiet_days(user, session, now: datetime) -> float | None:
    from stale_skip import days_quiet
    return days_quiet(user, session, now=now)


def due(user, session, now: datetime | None = None) -> float | None:
    """Days they have been quiet when it is time to stop and say so, else None."""
    if not enabled() or user is None or _feat(user, KEY) is not None:
        return None
    limit = float(getattr(config, "REMINDER_MAX_QUIET_DAYS", 3))
    if limit <= 0:
        return None
    now = now or _utcnow()
    dq = _quiet_days(user, session, now)
    if dq is None or dq <= limit:
        return None
    if not getattr(config, "QUIET_PINGS_ASK_FIRST", True):
        return dq
    from models import Message
    from reminders import QUIET_CHECKIN_TYPE
    ask = (session.query(Message.created_at)
           .filter(Message.user_id == user.id, Message.direction == "out", Message.message_type == QUIET_CHECKIN_TYPE)
           .order_by(Message.created_at.desc()).first())
    if not ask or not ask[0]:
        return None                                   # never asked: the ask goes first
    ask_age = (now - ask[0].replace(tzinfo=None)).total_seconds() / 86400.0
    if ask_age < float(getattr(config, "QUIET_PINGS_STOP_AFTER_ASK_DAYS", 1)):
        return None                                   # asked, and still inside the time to answer
    if dq <= ask_age:
        return None                                   # they showed up after that ask: it was not left unanswered
    return dq


# ── the text ──────────────────────────────────────────────────────────────────

def fallback(names_: list[str]) -> str:
    return (f"It's been quiet, so I'm stopping {said(names_)} for now. Nothing's lost. "
            "Text me anytime and they're back on.")


def _describe(row) -> str:
    """One paused ping as it is: its own words and when it goes."""
    text = " ".join(str(getattr(row, "text", "") or "").split())[:140]
    if getattr(row, "every_hours", None):
        when = f"every {row.every_hours} hours"
    else:
        when = " ".join(x for x in ((getattr(row, "recur_days", None) or "").replace(",", ", "),
                                    (f"at {row.local_time}" if getattr(row, "local_time", None) else "")) if x)
    return f"- \"{text}\"" + (f" ({when})" if when else "")


def write(user, names_: list[str], days: float, rows=None, session=None) -> str:
    """The coach's own line. The fallback goes when the model gives nothing usable."""
    try:
        import outreach
        if outreach.enabled() and rows and session is not None:
            # The shared path (outreach.py): the pings as they are, in full. Live 2026-12-16 (user 42): handed "hey
            # check if u" for "hey check if u have time for internship or research applications", the writer told him
            # "I'm pausing your pings to … check if your pings are stopped".
            seen, listed = set(), []
            for r in rows:
                d = _describe(r)
                if d.split(" (")[0] not in seen:
                    seen.add(d.split(" (")[0])
                    listed.append(d)
            situation = (
                f"They have not texted in about {max(1, round(days))} days, and they did not answer when you asked "
                "whether they still wanted their pings. From this text on, these repeating pings are paused. They "
                "are kept, not deleted: any text from them switches them back on.\n" + "\n".join(listed[:12]) + "\n\n"
                "Tell them. Say which pings you're pausing in a few plain words of your own (the kinds, not each "
                "one read out), that nothing is lost, and that a text from them brings them back. Warm, no guilt, "
                "no 'last chance'. Do not say how many days it has been. Their first name at most once.")
            text = outreach.decide(user, session, "pings_paused", situation, must_send=True)
            text = " ".join((text or "").replace("---", " ").split())
            if 20 <= len(text) <= 320 and "?" not in text:
                return text
    except Exception as e:  # noqa: BLE001 — the notice still goes, the older way
        logger.warning("QUIET_PINGS_OUTREACH_FAILED user=%s err=%s", getattr(user, "id", None), e)
    try:
        from workouts.review import _call, _system
        instruction = (
            f"They have not texted in about {max(1, round(days))} days, and they did not answer when you asked whether "
            f"they still wanted their pings. From this text on, {said(names_)} are stopped. The reminders are kept, "
            "not deleted: any text from them switches them back on.\n\nWrite the one text that tells them. One or "
            "two short sentences. Say plainly which pings you're stopping, that nothing is lost, and that a text "
            "from them brings them back. Warm, no guilt, no question, no pitch, no 'last chance'. Do not say how "
            "many days it has been. Use their first name at most once.")
        text = _call(user.id, "quiet_pings.stopped", _system(user.name or "them", getattr(user, "user_timezone", None)),
                     instruction, max_tokens=500)
        text = " ".join((text or "").replace("---", " ").split())
        if 20 <= len(text) <= 320 and "?" not in text:
            return text
        logger.info("QUIET_PINGS_LINE_REFUSED user=%s len=%s", user.id, len(text))
    except Exception as e:  # noqa: BLE001
        logger.warning("QUIET_PINGS_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)
    return fallback(names_)


def stop_if_due(user, session, now: datetime | None = None) -> str | None:
    """Stop them and send the one text. The text that went, or None when it is not time. Called by
    reminders._fire_one in place of the occurrence that was about to go, after that occurrence's own gates."""
    from sqlalchemy.orm.attributes import flag_modified
    now = now or _utcnow()
    dq = due(user, session, now)
    if dq is None:
        return None
    rows = _repeating(user.id, session)
    ns = names(rows)
    text = write(user, ns, dq, rows=rows, session=session)
    # Stopped first: if the send fails they simply get no more pings, which is the point.
    feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
    feats[KEY] = {"at": now.replace(microsecond=0).isoformat(), "names": ns, "quiet_days": round(dq)}
    feats.pop(BACK_KEY, None)
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()
    from sms import send_sms
    send_sms(user.phone, text, user_id=user.id, message_type=MESSAGE_TYPE)
    logger.info("QUIET_PINGS_STOPPED user=%s quiet_days=%.0f pings=%s text=%r", user.id, dq, ns, text[:120])
    return text


# ── holding and coming back ───────────────────────────────────────────────────

def lift(user, session, now: datetime | None = None) -> bool:
    """They showed up. Whatever the switch says now, the state goes: a stop never outlives their own text."""
    from sqlalchemy.orm.attributes import flag_modified
    st = _feat(user, KEY)
    if st is None:
        return False
    feats = dict(user.features_introduced)
    feats.pop(KEY, None)
    feats[BACK_KEY] = {"at": (now or _utcnow()).replace(microsecond=0).isoformat(), "stopped_at": st.get("at"),
                       "names": st.get("names") or []}
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()
    logger.info("QUIET_PINGS_BACK user=%s stopped_since=%s", user.id, st.get("at"))
    return True


def holds(user, row, session, now: datetime | None = None) -> bool:
    """Is THIS occurrence held back. Reads the record, so anything from them since the stop (a tapback, a poll
    tap, a card open, a text on any route) lifts it here even if no one called lift()."""
    if not is_stopped(user) or not covers(row):
        return False
    now = now or _utcnow()
    at = _at(_feat(user, KEY))
    try:
        dq = _quiet_days(user, session, now)
    except Exception as e:  # noqa: BLE001
        logger.warning("QUIET_PINGS_RECORD_FAILED user=%s err=%s", user.id, e)
        dq = None
    if at is not None and dq is not None and now - timedelta(days=dq) > at + timedelta(seconds=1):
        lift(user, session, now)
        return False
    return True


def _day(iso, tz) -> str:
    try:
        dt = datetime.fromisoformat(str(iso)).replace(tzinfo=timezone.utc).astimezone(tz)
        return dt.strftime("%a %b %-d")
    except (TypeError, ValueError):
        return "recently"


def context_lines(user, tz, now: datetime | None = None) -> list[str]:
    """What the coach is told in its REMINDERS block."""
    st = _feat(user, KEY)
    if st is not None and enabled():
        return [f"- STOPPED since {_day(st.get('at'), tz)}: none of the repeating ones above are going out. They went "
                f"quiet (about {st.get('quiet_days', 'several')} days without a text, and no answer to \"still want "
                "these?\"), so they were stopped and told so in one text. The rows are kept. Anything from them "
                "switches them back on by itself. Until then do not tell them a ping is coming."]
    back = _feat(user, BACK_KEY)
    at = _at(back) if back else None
    if back and at and (now or _utcnow()) - at <= timedelta(hours=BACK_SHOWN_HOURS):
        return [f"- BACK ON: {said(back.get('names') or [])} were stopped on {_day(back.get('stopped_at'), tz)} because "
                "they had gone quiet, and they were told then. Showing up again switched them back on. Say so once, "
                "in a few words. If they would rather keep any of them off, or at other times, cancel_reminder and "
                "update_reminder do that."]
    return []
