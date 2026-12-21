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
- who="coach": the coach SAID it would do something later, or come back to something ("I'll check in Monday", \
"I'll sort that out", "I'll text you tonight"). Set it due when the coach said, or within a day if it gave no time. \
Advice, encouragement and a plan for THEM ("we'll build up slowly") are not promises, and neither is something the \
coach had already done by the end of the conversation.
Every open_commitment needs `said`: the exact words from the conversation that make it a commitment (theirs for \
who="user", the coach's for who="coach"). No quote, no commitment.
Close one of THEIRS (close_commitment) only when THEY said how it went, or that it is off. Quote them in `said`. \
A plan nobody mentioned again is still open: silence is not an answer, and what the coach said or left out (a recap \
that did not mention it) is not evidence of what they did. Leave it; it is followed up, or it expires by itself. \
You cannot close one of the coach's own ("YOU said you'd"): those close when the coach has come back to it.

Rules:
- Only what was actually said. A vague intention ("I should sleep more") is not a commitment.
- A question the coach asked that got no answer is NOT a promise. Do not open a follow-up for it.
- A single meal or snack they mention ("gonna grab In-N-Out", "I'll send a pic when I eat") is not a commitment: \
that is what logging is for. Open one only for something they are working toward or might skip: a session, a week's \
meal prep, a weigh-in, an appointment, a habit they are starting.
- If they told the coach to stop or back off, or the coach said it would wait for them to text, open nothing for the coach.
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
    import copy
    import commitments
    opener = copy.deepcopy(commitments.OPEN_COMMITMENT_TOOL)        # the look-back's own: a quote is required
    opener["input_schema"]["properties"]["said"] = {
        "type": "string", "description": "the exact words from the conversation that make this a commitment"}
    opener["input_schema"]["required"] = ["who", "what", "said"]
    closer = copy.deepcopy(commitments.CLOSE_COMMITMENT_TOOL)      # and so is one to close: their own words
    closer["input_schema"]["properties"]["said"] = {
        "type": "string", "description": "their exact words that show how it went, or that it is off"}
    closer["input_schema"]["required"] = sorted(set(closer["input_schema"].get("required") or []) | {"id", "outcome", "said"})
    return [opener, closer]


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
    if (getattr(user, "checkin_level", None) or "").strip().lower() == "less":
        return None                                        # they asked for fewer texts: nothing new gets queued for them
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


def _words(s: str) -> str:
    """For comparing a quote with a text: lowercase, no punctuation, spaces collapsed."""
    import re
    return " ".join(re.sub(r"[^a-z0-9 ]", "", (s or "").lower().replace("’", "'").replace("\n", " ")).split())


_QUESTION_OPENERS = frozenset("how what whats when where who why which did do does are is was were want".split())


def _is_question(source: str, quote: str) -> bool:
    """Whether the quoted words are a question where they stand in the text.

    This is the whole of what code decides about a promise of the coach's; which statements are promises is the
    reader's call. It used to be a list of verbs (check, text, remind …) matched against the whole message:
    "I'll sort that out" was refused because "sort" was not on it (production 2026-12-20), and any promise was
    refused when the same text ended on a question."""
    import re
    q = _words(quote)
    for sentence in re.split(r"(?<=[.?!])\s+|\n+", source or ""):
        s = _words(sentence)
        if s and (q in s or s in q):
            if sentence.strip().endswith("?") or s.split()[0] in _QUESTION_OPENERS:
                return True
    return False


def _said_in(msgs: list, quote: str, direction: str) -> str | None:
    """The message of that direction that contains the quote (compared without case or punctuation), or None."""
    w = _words(quote)
    if len(w.split()) < 3:
        return None
    for m in msgs:
        if m["direction"] == direction and w in _words(m["body"]):
            return m["body"]
    return None


def _dispatch(user_id: int, name: str, tool_input: dict, msgs: list | None = None) -> str:
    import commitments
    if name == "open_commitment":
        # Only what was actually said, and it has to be quoted (production 2026-12-05: a follow-up was opened for a
        # passing question the coach had asked, to someone who had told it to back off).
        ti = tool_input or {}
        who = (ti.get("who") or "").strip().lower()
        quote = (ti.get("said") or "").strip()
        if not quote:
            return ("error: give `said`, the quote from the conversation that makes this a commitment (their words for "
                    "who='user', the coach's for who='coach'). No quote, no commitment.")
        source = _said_in(msgs or [], quote, "in" if who == "user" else "out")
        if source is None:
            return "error: that quote is not in the conversation (from the right speaker). Open nothing for it."
        if who == "coach" and _is_question(source, quote):
            return ("error: that line is not a promise to come back (a question the coach asked is not one). "
                    "Open nothing for it.")
        return commitments.handle_open_commitment(user_id, {k: v for k, v in ti.items() if k != "said"}, source="lookback")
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
        # Their plan closes on their word. Production 2026-12-08 (user 110): a barre class she never mentioned
        # again was closed as "didn't happen; day recap shows upper workout + incline walk instead, no mention of
        # barre". The recap was the coach's, and it had simply left the class out.
        quote = ((tool_input or {}).get("said") or "").strip()
        if not quote:
            return ("error: give `said`, THEIR words that show how it went or that it is off. If they never "
                    "mentioned it again, it is still open: leave it.")
        if _said_in(msgs or [], quote, "in") is None:
            return ("error: that quote is not something they said in this conversation. What the coach said or left "
                    "out is not evidence. Leave it open.")
        return commitments.handle_close_commitment(user_id, {k: v for k, v in (tool_input or {}).items() if k != "said"})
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
        plain = [{"direction": m.direction, "body": m.body or ""} for m in msgs]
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
                out = _dispatch(user_id, b.name, dict(b.input or {}), plain)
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
