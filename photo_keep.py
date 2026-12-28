"""A photo they texted is kept a few hours, so the coach can look at it again (MEAL_PHOTO_KEPT_ENABLED).

Why. The coach sees a photo once. When its turn ends the picture is gone and a line of text is all that is left
(recent_media.py: what the coach said it saw). So the photo block tells it to log now, guess every amount, and
ask after; and when the person answers "that was two eggs, not three" or "the rice was more than that", the
correction is made against the coach's own earlier words, never against the plate. In the 30 days to 2026-12-26,
84% of meals logged from a photo had their amount sized by eye, and 14 of the 27 calorie corrections that came
later than three minutes after the log were on photo meals.

What this does, for the people it is on for.

  keep(user, images, caption)   after a turn that carried photos: each is stored, shrunk to the size the model
                                reads anyway (long edge MEAL_PHOTO_KEEP_MAX_EDGE), for MEAL_PHOTO_KEEP_HOURS, the
                                newest MEAL_PHOTO_KEEP_MAX per person. Older ones are deleted on the next write.
  context_block(user)           which photos can still be looked at, newest first, with their caption and age
  look_at_photo                 a tool: hands the picture back to the coach, as fetch_page does for a picture
                                on the web. The coach decides when a second look is worth it.

The pictures are theirs: kept in our own database, shown to no one, read only by the coach on their own thread,
and deleted after the hours above.
"""
from __future__ import annotations

import base64
import io
import logging
from datetime import datetime, timedelta, timezone

import config
import trial

logger = logging.getLogger(__name__)

SWITCH = "MEAL_PHOTO_KEPT_ENABLED"
MAX_PER_TURN = 4
JPEG_QUALITY = 82


def on(user) -> bool:
    return trial.on(SWITCH, user)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _cutoff(now: datetime | None = None) -> datetime:
    return (now or _now()) - timedelta(hours=float(getattr(config, "MEAL_PHOTO_KEEP_HOURS", 6)))


def _shrunk(data: bytes, media_type: str) -> tuple[bytes, str]:
    """The picture at the size it is stored: the long edge capped, re-encoded as JPEG when that makes it
    smaller. On any failure the bytes as they came."""
    try:
        from PIL import Image
        edge = int(getattr(config, "MEAL_PHOTO_KEEP_MAX_EDGE", 1568))
        im = Image.open(io.BytesIO(data))
        im.load()
        if max(im.size) <= edge and len(data) <= 600_000:
            return data, media_type
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        if max(im.size) > edge:
            scale = edge / float(max(im.size))
            im = im.resize((max(1, int(im.size[0] * scale)), max(1, int(im.size[1] * scale))))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        small = out.getvalue()
        return (small, "image/jpeg") if len(small) < len(data) else (data, media_type)
    except Exception as e:  # noqa: BLE001
        logger.info("PHOTO_KEEP_SHRINK_FAILED err=%s", e)
        return data, media_type


def keep(user, images: list | None, caption: str = "", *, now: datetime | None = None) -> int:
    """Store this turn's photos. Returns how many were kept. Never raises."""
    if not images or not on(user):
        return 0
    user_id = getattr(user, "id", user)
    kept = 0
    try:
        from models import KeptPhoto, get_session
        now = now or _now()
        session = get_session()
        try:
            session.query(KeptPhoto).filter(KeptPhoto.created_at < _cutoff(now)).delete(synchronize_session=False)
            for block in images[:MAX_PER_TURN]:
                src = (block or {}).get("source") or {}
                if block.get("type") != "image" or src.get("type") != "base64" or not src.get("data"):
                    continue
                data, media = _shrunk(base64.b64decode(src["data"]), src.get("media_type") or "image/jpeg")
                session.add(KeptPhoto(user_id=user_id, created_at=now, media_type=media, size=len(data),
                                      caption=" ".join((caption or "").split())[:200], data=data))
                kept += 1
            session.flush()
            extra = (session.query(KeptPhoto.id).filter(KeptPhoto.user_id == user_id)
                     .order_by(KeptPhoto.created_at.desc(), KeptPhoto.id.desc())
                     .offset(int(getattr(config, "MEAL_PHOTO_KEEP_MAX", 6))).all())
            if extra:
                session.query(KeptPhoto).filter(KeptPhoto.id.in_([e[0] for e in extra])).delete(synchronize_session=False)
            session.commit()
        finally:
            session.close()
        if kept:
            logger.info("PHOTO_KEPT user=%s photos=%d", user_id, kept)
    except Exception as e:  # noqa: BLE001 — the reply is already written
        logger.warning("PHOTO_KEEP_FAILED user=%s err=%s", user_id, e)
    return kept


