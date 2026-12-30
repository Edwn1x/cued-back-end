"""
The commitments ledger (build plan step 2.3).

What they said they'd do ("I'll meal prep Sunday") and what the coach said it would come back to
("I'll check in Thursday on how the three sessions went") are rows, not lines in a conversation that
rolls out of context. One table: who, what, when it is due, how it ended.

  open_ / close                 the writes (tools open_commitment / close_commitment call them)
  context_block                 OPEN COMMITMENTS, in the coach's context on every path
  fire_due                      the sweep (60s): when one comes due, the coach follows up

The rules the sweep holds in code, so no prompt has to:
  - a due item is followed up once. The claim is an atomic update, so two workers cannot both send.
  - everything due for one person goes out as ONE text.
  - never into a live conversation, at night, in class or mid-workout (the heartbeat's own guardrails).
    The coach sees the due item in its context and handles it in the conversation instead.
  - into silence it backs off: with one follow-up already unanswered, the next waits a day and is
    written lighter. After FOLLOW_UP_LIMIT unanswered follow-ups code sends nothing more; the items
    stay on file and the coach sees them when the person is back. A text from them resets the count.
  - the coach's own promise closes only when the text reached them (send_sms returned an id). Held,
    failed or suppressed: it stays open and is tried again.
  - their commitment stays open after the follow-up until they say how it went (the coach closes it),
    and is dropped after EXPIRE_DAYS so the list stays true.

Not for lookups ("I'll find the room and text you": agent_tasks) or reminders they asked for
(reminders). COMMITMENTS_ENABLED off = no tools, no block, no sweep.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config
import went_out
from models import get_session, User, Message, Commitment

logger = logging.getLogger("cued.commitments")

WHO = ("user", "coach")
WHAT_MIN, WHAT_MAX = 8, 200
OPEN_MAX = 8                    # open rows per person
FOLLOW_UP_LIMIT = 2             # unanswered follow-ups after which code sends nothing more
LIGHT_DELAY = timedelta(hours=24)
USER_FOLLOW_UP_GAP_H = 20       # at most one "how did it go" a day; the coach's own promises are not capped
DEFER = timedelta(minutes=30)   # put off: live conversation, night, class, a send that did not land
MAX_ATTEMPTS = 3                # tries to write/send one follow-up before it is parked
EXPIRE_DAYS = 7                 # a parked item this far past due is dropped
MAX_AHEAD = timedelta(days=60)
MESSAGE_TYPE = "follow_up"
# The heartbeat's reasons that mean "not now", as opposed to "never for this person".
_NEVER = {"waitlisted"}


def enabled() -> bool:
    return bool(getattr(config, "COMMITMENTS_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _norm(what: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (what or "").lower()).strip()


_FILLER = {"a", "an", "the", "at", "on", "in", "to", "my", "their", "of", "and", "about", "for", "with", "it", "how", "after", "before"}


def _same_thing(a: str, b: str) -> bool:
    """The same commitment said again, perhaps with a time or a detail added ("…at 4pm")."""
    na, nb = _norm(a), _norm(b)
    if na == nb:
        return True
    ta, tb = set(na.split()) - _FILLER, set(nb.split()) - _FILLER
    if not ta or not tb:
        return False
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    return len(small) >= 3 and len(small & big) / len(small) >= 0.8


def _summary(r: Commitment) -> dict:
    return {"id": r.id, "who": r.who, "what": r.what, "due_at": r.due_at, "status": r.status,
            "follow_ups": r.follow_ups or 0, "light": bool(r.light)}


# ── writes ───────────────────────────────────────────────────────────────────

def open_(user_id: int, who: str, what: str, *, due_at: datetime | None = None, source: str = "model") -> dict:
    """Open one (or move the time of the same one said again). Raises ValueError with a reason the coach can act on."""
    who = (who or "").strip().lower()
    what = " ".join((what or "").split())
    if who not in WHO:
        raise ValueError("who must be 'user' (something they said they'd do) or 'coach' (something you said you'd come back to)")
    if not (WHAT_MIN <= len(what) <= WHAT_MAX):
        raise ValueError(f"what must be {WHAT_MIN} to {WHAT_MAX} characters: the thing itself, in plain words")
    now = _utcnow()
    if due_at is not None and due_at > now + MAX_AHEAD:
        raise ValueError("due too far out: a commitment is something for the next weeks, the goal holds the rest")
    session = get_session()
    try:
        rows = (session.query(Commitment).filter(Commitment.user_id == user_id, Commitment.status == "open")
                .order_by(Commitment.id).all())
        same = next((r for r in rows if r.who == who and _same_thing(r.what, what)), None)
        if same is not None:
            if due_at is not None:
                same.due_at = same.next_check_at = due_at
                same.light, same.attempts = False, 0
            session.commit()
            logger.info("COMMITMENT_UPDATED user=%s id=%s due=%s", user_id, same.id, same.due_at)
            return _summary(same)
        if len(rows) >= OPEN_MAX:
            raise ValueError(f"{OPEN_MAX} are already open: close the ones that are resolved or moot before opening another")
        r = Commitment(user_id=user_id, who=who, what=what, due_at=due_at, next_check_at=due_at, status="open",
                       source=source, opened_at=now, follow_ups=0, attempts=0, light=False)
        session.add(r)
        session.commit()
        logger.info("COMMITMENT_OPENED user=%s id=%s who=%s due=%s what=%r", user_id, r.id, who, due_at, what[:80])
        return _summary(r)
    finally:
        session.close()


def close(user_id: int, commitment_id, outcome: str, *, status: str = "done") -> bool:
    session = get_session()
    try:
        r = session.get(Commitment, int(commitment_id))
        if r is None or r.user_id != user_id or r.status != "open":
            return False
        r.status = status if status in ("done", "dropped") else "done"
        r.outcome = " ".join((outcome or "").split())[:300] or None
        r.closed_at = _utcnow()
        r.next_check_at = None
        session.commit()
        logger.info("COMMITMENT_CLOSED user=%s id=%s status=%s outcome=%r", user_id, r.id, r.status, (r.outcome or "")[:80])
        return True
    except (TypeError, ValueError):
        return False
    finally:
        session.close()


def promise(user_id: int, source: str, what: str, due_at: datetime) -> dict | None:
    """A promise CODE makes on the coach's behalf (a "later" to the goal talk, to the Sunday sit-down): one open
    row per source, moved when the time changes. None when the ledger is off or the write fails."""
    if not enabled():
        return None
    try:
        session = get_session()
        try:
            r = (session.query(Commitment).filter(Commitment.user_id == user_id, Commitment.status == "open",
                                                  Commitment.source == source).first())
            if r is not None:
                r.what, r.due_at, r.next_check_at, r.light, r.attempts = what[:WHAT_MAX], due_at, due_at, False, 0
                session.commit()
                logger.info("COMMITMENT_UPDATED user=%s id=%s due=%s source=%s", user_id, r.id, due_at, source)
                return _summary(r)
        finally:
            session.close()
        return open_(user_id, "coach", what, due_at=due_at, source=source)
    except Exception as e:  # noqa: BLE001 — the caller's own state is already saved
        logger.warning("COMMITMENT_PROMISE_FAILED user=%s source=%s err=%s", user_id, source, e)
        return None


def close_by_source(user_id: int, source: str, outcome: str) -> int:
    """Drop the open promise code made for `source`, when what it was for has been settled another way."""
    if not enabled():
        return 0
    session = get_session()
    try:
        rows = (session.query(Commitment).filter(Commitment.user_id == user_id, Commitment.status == "open",
                                                 Commitment.source == source).all())
        for r in rows:
            r.status, r.outcome, r.closed_at, r.next_check_at = "dropped", outcome[:300], _utcnow(), None
        if rows:
            session.commit()
            logger.info("COMMITMENT_CLOSED user=%s source=%s n=%s outcome=%r", user_id, source, len(rows), outcome[:80])
        return len(rows)
    except Exception as e:  # noqa: BLE001
        logger.warning("COMMITMENT_CLOSE_BY_SOURCE_FAILED user=%s source=%s err=%s", user_id, source, e)
        return 0
    finally:
        session.close()


def open_items(user_id: int, session) -> list:
    return (session.query(Commitment).filter(Commitment.user_id == user_id, Commitment.status == "open")
            .order_by(Commitment.due_at.is_(None), Commitment.due_at, Commitment.id).all())


# ── what the coach sees ──────────────────────────────────────────────────────

def _tz(user):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    except Exception:  # noqa: BLE001
        return ZoneInfo("America/Los_Angeles")


def _when(dt: datetime, tz, now: datetime) -> str:
    local = dt.replace(tzinfo=timezone.utc).astimezone(tz)
    today = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
    day = {0: "today", 1: "tomorrow", -1: "yesterday"}.get((local.date() - today).days) or local.strftime("%a %b %-d")
    return f"{day} {local.strftime('%-I:%M %p').lower().replace(':00', '')}"


def context_block(user, session, now: datetime | None = None) -> str | None:
    if not enabled() or user is None:
        return None
    try:
        rows = open_items(user.id, session)
        if not rows:
            return ("## OPEN COMMITMENTS\nNone open. When they say they'll do a specific thing at a specific time, or you "
                    "say you'll come back to something, open one (open_commitment) in that same turn: a promise with no "
                    "row behind it won't happen.")
        now = now or _utcnow()
        tz = _tz(user)
        lines = ["## OPEN COMMITMENTS (what they said they'd do, and what you said you'd come back to)"]
        for r in rows:
            head = "THEY said they'd" if r.who == "user" else "YOU said you'd"
            if r.due_at is None:
                due = "no time set"
            elif r.due_at <= now:
                due = f"was due {_when(r.due_at, tz, now)}"
            else:
                due = f"due {_when(r.due_at, tz, now)}"
            asked = ""
            if r.follow_ups:
                asked = f"; you already followed up {'once' if r.follow_ups == 1 else f'{r.follow_ups} times'}, no answer yet"
            owed = (" — YOU OWE THIS: you said you would and the time has passed. Do it in this reply, before "
                    "anything else you add.") if (r.who == "coach" and r.due_at is not None and r.due_at <= now) else ""
            lines.append(f"- [c{r.id}] {head}: {r.what} ({due}{asked}){owed}")
        lines.append(
            "When they tell you how one went, or it is plainly moot, close it (close_commitment, with what happened). "
            "One that was due and they are here now: bring it up yourself, once, in passing, not as an audit. Code "
            "follows up on a due one when the conversation is quiet, so don't send a separate check-in before its time. "
            "Open a new one (open_commitment) in the same turn you say you'll come back to something, or they name a "
            "specific thing they'll do and when. Not for vague intentions, not for a reminder they asked for "
            "(set_reminder), not for something you'll look up (schedule_task).")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a block must never break a turn
        logger.warning("COMMITMENTS_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


# ── tools ────────────────────────────────────────────────────────────────────

OPEN_COMMITMENT_TOOL = {
    "name": "open_commitment",
    "description": (
        "Write down a commitment so it is not lost: something THEY said they'd do at a specific time (who='user': "
        "'meal prep on Sunday', 'gym tomorrow at 7'), or something YOU said you'd come back to (who='coach': 'check "
        "how the three sessions went on Thursday'). Code has you follow up when it comes due and the conversation "
        "is quiet. Give the time as due_local (their local time) or in_minutes; for theirs, make it shortly AFTER "
        "the thing would be done. Not for a reminder they asked for (set_reminder) or a lookup (schedule_task). Not for a "
        "single meal or snack they mention ('gonna grab In-N-Out', 'I'll send a pic when I eat'): that is what logging "
        "is for. A commitment is something they are working toward or might skip: a session, a week's meal prep, a "
        "weigh-in, an appointment, a habit they are starting."),
    "input_schema": {"type": "object", "properties": {
        "who": {"type": "string", "enum": list(WHO)},
        "what": {"type": "string", "description": "the thing itself, in a few plain words"},
        "due_local": {"type": "string", "description": "YYYY-MM-DDTHH:MM in their local time"},
        "in_minutes": {"type": "integer", "description": "minutes from now, instead of due_local"}},
        "required": ["who", "what"]},
}
CLOSE_COMMITMENT_TOOL = {
    "name": "close_commitment",
    "description": (
        "Close an open commitment from OPEN COMMITMENTS once it is resolved: they did it, they didn't, the plan "
        "changed, or you followed up and have the answer. id is the [c12] tag. outcome is what happened, in a few "
        "words. dropped=true when it is moot rather than done."),
    "input_schema": {"type": "object", "properties": {
        "id": {"type": "string"}, "outcome": {"type": "string"}, "dropped": {"type": "boolean"}},
        "required": ["id", "outcome"]},
}


def tools() -> list[dict]:
    return [OPEN_COMMITMENT_TOOL, CLOSE_COMMITMENT_TOOL] if enabled() else []


def handle_open_commitment(user_id: int, tool_input: dict, *, source: str = "model", **_kw) -> str:
    if not enabled():
        return "error: not switched on"
    ti = tool_input or {}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return "error: user not found"
        tz = _tz(user)
    finally:
        session.close()
    now = _utcnow()
    due = None
    try:
        if ti.get("due_local"):
            from agent_tasks import _parse_local
            due = _parse_local(str(ti["due_local"]), tz)
            if due is None:
                raise ValueError("due_local must look like 2026-12-07T18:30 (their local time)")
        elif ti.get("in_minutes") is not None:
            due = now + timedelta(minutes=max(1, int(ti["in_minutes"])))
        if due is not None and due < now - timedelta(minutes=5):
            raise ValueError("that time has passed: give a time from now on, or leave it off")
        row = open_(user_id, ti.get("who"), ti.get("what"), due_at=due, source=source)
    except (ValueError, TypeError) as e:
        return f"error: {e}"
    when = f", due {_when(row['due_at'], tz, now)}" if row["due_at"] else ", no time set (it stays in your context; code will not follow up on it)"
    return f"ok: on file as [c{row['id']}]{when}. Don't tell them you wrote it down."


def handle_close_commitment(user_id: int, tool_input: dict, **_kw) -> str:
    if not enabled():
        return "error: not switched on"
    ti = tool_input or {}
    m = re.search(r"\d+", str(ti.get("id") or ""))
    outcome = (ti.get("outcome") or "").strip()
    if not m or not outcome:
        return "error: give the [c…] id from OPEN COMMITMENTS and what happened"
    if not close(user_id, int(m.group(0)), outcome, status="dropped" if ti.get("dropped") else "done"):
        return "error: no open commitment with that id (see OPEN COMMITMENTS)"
    return "ok: closed."


# ── the follow-up ────────────────────────────────────────────────────────────

# The two heartbeat rules that ration texts the coach starts on its own: its cap on check-ins a day, and "not a
# second unprompted text while the last one is unanswered" (three hours). They do not hold a check the coach
# promised for a set time (see run_due).
_RATIONED = frozenset({"daily_budget", "proactive_stack"})


def _blocked(user, session, now: datetime, *, promised: bool = False) -> str | None:
    """Why a proactive text must not go right now, or None. The heartbeat's own guardrails (night, class,
    mid-workout, a live conversation, an unanswered nudge just sent), minus its 'still in setup' rule for
    people whose setup runs in the coach's own loop. `promised`: asked for a check the coach promised for a set
    time, which the rationing rules (_RATIONED) do not hold; every other rule still does."""
    import heartbeat
    reason = heartbeat.guardrail_reason(user, session, now=now.replace(tzinfo=timezone.utc),
                                        skip=_RATIONED if promised else frozenset())
    if reason != "onboarding":
        return reason
    # In setup under the one loop: the heartbeat stops at 'onboarding', so check the ones that matter here.
    if heartbeat._in_standing_quiet_hours(user, now=now.replace(tzinfo=timezone.utc), session=session):
        return "quiet_hours_standing"
    if user.quiet_until and now < user.quiet_until:
        return "quiet_hours"
    last_in = (session.query(Message.created_at).filter(Message.user_id == user.id, Message.direction == "in")
               .order_by(Message.created_at.desc()).first())
    if last_in and last_in[0] and (now - last_in[0]) < timedelta(minutes=config.HEARTBEAT_ACTIVE_CONVO_MINUTES):
        return "active_conversation"
    return None


def _can_have_a_coach_turn(user) -> bool:
    if (user.onboarding_step or 0) >= 3:
        return True
    try:
        import intake
        return bool(intake.enabled_for(user))
    except Exception:  # noqa: BLE001
        return False


def unanswered(user_id: int, session) -> int:
    """Follow-ups sent since their last text."""
    last_in = (session.query(Message.created_at).filter(Message.user_id == user_id, Message.direction == "in")
               .order_by(Message.created_at.desc()).first())
    q = session.query(Message).filter(Message.user_id == user_id, Message.direction == "out",
                                      Message.message_type == MESSAGE_TYPE)
    if last_in and last_in[0]:
        q = q.filter(Message.created_at > last_in[0])
    return q.count()


_SILENT = re.compile(r"^\s*\[?(silent|react|none)\]?\s*$", re.I)


def shape(text: str | None) -> str | None:
    """At most two bubbles and one question; None when there is nothing to send."""
    t = (text or "").strip()
    if not t or _SILENT.match(t):
        return None
    bubbles = [b.strip() for b in re.split(r"\s*\n?---\n?\s*", t) if b.strip()][:2]
    out, asked = [], False
    for b in bubbles:
        if "?" in b:
            if asked:
                continue                                   # a second question: that bubble goes
            b = b[: b.index("?") + 1]                      # and nothing after the first question mark
            asked = True
        out.append(b)
    return " --- ".join(out) or None


def write_followup(user, items: list[dict], *, light: bool) -> str | None:
    """The coach's follow-up text for what just came due, written with the same context as any reply."""
    from agent_loop import _voice_prompt, build_loop_context, _join_text, stable_cache_control
    from cost_tracking import track
    from llm_client import make_client
    session = get_session()
    try:
        u = session.get(User, user.id)
        context = build_loop_context(u, session)
    finally:
        session.close()
    theirs = [i["what"] for i in items if i["who"] == "user"]
    yours = [i["what"] for i in items if i["who"] == "coach"]
    parts = ["## FOLLOW-UP DUE (you are starting this text; they have not just written to you)"]
    if theirs:
        parts.append("They said they'd: " + "; ".join(theirs) + ". The time for it has passed. Ask how it went, the way "
                     "you'd ask a client you like. Missing data is unknown, not a miss: do not assume they didn't.")
    if yours:
        parts.append("You said you'd come back to: " + "; ".join(yours) + ". Do that now, with what you can see in the "
                     "context (their week, what they logged). If it needs their answer, ask the one question. You can only text "
                     "from here: if the promise was to change or fix something and the context does not show it done, do "
                     "not say it is. Say it is still to do and get the one thing you need from them to do it.")
    if light:
        parts.append("Your last follow-up got no answer. Make this one lighter: ONE short line, no pressure, nothing "
                     "that reads as checking up on them, and it must be fine for them not to answer.")
    parts.append("If their recent texts show they want space (they told you to stop, were upset with you, or you told "
                 "them you would wait for them to text), send nothing: reply exactly [silent].")
    parts.append("Write only the text to send. One bubble, two at most (separate with a line of ---). At most ONE question. "
                 "No greeting by name, no 'just checking in', no recap of what they already know. If, from the context, "
                 "this is already answered or no longer makes sense to send, reply exactly [silent].")
    system = [{"type": "text", "text": _voice_prompt(), "cache_control": stable_cache_control()},
              {"type": "text", "text": "\n\n".join(parts) + "\n\n" + context}]
    try:
        from plain_voice import prompt_block as _plain_voice_block
        pv = _plain_voice_block(user)
        if pv:
            system.insert(1, {"type": "text", "text": pv})
    except Exception:  # noqa: BLE001
        pass
    client = make_client()
    resp = client.messages.create(model=config.AGENT_LOOP_MODEL, max_tokens=1500, system=system,
                                  thinking={"type": "adaptive"}, output_config={"effort": "low"},
                                  messages=[{"role": "user", "content": "Write the follow-up now."}])
    try:
        track(user.id, "commitments.followup", config.AGENT_LOOP_MODEL, resp)
    except Exception:  # noqa: BLE001
        pass
    if getattr(resp, "stop_reason", None) == "max_tokens":
        return None
    text = (_join_text(resp.content) or "").strip()
    from agent_tools import has_leaked_tool_xml
    return None if has_leaked_tool_xml(text) else text


