"""One path for a text Cued starts on its own (OUTREACH_PATH_ENABLED).

About thirty jobs can start a text, each built separately with its own checks. Three misses on 2026-12-16 came from
that:
  - "I'm pausing your water pings" at 2am, then "start with a big glass of water" at 8am: only reminders knew pings
    were paused.
  - "I'm pausing your pings to go run, take out the trash, go study, and check if your pings are stopped": the writer
    was handed the first four words of each reminder ("hey check if u") and guessed the rest.
  - "gym's quiet right now. quick legs?" put to the coach sixteen times in one morning for one person: what was SENT
    was recorded, what was DECIDED was not.
In each, code decided or shortened something before the coach saw it. The founder, 2026-12-16: one shared path.

  state_block(user, session)     the person's state right now, the same lines for every job: how long since they
                                 texted, what is paused, what they asked to leave out, texts of ours left unanswered
  decided(...)                   a decision already made for this kind of text, today or in the last few hours
  decide(...)                    the coach is given the situation in full, the state, and what it knows about them,
                                 and either writes the text or says why not. The decision is recorded either way.

Moved onto it so far: the quiet-gym nudge (gym_beats) and the pings-paused notice (quiet_pings). Each other job moves
in its own change, with the release check as the gate.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

SKIP = "SKIP"
MAX_CHARS = 320


def enabled() -> bool:
    return bool(getattr(config, "OUTREACH_PATH_ENABLED", False))


# When a text nobody asked for is welcome. Said once, here, for every job on this path (the first version of the path
# left it out, and the release check caught the quiet-gym nudge going to someone who only wanted his workouts
# tracked, in finals, with a text of ours unanswered: 5 of 6, where the job's own older instruction skipped 6 of 6).
WELCOME = (
    "You decide whether anything goes. A text nobody asked for is welcome when all of this holds: it is about "
    "something they are doing about now, not hours from now; they have not asked for less of this kind of thing "
    "(someone who said they only want one thing from you did); nothing bigger is going on for them right now "
    "(exams, being ill, travelling); and they have been answering you. After a text of yours they left unanswered, "
    "another one needs a real reason.")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def state_block(user, session, now: datetime | None = None) -> str:
    """Their state right now, as facts. Every line is skipped when it has nothing to say or fails."""
    from models import Message
    now = now or _utcnow()
    lines = []
    try:
        last_in = (session.query(Message.created_at).filter(Message.user_id == user.id, Message.direction == "in")
                   .order_by(Message.id.desc()).first())
        if last_in and last_in[0]:
            gap = now - last_in[0]
            ago = (f"{int(gap.total_seconds() // 3600)} hours ago" if gap < timedelta(hours=48)
                   else f"{gap.days} days ago")
            unanswered = (session.query(Message.id).filter(Message.user_id == user.id, Message.direction == "out",
                                                           Message.created_at > last_in[0],
                                                           Message.message_type != "reaction").count())
            lines.append(f"- They last texted {ago}. Since then you have sent {unanswered} text"
                         f"{'' if unanswered == 1 else 's'} they have not answered.")
        else:
            lines.append("- They have never texted you.")
    except Exception as e:  # noqa: BLE001
        logger.warning("OUTREACH_STATE_FAILED user=%s part=last_in err=%s", user.id, e)
    try:
        import quiet_pings
        if quiet_pings.is_stopped(user):
            st = (user.features_introduced or {}).get(quiet_pings.KEY) or {}
            what = quiet_pings.said(st.get("names") or [])
            lines.append(f"- Their repeating pings are paused ({what}), because they went quiet, and you told them so. "
                         "Any text from them turns them back on.")
    except Exception as e:  # noqa: BLE001
        logger.warning("OUTREACH_STATE_FAILED user=%s part=paused err=%s", user.id, e)
    try:
        from workouts.session_ops import session_in_progress
        live = session_in_progress(user.id, session=session, now=now)
        if live:
            lines.append(f"- They are in the middle of a workout right now (last set {live[1]} minutes ago).")
    except Exception as e:  # noqa: BLE001
        logger.warning("OUTREACH_STATE_FAILED user=%s part=session err=%s", user.id, e)
    return "## THEIR STATE RIGHT NOW\n" + "\n".join(lines) if lines else ""


def decided(session, user, kind: str, now: datetime | None = None, *, within_hours: float | None = None):
    """The latest decision for this kind of text: within the last `within_hours`, or, without it, since the start of
    their local day. None when there is none."""
    from models import OutreachDecision
    from timefmt import local_day_bounds
    now = now or _utcnow()
    since = now - timedelta(hours=within_hours) if within_hours else local_day_bounds(user, now=now)[0]
    return (session.query(OutreachDecision)
            .filter(OutreachDecision.user_id == user.id, OutreachDecision.kind == kind, OutreachDecision.created_at >= since)
            .order_by(OutreachDecision.id.desc()).first())


def record(user_id: int, kind: str, sent: bool, reason: str = "", body: str | None = None) -> None:
    try:
        from models import OutreachDecision, get_session
        s = get_session()
        try:
            s.add(OutreachDecision(user_id=user_id, kind=kind, sent=bool(sent), reason=(reason or "")[:300],
                                   body=(body or None)))
            s.commit()
        finally:
            s.close()
        logger.info("OUTREACH_DECISION user=%s kind=%s sent=%s reason=%r", user_id, kind, sent, (reason or "")[:120])
    except Exception as e:  # noqa: BLE001 — a record must never cost the text
        logger.warning("OUTREACH_RECORD_FAILED user=%s kind=%s err=%s", user_id, kind, e)


def decide(user, session, kind: str, situation: str, *, must_send: bool = False, again_after_hours: float | None = None,
           now: datetime | None = None, max_chars: int = MAX_CHARS) -> str | None:
    """The text to send, or None. `situation` is what happened and what code would otherwise have sent, in full.
    must_send: the notice is owed (code already acted), so the coach words it and cannot skip.
    again_after_hours: a decision stands this long before the coach is asked again (default: the rest of their day).
    Any failure → None; the caller falls back to what it did before."""
    try:
        if not must_send and decided(session, user, kind, now, within_hours=again_after_hours) is not None:
            return None                                   # already decided; not asked again yet
        import second_look
        from workouts.review import _call, _system
        aware = (now or _utcnow()).replace(tzinfo=timezone.utc)
        facts = "\n\n".join(x for x in (state_block(user, session, now), second_look.facts(user, session, aware)) if x)
        if must_send:
            ask = ("Write the one text that tells them, in your voice: one or two short sentences, no question, no "
                   "pitch. Reply with only the text.")
        else:
            ask = WELCOME + (f" If it would not be welcome, reply with exactly {SKIP}: and the reason in a few words. If "
                             "it would, write the one short text yourself, in your voice. Reply with only that.")
        out = (_call(user.id, f"outreach.{kind}", _system(user.name or "them", getattr(user, "user_timezone", None)),
                     f"{situation}\n\n{facts}\n\n{ask}", max_tokens=900) or "").strip().strip('"')
        if not out:
            record(user.id, kind, False, "no answer from the coach")
            return None
        if out.upper().startswith(SKIP):
            if must_send:
                return None
            record(user.id, kind, False, out[len(SKIP):].lstrip(": ").strip() or "the coach chose not to")
            return None
        if len(out) > max_chars:
            record(user.id, kind, False, f"too long ({len(out)} chars)")
            return None
        record(user.id, kind, True, "", out)
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("OUTREACH_DECIDE_FAILED user=%s kind=%s err=%s", getattr(user, "id", None), kind, e)
        return None
