"""
Stat cards — small fixed-height bubbles the coach drops into the thread:

  rsf     "rsf right now"  18% full · basically empty. go. · fullness bar
  macros  "today"          calories + protein bars against targets, "low" badge; carbs + fat as numbers
  week    "this week"      5-day grid: their calendar (exams, due, classes, events) + training days (week_view.py)

Unlike the workout card (static captions, tap → overlay), these are SHORT and never
scroll, the shape a LIVE bubble handles well: the page renders inline in the thread.
The page is server-rendered here (no JS to draw it, no API round trip) from the same readers the
coach already uses: occupancy.now() for the meter, the active meals of the local
nutrition day for totals, and week_view.days() for the week (calendar rows and training days,
the split cycle from workouts.start.infer_template). Every render recomputes, so an in-place
update is just the same URL with a new `v`.

No login: a signed, expiring token in the URL names (kind, user). Nothing here invents
a number. A dead meter refuses to send and a missing target shows no bar.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from flask import Blueprint, make_response, render_template_string, request

import config

logger = logging.getLogger("cued.stat_cards")

stat_bp = Blueprint("stat_cards", __name__)

KINDS = ("rsf", "macros", "week", "progress")
TOKEN_TTL_S = 7 * 24 * 3600   # a bubble scrolled back to a few days later still renders
_TOKEN_BYTES = 18
WEEK_DAYS = 5
MAX_CHIPS = 4


class StatCardUnavailable(RuntimeError):
    """No honest data for this card right now (meter stale, RSF closed). Don't send."""


# ─── token ───────────────────────────────────────────────────────────────────

def _secret() -> bytes:
    return (config.CARD_TOKEN_SECRET or config.PROFILE_TOKEN_SECRET or config.FLASK_SECRET_KEY).encode("utf-8")


def _mac(kind: str, user_id: int, exp: int) -> str:
    digest = hmac.new(_secret(), f"stat:{kind}:{user_id}:{exp}".encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:_TOKEN_BYTES]).decode("ascii").rstrip("=")


def stat_token(kind: str, user_id: int, *, exp: int | None = None, ttl_s: int = TOKEN_TTL_S) -> str:
    exp = int(exp if exp is not None else time.time() + ttl_s)
    return f"{int(user_id)}.{exp}.{_mac(kind, int(user_id), exp)}"


def verify_stat_token(kind: str, token: str | None, *, now: float | None = None) -> int | None:
    """user_id, or None (expired, tampered, wrong kind, malformed)."""
    if kind not in KINDS or not token or token.count(".") != 2:
        return None
    u, e, mac = token.split(".")
    if not (u.isdigit() and e.isdigit()) or len(u) > 12 or len(e) > 12:
        return None
    if int(e) < (now if now is not None else time.time()):
        return None
    if not hmac.compare_digest(mac, _mac(kind, int(u), int(e))):
        return None
    return int(u)


def stat_url(kind: str, user_id: int, *, version: int | None = None) -> str:
    url = f"{config.STAT_CARD_BASE_URL.rstrip('/')}/card/stat/{kind}?t={stat_token(kind, user_id)}"
    return f"{url}&v={version}" if version else url


# ─── state: rsf ──────────────────────────────────────────────────────────────

# The bubble's one line under the number, by occupancy label (occupancy.label_for).
RSF_SUBLINE = {
    "dead": "basically empty. go.",
    "light": "plenty of room.",
    "busy": "filling up.",
    "packed": "packed right now.",
}
RSF_TONE = {"dead": "blue", "light": "blue", "busy": "amber", "packed": "amber", "line": "red"}


def rsf_state(*, now_utc: datetime | None = None) -> dict:
    """The meter as a card. RSF closed or no reading in the last 20 min → a state with
    available=False (the page says so; send_stat_card refuses)."""
    import occupancy
    from integrations.rsf import is_open
    now_utc = now_utc or datetime.now(timezone.utc)
    base = {"kind": "rsf", "label": "rsf right now", "bars": [], "week": []}
    if not is_open(now_utc):
        return {**base, "available": False, "headline": "closed", "subline": "rsf is closed right now.",
                "caption": "rsf · closed", "subcaption": "closed right now"}
    reading = occupancy.now(now_utc.replace(tzinfo=None))
    if not reading:
        return {**base, "available": False, "headline": "no reading", "subline": "the meter's quiet right now.",
                "caption": "rsf · no reading", "subcaption": "the meter's quiet right now"}
    pct, label = reading["pct"], reading["label"]
    if reading["line_on"]:
        wait = reading.get("est_wait_min")
        sub = f"line's on · ~{wait} min." if wait else "line's on."
        tone = "red"
    else:
        sub, tone = RSF_SUBLINE.get(label, ""), RSF_TONE.get(label, "blue")
    return {**base, "available": True, "headline": f"{pct}% full", "subline": sub,
            "bars": [{"label": "", "frac": min(max(pct, 0), 100) / 100, "tone": tone, "badge": None, "value": ""}],
            "foot": f"as of {occupancy.as_of_local(reading)}",
            "caption": f"rsf · {pct}% full", "subcaption": sub}


