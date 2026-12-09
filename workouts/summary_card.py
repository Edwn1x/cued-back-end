"""
The workout summary as a picture card (iMessage) and as a cleaner text (SMS) (WORKOUT_SUMMARY_CARD_ENABLED).

Founder 2026-12-09, on user 110's first summary ("Lower · wed · 38 min / Squat — 35×12 · 35×12 · 35×12 / …"): "is
there a way to format that summary text nicer? perhaps we can even turn it into a cool card? for iphone users atleast,
for sms we'd want a nicer format with bolds and smaller case".

  render_png(s)   the session drawn like the stat cards (same fonts, same dark theme): the day and time on top, one
                  row per lift with its sets, PRs marked, and the totals at the bottom. Height grows with the lifts.
  sms_text(s)     the same, as text: a bold title line, one lowercase line per lift, identical sets folded
                  ("35×12 ×3"), PRs marked. The summary already uses × and ·, which are outside the basic SMS
                  alphabet, so the bold title does not change how the text is billed.
Both read workouts.summary.summarize().
"""
from __future__ import annotations

import io

from stat_card_image import (BG, CELL, CHIP, FG, MUTED, OUT_W, SS, TONE, TRACK, W_PT, _fit, _font, _p, _text, _width)
from workouts.templates import day_label

PAD = 16
ROW_H = 22
HEAD_H = 46
FOOT_H = 34
# iMessage crops a picture sent as an attachment when it is much wider than tall (the founder's thread, 12-09: the
# 2.5:1 macros card lost both edges). A short session would come out that wide, so the card is never wider than
# 1.6:1; the lifts keep their place at the top and the totals stay at the bottom.
MAX_ASPECT = 1.6


def _w(v: float) -> str:
    return f"{v:g}"


def sets_text(sets: list[tuple[float, int]]) -> str:
    """'35×12 ×3' when every set is the same, else '25×15 · 25×12 · 25×12'. Bodyweight sets are reps only."""
    if not sets:
        return ""
    one = lambda w, r: f"{_w(w)}×{r}" if w else f"{r} reps"
    if len(sets) > 1 and len(set(sets)) == 1:
        w, r = sets[0]
        return f"{one(w, r)} ×{len(sets)}" if w else f"{r} reps ×{len(sets)}"
    return " · ".join(one(w, r) for w, r in sets)


def _title(s: dict) -> str:
    return f"{day_label(s['template_key']) or 'Workout'} · {s['weekday']}".strip(" ·")


def _foot(s: dict) -> list[tuple[str, str]]:
    out = []
    if s.get("volume_lb"):
        out.append((f"{s['volume_lb']:,}", "lb lifted"))
    out.append((str(s["sets_done"]), "sets"))
    if s.get("pr_count"):
        out.append((str(s["pr_count"]), "PR" + ("s" if s["pr_count"] != 1 else "")))
    return out


def _draw(s: dict):
    from PIL import Image, ImageDraw
    exercises = s.get("exercises") or []
    h_pt = max(HEAD_H + ROW_H * max(1, len(exercises)) + FOOT_H, W_PT / MAX_ASPECT)
    img = Image.new("RGB", (_p(W_PT), _p(h_pt)), BG)
    d = ImageDraw.Draw(img)
    _text(d, (PAD, 26), _title(s), "Bold", 17, FG)
    if s.get("minutes"):
        _text(d, (W_PT - PAD, 26), f"{s['minutes']} min", "Regular", 12, MUTED, anchor="rs")
    d.line((_p(PAD), _p(36), _p(W_PT - PAD), _p(36)), fill=TRACK, width=max(1, _p(0.6)))
    y = HEAD_H + 8
    for ex in exercises:
        label_w = (W_PT - 2 * PAD) * 0.46
        label = _fit(ex["label"], "SemiBold", 11.5, label_w - (26 if ex.get("pr") else 0))
        _text(d, (PAD, y), label, "SemiBold", 11.5, FG)
        if ex.get("pr"):
            x = PAD + _width(label, "SemiBold", 11.5) + 5
            bg, fg = CHIP["done"]
            d.rounded_rectangle((_p(x), _p(y - 10), _p(x + 22), _p(y + 2)), radius=_p(4), fill=bg)
            _text(d, (x + 11, y - 4), "PR", "Bold", 8, fg, anchor="mm")
        sets = sets_text(ex["sets"])
        _text(d, (W_PT - PAD, y), _fit(sets, "Regular", 11, (W_PT - 2 * PAD) * 0.54), "Regular", 11, MUTED, anchor="rs")
        y += ROW_H
    y = h_pt - FOOT_H + 8                      # the totals sit at the bottom, however few the lifts
    d.line((_p(PAD), _p(y - 8), _p(W_PT - PAD), _p(y - 8)), fill=TRACK, width=max(1, _p(0.6)))
    x = PAD
    for i, (num, word) in enumerate(_foot(s)):
        _text(d, (x, y + 12), num, "Bold", 13, TONE["green"] if word.startswith("PR") else FG)
        x += _width(num, "Bold", 13) + 3
        tail = word + ("   " if i < len(_foot(s)) - 1 else "")
        _text(d, (x, y + 12), tail, "Regular", 11, MUTED)
        x += _width(tail, "Regular", 11)
    return img.resize((OUT_W, int(round(OUT_W * h_pt / W_PT))), Image.LANCZOS)


def render_png(s: dict) -> bytes:
    buf = io.BytesIO()
    _draw(s).save(buf, "PNG", optimize=True)
    return buf.getvalue()


_BOLD = {**{chr(ord("A") + i): chr(0x1D5D4 + i) for i in range(26)},
         **{chr(ord("a") + i): chr(0x1D5EE + i) for i in range(26)},
         **{chr(ord("0") + i): chr(0x1D7EC + i) for i in range(10)}}


def bold(text: str) -> str:
    """Sans-serif bold letters and digits (the only bold a plain text can carry)."""
    return "".join(_BOLD.get(c, c) for c in text)


def sms_text(s: dict) -> str:
    """
    𝗹𝗼𝘄𝗲𝗿 · 𝘄𝗲𝗱 · 𝟯𝟴 𝗺𝗶𝗻
    squat  35×12 ×3
    hip thrust  25×15 ×3  ★ pr
    …
    9,840 lb · 15 sets · 2 prs
    """
    head = _title(s).lower() + (f" · {s['minutes']} min" if s.get("minutes") else "")
    lines = [bold(head)]
    for ex in s.get("exercises") or []:
        lines.append(f"{ex['label'].lower()}  {sets_text(ex['sets'])}" + ("  ★ pr" if ex.get("pr") else ""))
    lines.append(" · ".join(f"{n} {w.lower()}" for n, w in _foot(s)))
    return "\n".join(lines)
