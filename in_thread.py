"""
Our own pages, opened INSIDE the thread when they have the extension (2026-12-16).

The Spectrum iMessage extension opens any URL in a sheet over Messages (photon_cards.send_card — the
workout card's path). So a page of ours the coach hands them (their profile, a page the coach wrote for
them) can open right in the thread instead of in Safari. Founder's rule: ONLY when we know the extension
is there; everyone else gets the plain link, exactly as before.

  extension_ready(user)   iMessage + the extension confirmed (users.card_opened_at, stamped by card_page the
                          first time a card renders in the extension) + they haven't chosen plain links.
  send_page(...)          a card when extension_ready, else the link; a refused card falls back to the link.
  queue_page(...)         the same, as its own bubble right after the coach's reply (agent_tools' queue).

What stays a plain link on purpose (it is not ours, or it must leave the sheet): connect links (Google
refuses sign-in inside an embedded web view), the invite link (it is forwarded to a friend who may not
have the extension), study-room / gym-line / video links (third-party sites), email drafts and calendar
links (they hand off to Mail / Calendar), files. The workout card and stat cards are already cards.
"""
from __future__ import annotations

import logging

import config

logger = logging.getLogger("cued.in_thread")


def extension_ready(user) -> bool:
    """True when a page should go to this user as an extension card."""
    if user is None or not getattr(user, "card_opened_at", None):
        return False
    if getattr(user, "prefers_card_link", False) and config.CARD_LINK_FALLBACK_ENABLED:
        return False
    from sms import _resolve_channel
    return _resolve_channel(user.id) == "imessage"


def _layout(caption: str, subcaption: str | None) -> dict:
    lay = {"caption": " ".join((caption or "").split())[:60] or "open"}
    if subcaption:
        lay["subcaption"] = " ".join(subcaption.split())[:80]
    return lay


def send_page(user_id: int, url: str, *, caption: str, subcaption: str | None = None,
              message_type: str, link_text: str | None = None, card: bool | None = None) -> dict:
    """Send `url`: as an extension card when `card` (default: extension_ready), else as text
    (`link_text`, default the bare URL). → {"mode": "card"|"link", "provider_message_id"}."""
    from models import get_session, User, Message
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None or not user.phone:
            raise ValueError("no such user / no phone")
        phone = user.phone
        as_card = extension_ready(user) if card is None else card
    finally:
        session.close()
    if as_card:
        from photon_cards import send_card, CardError
        layout = _layout(caption, subcaption)
        try:
            r = send_card(phone, url, live=False, layout=layout)
        except CardError as e:
            logger.warning("PAGE_CARD_REFUSED user=%s type=%s err=%s — sending the link", user_id, message_type, e)
        else:
            session = get_session()
            try:
                session.add(Message(user_id=user_id, direction="out", body=f"[page card: {layout['caption']}]",
                                    message_type=message_type, channel="imessage",
                                    provider_sid=r.get("provider_message_id"), delivery_status="sent"))
                session.commit()
            finally:
                session.close()
            logger.info("PAGE_CARD_SENT user=%s type=%s id=%s", user_id, message_type, r.get("provider_message_id"))
            return {"mode": "card", "provider_message_id": r.get("provider_message_id")}
    from sms import send_sms
    sid = send_sms(phone, link_text or url, user_id=user_id, message_type=message_type)
    logger.info("PAGE_LINK_SENT user=%s type=%s id=%s", user_id, message_type, sid)
    return {"mode": "link", "provider_message_id": sid}


def queue_page(user_id: int, url: str, *, caption: str, subcaption: str | None = None,
               message_type: str) -> bool:
    """Queue send_page to go out as its own bubble right after this turn's reply. False when one of
    this message_type is already queued (one per turn)."""
    from agent_tools import _TURN_STATE
    st = _TURN_STATE.setdefault(user_id, {"reacted": False, "reply_to": None})
    queued = st.setdefault("after_reply", [])
    if any(t == message_type for _b, t in queued):
        return False
    queued.append(({"url": url, "caption": caption, "subcaption": subcaption}, message_type))
    return True
