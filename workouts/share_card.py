"""
The share card: a finished workout as a 1080x1920 picture made for an Instagram story (SHARE_CARD_ENABLED).

Founder 2026-12-27: "make some sort of card for workouts that can be shared/posted on IG stories when workouts are
completed. this is more for aesthetic and sharing effects." Then, the same evening: "always lead with the most
impressive number as the headline", "something like hevy where it also says 'thats the equivalent of lifting a
helicopter'", and on the set marks: "what if theyre all cue balls but the pr set is a gold cue ball".

The summary card (workouts/summary_card.py) is for the person to read in the thread. This one is for their followers
to see, so it carries one big number, one fun line, the name `cued` and `cued.fit`, and nothing from outside the
workout: no body weight, food, sleep, calendar or name.

  fields(s)            what every style shows, from workouts.summary.summarize(): the headline number, the
                       comparison line, the lift rows and the cue-ball rows. Pure; no database, no clock.
  comparison(lb)       "that's about three giraffes." from the total, or None when the total is too small.
  render(style, s)     one style as (bytes, mime). The five styles are in STYLES. `photo` and `sticker` sit on a
                       picture: theirs (a mirror pic, a pump pic), or the placeholder until they send one.
  default_style(...)   which one a person gets before they have picked.

Drawn with Pillow like the other cards, at 2x and downsampled because Pillow's shapes aren't antialiased. Fonts are
the ones already in assets/fonts. Sizes are in story pixels (1080 wide); the top 250 and bottom 300 are kept clear
because Instagram draws its own bars there.
"""
from __future__ import annotations

import io
import os
import random
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

W, H = 1080, 1920
SS = 2
PAD = 88
SAFE_TOP, SAFE_BOTTOM = 250, 300
LEFT, RIGHT, FLOOR = PAD, W - PAD, H - SAFE_BOTTOM
INNER = RIGHT - LEFT

CREAM = (244, 234, 224)          # invite_card.CREAM, the mascot photo's own backdrop
INK = (11, 11, 12)
MUTED = (90, 90, 96)
BLUE = (0, 110, 253)
WHITE = (255, 255, 255)
GOLD = (242, 176, 30)            # one job only: the cue ball of a PR set
SOFT = (230, 230, 234)           # small text over a photo
RULE = (217, 206, 192)           # hairlines on cream
BUBBLE_GRAY = (233, 233, 235)    # a received iMessage bubble
DARK = (21, 23, 27)              # behind a photo card when there is no photo at all

STYLES = ("receipt", "number", "photo", "pass", "sticker")
ON_A_PHOTO = ("photo", "sticker")
SLOGAN = ("your ", "cue", " to lock in.")
SITE = "cued.fit"

# What the total is compared to. Round, typical weights in lb: check each against a source before this goes to
# everyone, and add freely. (key, lb, one of them, several of them)
COMPARISONS = (
    ("gorilla", 350, "a gorilla", "gorillas"),
    ("grand_piano", 1_000, "a grand piano", "grand pianos"),
    ("cow", 1_500, "a cow", "cows"),
    ("small_helicopter", 1_500, "a small helicopter", "small helicopters"),
    ("giraffe", 2_600, "a giraffe", "giraffes"),
    ("hippo", 3_300, "a hippo", "hippos"),
    ("car", 4_000, "a car", "cars"),
    ("monster_truck", 12_000, "a monster truck", "monster trucks"),
    ("elephant", 13_000, "an elephant", "elephants"),
    ("t_rex", 18_000, "a t. rex", "t. rexes"),
    ("passenger_jet", 90_000, "a passenger jet", "passenger jets"),
    ("blue_whale", 300_000, "a blue whale", "blue whales"),
    ("statue_of_liberty", 450_000, "the statue of liberty", "statues of liberty"),
)
_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}
ABOUT = 0.10                     # "about three giraffes" is within 10% of three giraffes
MAX_ROWS = 5                     # lifts shown; a sixth turns the last row into "+ N more"
MAX_BALLS = 8                    # cue balls in a row; more is written as a count

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FONT_DIR = os.path.join(_ROOT, "assets", "fonts")
PLACEHOLDER = os.path.join(_ROOT, "assets", "share", "placeholder.jpg")


