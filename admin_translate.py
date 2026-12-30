"""
"Show in English" on the admin person page (2026-12-30).

Some people switch the coach to another language (simplified Chinese, say). The founder reads their threads in the
admin console to judge the coach, so he needs them in English. On his click, every text in the thread that has no
translation yet goes to a cheap model, a batch at a time, and the English is kept in message_translations: one row
per text, made once. A text that is already English is kept as such and never sent again.

Nothing here touches what the coach reads or what is sent to anyone: the rows are read only by the admin page.
The cost is recorded under its own site, "admin.translate", with no person on it, so it is never counted as the
coach's spend on that person.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor

import config

logger = logging.getLogger(__name__)

SITE = "admin.translate"
MAX_CHARS = 2000            # of one text, sent to the model
PARALLEL = 4                # batches in flight at once

# A body that is nothing but a placeholder our side wrote ("[image attached]", "[week card]"): nothing to translate.
# A poll marker ('[poll "title": a / b]') has quotes in it and is translated as text.
_PLACEHOLDER = re.compile(r'^\[[^\[\]"]*\]$')

_PROMPT = """Below is a JSON list of text messages from one conversation between a fitness coach and a person, \
each with an id. The founder of the coaching service reads only English and needs to read this conversation.

For each message:
- If it is already in English, or has nothing to translate (only numbers, names, emoji, links), set \
"already_english" to true and "english" to "".
- Otherwise set "already_english" to false and "english" to a faithful, natural English translation of the whole \
message: keep the meaning, tone, numbers, units, emoji and line breaks; do not add, explain, soften or summarize. A \
message that mixes English with another language is translated whole.
- Bracketed markers are part of the text and keep their shape: translate the words inside the quotes and leave the \
rest of the marker as it is. [poll "要连接日历吗？": 好 / 不，谢谢] becomes [poll "Connect your calendar?": Yes / No \
thanks]; [picked "不，谢谢" on the poll "要连接日历吗？"] becomes [picked "No thanks" on the poll "Connect your \
calendar?"]; [reacted 👍 to your text "明天见"] becomes [reacted 👍 to your text "See you tomorrow"]. A message \
whose only non-English words are inside such quotes is not already English.
- Markers with no quotes, such as [image attached], stay exactly as they are, wherever they are in a message.

Messages:
<<ITEMS>>

