"""Card pictures in the phone's own appearance, light or dark.

A stat card goes out as a picture, and a picture cannot follow the phone when it switches between light and dark
(stat_card_image.py has been dark only since 2026-10-05). The pages behind the cards can: they follow
prefers-color-scheme already. So a page of ours that opens on their phone says which one it is seeing (the workout
card on the site sends an X-Color-Scheme header with its requests, a tapped stat card page posts it once), we keep
the last answer on the person, and their next card picture is drawn to match. Until a page has said, it stays dark.

Founder 2026-12-29, on matching each phone's setting: "yes". Founder first (CARD_THEME_ENABLED, trial.py).
"""
from __future__ import annotations

import logging

import trial

logger = logging.getLogger(__name__)

THEMES = ("light", "dark")
SWITCH = "CARD_THEME_ENABLED"


def _clean(value) -> str | None:
    v = str(value or "").strip().lower()
    return v if v in THEMES else None


def note_scheme(user_id: int, value, *, via: str = "") -> bool:
    """A page on their phone saw `value` ('light' / 'dark'). Kept when the build is on for them and it changed.
    Returns True when it was saved. Never raises: a page load is not the place to fail."""
    theme = _clean(value)
    if not theme or not user_id or not trial.on(SWITCH, user_id):
        return False
    try:
        from models import get_session, User
        session = get_session()
        try:
            u = session.get(User, user_id)
            if u is None or getattr(u, "card_theme", None) == theme:
                return False
            u.card_theme = theme
            session.commit()
        finally:
            session.close()
        logger.info("CARD_THEME_SEEN user=%s theme=%s via=%s", user_id, theme, via or "-")
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("CARD_THEME_SAVE_FAILED user=%s err=%s", user_id, e)
        return False


def theme_for(user_id: int | None) -> str:
    """The appearance to draw this person's card pictures in: their phone's, when the build is on for them and a page
    has seen it; dark otherwise (as every card was before)."""
    if not user_id or not trial.on(SWITCH, user_id):
        return "dark"
    try:
        from models import get_session, User
        session = get_session()
        try:
            u = session.get(User, user_id)
            return _clean(getattr(u, "card_theme", None)) or "dark"
        finally:
            session.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("CARD_THEME_READ_FAILED user=%s err=%s", user_id, e)
        return "dark"