# ── what the card says ────────────────────────────────────────────────────────────────────────────────────────────

def _w(v: float) -> str:
    return f"{float(v):g}"


def comparison(total_lb: float, *, avoid=(), seed=None) -> tuple[str, str] | None:
    """(key, "that's about three giraffes.") for a total, or None under the lightest thing in the table.

    "About" is only said within ABOUT of a whole count from one to nine; small counts are preferred because "three
    giraffes" is a picture and "nine pianos" is a sum. Keys in `avoid` (the person's last few cards) are skipped
    while anything else fits. With no close match the heaviest thing the total clears is used, as "more than".
    The pick is the same for the same total and `avoid`, so a card drawn twice says the same thing."""
    total = float(total_lb or 0)
    if total < min(lb for _, lb, _, _ in COMPARISONS):
        return None
    close = []
    for key, lb, one, many in COMPARISONS:
        n = total / lb
        k = int(round(n))
        if 1 <= k <= 9 and abs(n - k) / k <= ABOUT:
            close.append((key, k, one, many))
    fresh = [c for c in close if c[0] not in set(avoid)] or close
    if fresh:
        small = [c for c in fresh if c[1] <= 5] or fresh
        key, k, one, many = random.Random(f"{int(total)}:{seed}:{sorted(avoid)}").choice(small)
        return key, f"that's about {one if k == 1 else f'{_WORDS[k]} {many}'}."
    under = [(key, lb, one, many) for key, lb, one, many in COMPARISONS if lb <= total]
    under = [c for c in under if c[0] not in set(avoid) and total / c[1] < 10] or [under[-1]]
    key, lb, one, many = under[-1]
    k = min(int(total // lb), 9)
    return key, f"that's more than {one if k == 1 else f'{_WORDS[k]} {many}'}."


# Rows that are not a weight × reps (workouts/kinds.py): added weight on a bodyweight move, a timed hold, an interval.
# The summary writes each of their sets out ("+45×5", "10 s") and says its PR in its own units, and this card shows
# those words. An exercise without `kind` is read exactly as it always was.
_OWN_UNITS = ("added", "hold", "dist")


def _best_pr(s: dict) -> dict | None:
    """The PR that leads: the heaviest lift, then the most reps. With no lift PR, the first PR of another kind (a
    longer hang, more added weight), in its own words. `pr_details` (slug -> previous best) is optional."""
    before = {d.get("slug"): d for d in (s.get("pr_details") or [])}
    best, other = None, None
    for ex in s.get("exercises") or []:
        if ex.get("kind") in _OWN_UNITS:
            d = before.get(ex.get("slug")) or {}
            if ex.get("pr") and d.get("text") and other is None:
                other = {"label": ex["label"], "text": d["text"], "prev_text": d.get("prev_text") or ""}
            continue
        loaded = [(w, r) for w, r in ex.get("sets") or [] if w]
        if not ex.get("pr") or not loaded:
            continue
        w, r = max(loaded)
        if best is None or (w, r) > (best["weight"], best["reps"]):
            best = {"label": ex["label"], "weight": w, "reps": r, "before": before.get(ex.get("slug"))}
    return best or other


def headline(s: dict, session: str = "workout") -> dict:
    """The one number set far larger than everything else, and the short line above it.

    A new PR leads. With no PR the total weight moved leads. A session with no load at all (bodyweight) leads with
    its sets. {"kind", "value", "label", "sub"}."""
    pr = _best_pr(s)
    if pr and pr.get("text"):            # a PR in its own units: "12 s", "+45 × 5"
        lift = pr["label"].strip().lower()
        return {"kind": "pr", "value": pr["text"], "lift": lift,
                "label": f"new {lift} pr." if len(lift) <= 16 else "new pr.",
                "sub": f"last time was {pr['prev_text']}." if pr.get("prev_text") else ""}
    if pr:
        lift = pr["label"].strip().lower()
        b = pr.get("before") or {}
        sub = f"last time was {_w(b['prev_weight'])} × {b['prev_reps']}." if b.get("prev_weight") and b.get("prev_reps") else ""
        return {"kind": "pr", "value": f"{_w(pr['weight'])} × {pr['reps']}", "lift": lift,
                "label": f"new {lift} pr." if len(lift) <= 16 else "new pr.", "sub": sub}
    if s.get("volume_lb"):
        n, unit = _total(s)
        return {"kind": "volume", "value": f"{n:,} {unit}", "lift": "", "label": f"{session}.", "sub": ""}
    n = int(s.get("sets_done") or 0)
    return {"kind": "sets", "value": f"{n} set{'' if n == 1 else 's'}", "lift": "", "label": f"{session}.", "sub": ""}


def _total(s: dict) -> tuple[int, str]:
    """The total as its owner reads it: kilograms when the summary was built for someone whose card is in them
    (workouts/units.py), else the pounds it always was."""
    from workouts import units
    n, unit = units.total(s)
    return int(n), unit


def _segments(ex: dict) -> list[tuple[str, bool]]:
    """One lift's sets as (text, is the PR set) pieces: '185×5', '190×4' marked, or '35×12 ×3' when all are the same."""
    if ex.get("kind") in _OWN_UNITS and ex.get("texts"):
        texts = list(ex["texts"])
        if len(texts) > 1 and len(set(texts)) == 1:
            return [(f"{texts[0]} ×{len(texts)}", False)]
        return [(t, i == ex.get("pr_at")) for i, t in enumerate(texts)]
    sets = ex.get("sets") or []
    one = lambda w, r: f"{_w(w)}×{r}" if w else f"{r} reps"
    if len(sets) > 1 and len(set(sets)) == 1:
        return [(f"{one(*sets[0])} ×{len(sets)}", False)]
    pr_at = sets.index(max((x for x in sets if x[0]), default=None)) if ex.get("pr") and any(w for w, _ in sets) else None
    return [(one(w, r), i == pr_at) for i, (w, r) in enumerate(sets)]


def fields(s: dict, *, label: str | None = None, when: str = "", avoid=(), session_no: int | None = None,
           week: tuple[int, int] | None = None) -> dict:
    """Everything a style draws, from workouts.summary.summarize()'s dict.

    label       the day in words ("push day"); the caller has workouts.templates.day_label for it
    when        the date line as it should read ("wed · dec 23"); the weekday alone when empty
    avoid       comparison keys from this person's last few cards
    session_no  their count of finished sessions, for the pass
    week        (done, planned) sessions this week, for the pass's stub
    """
    session = (label or "workout").strip().lower()
    exercises = [ex for ex in (s.get("exercises") or []) if ex.get("sets")]
    shown = exercises if len(exercises) <= MAX_ROWS else exercises[:MAX_ROWS - 1]
    more = len(exercises) - len(shown)
    rows, balls = [], []
    for ex in shown:
        sets = ex["sets"]
        loaded = [x for x in sets if x[0]]
        rows.append({"label": ex["label"].strip().lower(), "segments": _segments(ex)})
        gold = sets.index(max(loaded)) if ex.get("pr") and loaded else None
        if ex.get("kind") in _OWN_UNITS:
            gold = ex.get("pr_at") if ex.get("pr") else None
        balls.append({"label": ex["label"].strip().lower(), "count": len(sets), "gold": gold})
    volume = int(s.get("volume_lb") or 0)
    cmp_ = comparison(volume, avoid=avoid) if volume else None      # the comparison is always picked from pounds
    shown, unit = _total(s) if volume else (0, "lb")
    return {"session": session, "when": when or (s.get("weekday") or ""), "minutes": int(s.get("minutes") or 0),
            "sets": int(s.get("sets_done") or 0), "lifts": len(exercises), "volume": shown, "unit": unit,
            "pr_count": int(s.get("pr_count") or 0), "headline": headline(s, session),
            "comparison": cmp_[1] if cmp_ else "", "comparison_key": cmp_[0] if cmp_ else None,
            "rows": rows, "balls": balls, "more": more, "session_no": session_no, "week": week}


def default_style(*, has_photo: bool, has_pr: bool) -> str:
    """The style someone gets before they have picked one."""
    if has_photo:
        return "sticker"
    return "number" if has_pr else "receipt"


# ── drawing ───────────────────────────────────────────────────────────────────────────────────────────────────────

@lru_cache(maxsize=128)
def _font(family: str, px: int, weight: int | None = None) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(os.path.join(_FONT_DIR, f"{family}.ttf"), int(round(px * SS)))
    if weight is not None:
        try:                                  # Outfit is a variable font; the default instance is thin
            f.set_variation_by_axes([weight])
        except Exception:                     # noqa: BLE001 - a FreeType without variation support: default weight
            pass
    return f


def serif(px: int):
    return _font("HedvigLettersSerif", px)


def sans(px: int, weight: int = 400):
    return _font("Outfit", px, weight)


def _len(s: str, f) -> float:
    return f.getlength(s) / SS


def _cap(f, s: str = "0") -> float:
    """How far the ink of `s` rises above its baseline, in card pixels."""
    return -f.getbbox(s, anchor="ls")[1] / SS


class _Layer:
    """A transparent 2x layer the size of the card, with drawing in card pixels."""

    def __init__(self):
        self.im = Image.new("RGBA", (W * SS, H * SS), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)

    def text(self, x, y, s, f, fill, anchor="ls"):
        self.d.text((x * SS, y * SS), s, font=f, fill=fill, anchor=anchor)

    def spaced(self, x, y, s, f, fill, gap):
        for ch in s:
            self.text(x, y, ch, f, fill)
            x += _len(ch, f) + gap
        return x

    def rect(self, box, fill, radius=0, corners=None):
        box = tuple(v * SS for v in box)
        if radius:
            self.d.rounded_rectangle(box, radius=radius * SS, fill=fill, corners=corners)
        else:
            self.d.rectangle(box, fill=fill)

    def rule(self, x0, x1, y, fill, width=2):
        self.d.rectangle((x0 * SS, y * SS, x1 * SS, (y + width) * SS), fill=fill)

    def ball(self, cx, cy, r, fill=BLUE, dot=WHITE):
        """The mark: a ball with the dot toward the bottom right (invite_card.py's proportions)."""
        self.d.ellipse(((cx - r) * SS, (cy - r) * SS, (cx + r) * SS, (cy + r) * SS), fill=fill)
        dr, ox, oy = r * 0.18, r * 0.27, r * 0.23
        self.d.ellipse(((cx + ox - dr) * SS, (cy + oy - dr) * SS, (cx + ox + dr) * SS, (cy + oy + dr) * SS), fill=dot)

    def ring(self, cx, cy, r, color, width=4):
        self.d.ellipse(((cx - r) * SS, (cy - r) * SS, (cx + r) * SS, (cy + r) * SS), outline=color, width=width * SS)

    def bubble(self, x, top, s, bg, fg, *, px=40, max_w=INNER, h=96):
        """One line in a message bubble with the tight corner at the bottom left, like a text that came in.
        The type shrinks until the line fits `max_w`. Returns the bubble's bottom."""
        pad = 38
        while px > 26 and _len(s, sans(px, 500)) + 2 * pad > max_w:
            px -= 2
        f = sans(px, 500)
        w = _len(s, f) + 2 * pad
        self.rect((x, top, x + w, top + h), bg, radius=40)
        self.rect((x, top + h - 40, x + 40, top + h), bg, radius=10)
        self.text(x + pad, top + h / 2, s, f, fg, anchor="lm")
        return top + h

    def wordmark(self, y, color, *, ball=BLUE, dot=WHITE, r=32, px=58, x=LEFT):
        self.ball(x + r, y, r, ball, dot)
        self.text(x + 2 * r + 18, y - 2, "cued", sans(px, 300), color, anchor="lm")
        return x + 2 * r + 18 + _len("cued", sans(px, 300))

    def flat(self) -> Image.Image:
        return self.im.resize((W, H), Image.LANCZOS)


def _fit(s: str, make, start: int, max_w: float, floor: int = 96):
    """The largest size from `start` down at which `s` sits on one line of `max_w`."""
    px = start
    while px > floor and _len(s, make(px)) > max_w:
        px -= 4
    return make(px)


def _clip(s: str, f, max_w: float) -> str:
    if _len(s, f) <= max_w:
        return s
    while s and _len(s + "…", f) > max_w:
        s = s[:-1]
    return (s.rstrip() + "…") if s else ""


def _top_row(L: _Layer, f: dict, color, small, **mark):
    L.wordmark(SAFE_TOP + 32, color, **mark)
    if f["when"]:
        L.text(RIGHT, SAFE_TOP + 32, f["when"], sans(32), small, anchor="rm")


def _slogan(L: _Layer, y: float, color, accent, small):
    x, f = LEFT, serif(46)
    for part, c in zip(SLOGAN, (color, accent, color)):
        L.text(x, y, part, f, c)
        x += _len(part, f)
    L.text(RIGHT, y, SITE, sans(34), small, anchor="rs")


def _stats(L: _Layer, y: float, cells, value_f, label_f, value_fill, label_fill, *, label_first=False, x0=LEFT, width=INNER):
    """Up to three numbers side by side. `y` is the baseline of the lower line of the pair."""
    col = width / len(cells)
    gap = _cap(value_f) + 22 if not label_first else _cap(value_f) + 26
    for i, (value, label) in enumerate(cells):
        x = x0 + i * col
        if label_first:
            L.text(x, y - gap, label, label_f, label_fill)
            L.text(x, y, _clip(value, value_f, col - 24), value_f, value_fill)
        else:
            L.text(x, y - 44, _clip(value, value_f, col - 24), value_f, value_fill)
            L.text(x, y, label, label_f, label_fill)


def _receipt(f: dict) -> _Layer:
    """A: cream. The number, the comparison, then every lift with its sets."""
    L = _Layer()
    _top_row(L, f, INK, MUTED)
    h = f["headline"]
    small = (f"{h['label']}" if h["kind"] == "pr" else " · ".join(
        p for p in (f["session"], f"{f['minutes']} min" if f["minutes"] else "", f"{f['sets']} sets") if p))
    L.text(LEFT, 500, small, sans(40, 500 if h["kind"] == "pr" else 400), INK if h["kind"] == "pr" else MUTED)
    big = _fit(h["value"], serif, 230, INNER)
    base = 540 + _cap(big)
    L.text(LEFT - 6, base, h["value"], big, INK)
    y = base + 44
    if f["comparison"]:
        y = L.bubble(LEFT, y, f["comparison"], WHITE, INK)
    rows = f["rows"] + ([{"label": f"+ {f['more']} more", "segments": []}] if f["more"] else [])
    row_h = 96
    top = max(y + 70, FLOOR - 170 - row_h * len(rows))
    for i, row in enumerate(rows):
        ry = top + i * row_h
        L.rule(LEFT, RIGHT, ry, RULE)
        name_f, set_f = sans(42, 500), sans(32)
        segs = row["segments"]
        total = sum(_len(t, set_f) for t, _ in segs) + _len(" · ", set_f) * max(0, len(segs) - 1)
        if total > INNER * 0.56 and segs:        # too many sets for the line: the PR set, or the last one, and a count
            keep = next((s for s in segs if s[1]), segs[-1])
            segs = [(f"{len(segs)} sets · best ", False), keep] if keep[1] else [(f"{len(segs)} sets", False)]
            total = sum(_len(t, set_f) for t, _ in segs)
            joiner = ""
        else:
            joiner = " · "
        L.text(LEFT, ry + 62, _clip(row["label"], name_f, INNER - total - 32), name_f, INK)
        x = RIGHT - total
        for j, (t, is_pr) in enumerate(segs):
            L.text(x, ry + 60, t, sans(32, 600) if is_pr else set_f, BLUE if is_pr else MUTED)
            x += _len(t, set_f)
            if joiner and j < len(segs) - 1:
                L.text(x, ry + 60, joiner, set_f, MUTED)
                x += _len(joiner, set_f)
    if rows:
        L.rule(LEFT, RIGHT, top + row_h * len(rows), RULE)
    _slogan(L, FLOOR - 20, INK, BLUE, MUTED)
    return L


def _number(f: dict) -> _Layer:
    """B: blue, all white. The number, three small facts, the comparison."""
    L = _Layer()
    _top_row(L, f, WHITE, WHITE, ball=WHITE, dot=BLUE)
    h = f["headline"]
    L.text(LEFT, 640, h["label"], sans(50, 500), WHITE)
    big = _fit(h["value"], serif, 250, INNER)
    base = 690 + _cap(big)
    L.text(LEFT - 6, base, h["value"], big, WHITE)
    if h["sub"]:
        L.text(LEFT, base + 86, h["sub"], sans(44), WHITE)
    y = 1150
    L.rule(LEFT, RIGHT, y, WHITE, width=3)
    time = f"{f['minutes']} min" if f["minutes"] else f"{f['sets']} sets"
    third = (("moved", f"{f['volume']:,} {f.get('unit', 'lb')}") if h["kind"] == "pr" and f["volume"] else ("sets", str(f["sets"])))
    cells = [(f["session"], "session"), (time, "time" if f["minutes"] else "sets"), (third[1], third[0])]
    if not f["minutes"] and third[0] == "sets":
        cells = cells[:2]
    _stats(L, y + 150, cells, sans(54, 500), sans(30), WHITE, WHITE, label_first=True)
    if f["comparison"]:
        L.bubble(LEFT, y + 200, f["comparison"], WHITE, BLUE)
    _slogan(L, FLOOR - 20, WHITE, WHITE, WHITE)
    return L


def _brand_row(L: _Layer, f: dict, *, extra: str = ""):
    """The bottom of a photo card: a hairline, the mark, and the site."""
    y = FLOOR - 26
    L.rule(LEFT, RIGHT, y - 64, (255, 255, 255, 115))
    x = L.wordmark(y, WHITE, r=26, px=48)
    if extra:
        L.text(x + 26, y - 1, _clip(extra, sans(34), RIGHT - x - 26 - _len(SITE, sans(34)) - 30), sans(34), SOFT, anchor="lm")
    L.text(RIGHT, y - 1, SITE, sans(34), SOFT, anchor="rm")
    return y - 64


def _photo(f: dict) -> _Layer:
    """C: over their picture. A chip, the number, three facts, the comparison."""
    L = _Layer()
    h = f["headline"]
    y = _brand_row(L, f) - 40
    if f["comparison"]:
        L.bubble(LEFT, y - 96, f["comparison"], WHITE, INK)
        y -= 96 + 44
    cells = [(str(f["minutes"]), "minutes")] if f["minutes"] else []
    if f["volume"] and h["kind"] != "volume":
        cells.append((f"{f['volume']:,}", f"{f.get('unit', 'lb')} moved"))
    cells.append((str(f["sets"]), "sets"))
    if h["kind"] == "volume" and f["lifts"]:
        cells.append((str(f["lifts"]), "lifts"))
    _stats(L, y, cells[:3], sans(68, 600), sans(30), WHITE, SOFT)
    y -= 44 + _cap(sans(68, 600)) + 48
    big = _fit(h["value"], serif, 240, INNER)
    L.text(LEFT - 6, y, h["value"], big, WHITE)
    y -= _cap(big) + 44
    chip = " · ".join(p for p in (f["session"], h["label"].rstrip(".") if h["kind"] == "pr" else "") if p)
    cf = sans(36, 600)
    chip = _clip(chip, cf, INNER - 64)
    L.rect((LEFT, y - 76, LEFT + _len(chip, cf) + 64, y), BLUE, radius=38)
    L.text(LEFT + 32, y - 38, chip, cf, WHITE, anchor="lm")
    return L


def _sticker(f: dict) -> _Layer:
    """E: over their picture. The number, then one cue ball for every set, the PR set in gold."""
    L = _Layer()
    h = f["headline"]
    extra = " · ".join(p for p in (f["session"], f"{f['minutes']} min" if f["minutes"] else "") if p)
    y = _brand_row(L, f, extra=extra) - 40
    line = f["comparison"]
    if line and h["kind"] != "volume":
        line = f"{f['volume']:,} {f.get('unit', 'lb')} moved. {line}"
    if line:
        L.bubble(LEFT, y - 96, line, WHITE, INK)
        y -= 96 + 44
    rows = f["balls"] + ([{"label": f"+ {f['more']} more", "count": 0, "gold": None}] if f["more"] else [])
    row_h, r, name_f = 70, 28, sans(34)
    name_w = min(330, max((_len(b["label"], name_f) for b in rows), default=0) + 8)
    for i, b in enumerate(reversed(rows)):
        cy = y - row_h / 2 - i * row_h
        L.text(LEFT, cy, _clip(b["label"], name_f, 330), name_f, SOFT, anchor="lm")
        x = LEFT + name_w + 36 + r
        for k in range(min(b["count"], MAX_BALLS)):
            L.ball(x, cy, r, GOLD if k == b["gold"] else BLUE)
            x += 2 * r + 16
        if b["count"] > MAX_BALLS:
            L.text(x - r + 6, cy, f"×{b['count']}", name_f, SOFT, anchor="lm")
    y -= row_h * len(rows) + (48 if rows else 0)
    big = _fit(h["value"], serif, 240, INNER)
    L.text(LEFT - 6, y, h["value"], big, WHITE)
    y -= _cap(big) + 34
    L.text(LEFT, y, h["label"], sans(44, 500), WHITE)
    return L


def _pass(f: dict) -> tuple[_Layer, Image.Image | None]:
    """D: cream, with a ticket. The number, four facts, the comparison, and the week on the stub."""
    L = _Layer()
    _top_row(L, f, INK, MUTED)
    h = f["headline"]
    x0, x1, top, pad = LEFT, RIGHT, 372, 52
    inner = (x1 - x0) - 2 * pad
    big = _fit(h["value"], serif, 230, inner)
    y_label = top + 110 + 86
    y_big = y_label + 30 + _cap(big)
    grid = [("split", f["session"]), ("time", f"{f['minutes']} min" if f["minutes"] else "—"),
            ("moved", f"{f['volume']:,} {f.get('unit', 'lb')}" if f["volume"] else "—"), ("sets", str(f["sets"]))]
    y_grid = y_big + 62
    y_bubble = y_grid + 2 * 122 + 14
    y_perf = (y_bubble + 96 + 44) if f["comparison"] else (y_bubble + 6)
    bottom = y_perf + 52 + 150
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((x0, top + 24, x1, bottom + 24), radius=40, fill=(11, 11, 12, 30))
    shadow = shadow.filter(ImageFilter.GaussianBlur(32))
    L.rect((x0, top, x1, bottom), WHITE, radius=40)
    L.rect((x0, top, x1, top + 110), BLUE, radius=40, corners=(True, True, False, False))
    L.spaced(x0 + pad, top + 67, "cued training club", sans(34, 600), WHITE, 7)
    tag = f"session {f['session_no']}" if f["session_no"] else f["when"]
    L.text(x1 - pad, top + 66, tag, sans(30, 500), WHITE, anchor="rs")
    label = h["label"].rstrip(".") if h["kind"] == "pr" else {"volume": "total moved", "sets": "done"}[h["kind"]]
    L.text(x0 + pad, y_label, label, sans(34, 500), BLUE)
    L.text(x0 + pad - 6, y_big, h["value"], big, INK)
    for i, (name, value) in enumerate(grid):
        gx, gy = x0 + pad + (i % 2) * (inner / 2), y_grid + (i // 2) * 122
        L.text(gx, gy + 30, name, sans(30), MUTED)
        L.text(gx, gy + 90, _clip(value, sans(50, 500), inner / 2 - 24), sans(50, 500), INK)
    if f["comparison"]:
        L.bubble(x0 + pad, y_bubble, f["comparison"], BUBBLE_GRAY, INK, max_w=inner)
    dash, x = 14, x0 + pad
    while x < x1 - pad:
        L.rule(x, min(x + dash, x1 - pad), y_perf + 24, RULE, width=4)
        x += dash * 2
    for cx in (x0, x1):                                   # the notches: bites of the cream out of the ticket's edge
        L.d.ellipse(((cx - 26) * SS, y_perf * SS, (cx + 26) * SS, (y_perf + 52) * SS), fill=CREAM)
    sy = y_perf + 52
    if f["week"]:
        done, planned = f["week"]
        L.text(x0 + pad, sy + 62, "this week", sans(44, 500), INK)
        L.text(x0 + pad, sy + 108, f"{done} of {planned} sessions done", sans(30), MUTED)
        x = x1 - pad - 22
        for k in reversed(range(min(planned, 7))):
            (L.ball(x, sy + 72, 22) if k < done else L.ring(x, sy + 72, 22, BLUE))
            x -= 60
    else:
        L.text(x0 + pad, sy + 62, f["session"], sans(44, 500), INK)
        L.text(x0 + pad, sy + 108, f"{f['sets']} sets" + (f" · {f['pr_count']} pr" if f["pr_count"] else ""), sans(30), MUTED)
    _slogan(L, FLOOR - 20, INK, BLUE, MUTED)
    return L, shadow


# ── the picture underneath ────────────────────────────────────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _fade() -> Image.Image:
    """Black over the whole picture, deepening toward the bottom, so white type reads over a bright photo too."""
    stops = ((0.0, 0.12), (0.38, 0.55), (0.62, 0.84), (1.0, 0.94))      # (how far down, how dark)
    col = []
    for yy in range(256):
        t = yy / 255
        for (t0, a0), (t1, a1) in zip(stops, stops[1:]):
            if t0 <= t <= t1:
                col.append(int(round(255 * (a0 + (a1 - a0) * (t - t0) / (t1 - t0)))))
                break
    mask = Image.new("L", (1, 256))
    mask.putdata(col)
    out = Image.new("RGBA", (W, H), (11, 11, 12, 255))
    out.putalpha(mask.resize((W, H), Image.BILINEAR))
    return out


def _backdrop(photo) -> Image.Image:
    """Their picture cropped to the story from its centre, under the fade. `photo` is bytes, a path or an image;
    None is the placeholder, and a card is still a card when even that is missing."""
    src = None
    try:
        if isinstance(photo, Image.Image):
            src = photo
        elif photo is not None:
            src = Image.open(io.BytesIO(photo) if isinstance(photo, (bytes, bytearray)) else photo)
        elif os.path.exists(PLACEHOLDER):
            src = Image.open(PLACEHOLDER)
    except Exception:                                     # noqa: BLE001 - an unreadable picture: the plain dark card
        src = None
    if src is None:
        base = Image.new("RGBA", (W, H), DARK + (255,))
    else:
        base = ImageOps.fit(ImageOps.exif_transpose(src).convert("RGB"), (W, H), Image.LANCZOS).convert("RGBA")
    return Image.alpha_composite(base, _fade())


def render(style: str, s: dict, *, photo=None, transparent: bool = False, **about) -> tuple[bytes, str]:
    """One style of the card as (bytes, mime type).

    photo        for the styles in ON_A_PHOTO: their picture (bytes, path or image). None draws on the placeholder.
    transparent  for the styles in ON_A_PHOTO: no picture and no fade, a PNG with a clear background that sits on
                 any photo or video inside Instagram.
    **about      passed to fields(): label, when, avoid, session_no, week.
    """
    if style not in STYLES:
        raise ValueError(f"no such share card style: {style!r}")
    f = fields(s, **about)
    shadow = None
    if style == "receipt":
        layer, base = _receipt(f), Image.new("RGBA", (W, H), CREAM + (255,))
    elif style == "number":
        layer, base = _number(f), Image.new("RGBA", (W, H), BLUE + (255,))
    elif style == "pass":
        (layer, shadow), base = _pass(f), Image.new("RGBA", (W, H), CREAM + (255,))
    else:
        layer = _photo(f) if style == "photo" else _sticker(f)
        base = None if transparent else _backdrop(photo)
    art = layer.flat()
    out = io.BytesIO()
    if base is None:
        art.save(out, "PNG", optimize=True)
        return out.getvalue(), "image/png"
    if shadow is not None:
        base = Image.alpha_composite(base, shadow)
    img = Image.alpha_composite(base, art).convert("RGB")
    if style in ON_A_PHOTO:                               # a photograph: JPEG keeps it a few hundred KB
        img.save(out, "JPEG", quality=90, optimize=True)
        return out.getvalue(), "image/jpeg"
    img.save(out, "PNG", optimize=True)
    return out.getvalue(), "image/png"