Answer with one object per message, in the same order, in "items". Write the answer once: no notes, no corrections, \
no second version."""

# The answer's shape, enforced by the API (structured outputs), so it is valid JSON by construction.
SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "english": {"type": "string"},
                    "already_english": {"type": "boolean"},
                },
                "required": ["id", "english", "already_english"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["items"],
    "additionalProperties": False,
}


def translatable(body) -> bool:
    """A text with words in it that are not just one of our placeholders."""
    b = (body or "").strip()
    if not b or _PLACEHOLDER.match(b):
        return False
    return any(ch.isalpha() for ch in b)


def source_hash(body) -> str:
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()[:16]


def _call_settings(model: str) -> dict:
    """The models after Haiku 4.5 think by default and thinking counts toward max_tokens (as in pantry_keeps.py)."""
    fmt = {"format": {"type": "json_schema", "schema": SCHEMA}}
    if model.startswith("claude-haiku-4"):
        return {"max_tokens": 8000, "output_config": fmt}
    return {"max_tokens": 16000, "output_config": {"effort": "low", **fmt}}


def _answers(raw: str) -> list:
    """The list of answers in what the model wrote. With structured outputs it is one {"items": [...]} object; should
    the text ever carry more (a note and a corrected second version, as Haiku 5.5 once wrote without them), every
    complete JSON value in it is read and the LAST list found wins."""
    raw = (raw or "").replace("```json", "").replace("```", "")
    decoder = json.JSONDecoder()
    found, i = None, 0
    while i < len(raw):
        if raw[i] not in "[{":
            i += 1
            continue
        try:
            value, end = decoder.raw_decode(raw, i)
        except ValueError:
            i += 1
            continue
        if isinstance(value, dict) and isinstance(value.get("items"), list) and value["items"]:
            found = value["items"]
        elif isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            found = value
        i = end
    if found is None:
        raise ValueError("no answer list")
    return found


def _parse(raw: str, asked: set) -> dict:
    """{message id: (english or None, already_english)} for the ids that were asked about and answered usably."""
    out = {}
    for item in _answers(raw):
        if not isinstance(item, dict):
            continue
        try:
            mid = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        if mid not in asked:
            continue
        if item.get("already_english") is True:
            out[mid] = (None, True)
            continue
        english = item.get("english")
        if isinstance(english, str) and english.strip():
            out[mid] = (english.strip(), False)
    return out


def _ask(batch: list, client, model: str) -> dict:
    """One model call for a batch of (id, body). Never raises: a batch that fails comes back empty and is tried
    again on the next click."""
    try:
        items = json.dumps([{"id": mid, "text": body[:MAX_CHARS]} for mid, body in batch], ensure_ascii=False)
        resp = client.messages.create(model=model,
                                      messages=[{"role": "user", "content": _PROMPT.replace("<<ITEMS>>", items)}],
                                      **_call_settings(model))
        try:
            from cost_tracking import track
            track(None, SITE, model, resp)
        except Exception:  # pragma: no cover — cost tracking never blocks this
            pass
        raw = "".join(b.text for b in (resp.content or [])
                      if getattr(b, "type", "text") == "text" and getattr(b, "text", None))
        return _parse(raw, {mid for mid, _ in batch})
    except Exception as e:  # noqa: BLE001
        logger.warning("ADMIN_TRANSLATE_BATCH_FAILED n=%s err=%s", len(batch), e.__class__.__name__)
        return {}


def _ask_or_split(batch: list, client, model: str) -> dict:
    """A batch that came back with nothing (a cut-off answer, bad JSON) is tried once more as two halves."""
    got = _ask(batch, client, model)
    if got or len(batch) < 2:
        return got
    half = len(batch) // 2
    return {**_ask(batch[:half], client, model), **_ask(batch[half:], client, model)}


def _pending(session, user_id: int) -> list:
    """(id, body) of this person's texts that need a translation, newest first: words in them and no row made from
    this body."""
    from models import Message, MessageTranslation
    rows = (session.query(Message.id, Message.body, MessageTranslation.source_hash)
            .outerjoin(MessageTranslation, MessageTranslation.message_id == Message.id)
            .filter(Message.user_id == user_id)
            .order_by(Message.id.desc()).all())
    return [(mid, body) for mid, body, h in rows
            if translatable(body) and h != source_hash(body)]


def translate_thread(user_id: int, *, client=None) -> dict:
    """Translate this person's texts that have no translation yet (both directions), newest first, up to
    ADMIN_TRANSLATE_MAX_PER_CLICK. Returns counts {'asked', 'translated', 'english', 'left'}. Never raises."""
    out = {"asked": 0, "translated": 0, "english": 0, "left": 0}
    try:
        from datetime import datetime, timezone
        from models import MessageTranslation, get_session
        model = config.ADMIN_TRANSLATE_MODEL
        session = get_session()
        try:
            pending = _pending(session, user_id)
            todo = pending[:max(0, config.ADMIN_TRANSLATE_MAX_PER_CLICK)]
            out["asked"] = len(todo)
            if not todo:
                return out
            from llm_client import make_client
            client = client or make_client()
            size = max(1, config.ADMIN_TRANSLATE_BATCH)
            batches = [todo[i:i + size] for i in range(0, len(todo), size)]
            with ThreadPoolExecutor(max_workers=min(PARALLEL, len(batches))) as pool:
                answers = list(pool.map(lambda b: _ask_or_split(b, client, model), batches))
            bodies = dict(todo)
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            for got in answers:
                for mid, (english, is_english) in got.items():
                    session.merge(MessageTranslation(message_id=mid, english=english, is_english=is_english,
                                                     source_hash=source_hash(bodies[mid]), model=model,
                                                     created_at=now))
                    out["english" if is_english else "translated"] += 1
            session.commit()
            out["left"] = len(pending) - out["translated"] - out["english"]
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    except Exception as e:  # noqa: BLE001 — never raises into the page
        logger.error("ADMIN_TRANSLATE_FAILED user=%s err=%s", user_id, e, exc_info=True)
    logger.info("ADMIN_TRANSLATE user=%s asked=%s translated=%s english=%s left=%s", user_id,
                out["asked"], out["translated"], out["english"], out["left"])
    return out


def for_page(session, messages) -> tuple[dict, int]:
    """What the person page shows with ?en=1: ({message id: English} for the texts with a translation made from
    their current body, how many texts with words in them have none yet)."""
    from models import MessageTranslation
    ids = [m.id for m in messages]
    saved = {}
    for i in range(0, len(ids), 1000):
        for row in session.query(MessageTranslation).filter(MessageTranslation.message_id.in_(ids[i:i + 1000])):
            saved[row.message_id] = row
    english, left = {}, 0
    for m in messages:
        if not translatable(m.body):
            continue
        row = saved.get(m.id)
        if row is None or row.source_hash != source_hash(m.body):
            left += 1
        elif not row.is_english and row.english:
            english[m.id] = row.english
    return english, left
