"""
The look-back after a conversation goes quiet (build plan step 5.3).

Mid-conversation the coach answers the last text; promises made in passing ("I'll check in tomorrow",
"ok I'll go at 7") are easy to leave unwritten. Once a conversation has been quiet for QUIET_MIN, one
cheap pass reads it back and keeps the commitments ledger true. It can open a commitment (including its
own follow-up), or close one. It cannot send: there is no send tool in its set, a tool it does not have
is refused, and whatever text it writes is thrown away.

Notes about the person are NOT its job: the per-turn memory extractor already writes those, and a second
writer on the same store makes duplicates.

Cost, held in code:
  - once per conversation (the id of the last message it read is kept; no new text from them, no pass)
  - MAX_PER_DAY passes a person a day, MAX_ROUNDS model calls a pass, MAX_PER_SWEEP people a sweep
  - nothing for an exchange too short to hold a promise
  - a failed pass is marked read, not retried
  - its own small prompt and the cheaper model (config.LOOKBACK_MODEL), not the coach's 30k-token prefix

LOOKBACK_ENABLED off, or the ledger off (COMMITMENTS_ENABLED), = nothing runs.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config
from models import get_session, User, Message

logger = logging.getLogger("cued.lookback")

QUIET_MIN = 45                 # minutes with no text either way before a conversation counts as over
MAX_AGE = timedelta(hours=24)  # older than this and the moment has passed
MAX_PER_DAY = 3
MAX_ROUNDS = 4
MAX_PER_SWEEP = 10
MAX_MESSAGES = 40
MIN_THEIR_CHARS = 12           # "ok" / "thanks" holds no promise
# Texts the coach starts on its own clock are not part of a conversation's back-and-forth.
_STATE_KEYS = ("lookback_msg", "lookback_log")

SYSTEM = """You are reading back a text conversation between a coach (Cued) and one person, after it has gone quiet. \
Nobody is waiting on you and you cannot send anything: you have no way to text them, and anything you write is discarded. \
Your only job is to keep the coach's commitments ledger true, using the two tools.

Open a commitment (open_commitment) when the conversation contains one that is not already on the list:
- who="user": they said they would do a specific thing at a specific time ("I'll meal prep Sunday night", "gym tomorrow at 7"). \
Set it due shortly AFTER the thing would be done.
- who="coach": the coach said it would come back to something or check on something ("I'll check in Monday", \
"tell me how it goes"), or asked a question that matters for the plan and never got an answer. Set it due when \
the coach said, or the next sensible moment.
Close one of THEIRS (close_commitment) when the conversation shows it is resolved, did not happen, or no longer \
applies. You cannot close one of the coach's own ("YOU said you'd"): those close when the coach has come back to it.

