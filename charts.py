"""Charts the coach can put in the thread: anything on file that has a number a day, over any stretch of days.

Production 2026-12-20 (user 128): asked for a chart of her days against her targets, the coach had nothing to draw with
and sent every number in one dense paragraph. The charts were then made by hand.

The coach chooses WHAT to show, over how long, and as bars or a line. Code reads every number from the log and draws
it, so a chart cannot show a figure the log does not hold. The coach is told what the picture shows and writes the
line around it.

  SERIES      what can be charted. A new kind is one entry: its name, its unit, where its numbers are, its target
  build       (user, what, days, view) → the chart as data, or ChartUnavailable with a plain reason
  render      the data → a PNG, in the look of the stat cards
  describe    the data → words, for the coach
  send        draws it and sends it as its own bubble; if the picture cannot go, the numbers go as text

A day with nothing logged is shown as that, never as zero.
"""
from __future__ import annotations

import io
import logging
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import config

logger = logging.getLogger("cued.charts")

MESSAGE_TYPE = "chart"
MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 3, 90, 14
BARS_MAX_DAYS = 14              # one row a day is readable up to about two weeks
MAX_SERIES = 2
MIN_POINTS = 2
ON_TARGET = 0.10                # within a tenth of the target is on it
REPEAT_MIN = 20


class ChartUnavailable(Exception):
    """No chart: the message is the reason, in words the coach can use."""


# ── what can be charted ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class Series:
    title: str
    unit: str                                   # written right after a number: " cal", "g", " lb"
    values: Callable                            # (session, user, days, exercise) → {date: number}
    target: Callable = lambda user: None
    more_is_fine: bool = False                  # over the target is on it (protein), rather than over
    from_zero: bool = True                      # an amount (bars and axes start at 0), not a level like body weight
    joins_gaps: bool = False                    # a level carries across days with no reading
    fills_up: bool = False                      # adds up through the day, so today's number is only so far
    decimals: int = 0


@dataclass(frozen=True)
class Day:
    day: date                                   # the date their day started on
    start: datetime                             # naive UTC, [start, end)
    end: datetime


def _meals(column: str):
    def values(session, user, days, _exercise):
        from models import Meal, active
        out: dict = {}
        for m in active(session, Meal, user_id=user.id).filter(Meal.eaten_at >= days[0].start, Meal.eaten_at < days[-1].end):
            d = next((x.day for x in days if x.start <= m.eaten_at < x.end), None)
            n = getattr(m, column, None)
            if d is not None and n is not None:
                out[d] = out.get(d, 0) + n
        return out
    return values


def _wearable(column: str, scale: float = 1.0):
    def values(session, user, days, _exercise):
        from models import WearableDay
        rows = session.query(WearableDay).filter(WearableDay.user_id == user.id, WearableDay.day >= days[0].day.isoformat(),
                                                 WearableDay.day <= days[-1].day.isoformat()).all()
        return {date.fromisoformat(r.day): getattr(r, column) * scale for r in rows if getattr(r, column, None)}
    return values


def _weight(session, user, days, _exercise):
    from models import WeightLog
    rows = (session.query(WeightLog).filter(WeightLog.user_id == user.id, WeightLog.weighed_at >= days[0].start,
                                            WeightLog.weighed_at < days[-1].end).order_by(WeightLog.weighed_at).all())
    out = {}
    for r in rows:                                                     # the day's last weigh-in
        d = next((x.day for x in days if x.start <= r.weighed_at < x.end), None)
        if d is not None:
            out[d] = r.weight_lbs
    return out