# ─── state: macros ───────────────────────────────────────────────────────────

# Protein reads "low" when it trails calories by this much of target: 30% of calories
# eaten but 10% of protein is the boba-for-lunch day the badge is for.
PROTEIN_LAG = 0.15


def _today_totals(session, user) -> tuple[int, int, int | None, int | None]:
    """(calories, protein_g, carbs_g, fat_g) of today's ACTIVE meals in the user's local
    nutrition day: the same window and rows recompute_daily_totals sums, read without
    writing. Carbs / fat are None when no meal today carries that number (a row logged
    before they were stored): the card shows nothing rather than a 0 nobody measured."""
    from models import active, Meal
    from timefmt import local_day_bounds
    start, end = local_day_bounds(user)
    meals = active(session, Meal, user_id=user.id).filter(Meal.eaten_at >= start, Meal.eaten_at < end).all()

    def _known(attr):
        vals = [getattr(m, attr) for m in meals if getattr(m, attr) is not None]
        return int(sum(vals)) if vals else None
    return (int(sum(m.calories or 0 for m in meals)), int(sum(m.protein_g or 0 for m in meals)),
            _known("carbs_g"), _known("fat_g"))


def _frac(n: int, target: int | None) -> float | None:
    return (n / target) if target else None


def macros_state(user_id: int) -> dict:
    from models import get_session, User
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            raise StatCardUnavailable("no such user")
        cal, pro, carbs, fat = _today_totals(session, user)
        cal_t, pro_t = user.calorie_target, user.protein_target
    finally:
        session.close()
    cf, pf = _frac(cal, cal_t), _frac(pro, pro_t)

    cal_badge = ("over", "red") if cf is not None and cf > 1.1 else None
    if pf is not None and pf >= 1:
        pro_badge = ("hit", "green")
    elif pf is not None and cf is not None and cf - pf >= PROTEIN_LAG:
        pro_badge = ("low", "amber")
    else:
        pro_badge = None
    bars = [
        {"label": "calories", "frac": None if cf is None else min(cf, 1.0),
         "tone": "red" if cal_badge else "blue", "badge": cal_badge[0] if cal_badge else None,
         "badge_tone": cal_badge[1] if cal_badge else None,
         "value": f"{cal:,} / {cal_t:,}" if cal_t else f"{cal:,}",
         "big": f"{cal:,}", "of": f"/ {cal_t:,} cal" if cal_t else "cal"},
        {"label": "protein", "frac": None if pf is None else min(pf, 1.0),
         "tone": pro_badge[1] if pro_badge else "blue", "badge": pro_badge[0] if pro_badge else None,
         "badge_tone": pro_badge[1] if pro_badge else None,
         "value": f"{pro} / {pro_t}g" if pro_t else f"{pro}g",
         "big": f"{pro}g", "of": f"/ {pro_t}g" if pro_t else ""},
    ]
    sub = f"{cal:,} cal · {pro}g protein"
    if pro_badge and pro_badge[0] == "low":
        sub += " · protein's low"
    # Carbs and fat ride along as plain numbers (founder 2026-12-04: "fats fs"). No bar and
    # no badge: neither has a target, and calories + protein stay the two things the card is
    # about. Left off entirely when today's meals don't carry the number.
    extras = [{"label": name, "value": f"{grams}g"} for name, grams in (("carbs", carbs), ("fat", fat)) if grams is not None]
    return {"kind": "macros", "label": "today", "available": True, "headline": None, "subline": None,
            "bars": bars, "extras": extras, "week": [], "caption": "today", "subcaption": sub,
            "no_targets": not (cal_t or pro_t)}


# ─── state: week ─────────────────────────────────────────────────────────────

_COURSE_TAG_RE = re.compile(r"\[([A-Za-z]{1,10}\s?\d{1,3}[A-Za-z]{0,2})\]")
_COURSE_RE = re.compile(r"\b([A-Za-z]{2,8})\s?(\d{1,3}[A-Za-z]{0,2})\b")
_GENERIC = {"due", "the", "a", "an", "homework", "hw", "assignment", "midterm", "exam", "final", "finals",
            "quiz", "test", "problem", "set", "pset", "project", "paper", "essay", "lab", "reading",
            "submission", "deadline", "turn", "in", "for", "my", "of"}