def _fresh(session, user_id: int, now: datetime | None = None) -> list:
    from models import KeptPhoto
    return (session.query(KeptPhoto.id, KeptPhoto.created_at, KeptPhoto.caption)
            .filter(KeptPhoto.user_id == user_id, KeptPhoto.created_at >= _cutoff(now))
            .order_by(KeptPhoto.created_at.desc(), KeptPhoto.id.desc()).all())


def _ago(at: datetime, now: datetime) -> str:
    mins = max(0, int((now - at).total_seconds() // 60))
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins}m ago"
    return f"{mins // 60}h {mins % 60}m ago" if mins % 60 else f"{mins // 60}h ago"


def context_block(user, session, *, now: datetime | None = None) -> str:
    """Which of their photos can still be looked at. '' when none, or when this is off for them."""
    if not on(user):
        return ""
    now = now or _now()
    rows = _fresh(session, user.id, now)
    if not rows:
        return ""
    lines = ["## PHOTOS YOU CAN STILL LOOK AT (look_at_photo shows you the picture itself again; 1 is the newest)"]
    for i, (_id, at, caption) in enumerate(rows, 1):
        lines.append(f"- photo {i}, sent {_ago(at, now)}" + (f': "{caption}"' if caption else ""))
    return "\n".join(lines)


LOOK_AT_PHOTO_TOOL = {
    "name": "look_at_photo",
    "description": (
        "Look again at a photo they texted in the last few hours (the ones listed under PHOTOS YOU CAN STILL LOOK "
        "AT). The picture is handed back to you as you first saw it. For when what they say now turns on what was "
        "in it: they correct an amount you sized by eye, say something on the plate was missed or was not theirs, "
        "or ask about a detail you did not note. A correction they state outright (\"it was 2 eggs\") needs no "
        "second look; take their word and edit the row. The photo adds no meal by itself: anything it changes is "
        "a manage_log edit on the row already logged, or a log_meal for food that was never logged."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"which": {"type": "integer",
                                 "description": "which photo, 1 being the newest (default 1)"}},
    },
}


def tools(user) -> list:
    return [LOOK_AT_PHOTO_TOOL] if on(user) else []


def handle_look_at_photo(user_id: int, tool_input: dict, *, message_id=None):
    """The picture as a tool result: words, then the image block (what the Messages API accepts)."""
    try:
        which = int(tool_input.get("which") or 1)
    except (TypeError, ValueError):
        which = 1
    from models import KeptPhoto, get_session
    now = _now()
    session = get_session()
    try:
        rows = _fresh(session, user_id, now)
        if not rows:
            return ("error: no photo of theirs is kept any more (a photo is kept for a few hours). Go by what you "
                    "noted at the time, or ask them to send it again.")
        if not 1 <= which <= len(rows):
            return f"error: there {'is' if len(rows) == 1 else 'are'} {len(rows)} kept; `which` is 1 to {len(rows)}"
        pid, at, caption = rows[which - 1]
        row = session.get(KeptPhoto, pid)
        data, media = bytes(row.data), row.media_type
    finally:
        session.close()
    logger.info("PHOTO_LOOKED_AT user=%s which=%s bytes=%d", user_id, which, len(data))
    words = (f"ok: the photo they sent {_ago(at, now)}" + (f' with the words "{caption}"' if caption else "")
             + ". It is the same picture you saw then; nothing in it is new food.")
    return [{"type": "text", "text": words},
            {"type": "image", "source": {"type": "base64", "media_type": media,
                                         "data": base64.b64encode(data).decode("ascii")}}]
