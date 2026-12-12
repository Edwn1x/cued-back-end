"""
The invite card: the picture an invite link shows in Messages (invites.py, spec 2026-12-11).

iMessage shows a large card when a link's og:image is large, and that card is what people see
and forward. One 1200x630 PNG per first name: the wordmark, "{Name} invited you to Cued",
"your cue to lock in", and the mascot, on the site's cream. Hedvig Letters Serif for the
headline and Outfit for the wordmark and the line under it, as on cued.fit.

It is a template with the name dropped in, drawn once per name and kept in memory (two Kates
share a picture). The layout lives here so the art can be swapped without touching the route:
replace assets/invite/mascot.jpg (any picture on the cream backdrop) or change the constants.
Bump CARD_VERSION when the look changes: it is in the image URL, and Messages keeps the
picture it fetched for a URL.
"""
from __future__ import annotations

import io
import os
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

CARD_VERSION = 1
W, H = 1200, 630

CREAM = (244, 234, 224)          # the mascot photo's own backdrop, so the seam disappears
INK = (11, 11, 12)               # --black
MUTED = (90, 90, 96)             # --gray-text
BLUE = (0, 110, 253)             # --blue

HEADLINE_WITH_NAME = "{name} invited you to Cued"
HEADLINE_PLAIN = "You\u2019re invited to Cued"
TAGLINE = "your cue to lock in"
WORDMARK = "cued"

_ROOT = os.path.dirname(os.path.abspath(__file__))
_FONT_DIR = os.path.join(_ROOT, "assets", "fonts")
_MASCOT = os.path.join(_ROOT, "assets", "invite", "mascot.jpg")

_LEFT = 72                       # the text column's left edge
_TEXT_MAX_W = 470                # the headline never runs under the mascot's glove
_MASCOT_X = 412                  # where the mascot photo's left edge sits
_SEAM = 150                      # px over which the photo fades into the flat cream


@lru_cache(maxsize=32)
def _font(family: str, px: int, weight: int | None = None) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(os.path.join(_FONT_DIR, f"{family}.ttf"), px)
    if weight is not None:
        try:                                  # Outfit is a variable font; the default instance is thin
            f.set_variation_by_axes([weight])
        except Exception:                     # noqa: BLE001 — a FreeType without variation support: default weight
            pass
    return f


def headline(first_name: str | None) -> str:
    return HEADLINE_WITH_NAME.format(name=first_name) if first_name else HEADLINE_PLAIN


def _wrap(d: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and d.textlength(trial, font=font) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _fit_headline(d: ImageDraw.ImageDraw, text: str) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """Two lines when the name allows it at a large size ("Kate invited / you to Cued"), else the
    largest size at which it sits in three. No line ever runs past the text column."""
    def fits(px: int, max_lines: int):
        font = _font("HedvigLettersSerif", px)
        lines = _wrap(d, text, font, _TEXT_MAX_W)
        ok = len(lines) <= max_lines and all(d.textlength(ln, font=font) <= _TEXT_MAX_W for ln in lines)
        return (font, lines) if ok else None

    for max_lines, sizes in ((2, (84, 78, 72, 66)), (3, (84, 78, 72, 66, 60, 54, 48, 44))):
        for px in sizes:
            hit = fits(px, max_lines)
            if hit:
                return hit
    font = _font("HedvigLettersSerif", 44)
    return font, _wrap(d, text, font, _TEXT_MAX_W)[:3]


def _mascot_layer() -> Image.Image | None:
    """The mascot photo scaled to the card's height, its left edge faded into the cream."""
    try:
        photo = Image.open(_MASCOT).convert("RGB")
    except Exception:                         # noqa: BLE001 — no art: the card is still a card
        return None
    scale = H / photo.height
    photo = photo.resize((int(round(photo.width * scale)), H), Image.LANCZOS)
    mask = Image.new("L", photo.size, 255)
    md = ImageDraw.Draw(mask)
    for x in range(_SEAM):
        md.line([(x, 0), (x, H)], fill=int(255 * x / _SEAM))
    photo.putalpha(mask)
    return photo


@lru_cache(maxsize=256)
def render_png(first_name: str | None) -> bytes:
    """The card for one first name (None: the plain "You're invited" card), as PNG bytes."""
    img = Image.new("RGB", (W, H), CREAM)
    mascot = _mascot_layer()
    if mascot is not None:
        img.paste(mascot, (_MASCOT_X, 0), mascot)
    d = ImageDraw.Draw(img)

    # wordmark, top left: the circle-and-dot mark and "cued"
    r = 22
    cx, cy = _LEFT + r, 84
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=BLUE)
    dot = r * 0.18
    d.ellipse([cx + r * 0.27 - dot, cy + r * 0.23 - dot, cx + r * 0.27 + dot, cy + r * 0.23 + dot], fill=(255, 255, 255))
    d.text((cx + r + 14, cy - 2), WORDMARK, font=_font("Outfit", 40, 500), fill=BLUE, anchor="lm")

    # headline, then the line under it, centred as a block in the space below the wordmark
    font, lines = _fit_headline(d, headline(first_name))
    line_h = int(font.size * 1.12)
    tag_font = _font("Outfit", 30, 400)
    block_h = line_h * len(lines) + 26 + 30
    y = 150 + max(0, (H - 150 - 70 - block_h) // 2)
    for ln in lines:
        d.text((_LEFT, y), ln, font=font, fill=INK, anchor="la")
        y += line_h
    d.text((_LEFT + 2, y + 26), TAGLINE, font=tag_font, fill=MUTED, anchor="la")

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()