Rules:
- Only what was actually said. A vague intention ("I should sleep more") is not a commitment.
- Never a duplicate of one already open.
- Nothing for a reminder they asked the coach to set, or for something the coach said it would look up: \
other parts of the system keep those.
- Most conversations need no change at all. When that is the case, do not call any tool: just write the word \
"none" as plain text. (There is no tool called none.)"""


def enabled() -> bool:
    return bool(getattr(config, "LOOKBACK_ENABLED", False)) and bool(getattr(config, "COMMITMENTS_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def tools() -> list[dict]:
    import commitments
    return [commitments.OPEN_COMMITMENT_TOOL, commitments.CLOSE_COMMITMENT_TOOL]


def _state(user) -> dict:
    f = getattr(user, "features_introduced", None)
    return dict(f) if isinstance(f, dict) else {}


def _save_state(user_id: int, **changes) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return
        f = _state(u)
        f.update(changes)
        u.features_introduced = f
        flag_modified(u, "features_introduced")
        session.commit()
    finally:
        session.close()


def _tz(user):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    except Exception:  # noqa: BLE001
        return ZoneInfo("America/Los_Angeles")


def _runs_today(user, now: datetime) -> int:
    tz = _tz(user)
    today = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
    n = 0
    for iso in _state(user).get("lookback_log") or []:
        try:
            if datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).astimezone(tz).date() == today:
                n += 1
        except (TypeError, ValueError):
            continue
    return n


def due(user, session, now: datetime) -> list | None:
    """The messages of the conversation to read back, or None when there is nothing to do right now."""
    if user is None or not user.active or getattr(user, "opted_out", False):
        return None
    last = (session.query(Message).filter(Message.user_id == user.id)
            .order_by(Message.created_at.desc(), Message.id.desc()).first())
    if last is None or last.created_at is None:
        return None
    age = now - last.created_at
    if age < timedelta(minutes=QUIET_MIN) or age > MAX_AGE:
        return None
    seen = int(_state(user).get("lookback_msg") or 0)
    q = session.query(Message).filter(Message.user_id == user.id, Message.id > seen,
                                      Message.created_at >= now - MAX_AGE - timedelta(hours=12),
                                      Message.created_at <= now)
    msgs = q.order_by(Message.created_at, Message.id).all()[-MAX_MESSAGES:]
    if not any(m.direction == "in" for m in msgs):
        return None                                        # nothing new from them: not a conversation
    return msgs


def _worth_it(msgs: list) -> bool:
    theirs = " ".join((m.body or "") for m in msgs if m.direction == "in")
    return len(theirs.strip()) >= MIN_THEIR_CHARS


def _transcript(user, msgs: list) -> str:
    tz = _tz(user)
    name = (user.name or "them").split()[0]
    lines = []
    for m in msgs:
        at = m.created_at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%a %-I:%M %p").lower()
        who = name if m.direction == "in" else "Coach"
        body = " ".join((m.body or "").split())[:600]
        if body:
            lines.append(f"[{at}] {who}: {body}")
    return "\n".join(lines)


def _create(**kw):
    """The model call. A seam: tests script it."""
    from llm_client import make_client
    return make_client().messages.create(**kw)


def _dispatch(user_id: int, name: str, tool_input: dict) -> str:
    import commitments
    if name == "open_commitment":
        return commitments.handle_open_commitment(user_id, tool_input, source="lookback")
    if name == "close_commitment":
        # The coach's own promise closes when the coach keeps it (its follow-up reached them, or the coach closes
        # it in the conversation). A pass that cannot send must not mark it done.
        import re
        from models import Commitment
        m = re.search(r"\d+", str((tool_input or {}).get("id") or ""))
        if m:
            session = get_session()
            try:
                row = session.get(Commitment, int(m.group(0)))
                if row is not None and row.user_id == user_id and row.who == "coach":
                    return ("error: that one is the coach's own promise. It closes when the coach has actually come "
                            "back to it; you cannot close it. Leave it open.")
            finally:
                session.close()
        return commitments.handle_close_commitment(user_id, tool_input)
    return "error: you do not have that tool. You cannot send anything; only open_commitment and close_commitment."


def run(user_id: int, now: datetime | None = None) -> dict | None:
    """One pass for one person. Returns {"writes": [...], "rounds": n}, or None when nothing was due."""
    import commitments
    now = now or _utcnow()
    session = get_session()
    try:
        user = session.get(User, user_id)
        msgs = due(user, session, now)
        if not msgs:
            return None
        newest = max(m.id for m in msgs)
        if not _worth_it(msgs):
            _save_state(user_id, lookback_msg=newest)
            logger.info("LOOKBACK_SKIPPED user=%s reason=too_short", user_id)
            return None
        if _runs_today(user, now) >= MAX_PER_DAY:
            logger.info("LOOKBACK_SKIPPED user=%s reason=daily_cap", user_id)
            return None
        block = commitments.context_block(user, session, now) or "## OPEN COMMITMENTS\nNone open."
        tz = _tz(user)
        local_now = now.replace(tzinfo=timezone.utc).astimezone(tz)
        prompt = (f"It is now {local_now.strftime('%A %Y-%m-%d %-I:%M %p')} their time ({tz.key}).\n\n"
                  f"{block}\n\n## THE CONVERSATION THAT JUST WENT QUIET\n{_transcript(user, msgs)}\n\n"
                  "Read it back and make the ledger true. Times you give are their local time.")
        log = [iso for iso in (_state(user).get("lookback_log") or [])][-9:] + [now.replace(microsecond=0).isoformat()]
    finally:
        session.close()
    # Marked read before the call: a pass that fails is not retried, and two sweeps cannot both run it.
    _save_state(user_id, lookback_msg=newest, lookback_log=log)

    messages = [{"role": "user", "content": prompt}]
    writes, rounds = [], 0
    model = getattr(config, "LOOKBACK_MODEL", None) or config.MEMORY_EXTRACTOR_MODEL
    try:
        while rounds < MAX_ROUNDS:
            rounds += 1
            resp = _create(model=model, max_tokens=1200, system=SYSTEM, tools=tools(), messages=messages)
            try:
                from cost_tracking import track
                track(user_id, "lookback", model, resp)
            except Exception:  # noqa: BLE001
                pass
            uses = [b for b in (resp.content or []) if getattr(b, "type", None) == "tool_use"]
            if not uses:
                break                                      # any text it wrote ends here: it is never sent
            results = []
            for b in uses:
                out = _dispatch(user_id, b.name, dict(b.input or {}))
                ok = out.startswith("ok")
                if b.name in ("open_commitment", "close_commitment"):
                    logger.info("LOOKBACK_WRITE user=%s tool=%s ok=%s input=%r result=%r", user_id, b.name, ok,
                                dict(b.input or {}), out[:120])
                    if ok:
                        writes.append({"tool": b.name, "input": dict(b.input or {})})
                else:
                    logger.warning("LOOKBACK_REFUSED user=%s tool=%s", user_id, b.name)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
            messages = messages + [{"role": "assistant", "content": resp.content}, {"role": "user", "content": results}]
    except Exception as e:  # noqa: BLE001 — never retried: the conversation is already marked read
        logger.warning("LOOKBACK_FAILED user=%s rounds=%s err=%s", user_id, rounds, e)
        return None
    logger.info("LOOKBACK_DONE user=%s rounds=%s writes=%s", user_id, rounds, len(writes))
    return {"writes": writes, "rounds": rounds}


def sweep(now: datetime | None = None) -> int:
    """Scheduler sweep. Returns the number of passes that ran."""
    if not enabled():
        return 0
    now = now or _utcnow()
    session = get_session()
    try:
        ids = [uid for (uid,) in (session.query(Message.user_id)
                                  .filter(Message.direction == "in", Message.created_at >= now - MAX_AGE,
                                          Message.created_at <= now - timedelta(minutes=QUIET_MIN))
                                  .distinct().all())]
    finally:
        session.close()
    ran = 0
    for uid in ids:
        if ran >= MAX_PER_SWEEP:
            break
        try:
            if run(uid, now) is not None:
                ran += 1
        except Exception as e:  # noqa: BLE001
            logger.error("LOOKBACK_SWEEP_FAILED user=%s err=%s", uid, e, exc_info=True)
    return ran
