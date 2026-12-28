"""hand_texts — a text typed by hand stands, and a number set by hand holds (HAND_TEXTS_STAND_ENABLED).

A text sent from the admin page (messages.message_type 'admin') reads to the coach as one of its own, on purpose: the
person only ever saw a text from their coach. But the text changed the words in the thread and nothing else. Production,
2026-12-27, one thread, one hour: a hand-typed text gave a calorie rule of thumb, and the next check-in "fixed" it ("I
need to fix my last text"), because it did not match what the coach had said earlier or the number on file. A second
hand-typed text offered a lower calorie number; the person took it; the coach tried to set it, the target tool refused
(outside its range), and the coach took the offer back and saved a lesson against ever making it again. The founder:
"why is the coach fighting my own texts, it needs to go along with the texts im sending".

So the coach is told which of its recent texts are settled, in a block of their own under the thread. Nothing in it
says who typed them (a mark that did was tried and taken out: asked "did a real person write that?", the coach said
someone on the team had). And the code that had the last word on a number gives way to one that was set by hand:

  block(user, session)                  the context block: the texts that stand, and the number set on purpose
  standing(session, user_id)            the hand-typed texts still in force, oldest first
  named(session, user_id, field, n)     did one of them name this number (so set_targets may set it)
  widen(user, session, field, n, lo, hi)  the target tool's range, opened to a number set by hand or named in a text
  set_by_hand(user_id, calories, protein)  the admin page's write: the number, and the record that it was set on purpose
  held(user)                            the pair set by hand, or None: the nightly adjust and the plan step leave it be
  note_for_summary(session, user_id)    one paragraph for the rolling summary's writer, so it records them as decisions
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.hand_texts")

KEY = "hand_targets"          # users.features_introduced[KEY] = {"calories", "protein", "at", "from"}
WINDOW_DAYS = 7               # a hand-typed text is "recent" for this long; after that the thread has moved on
MAX_TEXTS = 6
MAX_TEXT_CHARS = 500
TYPE = "admin"


def enabled() -> bool:
    return bool(getattr(config, "HAND_TEXTS_STAND_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def standing(session, user_id: int, now: datetime | None = None) -> list:
    """The hand-typed texts of the last WINDOW_DAYS, oldest first. Words only: a row that describes a picture or a
    poll ("[gif ...]") has nothing in it to stand by."""
    if not enabled():
        return []
    from models import Message
    since = (now or _utcnow()) - timedelta(days=WINDOW_DAYS)
    rows = (session.query(Message)
            .filter(Message.user_id == user_id, Message.direction == "out", Message.message_type == TYPE,
                    Message.created_at >= since)
            .order_by(Message.id.desc()).limit(MAX_TEXTS * 3).all())
    rows = [m for m in rows if (m.body or "").strip() and not (m.body or "").lstrip().startswith("[")
            and getattr(m, "delivery_status", None) != "failed"]
    return list(reversed(rows[:MAX_TEXTS]))


def held(user) -> dict | None:
    """The numbers set by hand for them, {"calories": n, "protein": n, "at": iso}, or None."""
    if not enabled():
        return None
    f = getattr(user, "features_introduced", None)
    h = f.get(KEY) if isinstance(f, dict) else None
    return h if isinstance(h, dict) and (h.get("calories") or h.get("protein")) else None


def _number_re(field: str, n: int) -> re.Pattern:
    digits = str(int(n))
    with_comma = f"{digits[:-3]},?{digits[-3:]}" if len(digits) > 3 else digits
    # Protein is a small number that turns up everywhere ("120 cal"), so it has to be written as grams.
    tail = r"\s*(?:g|grams?)\b" if field == "protein" else r"(?![\d,.]*\d)"
    return re.compile(rf"(?<![\d,.]){with_comma}{tail}", re.I)


def named(session, user_id: int, field: str, n) -> bool:
    """Did a hand-typed text still in force name this number? '1200' and '1,200' are the same number."""
    try:
        pat = _number_re(field, int(n))
    except (TypeError, ValueError):
        return False
    return any(pat.search(m.body or "") for m in standing(session, user_id))


def widen(user, session, field: str, asked: int, lo: int, hi: int) -> tuple[int, int, bool]:
    """The target tool's allowed range for `field` ('calories' | 'protein'), opened as far as a number set by hand,
    and to `asked` itself when a hand-typed text named it. Returns (lo, hi, from_text)."""
    if not enabled():
        return lo, hi, False
    h = held(user) or {}
    if h.get(field):
        lo, hi = min(lo, int(h[field])), max(hi, int(h[field]))
    if not (lo <= asked <= hi) and named(session, user.id, field, asked):
        return min(lo, asked), max(hi, asked), True
    return lo, hi, False


def record(user, *, calories=None, protein=None, source: str = "page", now: datetime | None = None) -> dict:
    """Mark the numbers as set on purpose (on the row; the caller commits). Keeps the other field of an earlier pair."""
    from sqlalchemy.orm.attributes import flag_modified
    f = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
    h = dict(f.get(KEY) or {})
    if calories:
        h["calories"] = int(calories)
    if protein:
        h["protein"] = int(protein)
    h["at"] = (now or _utcnow()).replace(microsecond=0).isoformat()
    h["from"] = source
    f[KEY] = h
    user.features_introduced = f
    flag_modified(user, "features_introduced")
    return h


def set_by_hand(user_id: int, calories=None, protein=None) -> dict:
    """The admin page's write. Any number: this is the one place with no range, because the person typing it is the
    one the range answers to. {"ok": True, "calories": n, "protein": n} or {"error": "..."}."""
    from models import User, get_session
    try:
        cal = int(calories) if str(calories or "").strip() else None
        pro = int(protein) if str(protein or "").strip() else None
    except (TypeError, ValueError):
        return {"error": "calories and protein must be whole numbers"}
    if not cal and not pro:
        return {"error": "give calories, protein, or both"}
    if (cal is not None and not 500 <= cal <= 8000) or (pro is not None and not 20 <= pro <= 400):
        return {"error": "that does not look like a daily number"}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"error": "user not found"}
        was = (user.calorie_target, user.protein_target)
        if cal:
            user.calorie_target = cal
        if pro:
            user.protein_target = pro
        user.targets_source = "user"          # every recompute already leaves a 'user' number alone
        record(user, calories=cal, protein=pro)
        session.commit()
        logger.info("HAND_TARGETS_SET user=%s was=%s now=%s", user_id, was, (user.calorie_target, user.protein_target))
        return {"ok": True, "calories": user.calorie_target, "protein": user.protein_target}
    finally:
        session.close()


def _when(dt, user) -> str:
    try:
        from timefmt import to_local
        loc = to_local(dt, user)
        return f"{loc:%b} {loc.day}, {loc.strftime('%I:%M %p').lstrip('0')}"
    except Exception:  # noqa: BLE001
        return f"{dt:%b %d}"


def _clip(body: str) -> str:
    body = " ".join((body or "").split())
    return body if len(body) <= MAX_TEXT_CHARS else body[:MAX_TEXT_CHARS].rsplit(" ", 1)[0] + " ..."


def block(user, session, now: datetime | None = None) -> str:
    """The block the coach reads under the thread. '' when no text stands and no number is held."""
    if not enabled():
        return ""
    parts = []
    texts = standing(session, user.id, now)
    if texts:
        lines = "\n".join(f"- [{_when(m.created_at, user)}] {_clip(m.body)}" for m in texts)
        parts.append(
            "## TEXTS OF YOURS THAT STAND\n"
            "You sent each of these on purpose, with more in view than this page shows, and it is a call already "
            "made with them. Go along with it.\n"
            "- Never take one back, correct it, soften it, apologise for it or talk them out of it, and never save "
            "a lesson or a note against it. A check-in is never the place to reopen one: if one of these is the "
            "last thing in the thread, it needs nothing added.\n"
            "- Where an earlier text of yours, your summary, a lesson, a number on file or your own arithmetic says "
            "something else, this is the newer call and the other is out of date. Carry on from this one. If they "
            "ask why it changed, say you thought about it again for them, in one line. Where two of the texts "
            "below differ, the later one is the call.\n"
            "- When they take you up on what one of them offers, do it in that turn. A number one of them names "
            "can be set with set_targets even where it would otherwise be refused.\n"
            f"{lines}")
    h = held(user)
    if h:
        num = " and ".join(x for x in (f"{int(h['calories']):,} cal" if h.get("calories") else "",
                                       f"{int(h['protein'])}g protein" if h.get("protein") else "") if x)
        try:
            day = _when(datetime.fromisoformat(str(h.get("at"))), user).split(",")[0]
        except (TypeError, ValueError):
            day = "recently"
        parts.append(
            "## A NUMBER SET ON PURPOSE\n"
            f"Their target of {num} a day was set on purpose with them on {day}, and it is the plan. Do not raise "
            "it, lower it, re-propose it, set a plan over it or call it provisional. If THEY ask for a different "
            "number, set_targets takes anything between this one and the usual range.")
    return "\n\n".join(parts)


def note_for_summary(session, user_id: int) -> str:
    """For the writer of the rolling summary: the hand-typed texts are decisions, never conflicts to fix."""
    texts = standing(session, user_id)
    if not texts:
        return ""
    lines = "\n".join(f"- {_clip(m.body)}" for m in texts)
    return ("These texts from the Coach were sent on purpose and each one stands as the newer decision. Record what "
            "they decide under Coaching Decisions. Never write one up as a conflict, a mistake, or something to fix, "
            "clarify or walk back, even where it differs from what the Coach said before:\n" + lines)
