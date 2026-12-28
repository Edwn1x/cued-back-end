"""What a photo showed stays in the thread (PHOTO_NOTES_ENABLED).

Production 2026-12-26, 11:29 pm (user 51). The coach asked how much chicken was on top; he sent a photo of a whole
piece and said "Half of what I just sent". The coach logged half. Three minutes later: "Is that including what I
just sent rn", meaning the piece in that photo, which he was eating too. By then the photo was gone from what the
coach is shown: a picture is in front of it only on the turn it arrives, and on every later turn the thread reads
"[image attached]" and nothing else. So it could not look. It decided there must be a newer photo, rewrote its own
correct answer to say so, told him "I don't see it here. Can you resend it?", then asked two things he had already
answered and saved three lessons from the muddle.

So after a turn that read a photo, one line saying what was in it is saved on their message, and the thread reads
"[image attached: one whole cooked chicken breast on a white plate, nothing else]" from then on. A fact about what
they sent, in the place the coach already reads; what to do with it is the coach's.

One small-model call per photo turn, after the reply has gone, so it never slows a reply. It never raises, and a
photo without a note reads exactly as it did before.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.photo_notes")

MAX_CHARS = 240
_PROMPT = """Someone texted {n_photos} to their coach. Later in the conversation the coach will only see a note in \
place of the picture, so write that note: what is in it, plainly, for someone who cannot see it.

- Say what is there and how much of it: how many pieces, how full the plate or bowl is, the size against the plate, \
a hand or a package. For a package or a label, copy the product name and the size printed on it.
- For a screenshot, say what it is a screenshot of and the one or two things it shows.
- For a photo of a person, say only that it is a photo of a person and where it was taken. Nothing about their body \
or how they look.
- Only what can be seen. No calories, no advice, no guess about what they did with it.
- One line, 30 words at most{many}. No preamble."""


def enabled() -> bool:
    return bool(getattr(config, "PHOTO_NOTES_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def describe(images: list, *, user_id=None, client=None) -> str | None:
    """One line saying what the photos show, or None when the read failed. Never raises."""
    images = [b for b in (images or []) if isinstance(b, dict) and b.get("type") == "image"]
    if not images:
        return None
    try:
        from llm_client import make_client
        client = client or make_client()
        model = config.PHOTO_NOTE_MODEL
        settings = {"max_tokens": 200} if model.startswith("claude-haiku-4") else {"max_tokens": 1024, "output_config": {"effort": "low"}}
        n = len(images)
        prompt = _PROMPT.format(n_photos="a photo" if n == 1 else f"{n} photos",
                                many="" if n == 1 else " for each photo, as 'photo 1: …; photo 2: …'")
        resp = client.messages.create(model=model, messages=[{"role": "user", "content": [*images, {"type": "text", "text": prompt}]}],
                                      **settings)
        try:
            from cost_tracking import track
            track(user_id, "photo_notes.describe", model, resp)
        except Exception:  # pragma: no cover: cost tracking never blocks this
            pass
        raw = next((b.text for b in (resp.content or [])
                    if getattr(b, "type", "text") == "text" and getattr(b, "text", None)), "")
        note = " ".join(raw.replace("[", "(").replace("]", ")").split()).strip(" .")
        cap = MAX_CHARS * max(1, len(images))
        if len(note) > cap:
            note = note[:cap].rsplit(" ", 1)[0] + "…"            # cut at a word, and say it was cut
        return note or None
    except Exception as e:  # noqa: BLE001
        logger.warning("PHOTO_NOTE_FAILED user=%s err=%s", user_id, e.__class__.__name__)
        return None


def hold(user_id: int, images: list) -> None:
    """Called by the reply loop when a turn carries photos: keeps them on the turn until the reply has gone."""
    if not enabled() or not images:
        return
    try:
        from agent_tools import _TURN_STATE
        _TURN_STATE.setdefault(user_id, {"reacted": False, "reply_to": None})["photo_blocks"] = list(images)
    except Exception as e:  # noqa: BLE001
        logger.warning("PHOTO_NOTE_HOLD_FAILED user=%s err=%s", user_id, e)


def _data(block) -> str | None:
    return ((block or {}).get("source") or {}).get("data") if isinstance(block, dict) else None


def flush(user_id: int, turn: dict, *, client=None) -> str | None:
    """Called by app.py after the reply text: writes the note on the photo message of this turn. Never raises.

    A picture the turn already has the words for (`photo_note_said` = {"data", "words"}, set by the code that used
    it) is not shown to the small model: its note is those words. That is a picture a story card was put on
    (workouts/share_send.py): it was theirs to post, so nothing describes it."""
    images = (turn or {}).pop("photo_blocks", None)
    said = (turn or {}).pop("photo_note_said", None)
    if not images or not enabled():
        return None
    words = None
    if isinstance(said, dict) and said.get("words"):
        rest = [b for b in images if _data(b) != said.get("data")]
        if len(rest) == len(images):
            rest = []                    # it cannot tell which picture that was: none of them is described
        images, words = rest, str(said["words"])
    try:
        from models import get_session, Message
        from sms import IMAGE_MARKER
        session = get_session()
        try:
            since = _utcnow() - timedelta(minutes=int(getattr(config, "PHOTO_NOTE_WINDOW_MINUTES", 10)))
            row = (session.query(Message)
                   .filter(Message.user_id == user_id, Message.direction == "in", Message.created_at >= since,
                           Message.body.contains(IMAGE_MARKER), Message.image_note.is_(None))
                   .order_by(Message.id.desc()).first())
            if row is None:
                return None
            row_id = row.id
        finally:
            session.close()
        # the model call holds no database connection
        note = describe(images, user_id=user_id, client=client) if images else None
        if words:
            note = f"{note}; and {words}" if note else words
        if not note:
            return None
        session = get_session()
        try:
            row = session.get(Message, row_id)
            if row is None or row.image_note:
                return None
            row.image_note = note
            session.commit()
        finally:
            session.close()
        logger.info("PHOTO_NOTE_SAVED user=%s msg=%s photos=%d chars=%d said=%d", user_id, row_id, len(images),
                    len(note), 1 if words else 0)
        return note
    except Exception as e:  # noqa: BLE001
        logger.warning("PHOTO_NOTE_FLUSH_FAILED user=%s err=%s", user_id, e)
        return None


def shown(body: str, note: str | None) -> str:
    """Their message as the coach reads it on a later turn: the marker carries what the photo showed."""
    if not note or not enabled():
        return body
    from sms import IMAGE_MARKER
    marked = f"{IMAGE_MARKER[:-1]}: {note}]"
    return body.replace(IMAGE_MARKER, marked, 1) if IMAGE_MARKER in (body or "") else f"{body} {marked}".strip()
