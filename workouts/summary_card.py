"""
The workout summary as a picture card (iMessage) and as a cleaner text (SMS) (WORKOUT_SUMMARY_CARD_ENABLED).

Founder 2026-12-09, on user 110's first summary ("Lower · wed · 38 min / Squat — 35×12 · 35×12 · 35×12 / …"): "is
there a way to format that summary text nicer? perhaps we can even turn it into a cool card? for iphone users atleast,
for sms we'd want a nicer format with bolds and smaller case".

  render_png(s)   the session drawn like the stat cards (same fonts, same colours, dark or the phone's light: card_theme.py): the day and time on top, one
                  row per lift with its sets, PRs marked, and the totals at the bottom. Height grows with the lifts.
  sms_text(s)     the same, as text: a bold title line, one lowercase line per lift, identical sets folded
                  ("35×12 ×3"), PRs marked. The summary already uses × and ·, which are outside the basic SMS
                  alphabet, so the bold title does not change how the text is billed.
Both read workouts.summary.summarize().
"""
from __future__ import annotations

import io

from stat_card_image import (OUT_W, SS, W_PT, _fit, _font, _p, _pal, _text, _width, palette)
from workouts.templates import session_name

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
    sets = [tuple(x) for x in sets]            # a summary that came through JSON carries lists
    one = lambda w, r: f"{_w(w)}×{r}" if w else f"{r} reps"
    if len(sets) > 1 and len(set(sets)) == 1:
        w, r = sets[0]
        return f"{one(w, r)} ×{len(sets)}" if w else f"{r} reps ×{len(sets)}"
    return " · ".join(one(w, r) for w, r in sets)


def row_text(ex: dict) -> str:
    """One exercise's sets as the summary writes them. A row that is not a loaded lift or plain reps (added weight,
    a hold, an interval: workouts/kinds.py) comes with each set already written by its kind: '10 s ×6', '+45×5 ×4'."""
    if ex.get("texts"):
        from workouts import kinds
        return kinds.folded(ex["texts"])
    return sets_text(ex["sets"])


def _title(s: dict) -> str:
    return f"{session_name(s) or 'Workout'} · {s['weekday']}".strip(" ·")


def _foot(s: dict) -> list[tuple[str, str]]:
    out = []
    if s.get("volume_lb"):
        from workouts import units
        n, unit = units.total(s)               # kilograms for a summary built for someone whose card reads them
        out.append((f"{n:,}", f"{unit} lifted"))
    out.append((str(s["sets_done"]), "sets"))
    if s.get("pr_count"):
        out.append((str(s["pr_count"]), "PR" + ("s" if s["pr_count"] != 1 else "")))
    return out


def _draw(s: dict):
    from PIL import Image, ImageDraw
    P = _pal()
    exercises = s.get("exercises") or []
    h_pt = max(HEAD_H + ROW_H * max(1, len(exercises)) + FOOT_H, W_PT / MAX_ASPECT)
    img = Image.new("RGB", (_p(W_PT), _p(h_pt)), P.BG)
    d = ImageDraw.Draw(img)
    _text(d, (PAD, 26), _title(s), "Bold", 17, P.FG)
    if s.get("minutes"):
        _text(d, (W_PT - PAD, 26), f"{s['minutes']} min", "Regular", 12, P.MUTED, anchor="rs")
    d.line((_p(PAD), _p(36), _p(W_PT - PAD), _p(36)), fill=P.TRACK, width=max(1, _p(0.6)))
    room = h_pt - HEAD_H - FOOT_H                      # rows share whatever space the minimum height leaves
    row_h = min(ROW_H * 1.6, room / max(1, len(exercises))) if exercises else ROW_H
    y = HEAD_H + 8 + max(0.0, (room - row_h * len(exercises)) / 2)
    for ex in exercises:
        label_w = (W_PT - 2 * PAD) * 0.46
        label = _fit(ex["label"], "SemiBold", 11.5, label_w - (26 if ex.get("pr") else 0))
        _text(d, (PAD, y), label, "SemiBold", 11.5, P.FG)
        if ex.get("pr"):
            x = PAD + _width(label, "SemiBold", 11.5) + 5
            bg, fg = P.CHIP["done"]
            d.rounded_rectangle((_p(x), _p(y - 10), _p(x + 22), _p(y + 2)), radius=_p(4), fill=bg)
            _text(d, (x + 11, y - 4), "PR", "Bold", 8, fg, anchor="mm")
        if ex.get("detail"):               # "20 mm edge", small and muted after the name, when there is room
            dx = PAD + _width(label, "SemiBold", 11.5) + (32 if ex.get("pr") else 6)
            room_d = PAD + label_w - dx
            if room_d > 24:
                _text(d, (dx, y), _fit(ex["detail"], "Regular", 9.5, room_d), "Regular", 9.5, P.MUTED)
        sets = row_text(ex)
        _text(d, (W_PT - PAD, y), _fit(sets, "Regular", 11, (W_PT - 2 * PAD) * 0.54), "Regular", 11, P.MUTED, anchor="rs")
        y += row_h
    y = h_pt - FOOT_H + 8                      # the totals sit at the bottom, however few the lifts
    d.line((_p(PAD), _p(y - 8), _p(W_PT - PAD), _p(y - 8)), fill=P.TRACK, width=max(1, _p(0.6)))
    x = PAD
    for i, (num, word) in enumerate(_foot(s)):
        _text(d, (x, y + 12), num, "Bold", 13, P.TONE["green"] if word.startswith("PR") else P.FG)
        x += _width(num, "Bold", 13) + 3
        tail = word + ("   " if i < len(_foot(s)) - 1 else "")
        _text(d, (x, y + 12), tail, "Regular", 11, P.MUTED)
        x += _width(tail, "Regular", 11)
    return img.resize((OUT_W, int(round(OUT_W * h_pt / W_PT))), Image.LANCZOS)


def render_png(s: dict, theme: str | None = None) -> bytes:
    buf = io.BytesIO()
    with palette(theme):
        _draw(s).save(buf, "PNG", optimize=True)
    return buf.getvalue()


_BOLD = {**{chr(ord("A") + i): chr(0x1D5D4 + i) for i in range(26)},
         **{chr(ord("a") + i): chr(0x1D5EE + i) for i in range(26)},
         **{chr(ord("0") + i): chr(0x1D7EC + i) for i in range(10)}}


def bold(text: str) -> str:
    """Sans-serif bold letters and digits (the only bold a plain text can carry)."""
    return "".join(_BOLD.get(c, c) for c in text)


def sms_text(s: dict) -> str:
    """Sections set apart by blank lines and by type (founder 2026-12-09: "add more spaces perhaps and also add more
    bold or different font types to distinguish each little section"):

    𝗟𝗢𝗪𝗘𝗥 · 𝗪𝗘𝗗 · 𝟯𝟴 𝗠𝗜𝗡

    𝘀𝗾𝘂𝗮𝘁   35×12 ×3  ★ PR
    𝗵𝗶𝗽 𝘁𝗵𝗿𝘂𝘀𝘁   25×15 ×3
    …

    9,840 lb lifted · 15 sets · 2 PRs
    """
    head = _title(s).upper() + (f" · {s['minutes']} MIN" if s.get("minutes") else "")
    lifts = [f"{bold(ex['label'].lower())}" + (f" ({ex['detail']})" if ex.get("detail") else "")
             + f"   {row_text(ex)}" + ("  ★ PR" if ex.get("pr") else "")
             for ex in s.get("exercises") or []]
    foot = " · ".join(f"{n} {w}" for n, w in _foot(s))
    return "\n\n".join([bold(head), "\n".join(lifts), foot])