def chip_label(title: str) -> str:
    """A deadline title → the one word that fits a grid cell. Course tag first
    ('Homework 4: RISC-V [CS61C]' → 'cs61c'), then a course code in the text
    ('CS 70 midterm' → 'cs70'), then the first non-generic word ('Ochem midterm' →
    'ochem'), else the first word ('Midterm 2' → 'midterm')."""
    from schedule import display_title
    t = display_title(title or "")
    m = _COURSE_TAG_RE.search(t) or next((c for c in _COURSE_RE.finditer(_COURSE_TAG_RE.sub("", t))
                                         if c.group(1).lower() not in _GENERIC), None)
    if m:
        return re.sub(r"\s+", "", m.group(0).strip("[]")).lower()
    words = re.findall(r"[A-Za-z][A-Za-z'\-]*", t)
    for w in words:
        if w.lower() not in _GENERIC:
            return w.lower()
    return words[0].lower() if words else "due"


def _week_start(today_local):
    """Five days from today; on a weekend, the coming Mon–Fri (Sunday night's 'this week')."""
    wd = today_local.weekday()
    return today_local + timedelta(days=7 - wd) if wd >= 5 else today_local


def _training_weekdays(user) -> set[int]:
    from week_view import training_weekdays
    return training_weekdays(user)


# A day's chips, most important first: the order decides what goes into "+N" when a day has more than fits.
# Lifts and training are drawn at the foot of the day whatever their place here.
CHIP_ORDER = ("exam", "lift", "training", "due", "class", "event")
CHIP_TONE = {"exam": "exam", "due": "due", "class": "class", "event": "event", "lift": "lift", "training": "lift"}
# Several of one kind on a day fold into one chip: "3 class". Short words, so the chip fits a fifth of the card.
CHIP_MANY = {"exam": "exams", "due": "due", "class": "class", "event": "events", "lift": "sessions",
             "training": "sessions"}


def _clock(hhmm: str | None) -> str:
    """'19:00' → '7pm', '09:30' → '9:30am'; '' for None."""
    if not hhmm:
        return ""
    h, m = (int(x) for x in hhmm.split(":"))
    return f"{h % 12 or 12}{f':{m:02d}' if m else ''}{'am' if h < 12 else 'pm'}"


def _said(item: dict, *, lifts: bool) -> str:
    """One item as the coach reads it in the send result: what it is, its full name, its time."""
    k, label, t = item["kind"], item["label"], _clock(item.get("time"))
    if k in ("lift", "training"):
        note = {"projected": "one of their training days, no card yet" if not lifts or k == "training"
                else "next day in their split by their training days, no card yet",
                "planned": "a card you planned", "active": "a card under way", "done": "done today"}.get(item["status"], "")
        return f"{label}" + (f" at {t}" if t else "") + (f" ({note})" if note else "")
    return f"{k} '{label}'" + (f" {t}" if t else " all day")


def _chips_for(items: list[dict], *, lifts: bool) -> tuple[list[dict], list[dict], int, list[str]]:
    """A day's items → (chips drawn, what each drawn chip holds, how many items went into '+N', those items).
    Past calendar rows and rest days are not drawn. Like items fold into one chip."""
    groups: dict[tuple, list[dict]] = {}
    for it in items:
        if it["kind"] == "rest" or it["status"] == "past":
            continue
        groups.setdefault((it["kind"], it["status"] == "done"), []).append(it)
    order = sorted(groups, key=lambda g: (CHIP_ORDER.index(g[0]), not g[1]))
    chips = []
    for kind, done in order:
        its = groups[(kind, done)]
        if len(its) == 1:
            one = its[0]
            text = chip_label(one["label"]) if kind in ("exam", "due", "class", "event") else one["label"].lower()
        else:
            text = f"{len(its)} {CHIP_MANY[kind]}"
        chips.append(({"text": text, "tone": "done" if done else CHIP_TONE[kind]}, its))
    shown = chips if len(chips) <= MAX_CHIPS else chips[:MAX_CHIPS - 1]
    hidden = [it for _c, its in chips[len(shown):] for it in its]
    drawn = [{"chip": c["text"], "kind": its[0]["kind"], "what": [_said(it, lifts=lifts) for it in its]}
             for c, its in shown]
    return [c for c, _its in shown], drawn, len(hidden), [_said(it, lifts=lifts) for it in hidden]


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def week_state(user_id: int, *, now_utc: datetime | None = None) -> dict:
    """The week card: their next five days (the coming Mon–Fri on a weekend) from week_view.days, everything on their
    calendar and their training, as chips. The drawing (stat_card_image._draw_week and the page's grid) reads only
    `week[].items` ({text, tone}) and `more`; `drawn` / `hidden` say what each chip holds, for the coach."""
    import week_view
    from models import get_session, User
    from timefmt import resolve_tz

    now_utc = now_utc or datetime.now(timezone.utc)
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            raise StatCardUnavailable("no such user")
        tz = resolve_tz(user)
        today = now_utc.astimezone(tz).date()
        start = _week_start(today)
        days = week_view.days(user, start, WEEK_DAYS, now=now_utc, session=session)
        lifts = week_view.lifting(user)
        weekdays = week_view.training_weekdays(user)
    finally:
        session.close()

    week = []
    counts = {k: 0 for k in CHIP_ORDER}
    for day in days:
        items, drawn, more, hidden = _chips_for(day["items"], lifts=lifts)
        d = day["date"]
        week.append({"dow": d.strftime("%a").lower(), "date": d.isoformat(), "today": day["today"],
                     "items": items, "more": more, "drawn": drawn, "hidden": hidden})
        for it in day["items"]:
            if it["kind"] in counts and it["status"] not in ("past", "done"):
                counts[it["kind"]] += 1
    label = "this week" if start.weekday() == 0 else "next 5 days"
    # An all-empty grid says why instead of looking broken. Someone whose training is not a lifting program is never
    # asked for lift days.
    empty_note = empty_short = None
    if not any(d["items"] for d in week):
        if lifts and not weekdays:
            empty_note = "nothing on the calendar. tell me your lift days and they'll show here."
            empty_short = "nothing yet · tell me your lift days"
        else:
            empty_note = "nothing on the calendar."
    n_train = counts["lift"] + counts["training"]
    bits = [_plural(counts["exam"], "exam", "exams") if counts["exam"] else None,
            f"{counts['due']} due" if counts["due"] else None,
            _plural(counts["class"], "class", "classes") if counts["class"] else None,
            _plural(counts["event"], "event", "events") if counts["event"] else None,
            _plural(n_train, "lift day" if lifts else "training day", "lift days" if lifts else "training days")
            if n_train else None]
    sub = " · ".join(b for b in bits if b) or "nothing on these days"
    return {"kind": "week", "label": label, "available": True, "headline": None, "subline": None,
            "bars": [], "week": week, "caption": label, "empty_note": empty_note, "empty_short": empty_short,
            "subcaption": sub}