def _claim(session, ids: list[int], now: datetime) -> list[int]:
    """Take the due rows for this run. Atomic per row: only one caller's update matches."""
    got = []
    for cid in ids:
        n = (session.query(Commitment)
             .filter(Commitment.id == cid, Commitment.status == "open", Commitment.next_check_at.isnot(None),
                     Commitment.next_check_at <= now)
             .update({"next_check_at": None, "attempts": Commitment.attempts + 1}, synchronize_session=False))
        if n:
            got.append(cid)
    session.commit()
    return got


def _put_off(session, ids: list[int], until: datetime, **also) -> None:
    session.query(Commitment).filter(Commitment.id.in_(ids), Commitment.status == "open").update(
        {"next_check_at": until, **also}, synchronize_session=False)
    session.commit()


@went_out.sent_by(MESSAGE_TYPE)
def run_due(user_id: int, now: datetime) -> bool:
    """Follow up on everything due for one person, in one text. True when a text reached them."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        due = (session.query(Commitment)
               .filter(Commitment.user_id == user_id, Commitment.status == "open",
                       Commitment.next_check_at.isnot(None), Commitment.next_check_at <= now)
               .order_by(Commitment.due_at, Commitment.id).all())
        if not due:
            return False
        ids = [r.id for r in due]
        if user is None or not user.active:
            for r in due:
                r.status, r.outcome, r.closed_at, r.next_check_at = "dropped", "account gone", now, None
            session.commit()
            return False
        if getattr(user, "opted_out", False) or not _can_have_a_coach_turn(user):
            _put_off(session, ids, now + timedelta(hours=6))          # not lost: they may come back / finish setup
            logger.info("COMMITMENT_DEFERRED user=%s ids=%s reason=%s", user_id, ids,
                        "opted_out" if getattr(user, "opted_out", False) else "no_coach_turn")
            return False
        # Tonight's recap is the coach's and goes within the hour (coach_recap.py): "how did it go" about their own
        # plans waits for it and can ride in it, instead of a second text minutes from the recap. A check the coach
        # promised for a set time is not held. Never past the recap's window: then it goes as before.
        try:
            import coach_recap
            _recap_at = coach_recap.hold_for_recap(session, user, now) if any(r.who == "user" for r in due) else None
        except Exception as e:  # noqa: BLE001 — the follow-up goes as before
            logger.warning("COMMITMENT_RECAP_HOLD_FAILED user=%s err=%s", user_id, e)
            _recap_at = None
        if _recap_at:
            theirs = [r.id for r in due if r.who == "user"]
            _put_off(session, theirs, _recap_at)
            logger.info("COMMITMENT_DEFERRED user=%s ids=%s reason=tonights_recap until=%s", user_id, theirs, _recap_at)
            due = [r for r in due if r.id not in theirs]
            ids = [r.id for r in due]
            if not ids:
                return False
        reason = _blocked(user, session, now)
        if reason in _RATIONED:
            # A check the coach promised for a set time goes at that time. Production 2026-12-26: "I'll check how
            # your legs feel that day before we decide", due 2:00 pm. A check-in about the weather had gone at
            # 1:21 pm and was unanswered, so the promise was held here and would have been until after 4:21 pm;
            # it only happened because they texted first at 2:23 pm. They were told that check was coming: it is
            # not one more text piled on a quiet person. Night, class, a workout, a hold and a live conversation
            # still hold it, and "how did it go" about their own plans still waits.
            kept = [r for r in due if r.who == "coach" and r.due_at is not None]
            if kept and not _blocked(user, session, now, promised=True):
                rest = [r.id for r in due if r not in kept]
                if rest:
                    _put_off(session, rest, now + DEFER)
                logger.info("COMMITMENT_PROMISE_NOT_HELD user=%s ids=%s past=%s put_off=%s",
                            user_id, [r.id for r in kept], reason, rest)
                due, ids, reason = kept, [r.id for r in kept], None
        if reason in _NEVER:
            _put_off(session, ids, now + timedelta(hours=24))
            return False
        if reason:
            _put_off(session, ids, now + DEFER)
            logger.info("COMMITMENT_DEFERRED user=%s ids=%s reason=%s", user_id, ids, reason)
            return False
        from agent_tools import live_turn_in_progress
        if live_turn_in_progress(user_id):
            _put_off(session, ids, now + DEFER)
            return False
        # They asked for fewer texts ("chill with the texts": users.checkin_level = less). Only a check-in the coach
        # actually promised goes out. Anything the look-back opened is dropped when it comes due, and "how did it
        # go" about their own plans waits for them to text (production 2026-12-05: a follow-up about small talk was
        # queued for someone who had just told the coach to back off).
        if (getattr(user, "checkin_level", None) or "").strip().lower() == "less":
            keep = []
            for r in due:
                if r.source == "lookback":
                    r.status, r.outcome, r.closed_at, r.next_check_at = "dropped", "not sent: they asked for fewer texts", now, None
                elif r.who == "user":
                    r.next_check_at = None
                else:
                    keep.append(r)
            session.commit()
            if len(keep) != len(due):
                logger.info("COMMITMENT_HELD user=%s reason=fewer_texts kept=%s of=%s", user_id, [r.id for r in keep], ids)
            due, ids = keep, [r.id for r in keep]
            if not ids:
                return False
        # Into silence: back off, then stop.
        quiet = unanswered(user_id, session)
        if quiet >= FOLLOW_UP_LIMIT:
            _put_off(session, ids, None)
            logger.info("COMMITMENT_PARKED user=%s ids=%s reason=follow_up_limit unanswered=%s", user_id, ids, quiet)
            return False
        light = False
        if quiet >= 1:
            # Asking "how did it go" again into silence waits a day and goes lighter. The coach's OWN promise does
            # not wait: they asked for that check-in (simulated 2026-12-05: "u were supposed to check in at 9").
            fresh = [r.id for r in due if r.who == "user" and not r.light]
            if fresh:
                _put_off(session, fresh, now + LIGHT_DELAY, light=True)
                logger.info("COMMITMENT_DEFERRED user=%s ids=%s reason=unanswered_follow_up next=light", user_id, fresh)
                due = [r for r in due if r.id not in fresh]
                ids = [r.id for r in due]
                if not ids:
                    return False
            light = all(r.who == "user" for r in due)
        # One "how did it go" a day. Simulated 2026-12-05: three in twenty hours, each answered, so the silence
        # back-off below never applied. A check-in the coach promised is not held by this.
        last_ask = (session.query(Message.created_at)
                    .filter(Message.user_id == user_id, Message.direction == "out", Message.message_type == MESSAGE_TYPE)
                    .order_by(Message.created_at.desc()).first())
        if last_ask and last_ask[0] and (now - last_ask[0]) < timedelta(hours=USER_FOLLOW_UP_GAP_H):
            theirs = [r.id for r in due if r.who == "user"]
            if theirs:
                _put_off(session, theirs, last_ask[0] + timedelta(hours=USER_FOLLOW_UP_GAP_H))
                logger.info("COMMITMENT_DEFERRED user=%s ids=%s reason=one_a_day", user_id, theirs)
                due = [r for r in due if r.id not in theirs]
                ids = [r.id for r in due]
                if not ids:
                    return False
        over = [r.id for r in due if (r.attempts or 0) >= MAX_ATTEMPTS]
        if over:
            _put_off(session, over, None)
            logger.warning("COMMITMENT_PARKED user=%s ids=%s reason=attempts", user_id, over)
            ids = [i for i in ids if i not in over]
            if not ids:
                return False
        ids = _claim(session, ids, now)
        if not ids:
            return False
        items = [_summary(r) for r in session.query(Commitment).filter(Commitment.id.in_(ids)).order_by(Commitment.id)]
        session.refresh(user)                                # the commits above expired it; reload before detaching
        session.expunge(user)
    finally:
        session.close()

    text, covered = None, False
    try:
        raw = write_followup(user, items, light=light)
        covered = bool(raw and _SILENT.match(raw))          # the coach read the context and found nothing left to say
        text = shape(raw)
    except Exception as e:  # noqa: BLE001
        logger.warning("COMMITMENT_FOLLOWUP_WRITE_FAILED user=%s ids=%s err=%s", user_id, ids, e)
    if covered:
        session = get_session()
        try:
            for r in session.query(Commitment).filter(Commitment.id.in_(ids), Commitment.status == "open").all():
                r.attempts = 0
                if r.who == "coach":
                    r.status, r.closed_at, r.outcome = "dropped", now, "already covered when it came due"
            session.commit()                                  # theirs stay open and parked (next_check_at is None)
        finally:
            session.close()
        logger.info("COMMITMENT_ALREADY_COVERED user=%s ids=%s", user_id, ids)
        return False
    sid = None
    if text:
        import sms
        try:
            sid = sms.send_sms(user.phone, text, user_id=user_id, message_type=MESSAGE_TYPE)
        except Exception as e:  # noqa: BLE001
            logger.warning("COMMITMENT_FOLLOWUP_SEND_FAILED user=%s ids=%s err=%s", user_id, ids, e)
    session = get_session()
    try:
        rows = session.query(Commitment).filter(Commitment.id.in_(ids)).all()
        if not sid:
            for r in rows:                                   # nothing reached them: still owed, tried again later
                if r.status == "open":
                    r.next_check_at = now + DEFER
            session.commit()
            logger.info("COMMITMENT_FOLLOWUP_NOT_SENT user=%s ids=%s reason=%s", user_id, ids, "no_text" if not text else "send")
            return False
        for r in rows:
            if r.status != "open":
                continue
            r.follow_ups = (r.follow_ups or 0) + 1
            r.last_follow_up_at = now
            r.attempts = 0
            if r.who == "coach":                             # the coach's promise was to come back: it has
                r.status, r.closed_at, r.outcome = "done", now, f"followed up: {text[:200]}"
        session.commit()
        logger.info("COMMITMENT_FOLLOWED_UP user=%s ids=%s light=%s", user_id, ids, light)
        return True
    finally:
        session.close()


def _expire(now: datetime) -> None:
    session = get_session()
    try:
        cutoff = now - timedelta(days=EXPIRE_DAYS)
        rows = (session.query(Commitment)
                .filter(Commitment.status == "open", Commitment.next_check_at.is_(None),
                        ((Commitment.due_at.isnot(None)) & (Commitment.due_at < cutoff))
                        | ((Commitment.due_at.is_(None)) & (Commitment.opened_at < cutoff - timedelta(days=EXPIRE_DAYS))))
                .all())
        for r in rows:
            r.status, r.outcome, r.closed_at = "dropped", "expired: never resolved", now
        if rows:
            session.commit()
            logger.info("COMMITMENTS_EXPIRED n=%s", len(rows))
    finally:
        session.close()


def fire_due(now: datetime | None = None) -> int:
    """Scheduler sweep (60s). Returns the number of follow-up texts that reached someone."""
    if not enabled():
        return 0
    now = now or _utcnow()
    session = get_session()
    try:
        user_ids = [uid for (uid,) in (session.query(Commitment.user_id)
                                       .filter(Commitment.status == "open", Commitment.next_check_at.isnot(None),
                                               Commitment.next_check_at <= now).distinct().all())]
    finally:
        session.close()
    sent = 0
    for uid in user_ids:
        try:
            if run_due(uid, now):
                sent += 1
        except Exception as e:  # noqa: BLE001 — one person's row must not block the rest
            logger.error("COMMITMENT_FIRE_FAILED user=%s err=%s", uid, e, exc_info=True)
    try:
        _expire(now)
    except Exception as e:  # noqa: BLE001
        logger.warning("COMMITMENTS_EXPIRE_FAILED err=%s", e)
    return sent
