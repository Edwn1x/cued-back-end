"""
A word in a text can mean an injury, a condition, an allergy or a diet. Code spots the word; the coach decides what
it meant (config.SAFETY_MENTIONS_TO_COACH_ENABLED).

What this replaces. Since June every inbound text has been scanned by memory.detect_safety_signals, and whatever
fragment matched was saved word for word: an injury, a condition or a doctor's instruction as a permanent safety note,
"can't eat X" onto users.restrictions, a diet word onto users.diet. A match is not a meaning. A joke about a dessert
"giving me diabetes" became a standing medical note, shown to the coach on every turn, and the coach then answered
a plain food question with advice for a condition the person never had. Other notes written the
same way: "hurt my macros", "hurts", "sprained", a meal with "pulled pork" in it. Safety notes never age out, so each
of those stays in front of the coach beside the real ones.

What happens now. The word list is only a trigger. A match is kept here, on the person's row, with the text it came
from, and the coach is shown it on its next reply turn: what they wrote, that code only matched words, and when to save
(they are saying something true about themselves) and when to save nothing (a joke, a figure of speech, a food,
somebody else). The coach saves with the tool it already has (remember, safety_critical), in a full sentence with the
date, which is how every good safety note on file was written.

A text that code answers (a goodnight, a held thread, an acknowledgement) has no coach turn. Its mention waits here
and is shown on the next turn the coach runs, for up to MAX_AGE_DAYS.

  note_inbound    the webhook's pre-pass: a match is kept, nothing is saved to memory, restrictions or diet
  for_reply_turn  the block for the coach's reply turn, and the ids it shows
  mark_shown      those ids are done: the coach has read them on a turn that ran

State: users.safety_mentions = [{"id", "at", "msg", "text", "matched": [..]}], a few entries at most.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

MAX_KEPT = 6                  # the newest few; a seventh pushes the oldest out
MAX_AGE_DAYS = 7              # a mention nobody was shown in a week is dropped: the thread has moved on
TEXT_CHARS = 280              # their text, as much of it as the coach needs to read the word in its sentence
MATCH_CHARS = 60


def enabled() -> bool:
    return bool(getattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fresh(rows, now: datetime) -> list:
    """The entries still worth showing: well-formed and inside MAX_AGE_DAYS."""
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or not r.get("id") or not (r.get("text") or "").strip():
            continue
        try:
            at = datetime.fromisoformat(str(r.get("at")))
        except (TypeError, ValueError):
            continue
        if now - at <= timedelta(days=MAX_AGE_DAYS):
            out.append(r)
    return out


def _matched(signals: dict) -> list[str]:
    """The fragments the word list matched, in the order found, each once."""
    found = []
    for frag in ([signals.get("diet")] + list(signals.get("restrictions_append") or [])
                 + list(signals.get("constraints") or [])):
        frag = " ".join(str(frag or "").split())[:MATCH_CHARS]
        if frag and frag.lower() not in (f.lower() for f in found):
            found.append(frag)
    return found


def note_inbound(user_id: int, body: str, *, now: datetime | None = None) -> dict | None:
    """The pre-pass on one inbound text. When the word list matches, the text is kept for the coach's next turn and
    nothing is written anywhere else. Returns the entry kept, or None. Never raises: the webhook calls this."""
    try:
        from memory import detect_safety_signals
        matched = _matched(detect_safety_signals(body))
        if not matched:
            return None
        from sqlalchemy.orm.attributes import flag_modified
        from models import Message, User, get_session
        now = now or _utcnow()
        text = " ".join((body or "").split())[:TEXT_CHARS]
        session = get_session()
        try:
            user = (session.query(User).filter(User.id == user_id)
                    .with_for_update(key_share=True).one_or_none())
            if user is None:
                return None
            rows = _fresh(user.safety_mentions, now)
            if any((r.get("text") or "") == text for r in rows):
                return None                                   # the same text, already waiting (a webhook retry)
            msg = (session.query(Message.id).filter(Message.user_id == user_id, Message.direction == "in")
                   .order_by(Message.id.desc()).first())
            entry = {"id": uuid.uuid4().hex[:8], "at": now.replace(microsecond=0).isoformat(),
                     "msg": msg[0] if msg else None, "text": text, "matched": matched}
            user.safety_mentions = (rows + [entry])[-MAX_KEPT:]
            flag_modified(user, "safety_mentions")
            session.commit()
        finally:
            session.close()
        logger.info("SAFETY_MENTION_NOTED user=%s matched=%s waiting=%d", user_id, matched, len(rows) + 1)
        return entry
    except Exception as e:  # noqa: BLE001 - a pre-pass never costs the person their turn
        logger.warning("SAFETY_MENTION_NOTE_FAILED user=%s err=%s", user_id, e)
        return None


def waiting(user_id: int, *, now: datetime | None = None) -> list:
    """The mentions the coach has not been shown yet, oldest first. Read from the row, not from a loaded user: the
    webhook wrote it a moment ago on another session."""
    from models import User, get_session
    session = get_session()
    try:
        row = session.query(User.safety_mentions).filter(User.id == user_id).first()
    finally:
        session.close()
    return _fresh(row[0] if row else None, now or _utcnow())


def _when(entry: dict, user, now: datetime) -> str:
    try:
        from timefmt import to_local
        at = datetime.fromisoformat(entry["at"])
        loc, today = to_local(at, user), to_local(now, user).date()
        clock = loc.strftime("%I:%M%p").lstrip("0").lower()
        if loc.date() == today:
            return f"today {clock}"
        if loc.date() == today - timedelta(days=1):
            return f"yesterday {clock}"
        return f"{loc:%a %b} {loc.day}, {clock}"
    except Exception:  # noqa: BLE001 - the time is a help, not a need
        return "earlier"


def for_reply_turn(user, *, now: datetime | None = None) -> tuple[str | None, list[str]]:
    """(the block for this reply turn, the ids it shows). (None, []) when nothing is waiting or the switch is off."""
    uid = getattr(user, "id", None)
    if not uid or not enabled():
        return None, []
    now = now or _utcnow()
    rows = waiting(uid, now=now)
    if not rows:
        return None, []
    lines = []
    for r in rows:
        words = ", ".join(f'"{m}"' for m in (r.get("matched") or []))
        lines.append(f'- {_when(r, user, now)}: "{r["text"]}"' + (f" (the words code matched: {words})" if words else ""))
    block = (
        "## A TEXT OF THEIRS MAY HOLD SOMETHING TO KEEP FOR THEIR SAFETY\n"
        "Code spotted words that can mean an injury or pain, a medical condition, something a doctor or PT told them, "
        "an allergy or an intolerance, or a diet they keep. Code only matches words. It does not know what they "
        "meant, and nothing has been saved:\n"
        + "\n".join(lines) + "\n"
        "Read each one in its conversation and decide what it was.\n"
        "- They are telling you something true about themselves (their own injury or pain, a condition they have, "
        "what a doctor or PT told them to do, a food they are allergic to or cannot have, a diet they keep): save it "
        "with remember, category constraints, safety_critical true. Write one full sentence in plain words that will "
        "still make sense in a month, with the date: what it is, which side or which food, since when, and any limit "
        "they were given. If WHAT YOU REMEMBER already holds it, leave it, or update that entry when this adds "
        "something. If they say it is over, save that it is over.\n"
        "- It is a joke, a figure of speech, a food or a dish, a number that took a hit, something about another "
        "person, a question, or something they say they do not have: save nothing, and do not bring it up.\n"
        "- You cannot tell, and it would change how you coach them: ask them, in passing, and save what they answer.\n"
        "This is only about what to keep. Answer what they sent as you would have."
    )
    return block, [r["id"] for r in rows]


def mark_shown(user_id: int, ids) -> None:
    """The coach has read these on a turn that ran. They leave the row; anything that arrived since stays."""
    ids = {i for i in (ids or []) if i}
    if not ids:
        return
    try:
        from sqlalchemy.orm.attributes import flag_modified
        from models import User, get_session
        session = get_session()
        try:
            user = (session.query(User).filter(User.id == user_id)
                    .with_for_update(key_share=True).one_or_none())
            if user is None:
                return
            rows = [r for r in _fresh(user.safety_mentions, _utcnow()) if r.get("id") not in ids]
            user.safety_mentions = rows or None
            flag_modified(user, "safety_mentions")
            session.commit()
        finally:
            session.close()
        logger.info("SAFETY_MENTION_SHOWN user=%s shown=%d left=%d", user_id, len(ids), len(rows))
    except Exception as e:  # noqa: BLE001 - shown twice is better than a turn lost
        logger.warning("SAFETY_MENTION_MARK_FAILED user=%s err=%s", user_id, e)