def week_says(state: dict) -> str:
    """What the week card shows, day by day and chip by chip, for the send result: so the coach's text never
    says something the picture does not."""
    lines = []
    for d in state.get("week") or []:
        dt = datetime.fromisoformat(d["date"])
        head = f"{d['dow']} {dt.month}/{dt.day}" + (" (today)" if d.get("today") else "")
        parts = [f"\"{c['chip']}\" = " + "; ".join(c["what"]) for c in d.get("drawn") or []]
        if d.get("more"):
            parts.append(f"\"+{d['more']}\" = " + "; ".join(d.get("hidden") or []))
        lines.append(f"{head}: " + (" | ".join(parts) if parts else "nothing"))
    out = "\n".join(lines)
    if state.get("empty_note"):
        out += f"\nThe empty card says: '{state['empty_note']}'"
    return out


def build_state(kind: str, user_id: int, *, now_utc: datetime | None = None) -> dict:
    if kind == "rsf":
        return rsf_state(now_utc=now_utc)
    if kind == "macros":
        return macros_state(user_id)
    if kind == "week":
        return week_state(user_id, now_utc=now_utc)
    if kind == "progress":
        # The goal's week at a glance (progress_card.py): the nightly recap's card.
        import progress_card
        return progress_card.state_for(user_id, now=now_utc.replace(tzinfo=None) if now_utc else None)
    raise ValueError(f"unknown stat card kind: {kind}")


# ─── page ────────────────────────────────────────────────────────────────────

# The live bubble's frame is set by the Spectrum extension, not the page: on the
# founder's phone (2026-10-05) every card came out ~268×292pt, near square, whatever
# height the page asked for, and a fixed 300px body clipped on the right. So the page
# FILLS the frame: fluid width, full height, content spread top to bottom, overflow
# hidden (never scrolls; the 09-14 live test failed on a page fighting the thread's
# scroll). The launcher icon overlays the top-left ~36px, so it IS the dot before the
# label in the mockups; we leave room for it.