def _lift(session, user, days, exercise):
    """The heaviest set of that lift on each day they did it."""
    from models import SetLog, WorkoutSession
    from workouts.templates import slug_for_name, exercise_id
    if not (exercise or "").strip():
        raise ChartUnavailable("say which lift, in `exercise`")
    rows = (session.query(SetLog, WorkoutSession.date).join(WorkoutSession, WorkoutSession.id == SetLog.session_id)
            .filter(WorkoutSession.user_id == user.id, WorkoutSession.status != "deleted", SetLog.done.is_(True), SetLog.warmup.isnot(True),
                    WorkoutSession.date >= days[0].start, WorkoutSession.date < days[-1].end).all())
    said = " ".join(re.sub(r"[^a-z0-9 ]", " ", exercise.lower()).split())
    from workouts.exercise_names import links_of
    slug = slug_for_name(said, links_of(user)) or exercise_id(said)
    out: dict = {}
    for s, at in rows:
        if s.exercise != slug and (s.exercise_label or "").lower() != said:
            continue
        w = s.actual_weight if s.actual_weight is not None else s.planned_weight
        at = s.done_at or at
        d = next((x.day for x in days if x.start <= at < x.end), None)
        if d is not None and w:
            out[d] = max(out.get(d, 0), w)
    return out


def _on_file(attr: str):
    return lambda user: getattr(user, attr, None) or None


SERIES: dict[str, Series] = {
    "calories": Series("Calories", " cal", _meals("calories"), _on_file("calorie_target"), fills_up=True),
    "protein": Series("Protein", "g", _meals("protein_g"), _on_file("protein_target"), more_is_fine=True, fills_up=True),
    "carbs": Series("Carbs", "g", _meals("carbs_g"), fills_up=True),
    "fat": Series("Fat", "g", _meals("fat_g"), fills_up=True),
    "weight": Series("Body weight", " lb", _weight, from_zero=False, joins_gaps=True, decimals=1),
    "sleep": Series("Sleep", "h", _wearable("sleep_minutes", 1 / 60), decimals=1),
    "steps": Series("Steps", "", _wearable("steps"), fills_up=True),
    "resting_hr": Series("Resting heart rate", " bpm", _wearable("resting_hr"), from_zero=False, joins_gaps=True),
    "lift": Series("Heaviest set", " lb", _lift, from_zero=False, joins_gaps=True),
}


# ── the chart as data ────────────────────────────────────────────────────────

def _days(user, n: int, now: datetime | None) -> list[Day]:
    """The last n of THEIR days, oldest first, today included."""
    from timefmt import local_day_bounds, resolve_tz
    tz = resolve_tz(user)
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    out, at = [], now
    for _ in range(n):
        start, end = local_day_bounds(user, now=at)
        out.append(Day(start.replace(tzinfo=timezone.utc).astimezone(tz).date(), start, end))
        at = start - timedelta(hours=12)
    return out[::-1]


def _targets_shared(user) -> bool:
    try:
        import day_one
        return not day_one.is_open(user)
    except Exception:  # noqa: BLE001
        return False


