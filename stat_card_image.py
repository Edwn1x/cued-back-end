"""
Stat cards as a picture: the "image" send mode (stat_cards.py, STAT_CARDS_MODE).

The live bubble's frame is fixed by the Spectrum extension (~268×292pt, too tall for
a three-line card). A static app card instead shows its layout image, and iMessage
sizes that bubble to the image's aspect ratio, so a 2.5:1 picture gives a bubble
about half the height. The SDK builds the static layout from the page's Open Graph
tags (og:image → JPEG), so this module only has to draw the same state the HTML page
renders, from the same stat_cards.build_state().

Trade-offs (founder test 2026-10-05): not live (an in-place update swaps in a fresh image), and an image can't
follow the phone's appearance. It was dark only; since 2026-12-29 it is drawn in the appearance a page of ours saw on
their phone (card_theme.py), light or dark, and dark when none has.
Drawn at 2× and downsampled, because Pillow's shapes aren't antialiased.
"""

from __future__ import annotations

import io
import os
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont

W_PT, H_PT = 268, 107          # the bubble's width in points; 2.5:1
OUT_W = 1200                   # SDK caps layout images at 1200px wide
SS = 2                         # supersample factor
S = OUT_W / W_PT * SS          # px per point at draw size

BG = (22, 22, 24)
FG = (245, 245, 247)
MUTED = (152, 152, 159)
TRACK = (58, 58, 60)
CELL = (44, 44, 46)
TONE = {"blue": (47, 107, 246), "amber": (242, 169, 59), "red": (229, 72, 77), "green": (48, 164, 108)}
CHIP = {  # (background, text)
    "exam": ((74, 30, 30), (255, 139, 133)),
    "due": ((74, 53, 18), (245, 194, 107)),
    "lift": ((47, 107, 246), (255, 255, 255)),
    "done": ((23, 56, 38), (111, 211, 155)),
    "class": ((55, 40, 80), (196, 170, 255)),
    "event": ((58, 58, 60), (225, 225, 230)),
    "more": (CELL, MUTED),
}
BADGE = {"amber": CHIP["due"], "red": CHIP["exam"], "green": CHIP["done"]}

# The two appearances. The names above stay the dark one, for anything that imports them. The
# light one is the stat card page's own light colours (stat_cards.py, :root). ON_BLUE is a word drawn on a blue fill:
# FG in dark, as it always was, and white in light, where FG is near black.
DARK = SimpleNamespace(BG=BG, FG=FG, MUTED=MUTED, TRACK=TRACK, CELL=CELL, TONE=TONE, CHIP=CHIP, BADGE=BADGE, ON_BLUE=FG)
_L_CELL, _L_MUTED = (244, 244, 246), (138, 138, 142)
_L_CHIP = {
    "exam": ((253, 228, 228), (194, 54, 47)),
    "due": ((253, 241, 220), (168, 101, 10)),
    "lift": ((47, 107, 246), (255, 255, 255)),
    "done": ((223, 243, 231), (31, 122, 77)),
    "class": ((236, 230, 251), (91, 63, 176)),
    "event": ((230, 230, 234), (17, 17, 17)),
    "more": (_L_CELL, _L_MUTED),
}
LIGHT = SimpleNamespace(BG=(255, 255, 255), FG=(17, 17, 17), MUTED=_L_MUTED, TRACK=(236, 236, 239), CELL=_L_CELL,
                        TONE=TONE, CHIP=_L_CHIP, BADGE={"amber": _L_CHIP["due"], "red": _L_CHIP["exam"],
                                                        "green": _L_CHIP["done"]}, ON_BLUE=(255, 255, 255))
PALETTES = {"dark": DARK, "light": LIGHT}
_PAL: ContextVar = ContextVar("stat_card_palette", default=DARK)    # per render, so two renders at once don't mix


def _pal() -> SimpleNamespace:
    return _PAL.get()


@contextmanager
def palette(theme: str | None):
    """Draw in `theme` ('light' / 'dark', default dark) inside the block: the card pictures here, and the pictures
    drawn with these colours elsewhere (workouts/summary_card.py, charts.py)."""
    token = _PAL.set(PALETTES.get(theme or "dark", DARK))
    try:
        yield _PAL.get()
    finally:
        _PAL.reset(token)

_FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")


@lru_cache(maxsize=64)
def _font(weight: str, pt: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(os.path.join(_FONT_DIR, f"Inter-{weight}.ttf"), int(round(pt * S)))


def _p(v: float) -> int:
    return int(round(v * S))


def _text(d: ImageDraw.ImageDraw, xy, s: str, weight: str, pt: float, fill, anchor="ls"):
    d.text((_p(xy[0]), _p(xy[1])), s, font=_font(weight, pt), fill=fill, anchor=anchor)


def _width(s: str, weight: str, pt: float) -> float:
    return _font(weight, pt).getlength(s) / S


def _fit(s: str, weight: str, pt: float, max_w: float) -> str:
    """Truncate with an ellipsis so `s` fits `max_w` points."""
    if _width(s, weight, pt) <= max_w:
        return s
    while s and _width(s + "…", weight, pt) > max_w:
        s = s[:-1]
    return (s + "…") if s else ""


def _bar(d, x, y, w, h, frac, tone):
    P = _pal()
    d.rounded_rectangle((_p(x), _p(y), _p(x + w), _p(y + h)), radius=_p(h / 2), fill=P.TRACK)
    if frac:
        fw = max(h, w * min(max(frac, 0), 1))
        d.rounded_rectangle((_p(x), _p(y), _p(x + fw), _p(y + h)), radius=_p(h / 2), fill=P.TONE.get(tone, P.TONE["blue"]))


def _pill(d, x_right, y_mid, s, colors, pt=10):
    """A badge right-aligned at x_right; returns its left edge."""
    w = _width(s, "SemiBold", pt) + 12
    h = pt + 6
    x = x_right - w
    d.rounded_rectangle((_p(x), _p(y_mid - h / 2), _p(x_right), _p(y_mid + h / 2)), radius=_p(h / 2), fill=colors[0])
    _text(d, (x + w / 2, y_mid), s, "SemiBold", pt, colors[1], anchor="mm")
    return x


PAD = 14
# The Spectrum launcher icon sits over the picture's top-left (~32pt, phone 2026-10-05:
# it covered "rsf r", "tod"), so the label row starts after it.
LABEL_X = PAD + 32


def _draw_rsf(d, s):
    P = _pal()
    _text(d, (LABEL_X, 24), s["label"], "Regular", 13, P.MUTED)
    if s.get("foot"):
        _text(d, (W_PT - PAD, 24), s["foot"], "Regular", 11, P.MUTED, anchor="rs")
    head = s.get("headline") or ""
    _text(d, (PAD, 64), head, "Bold", 30, P.FG)
    if s.get("subline"):
        x = PAD + _width(head, "Bold", 30) + 8
        room = W_PT - PAD - x
        pt = 13 if _width(s["subline"], "Regular", 13) <= room else 11   # "line's on · ~25 min wait." is long
        _text(d, (x, 64), _fit(s["subline"], "Regular", pt, room), "Regular", pt, P.MUTED)
    for b in s.get("bars") or []:
        _bar(d, PAD, H_PT - PAD - 8, W_PT - 2 * PAD, 8, b.get("frac"), b.get("tone"))


def _draw_macros(d, s):
    P = _pal()
    _text(d, (LABEL_X, 24), s["label"], "Regular", 13, P.MUTED)
    bars = s.get("bars") or []
    gap = 16
    col_w = (W_PT - 2 * PAD - gap) / 2
    for i, b in enumerate(bars[:2]):
        x = PAD + i * (col_w + gap)
        _text(d, (x, 46), b["label"], "Regular", 12, P.MUTED)
        if b.get("badge"):
            _pill(d, x + col_w, 42, b["badge"], P.BADGE.get(b.get("badge_tone"), P.CHIP["more"]))
        big = b.get("big") or b.get("value") or ""
        of = (b.get("of") or "").replace(" cal", "")          # the column is narrow; the label says calories
        _text(d, (x, 74), big, "Bold", 24, P.FG)
        if of:
            bx = x + _width(big, "Bold", 24) + 4
            _text(d, (bx, 74), _fit(of, "Regular", 11, x + col_w - bx), "Regular", 11, P.MUTED)
        if b.get("frac") is not None:
            _bar(d, x, H_PT - PAD - 7, col_w, 7, b["frac"], b.get("tone"))
    # Carbs and fat: one quiet line in the label row, numbers bright and words muted, right-
    # aligned. Drawn right to left so the line ends at the card's edge whatever its length.
    x = W_PT - PAD
    extras = s.get("extras") or []
    for i, e in enumerate(reversed(extras)):
        word = f" {e['label']}" + ("" if i == 0 else "  ·  ")
        x -= _width(word, "Regular", 11)
        _text(d, (x, 24), word, "Regular", 11, P.MUTED)
        x -= _width(e["value"], "SemiBold", 11)
        _text(d, (x, 24), e["value"], "SemiBold", 11, P.FG)
    if s.get("no_targets"):
        # With carbs / fat in the label row the note moves to the floor, where the bars would be.
        if extras:
            _text(d, (PAD, H_PT - PAD), "no targets set yet", "Regular", 11, P.MUTED)
        else:
            _text(d, (W_PT - PAD, 24), "no targets set yet", "Regular", 11, P.MUTED, anchor="rs")


WEEK_H_PT = 134               # the week card: 2:1 like the plan card, four chips a day
WEEK_PAD = 10
# The label row's key: each calendar colour on the card, named in its own colour ("exam due class event").
WEEK_KEY = ("exam", "due", "class", "event")


def _draw_week(d, s):
    """Five days, one column each: exams, things due, classes and events from the top of the day, training at its
    foot, '+N' for what did not fit. A label longer than its chip shrinks a point or two before it is cut."""
    P = _pal()
    _text(d, (LABEL_X, 24), s["label"], "Regular", 13, P.MUTED)
    days = s.get("week") or []
    shown = {c["tone"] for day in days for c in day.get("items") or []}
    x = W_PT - WEEK_PAD
    for tone in reversed([t for t in WEEK_KEY if t in shown]):
        x -= _width(tone, "Regular", 10)
        _text(d, (x, 24), tone, "Regular", 10, P.CHIP[tone][1])
        x -= 7
    n = max(len(days), 1)
    gap = 3
    col_w = (W_PT - 2 * WEEK_PAD - gap * (n - 1)) / n
    top, bottom = 44, WEEK_H_PT - 10
    ch, step = 15, 19
    for i, day in enumerate(days):
        x = WEEK_PAD + i * (col_w + gap)
        _text(d, (x + col_w / 2, 38), day["dow"], "SemiBold" if day.get("today") else "Regular", 11,
              P.TONE["blue"] if day.get("today") else P.MUTED, anchor="ms")
        d.rounded_rectangle((_p(x), _p(top), _p(x + col_w), _p(bottom)), radius=_p(7), fill=P.CELL)
        chips = list(day.get("items") or [])
        if day.get("more"):
            chips.append({"text": f"+{day['more']}", "tone": "more"})
        heads = [c for c in chips if c["tone"] not in ("lift", "done")]
        feet = [c for c in chips if c["tone"] in ("lift", "done")]   # training sits at the foot of the day, like the page
        for j, c in enumerate(heads):
            _chip(d, x + 1, top + 3 + j * step, col_w - 2, ch, c)
        for j, c in enumerate(reversed(feet)):
            _chip(d, x + 1, bottom - 3 - ch - j * step, col_w - 2, ch, c)
    if s.get("empty_note"):
        note = s["empty_note"]
        if _width(note, "Regular", 11) > W_PT - 2 * PAD - 16:
            note = s.get("empty_short") or _fit(note, "Regular", 11, W_PT - 2 * PAD - 16)
        w = _width(note, "Regular", 11) + 16
        mid = (top + bottom) / 2
        d.rounded_rectangle((_p(W_PT / 2 - w / 2), _p(mid - 11), _p(W_PT / 2 + w / 2), _p(mid + 11)), radius=_p(11), fill=P.BG)
        _text(d, (W_PT / 2, mid), note, "Regular", 11, P.MUTED, anchor="mm")


def chip_text(text: str, w: float) -> tuple[str, float]:
    """(what a chip `w` points wide prints, at what size): 10pt, else 9 or 8 when that fits, else cut at 8."""
    room = w - 2.5
    for pt in (10, 9, 8):
        if _width(text, "SemiBold", pt) <= room:
            return text, pt
    return _fit(text, "SemiBold", 8, room), 8


def _chip(d, x, y, w, h, c):
    P = _pal()
    bg, fg = P.CHIP.get(c["tone"], P.CHIP["more"])
    d.rounded_rectangle((_p(x), _p(y), _p(x + w), _p(y + h)), radius=_p(4), fill=bg)
    text, pt = chip_text(c["text"], w)
    _text(d, (x + w / 2, y + h / 2), text, "SemiBold", pt, fg, anchor="mm")


# The goal's week at a glance (progress_card.py). One cell a day: a session (blue), food logged
# (green), both (blue with a green foot), nothing logged (dim: unknown, not a miss), not yet
# (outlined). Today's letter is bright. The target text is fitted to the card's width.
PROGRESS_CELL = {"session": CHIP["lift"], "both": CHIP["lift"], "food": CHIP["done"], "unknown": (CELL, MUTED)}


def _progress_cell(P) -> dict:
    return {"session": P.CHIP["lift"], "both": P.CHIP["lift"], "food": P.CHIP["done"], "unknown": (P.CELL, P.MUTED)}


def _draw_progress(d, s):
    P = _pal()
    _text(d, (LABEL_X, 24), s["label"], "Regular", 13, P.MUTED)
    if s.get("foot"):
        _text(d, (W_PT - PAD, 24), s["foot"], "Regular", 11, P.MUTED, anchor="rs")
    head = s.get("headline") or ""
    pt = next((x for x in (13, 12, 11) if _width(head, "SemiBold", x) <= W_PT - 2 * PAD), 11)   # shrink before cutting
    _text(d, (PAD, 44), _fit(head, "SemiBold", pt, W_PT - 2 * PAD), "SemiBold", pt, P.FG)
    cells = s.get("cells") or []
    gap = 4
    col_w = (W_PT - 2 * PAD - gap * 6) / 7
    top, bottom = 52, 76
    for i, c in enumerate(cells[:7]):
        x = PAD + i * (col_w + gap)
        box = (_p(x), _p(top), _p(x + col_w), _p(bottom))
        if c["state"] == "future":
            d.rounded_rectangle(box, radius=_p(6), outline=P.TRACK, width=max(1, _p(1)))
            fg = P.MUTED
        else:
            bg, fg = _progress_cell(P).get(c["state"], (P.CELL, P.MUTED))
            d.rounded_rectangle(box, radius=_p(6), fill=bg)
            if c["state"] == "both":
                d.rounded_rectangle((_p(x + 6), _p(bottom - 5), _p(x + col_w - 6), _p(bottom - 2.5)), radius=_p(1.2),
                                    fill=P.CHIP["done"][1])
        _text(d, (x + col_w / 2, (top + bottom) / 2 - (1.5 if c["state"] == "both" else 0)), c["dow"],
              "Bold" if c.get("today") else "SemiBold", 11,
              (P.ON_BLUE if c["state"] in ("session", "both") else P.FG) if c.get("today") and c["state"] != "food" else fg,
              anchor="mm")
    # the counts: numbers bright, words muted; shrink the words before they run off the card
    x = PAD
    stats = s.get("stats") or []
    total = sum(_width(st["value"], "SemiBold", 11) + _width(" " + st["label"], "Regular", 11) for st in stats) \
        + _width("  ·  ", "Regular", 11) * max(0, len(stats) - 1)
    pt = 11 if total <= W_PT - 2 * PAD else 10
    for i, st in enumerate(stats):
        _text(d, (x, H_PT - 12), st["value"], "SemiBold", pt, P.FG)
        x += _width(st["value"], "SemiBold", pt)
        word = " " + st["label"] + ("  ·  " if i < len(stats) - 1 else "")
        room = W_PT - PAD - x
        _text(d, (x, H_PT - 12), _fit(word, "Regular", pt, room) if _width(word, "Regular", pt) > room else word, "Regular", pt, P.MUTED)
        x += _width(word, "Regular", pt)


PLAN_H_PT = 134                # the plan card (plan_card.py): seven days and the numbers need 2:1


def _draw_plan(d, s):
    """Their week, Monday first: each training day's session in blue, rest days empty, today ringed; then the
    numbers when the close said them. Drawn like the other cards (dark, or light per card_theme.py); the tap opens their page."""
    P = _pal()
    _text(d, (PAD, 24), s["label"], "Regular", 13, P.MUTED)      # no icon on this card: the label lines up with the days
    _text(d, (W_PT - PAD, 24), "tap to open", "Regular", 11, P.MUTED, anchor="rs")
    days = s.get("week") or []
    n = max(len(days), 1)
    gap = 4
    col_w = (W_PT - 2 * PAD - gap * (n - 1)) / n
    top, bottom = 46, 88
    for i, day in enumerate(days):
        x = PAD + i * (col_w + gap)
        tone = P.TONE["blue"] if day.get("today") else (P.MUTED if not day.get("past") else P.TRACK)
        _text(d, (x + col_w / 2, 40), day["dow"], "SemiBold" if day.get("today") else "Regular", 11, tone, anchor="ms")
        box = (_p(x), _p(top), _p(x + col_w), _p(bottom))
        if day.get("lift"):
            fill = P.TONE["blue"] if not day.get("past") else P.CELL
            d.rounded_rectangle(box, radius=_p(7), fill=fill)
            label = _fit(day.get("label") or "lift", "SemiBold", 10, col_w - 4)
            _text(d, (x + col_w / 2, (top + bottom) / 2), label, "SemiBold", 10, P.ON_BLUE if not day.get("past") else P.MUTED,
                  anchor="mm")
        else:
            d.rounded_rectangle(box, radius=_p(7), fill=P.CELL)
        if day.get("today"):
            d.rounded_rectangle(box, radius=_p(7), outline=P.FG, width=max(1, _p(1.2)))
    y = PLAN_H_PT - PAD - 2
    if s.get("calories"):
        x = PAD
        for big, small in ((f"{s['calories']:,}", " cal a day"),
                           ((f"{s['protein_g']}g", " protein") if s.get("protein_g") else (None, None))):
            if not big:
                continue
            _text(d, (x, y), big, "Bold", 20, P.FG)
            x += _width(big, "Bold", 20)
            _text(d, (x, y), small, "Regular", 11, P.MUTED)
            x += _width(small, "Regular", 11) + 14
    else:
        k = s.get("lift_days") or 0
        _text(d, (PAD, y), f"{k} training day{'s' if k != 1 else ''}" if k else "your plan", "SemiBold", 14, P.FG)


DRAW = {"rsf": _draw_rsf, "macros": _draw_macros, "week": _draw_week, "progress": _draw_progress, "plan": _draw_plan}
HEIGHT_PT = {"plan": PLAN_H_PT, "week": WEEK_H_PT}


def out_size(kind: str) -> tuple[int, int]:
    """The picture's size in pixels for a card kind: 1200 wide, its height by the card's shape."""
    return OUT_W, int(round(OUT_W * HEIGHT_PT.get(kind, H_PT) / W_PT))


def _draw(state: dict, theme: str | None = None) -> Image.Image:
    with palette(theme) as P:
        h = HEIGHT_PT.get(state["kind"], H_PT)
        img = Image.new("RGB", (_p(W_PT), _p(h)), P.BG)
        DRAW[state["kind"]](ImageDraw.Draw(img), state)
        return img.resize(out_size(state["kind"]), Image.LANCZOS)


def render_png(state: dict, theme: str | None = None) -> bytes:
    """The card as a PNG 1200 wide (1200×479, the week and plan cards 1200×600): og:image / link previews. `theme`
    'light' or 'dark' (default)."""
    buf = io.BytesIO()
    _draw(state, theme).save(buf, "PNG", optimize=True)
    return buf.getvalue()


def render_jpeg(state: dict, theme: str | None = None) -> bytes:
    """The card as JPEG: the bubble's layout image (the SDK's own previews are JPEG)."""
    buf = io.BytesIO()
    _draw(state, theme).save(buf, "JPEG", quality=92, optimize=True)
    return buf.getvalue()