PAGE_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>{{ s.label }}</title>
<meta property="og:title" content="{{ s.label }}">
{% if og_image %}<meta property="og:image" content="{{ og_image }}">
<meta property="og:image:width" content="1200"><meta property="og:image:height" content="{{ og_h or 479 }}">{% endif %}
<style>
  :root { color-scheme: light dark; --fg: #111; --muted: #8a8a8e; --track: #ececef; --cell: #f4f4f6;
          --blue: #2f6bf6; --amber: #f2a93b; --red: #e5484d; --green: #30a46c;
          --amber-bg: #fdf1dc; --amber-fg: #a8650a; --red-bg: #fde4e4; --red-fg: #c2362f;
          --green-bg: #dff3e7; --green-fg: #1f7a4d; --purple-bg: #ece6fb; --purple-fg: #5b3fb0;
          --event-bg: #e6e6ea; }
  @media (prefers-color-scheme: dark) {
    :root { --fg: #f5f5f7; --muted: #98989f; --track: #3a3a3c; --cell: #2c2c2e;
            --amber-bg: #4a3512; --amber-fg: #f5c26b; --red-bg: #4a1e1e; --red-fg: #ff8b85;
            --green-bg: #173826; --green-fg: #6fd39b; --purple-bg: #372850; --purple-fg: #c4aaff;
            --event-bg: #3a3a3c; }
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; width: 100%; height: 100%; overflow: hidden; background: transparent; }
  body { display: flex; flex-direction: column; padding: 12px 16px 16px; color: var(--fg);
         font-family: -apple-system, system-ui, sans-serif; -webkit-font-smoothing: antialiased; }
  .label { flex: none; padding-left: 24px; font-size: 15px; color: var(--muted); line-height: 22px; }
  .main { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  .track { height: 10px; border-radius: 5px; background: var(--track); overflow: hidden; flex: none; }
  .fill { height: 100%; border-radius: 5px; }
  .fill.blue { background: var(--blue); } .fill.amber { background: var(--amber); }
  .fill.red { background: var(--red); } .fill.green { background: var(--green); }
  .muted { color: var(--muted); }
  .badge { font-size: 13px; font-weight: 600; padding: 2px 9px; border-radius: 10px; white-space: nowrap; }
  .badge.amber { background: var(--amber-bg); color: var(--amber-fg); }
  .badge.red { background: var(--red-bg); color: var(--red-fg); }
  .badge.green { background: var(--green-bg); color: var(--green-fg); }

  /* rsf: the number owns the middle, the bar sits on the floor */
  .rsf .main { justify-content: center; }
  .headline { font-size: clamp(40px, 19vw, 72px); font-weight: 700; letter-spacing: -1px; line-height: 1.05; }
  .subline { font-size: 17px; color: var(--muted); line-height: 22px; margin-top: 4px; }
  .rsf .floor { flex: none; }
  .rsf .foot { font-size: 12px; color: var(--muted); margin-top: 8px; }

  /* macros: two rows spread over the height, number big, target small */
  .macros .main { justify-content: space-evenly; }
  .row-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .row-top .name { font-size: 15px; color: var(--muted); }
  .num { font-size: clamp(24px, 11vw, 40px); font-weight: 700; letter-spacing: -0.5px; line-height: 1.1;
         margin: 2px 0 8px; white-space: nowrap; }
  .num small { font-size: 15px; font-weight: 500; color: var(--muted); letter-spacing: 0; }
  .note { font-size: 13px; color: var(--muted); }
  .extras { font-size: 15px; color: var(--muted); }
  .extras b { color: var(--fg); font-weight: 600; }

  /* week: the columns take all the height left */
  body.week { padding-left: 12px; padding-right: 12px; }
  .week .label { padding-left: 28px; }
  .week .main { margin-top: 6px; }
  .grid { flex: 1; min-height: 0; display: grid; grid-template-columns: repeat({{ s.week|length or 5 }}, minmax(0, 1fr));
          grid-template-rows: auto 1fr; gap: 4px; }
  .dow { text-align: center; font-size: 13px; color: var(--muted); }
  .dow.today { color: var(--blue); font-weight: 600; }
  .cell { background: var(--cell); border-radius: 8px; min-height: 0; padding: 4px 2px;
          display: flex; flex-direction: column; gap: 4px; overflow: hidden; }
  .chip { font-size: 11px; font-weight: 600; letter-spacing: -0.2px; text-align: center; border-radius: 6px; padding: 3px 0;
          white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: none; }
  .chip.exam { background: var(--red-bg); color: var(--red-fg); }
  .chip.due { background: var(--amber-bg); color: var(--amber-fg); }
  .chip.lift { background: var(--blue); color: #fff; }
  .chip.done { background: var(--green-bg); color: var(--green-fg); }
  .chip.class { background: var(--purple-bg); color: var(--purple-fg); }
  .chip.event { background: var(--event-bg); color: var(--fg); }
  .chip.more { color: var(--muted); font-weight: 500; }
  .spacer { flex: 1; }
  .empty { font-size: 13px; color: var(--muted); text-align: center; margin-top: 6px; flex: none; }

  /* progress: the target, one cell a day, the counts */
  .progress .main { justify-content: space-evenly; }
  .progress .label { display: flex; justify-content: space-between; }
  .ptarget { font-size: 17px; font-weight: 600; line-height: 1.25; display: -webkit-box; -webkit-line-clamp: 3;
             -webkit-box-orient: vertical; overflow: hidden; }
  .pcells { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 4px; }
  .pcell { height: 40px; border-radius: 8px; display: flex; align-items: center; justify-content: center;
           font-size: 13px; font-weight: 600; color: var(--muted); background: var(--cell); }
  .pcell.session, .pcell.both { background: var(--blue); color: #fff; }
  .pcell.both { box-shadow: inset 0 -4px 0 var(--green-fg); }
  .pcell.food { background: var(--green-bg); color: var(--green-fg); }
  .pcell.future { background: transparent; border: 1.5px solid var(--track); }
  .pcell.today { font-weight: 800; }
  .pstats { font-size: 15px; color: var(--muted); }
  .pstats b { color: var(--fg); font-weight: 600; }
</style></head>
<body class="{{ s.kind }}">
<div class="label">{{ s.label }}</div>
{% if s.kind == 'rsf' %}
  <div class="main">
    {% if s.headline %}<div class="headline">{{ s.headline }}</div>{% endif %}
    {% if s.subline %}<div class="subline">{{ s.subline }}</div>{% endif %}
  </div>
  <div class="floor">
    {% for b in s.bars %}<div class="track"><div class="fill {{ b.tone }}" style="width: {{ (b.frac * 100)|round(1) }}%"></div></div>{% endfor %}
    {% if s.foot %}<div class="foot">{{ s.foot }}</div>{% endif %}
  </div>
{% elif s.kind == 'macros' %}
  <div class="main">
  {% for b in s.bars %}
    <div class="row">
      <div class="row-top"><span class="name">{{ b.label }}</span>{% if b.badge %}<span class="badge {{ b.badge_tone }}">{{ b.badge }}</span>{% endif %}</div>
      <div class="num">{{ b.big }}{% if b.of %} <small>{{ b.of }}</small>{% endif %}</div>
      {% if b.frac is not none %}<div class="track"><div class="fill {{ b.tone }}" style="width: {{ (b.frac * 100)|round(1) }}%"></div></div>{% endif %}
    </div>
  {% endfor %}
  {% if s.extras %}<div class="extras">{% for e in s.extras %}{% if not loop.first %} · {% endif %}<b>{{ e.value }}</b> {{ e.label }}{% endfor %}</div>{% endif %}
  {% if s.no_targets %}<div class="note">no targets set yet</div>{% endif %}
  </div>
{% elif s.kind == 'week' %}
  <div class="main">
    <div class="grid">
      {% for d in s.week %}<div class="dow{{ ' today' if d.today else '' }}">{{ d.dow }}</div>{% endfor %}
      {% for d in s.week %}<div class="cell">
        {% for c in d['items'] %}{% if c.tone in ('lift', 'done') %}<div class="spacer"></div>{% endif %}<div class="chip {{ c.tone }}">{{ c.text }}</div>{% endfor %}
        {% if d.more %}<div class="chip more">+{{ d.more }}</div>{% endif %}
      </div>{% endfor %}
    </div>
    {% if s.empty_note %}<div class="empty">{{ s.empty_note }}</div>{% endif %}
  </div>
{% elif s.kind == 'progress' %}
  <div class="main">
    <div class="ptarget">{{ s.headline }}</div>
    <div class="pcells">{% for c in s.cells %}<div class="pcell {{ c.state }}{{ ' today' if c.today else '' }}">{{ c.dow }}</div>{% endfor %}</div>
    <div class="pstats">{% for x in s.stats %}{% if not loop.first %} · {% endif %}<b>{{ x.value }}</b> {{ x.label }}{% endfor %}{% if s.foot %} · {{ s.foot }}{% endif %}</div>
  </div>
{% endif %}
{% if scheme_url %}<script>
// Their phone's appearance, for the card pictures (card_theme.py). Once per load; nothing waits on it.
try { fetch({{ scheme_url|tojson }}, {method: "POST", headers: {"Content-Type": "application/json"},
  body: JSON.stringify({scheme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"})}); } catch (e) {}
</script>{% endif %}
</body></html>"""

EXPIRED_HTML = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
<style>body{margin:0;padding:14px 16px 14px 40px;box-sizing:border-box;font:15px -apple-system,system-ui,sans-serif;color:#8a8a8e;background:transparent}</style>
</head><body>this card expired. text me for a fresh one.</body></html>"""


def render(state: dict, *, og_image: str | None = None, scheme_url: str | None = None) -> str:
    og_h = None
    if og_image:
        from stat_card_image import out_size
        og_h = out_size(state["kind"])[1]
    return render_template_string(PAGE_HTML, s=state, og_image=og_image, og_h=og_h, scheme_url=scheme_url)


@stat_bp.route("/card/stat/<kind>", methods=["GET"])
def stat_card_page(kind):
    """The bubble. Recomputed every fetch: an in-place update is a new `v` on the same URL."""
    user_id = verify_stat_token(kind, request.args.get("t"))
    if user_id is None:
        resp = make_response(EXPIRED_HTML, 401)
    else:
        try:
            state = build_state(kind, user_id)
            # og:image = the same card as a picture: image mode's bubble (the SDK builds a
            # static layout from these tags) and the link preview for web-link users.
            og = (f"{config.STAT_CARD_BASE_URL.rstrip('/')}/card/stat/{kind}/image.png"
                  f"?t={request.args.get('t')}&v={(request.args.get('v') or '')[:12]}")
            import card_theme, trial
            scheme = (f"/card/stat/{kind}/scheme?t={request.args.get('t')}"
                      if trial.on(card_theme.SWITCH, user_id) else None)
            resp = make_response(render(state, og_image=og, scheme_url=scheme))
            logger.info("STAT_CARD_VIEW user=%s kind=%s v=%s", user_id, kind, (request.args.get("v") or "")[:12])
        except StatCardUnavailable:
            resp = make_response(EXPIRED_HTML, 404)
        # The bubble render is "they're on their phone", same as a workout card open.
        try:
            from wake_model import touch_last_active
            touch_last_active(user_id, signal="stat_card_view")
        except Exception:  # noqa: BLE001
            pass
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@stat_bp.route("/card/stat/<kind>/scheme", methods=["POST"])
def stat_card_scheme(kind):
    """The page saw their phone in light or dark (card_theme.py). Same token as the page."""
    user_id = verify_stat_token(kind, request.args.get("t"))
    if user_id is None:
        return make_response("link expired", 401)
    import card_theme
    card_theme.note_scheme(user_id, (request.get_json(silent=True) or {}).get("scheme"), via=f"stat_{kind}")
    return make_response("", 204)


@stat_bp.route("/card/stat/<kind>/image.png", methods=["GET"])
def stat_card_image(kind):
    """The card as a PNG (stat_card_image.py: 2.5:1, the week card 2:1), same token as the page."""
    user_id = verify_stat_token(kind, request.args.get("t"))
    if user_id is None:
        return make_response("link expired", 401)
    try:
        from stat_card_image import render_png
        from card_theme import theme_for
        png = render_png(build_state(kind, user_id), theme=theme_for(user_id))
    except StatCardUnavailable:
        return make_response("not found", 404)
    resp = make_response(png)
    resp.headers["Content-Type"] = "image/png"
    resp.headers["Cache-Control"] = "no-store"
    logger.info("STAT_CARD_IMAGE user=%s kind=%s bytes=%s", user_id, kind, len(png))
    return resp


# ─── send / update ───────────────────────────────────────────────────────────

def _layout(state: dict) -> dict:
    return {"caption": state["caption"], "subcaption": state["subcaption"], "summary": state["label"]}


MODES = ("live", "image", "static")
BLANK_TITLE = "\u2800"


def _mode(mode: str | None, live: bool | None) -> str:
    """live = the page inline in the bubble (frame fixed ~268×292 by the extension);
    image = a static card whose layout is just the 2.5:1 picture (JPEG via the sidecar's
    imageBase64), about half the height; static = captions only. Default
    STAT_CARDS_MODE; the legacy `live` flag maps to live/static."""
    if mode:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        return mode
    if live is not None:
        return "live" if live else "static"
    return config.STAT_CARDS_MODE


def _card_args(mode: str, state: dict, *, theme: str | None = None) -> dict:
    if mode == "live":
        return {"live": True, "layout": None}
    if mode == "image":
        # The picture IS the bubble: no caption (so no caption strip) and a blank
        # imageTitle (the SDK requires one with an image; letting it build the layout
        # from og tags printed the title over the picture AND in a strip, phone 10-05).
        # U+2800 (braille blank): Photon's upstream strips " " and U+200B and then
        # refuses the image ("image and image_title must be set together"); this one
        # survives and draws nothing.
        import base64
        from stat_card_image import render_jpeg
        return {"live": False, "layout": {"imageBase64": base64.b64encode(render_jpeg(state, theme)).decode("ascii"),
                                          "imageTitle": BLANK_TITLE, "summary": state["label"]}}
    return {"live": False, "layout": _layout(state)}


def _theme(user_id: int | None) -> str:
    from card_theme import theme_for
    return theme_for(user_id)


def _send_with_fallback(phone: str, url: str, mode: str, state: dict, *, user_id: int, kind: str):
    """send_card in `mode`; an image the sidecar/Photon refuses (the U+2800 title is a
    workaround Photon could close) goes again as plain captions, so a Photon-side
    change degrades the card instead of dropping it. → (result, mode actually used)."""
    from photon_cards import send_card, CardError
    try:
        return send_card(phone, url, **_card_args(mode, state, theme=_theme(user_id))), mode
    except CardError as e:
        if mode != "image":
            raise
        logger.warning("STAT_CARD_IMAGE_REFUSED user=%s kind=%s err=%s — captions instead", user_id, kind, e)
        return send_card(phone, url, **_card_args("static", state)), "static"


def minutes_since_sent(user_id: int, kind: str, *, now_utc: datetime | None = None) -> float | None:
    """Minutes since this card kind last went to the user (any mode), or None."""
    from models import get_session, Message
    session = get_session()
    try:
        row = (session.query(Message.created_at)
               .filter(Message.user_id == user_id, Message.direction == "out",
                       Message.message_type == f"stat_card_{kind}")
               .order_by(Message.created_at.desc()).first())
    finally:
        session.close()
    if not row or not row[0]:
        return None
    now = (now_utc or datetime.now(timezone.utc)).replace(tzinfo=None)
    return (now - row[0]).total_seconds() / 60


def send_stat_card(user_id: int, kind: str, *, mode: str | None = None, live: bool | None = None,
                   now_utc: datetime | None = None) -> dict:
    """Send one stat card to the user's thread in `mode` (live / image / static, see
    _mode; tapping any of them opens the page). A user on the web-link
    fallback gets the URL as text. Raises StatCardUnavailable when there's nothing true
    to show (RSF closed / meter stale) and CardError when the sidecar refuses.

    Returns {provider_message_id, card_session, url, state}. Keep card_session to
    update_stat_card() the bubble in place."""
    from models import get_session, User, Message
    if kind not in KINDS:
        raise ValueError(f"unknown stat card kind: {kind}")
    state = build_state(kind, user_id, now_utc=now_utc)
    if not state.get("available"):
        raise StatCardUnavailable(state.get("subcaption") or "unavailable")
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            raise StatCardUnavailable("no such user")
        phone, prefers_link = user.phone, bool(getattr(user, "prefers_card_link", False))
    finally:
        session.close()
    url = stat_url(kind, user_id, version=int(time.time()))
    mode = _mode(mode, live)
    from sms import _resolve_channel
    # A card only renders in iMessage. On SMS (green bubbles) or for a user who chose
    # links, the URL goes as text; its preview is the same picture (og:image).
    if (prefers_link and config.CARD_LINK_FALLBACK_ENABLED) or _resolve_channel(user_id) != "imessage":
        from sms import send_sms
        # Plain ASCII so it stays one GSM-7 segment; the preview carries the numbers.
        # The card's label is lowercase on the card ("rsf right now"); as a line of text it opens a sentence.
        from plain_voice import cap_first
        title = "RSF right now" if kind == "rsf" else cap_first(state["label"])
        sid = send_sms(phone, f"{title}: {url}", user_id=user_id, message_type=f"stat_card_{kind}")
        logger.info("STAT_CARD_LINK_SENT user=%s kind=%s id=%s", user_id, kind, sid)
        return {"provider_message_id": sid, "card_session": None, "url": url, "state": state, "mode": "link"}

    r, mode = _send_with_fallback(phone, url, mode, state, user_id=user_id, kind=kind)
    from went_out import current_sender     # a recap's card is the recap's (went_out.sent_by)
    session = get_session()
    try:
        session.add(Message(user_id=user_id, direction="out",
                            body=f"[{state['label']} card: {state['caption']} · {state['subcaption']}]",
                            message_type=f"stat_card_{kind}", channel="imessage",
                            provider_sid=r.get("provider_message_id"), delivery_status="sent",
                            sender=current_sender()))
        session.commit()
    finally:
        session.close()
    logger.info("STAT_CARD_SENT user=%s kind=%s mode=%s id=%s sub=%s",
                user_id, kind, mode, r.get("provider_message_id"), state["subcaption"])
    return {**r, "url": url, "state": state, "mode": mode}


def update_stat_card(user_id: int, kind: str, card_session: dict, *, mode: str | None = None,
                     live: bool | None = None) -> dict:
    """Re-render the bubble in place (same page, new `v`): the RSF meter ticking, the
    macros bar after a log. Best-effort; raises CardError on refusal."""
    from models import get_session, User
    from photon_cards import update_card, CardError
    state = build_state(kind, user_id)
    session = get_session()
    try:
        user = session.get(User, user_id)
        phone = user.phone if user else None
    finally:
        session.close()
    if not phone:
        raise StatCardUnavailable("no such user")
    mode = _mode(mode, live)
    url = stat_url(kind, user_id, version=int(time.time()))
    try:
        update_card(phone, card_session, url, **_card_args(mode, state, theme=_theme(user_id)))
    except CardError as e:
        if mode != "image":
            raise
        logger.warning("STAT_CARD_IMAGE_REFUSED user=%s kind=%s op=update err=%s — captions instead", user_id, kind, e)
        mode = "static"
        update_card(phone, card_session, url, **_card_args(mode, state))
    logger.info("STAT_CARD_UPDATED user=%s kind=%s mode=%s sub=%s", user_id, kind, mode, state["subcaption"])
    return {"url": url, "state": state, "mode": mode}