def build(user_id: int, show: list, days=None, view: str | None = None, exercise: str | None = None,
          now: datetime | None = None) -> dict:
    """{"view", "days": [date], "today": date, "title", "series": [{"key", "title", "unit", "target", "values": [n|None], …}]}.
    Starts at the first day that has a number, so a new person's chart is not mostly empty."""
    from models import get_session, User
    keys = list(dict.fromkeys(str(k or "").strip().lower() for k in (show if isinstance(show, (list, tuple)) else [show])))
    unknown = [k for k in keys if k not in SERIES]
    if not keys or unknown:
        raise ChartUnavailable(f"`show` takes {', '.join(SERIES)}")
    if len(keys) > MAX_SERIES:
        raise ChartUnavailable(f"one chart shows {MAX_SERIES} things at most; pick the ones that matter")
    try:
        n = max(MIN_DAYS, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    except (TypeError, ValueError):
        n = DEFAULT_DAYS
    session = get_session()
    try:
        user = session.get(User, user_id)
        window = _days(user, n, now)
        got = {k: SERIES[k].values(session, user, window, exercise) for k in keys}
        targets = {k: SERIES[k].target(user) if _targets_shared(user) else None for k in keys}
    finally:
        session.close()
    for k in keys:
        if len(got[k]) < MIN_POINTS:
            what = f"{exercise} sets" if k == "lift" else SERIES[k].title.lower()
            raise ChartUnavailable(f"{len(got[k]) or 'no'} day{'s' if len(got[k]) != 1 else ''} with {what} in the last {n}, "
                                   "not enough to draw")
    first = min(min(v) for v in got.values())
    dates = [d.day for d in window if d.day >= first]
    if view not in ("bars", "line"):
        view = "bars" if len(dates) <= BARS_MAX_DAYS and any(targets.values()) else "line"
    if view == "bars" and (len(dates) > BARS_MAX_DAYS or not all(SERIES[k].from_zero for k in keys)):
        view = "line"                           # too many rows, or a level whose bars would all look the same
    series = []
    for k in keys:
        s = SERIES[k]
        title = f"{exercise.strip().capitalize()}, heaviest set" if k == "lift" else s.title
        series.append({"key": k, "title": title, "unit": s.unit, "target": targets[k], "decimals": s.decimals,
                       "values": [got[k].get(d) for d in dates], "more_is_fine": s.more_is_fine, "from_zero": s.from_zero,
                       "joins_gaps": s.joins_gaps, "fills_up": s.fills_up})
    names = " and ".join(x["title"] if i == 0 else x["title"].lower() for i, x in enumerate(series))
    return {"view": view, "days": dates, "today": window[-1].day, "series": series, "title": names}


def number(v: float, s: dict, unit: bool = True) -> str:
    return f"{v:,.{s['decimals']}f}" + (s["unit"] if unit else "")


def standing(v: float | None, s: dict) -> str | None:
    """'on' / 'under' / 'over' against the target; None with no number or no target."""
    if v is None or not s["target"]:
        return None
    gap = v / s["target"] - 1
    if gap < -ON_TARGET:
        return "under"
    return "over" if gap > ON_TARGET and not s["more_is_fine"] else "on"


def _in_short(chart: dict) -> str:
    """A long chart by its landmarks: first, last, high, low and the average. Its days stay on the picture."""
    on = lambda d, v, s: f"{number(v, s)} on {d.month}/{d.day}"                        # noqa: E731
    parts = []
    for s in chart["series"]:
        have = [(d, v) for d, v in zip(chart["days"], s["values"]) if v is not None]
        high, low = max(have, key=lambda q: q[1]), min(have, key=lambda q: q[1])
        done = [v for d, v in have if not (s["fills_up"] and d == chart["today"])] or [v for _d, v in have]
        parts.append(f"{s['title']}" + (f" (target {number(s['target'], s)})" if s["target"] else "") + f", {len(have)} days: "
                     f"first {on(*have[0], s)}, latest {on(*have[-1], s)}, high {on(*high, s)}, low {on(*low, s)}, "
                     f"average {number(sum(done) / len(done), s)}")
    return ". ".join(parts)


def describe(chart: dict) -> str:
    """What the picture shows, for the coach: every number on it, and the ones that are missing."""
    parts = []
    for s in chart["series"]:
        have = [(d, v) for d, v in zip(chart["days"], s["values"]) if v is not None]
        line = f"{s['title']}" + (f" (target {number(s['target'], s)})" if s["target"] else "") + ": "
        line += ", ".join(f"{d.strftime('%a')} {d.month}/{d.day} {number(v, s, unit=False)}" + (" so far" if d == chart["today"] and s["fills_up"] else "")
                          for d, v in have)
        gaps = len(s["values"]) - len(have)
        if gaps and s["from_zero"]:
            line += f"; {gaps} day{'s' if gaps != 1 else ''} with nothing logged, shown empty"
        parts.append(line)
    return ". ".join(parts)


# ── the picture ──────────────────────────────────────────────────────────────

W, SS = 1200, 2
PAD = 56


def _pen(height: int):
    from PIL import Image, ImageDraw
    import stat_card_image
    look = stat_card_image._pal()                   # the colours of this picture: dark, or the phone's light
    im = Image.new("RGB", (W * SS, height * SS), look.BG)
    d = ImageDraw.Draw(im)

    def font(weight, px):
        from PIL import ImageFont
        import os
        return ImageFont.truetype(os.path.join(stat_card_image._FONT_DIR, f"Inter-{weight}.ttf"), px * SS)

    def text(x, y, s, weight, px, fill, anchor="lm"):
        d.text((x * SS, y * SS), s, font=font(weight, px), fill=fill, anchor=anchor)

    def width(s, weight, px):
        return font(weight, px).getlength(s) / SS

    def fit(s, weight, px, room):
        while px > 20 and width(s, weight, px) > room:
            px -= 2
        return px
    return im, d, look, text, width, fit


def _dash(d, x0, y0, x1, y1, on=10, off=8):
    """A dashed target line, straight across or straight down."""
    pos, end, vertical = (y0, y1, True) if x0 == x1 else (x0, x1, False)
    while pos < end:
        to = min(pos + on, end)
        d.line([(x0 * SS, pos * SS), (x0 * SS, to * SS)] if vertical else [(pos * SS, y0 * SS), (to * SS, y0 * SS)],
               fill=(200, 200, 206), width=3 * SS)
        pos += on + off


def _date_text(d: date) -> str:
    return f"{d.strftime('%a')} {d.month}/{d.day}"


def _finish(im) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    im.resize((im.width // SS, im.height // SS), Image.LANCZOS).save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _legend(chart, text, width, d, look, y):
    """What the colours mean, only when there is a target to be on."""
    if not any(s["target"] for s in chart["series"]):
        return
    x = PAD
    for color, label in ((look.TONE["green"], "on target (within 10%)"), (look.TONE["blue"], "not on it")):
        d.rounded_rectangle((x * SS, (y - 11) * SS, (x + 22) * SS, (y + 11) * SS), radius=5 * SS, fill=color)
        text(x + 34, y, label, "Regular", 28, look.MUTED)
        x += 34 + width(label, "Regular", 28) + 44


def _bars(chart: dict) -> bytes:
    n, cols = len(chart["days"]), len(chart["series"])
    has_target = any(s["target"] for s in chart["series"])
    # Room above the rows only for what is there: the colour key with a target, the column names with two of them.
    top, row = 300 if has_target else 236 if cols > 1 else 176, 86
    height = top + n * row + 40
    im, d, look, text, width, fit = _pen(height)
    text(PAD, 80, chart["title"], "Bold", fit(chart["title"], "Bold", 48, W - 2 * PAD), look.FG)
    _legend(chart, text, width, d, look, 148)
    left, col_w = 250, (W - PAD - 250) / cols
    bar_w = col_w - (210 if cols > 1 else 260)
    for c, s in enumerate(chart["series"]):
        cx = left + c * col_w
        if cols > 1 or s["target"]:                     # alone, its name is already the chart's title
            text(cx, top - 85, s["title"], "SemiBold", 34, look.FG)
        if s["target"]:
            text(cx + width(s["title"], "SemiBold", 34) + 14, top - 83, f"target {number(s['target'], s)}", "Regular", 28, look.MUTED)
        most = max([v for v in s["values"] if v is not None] + [(s["target"] or 0) * 1.1])
        for i, (day, v) in enumerate(zip(chart["days"], s["values"])):
            y = top + i * row
            if c == 0:
                if i:
                    d.line((PAD * SS, (y - row / 2) * SS, (W - PAD) * SS, (y - row / 2) * SS), fill=look.CELL, width=SS)
                text(PAD, y, "Today" if day == chart["today"] else _date_text(day), "Regular", 30, look.FG)
            if v is None:
                text(cx, y, "not logged", "Regular", 28, look.MUTED)
                continue
            where = standing(v, s)
            color = look.TONE["green"] if where == "on" else look.TONE["blue"]
            w = max(8.0, bar_w * v / most) if v else 0
            if w:
                d.rounded_rectangle((cx * SS, (y - 12) * SS, (cx + w) * SS, (y + 12) * SS), radius=5 * SS, fill=color)
                d.rectangle((cx * SS, (y - 12) * SS, (cx + min(w, 6)) * SS, (y + 12) * SS), fill=color)
            text(cx + bar_w + 16, y, number(v, s), "SemiBold", 28, look.FG)
        if s["target"]:
            x = cx + bar_w * s["target"] / most
            _dash(d, x, top - row / 2 + 6, x, top + (n - 0.5) * row - 6)
    return _finish(im)


def _nice_ticks(lo: float, hi: float, want: int = 5) -> list[float]:
    span = max(hi - lo, 1e-9)
    raw = span / (want - 1)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    t, out = math.floor(lo / step) * step, []
    while True:
        out.append(round(t, 6))
        if t >= hi - 1e-9:
            return out
        t += step


def _notes(chart: dict) -> str:
    """The small print under a line chart: only what this one needs explained."""
    out = []
    if any(s["target"] for s in chart["series"]):
        out.append("Green dots are on target (within 10%).")
    if any(s["fills_up"] and s["values"][-1] is not None for s in chart["series"]) and chart["days"][-1] == chart["today"]:
        out.append("The open dot is today so far.")
    return " ".join(out)


def _line(chart: dict) -> bytes:
    days, n = chart["days"], len(chart["days"])
    panel, gap = 360, 220
    notes = _notes(chart)
    head = 250 if len(chart["series"]) > 1 or chart["series"][0]["target"] else 180
    height = head + len(chart["series"]) * panel + (len(chart["series"]) - 1) * gap + 90 + (62 if notes else 0)
    im, d, look, text, width, fit = _pen(height)
    text(PAD, 80, chart["title"], "Bold", fit(chart["title"], "Bold", 48, W - 2 * PAD), look.FG)
    left, right = 170, W - 60
    X = lambda i: left + 30 + (right - left - 60) * i / max(n - 1, 1)                   # noqa: E731
    for p, s in enumerate(chart["series"]):
        top = head + p * (panel + gap)
        bot = top + panel
        have = [(i, v) for i, v in enumerate(s["values"]) if v is not None]
        nums = [v for _i, v in have] + ([s["target"]] if s["target"] else [])
        ticks = _nice_ticks(0 if s["from_zero"] else min(nums), max(nums) * (1.0 if not s["from_zero"] else 1.05))
        if len(ticks) < 2 or ticks[0] == ticks[-1]:
            ticks = [ticks[0] - 1, ticks[0], ticks[0] + 1]
        Y = lambda v: bot - (bot - top) * (v - ticks[0]) / (ticks[-1] - ticks[0])      # noqa: B023,E731
        after = PAD
        if len(chart["series"]) > 1:                    # alone, its name is already the chart's title
            text(PAD, top - 62, s["title"], "SemiBold", 34, look.FG)
            after += width(s["title"], "SemiBold", 34) + 14
        if s["target"]:
            text(after, top - 60, f"dashed line is the target, {number(s['target'], s)}",
                 "Regular", 28, look.MUTED)
        for v in ticks:
            d.line((left * SS, Y(v) * SS, right * SS, Y(v) * SS), fill=look.CELL, width=SS)
            text(left - 16, Y(v), f"{v:,g}" if v % 1 else f"{v:,.0f}", "Regular", 26, look.MUTED, "rm")
        for (i, v), (j, u) in zip(have, have[1:]):
            if j == i + 1 or s["joins_gaps"]:
                d.line([(X(i) * SS, Y(v) * SS), (X(j) * SS, Y(u) * SS)], fill=look.TONE["blue"], width=5 * SS)
        if s["target"]:
            _dash(d, left, Y(s["target"]), right, Y(s["target"]), 12, 8)
        r = 9 if n <= 31 else 6
        for i, v in have:
            x, y = X(i) * SS, Y(v) * SS
            d.ellipse((x - (r + 4) * SS, y - (r + 4) * SS, x + (r + 4) * SS, y + (r + 4) * SS), fill=look.BG)
            tone = look.TONE["green"] if standing(v, s) == "on" else look.TONE["blue"]
            so_far = s["fills_up"] and days[i] == chart["today"]
            d.ellipse((x - r * SS, y - r * SS, x + r * SS, y + r * SS), fill=look.BG if so_far else tone, outline=tone, width=4 * SS)
        # Words on the few points people look for: the latest, the highest, the lowest. Never two on top of each other.
        placed: list[tuple[float, float]] = []
        for i, v in dict.fromkeys([have[-1], max(have, key=lambda q: q[1]), min(have, key=lambda q: q[1])]):
            label = number(v, s)
            half = width(label, "SemiBold", 28) / 2
            x = min(max(X(i), left + half), right - half)
            near = [u for j, u in have if abs(j - i) == 1]
            up = not near or v >= sum(near) / len(near)
            y = Y(v) + (-36 if up else 36)
            if y > bot - 14:
                y = Y(v) - 36
            if s["target"] and abs(y - Y(s["target"])) < 20:
                y = Y(s["target"]) + (-26 if y < Y(v) else 26)
            if all(abs(x - a) > half + b + 8 for a, b in placed):
                text(x, y, label, "SemiBold", 28, look.FG, "mm")
                placed.append((x, half))
        every = 1 if n <= 12 else math.ceil(n / 7)
        for i in range(n - 1, -1, -every):
            if n <= 12:
                text(X(i), bot + 30, days[i].strftime("%a"), "Regular", 25, look.MUTED, "mm")
            text(X(i), bot + (60 if n <= 12 else 32), f"{days[i].month}/{days[i].day}", "Regular", 25, look.MUTED, "mm")
    if notes:
        text(PAD, height - 42, notes, "Regular", 26, look.MUTED)
    return _finish(im)


def render(chart: dict, theme: str | None = None) -> bytes:
    from stat_card_image import palette
    with palette(theme):
        return _bars(chart) if chart["view"] == "bars" else _line(chart)


# ── out the door ─────────────────────────────────────────────────────────────

def marker(chart: dict) -> str:
    """The thread's record of it: what went out, in words, so a later "what about Tuesday" has something to stand on."""
    from outbound_images import SENT_MARKER_PREFIX
    words = describe(chart) if len(chart["days"]) <= BARS_MAX_DAYS else _in_short(chart)
    return f"{SENT_MARKER_PREFIX}{chart['view']} chart. {words}]"


def sent_lately(user_id: int, chart: dict) -> bool:
    from models import get_session, Message
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=REPEAT_MIN)
    session = get_session()
    try:
        return session.query(Message.id).filter(Message.user_id == user_id, Message.message_type == MESSAGE_TYPE,
                                                Message.created_at >= since, Message.body == marker(chart)).first() is not None
    finally:
        session.close()


def send(user_id: int, spec: dict) -> bool:
    """Draw it and send it as its own bubble. The reply already said a chart is coming, so if the picture cannot go
    the numbers go as text."""
    import sms
    from models import get_session, User
    chart = build(user_id, **spec)
    session = get_session()
    try:
        phone = session.get(User, user_id).phone
    finally:
        session.close()
    try:
        from card_theme import theme_for
        sid = sms._send_imessage_attachment(phone, render(chart, theme_for(user_id)), "chart.png", "image/png")
    except Exception as e:  # noqa: BLE001
        if "dispatch may have completed" not in str(e).lower():
            logger.warning("CHART_SEND_FAILED user=%s err=%s — numbers as text", user_id, e)
            sms.send_sms(phone, "The picture didn't go through, so here it is in words. "
                         + (describe(chart) if len(chart["days"]) <= BARS_MAX_DAYS else _in_short(chart)),
                         user_id=user_id, message_type="freeform")
            return False
        sid = None                              # it usually landed: a second copy is worse
    sms._log_message(user_id, marker(chart), MESSAGE_TYPE, channel="imessage", provider_sid=sid, delivery_status="sent")
    logger.info("CHART_SENT user=%s view=%s show=%s days=%s", user_id, chart["view"], spec.get("show"), len(chart["days"]))
    return True


# ── the coach's tool ─────────────────────────────────────────────────────────

SEND_CHART_TOOL = {
    "name": "send_chart",
    "description": (
        "Draw a chart from their log and put it in the thread as a picture, right after your reply. Use it when what "
        "they want is to see days side by side or a change over time: they ask for a chart, a graph or their numbers "
        "over some days, or a trend is the point and a list of numbers would bury it. For today alone, send_stat_card. "
        "You choose what to show and over how long; the numbers come from their log, you never supply them. The result "
        "lists every number on the picture, so talk about those and nothing else: one or two short lines with what it "
        "says about them (what leans which way, what changed), never the list again. An error means no chart goes out: "
        "say what there is in words and don't mention a chart."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "show": {"type": "array", "items": {"type": "string", "enum": list(SERIES)},
                     "description": "one or two things, each in its own panel. 'lift' = their heaviest set of `exercise` per day"},
            "days": {"type": "integer", "description": f"how many days back, today included ({MIN_DAYS} to {MAX_DAYS}; default "
                                                       f"{DEFAULT_DAYS}). It starts at their first day with a number"},
            "view": {"type": "string", "enum": ["bars", "line"],
                     "description": "'bars': one row a day, best for days against a target (up to two weeks). 'line': best for "
                                    "a change over time. Leave out and the better one is picked; if they said which they "
                                    "like, use that"},
            "exercise": {"type": "string", "description": "for 'lift': which one, e.g. 'bench press'"},
        },
        "required": ["show"],
    },
}


def tools() -> list[dict]:
    """The same for everyone, so the cached tool list stays one copy; the handler turns down whoever is on SMS."""
    return [SEND_CHART_TOOL] if config.CHARTS_ENABLED else []


def handle_send_chart(user_id: int, tool_input: dict, *, message_id=None) -> str:
    """Check it now, so nobody is promised a chart that cannot be drawn, and queue it behind the reply."""
    from agent_tools import _TURN_STATE
    from models import get_session, User
    from sms import _resolve_channel
    if not config.CHARTS_ENABLED:
        return "error: charts are not on"
    if _resolve_channel(user_id) != "imessage":
        return "error: they're on SMS, where a chart can't be sent; say it in a few short lines"
    ti = tool_input or {}
    spec = {"show": ti.get("show"), "days": ti.get("days"), "view": ti.get("view"), "exercise": ti.get("exercise")}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None or (user.onboarding_step or 0) < 3:
            return "error: no charts during setup"
    finally:
        session.close()
    try:
        chart = build(user_id, **spec)
        render(chart)
    except ChartUnavailable as e:
        return f"error: no chart: {e}"
    if sent_lately(user_id, chart):
        return "error: that same chart is in the thread from a few minutes ago; point at it"
    queued = _TURN_STATE.setdefault(user_id, {"reacted": False, "reply_to": None}).setdefault("after_reply", [])
    if any(t == MESSAGE_TYPE for _b, t in queued):
        return "error: a chart is already going out with this reply; one is enough"
    queued.append((spec, MESSAGE_TYPE))
    return f"ok: a {chart['view']} chart goes out right after your reply. It shows {describe(chart)}."
