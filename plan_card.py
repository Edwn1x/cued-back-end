"""The plan card: their week as a card at the end of setup, and the page it opens (founder 2026-12-28).

Why: the iMessage extension carries more than the workout card (stat cards, their page, the pages the coach writes),
and the first card sent within an hour of setup was opened 5 of 5 times, within minutes; sent 3 to 17 hours later, 0
of 3. So the extension is asked for once, at the end of setup, as the first thing it gives them: a picture of their
week that opens their page. Founder, 12-28, on the mockup: "yes" (build it, on for his number first), and "no" to
the coach naming the app it asks them to add.

What goes, once per person, on iMessage, right after the close (week_one.send_close):
  1. the card: a dark picture of their week (training days and their numbers, when the close said them), a tap
     opens their page (profile_page.profile_url) in the sheet over Messages. Without the extension the bubble looks
     the same (checked on the founder's phone 12-28); the tap asks them to add it first.
  2. one line under it, in the coach's own words (onboarding_agent._generate on the setup conversation's prompt),
     never code's. No line when the model gives none: the card's own picture says "your plan · tap to open".

Not sent: on SMS (a card does not render there), to someone who chose plain links, when the close was the first
workout card (that card is the extension ask), or a second time.

The page then shows their next workout before its card exists (profile_page: next_session), so the first tap has
something in it beyond today's empty rings.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.plan_card")

SENT_KEY = "plan_card_at"            # users.features_introduced: when it went (once per person)
MESSAGE_TYPE = "plan_card"
LINE_TYPE = "onboarding"             # the coach's line under it is part of the setup conversation
CAPTION = {"caption": "your plan", "subcaption": "tap to open"}     # when the picture is refused
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# A day's label in a column a seventh of the card wide. The rest go through as their first word, cut to five.
SHORT = {"upper": "up", "lower": "low", "full_body": "full", "push": "push", "pull": "pull", "legs": "legs",
         "arms": "arms", "chest": "chest", "back": "back", "shoulders": "delts", "glutes": "glute", "core": "core"}


def on(user) -> bool:
    """On for everyone (the switch), or for this person (the trial list, trial.py)."""
    import trial
    return trial.on("PLAN_CARD_ENABLED", user)


def _short(key: str | None) -> str:
    k = (key or "").strip().lower()
    if not k:
        return ""
    if k in SHORT:
        return SHORT[k]
    return k.replace("_", " ").split()[0][:5]


def week_start(today):
    """The Monday of the week the card shows: this week on a weekday, the coming one on a weekend (Sunday night's
    'your week' is the one about to start)."""
    wd = today.weekday()
    return today - timedelta(days=wd) if wd < 5 else today + timedelta(days=7 - wd)


def state(user, *, now: datetime | None = None, numbers: bool = True) -> dict:
    """What the card's picture shows. `numbers`: their daily calories and protein are on it only when the close
    said them (a close that is still watching their first day gives no number, and neither does the card)."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    today = (now or datetime.now(timezone.utc)).astimezone(tz).date()
    start = week_start(today)
    prog = getattr(user, "program", None)
    days = (prog or {}).get("days") if isinstance(prog, dict) else None
    days = days if isinstance(days, dict) else {}
    week = []
    for i, k in enumerate(WEEKDAYS):
        d = start + timedelta(days=i)
        key = days.get(k)
        week.append({"dow": k[0], "label": _short(key), "lift": bool(key), "today": d == today, "past": d < today})
    cal, pro = getattr(user, "calorie_target", None), getattr(user, "protein_target", None)
    show = bool(numbers and cal)
    return {"kind": "plan", "label": "your week", "week": week, "lift_days": sum(1 for w in week if w["lift"]),
            "calories": int(cal) if show else None, "protein_g": int(pro) if show and pro else None,
            "foot": "your plan · tap to open", "caption": CAPTION["caption"], "subcaption": CAPTION["subcaption"]}


def _sent(user) -> bool:
    return bool((getattr(user, "features_introduced", None) or {}).get(SENT_KEY))


def _mark(user_id: int) -> None:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if u is None:
            return
        fi = dict(u.features_introduced or {})
        fi[SENT_KEY] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        u.features_introduced = fi
        flag_modified(u, "features_introduced")
        session.commit()
    finally:
        session.close()


def why_not(user, *, close: str | None = None) -> str | None:
    """None when the card should go now; else the reason it does not (logged)."""
    if user is None or not getattr(user, "phone", None):
        return "no_user"
    if not on(user):
        return "off"
    if _sent(user):
        return "sent_before"
    if close in ("card", "quiet"):
        return f"close={close}"          # the first workout card is the extension ask; a quiet close sends nothing
    if getattr(user, "prefers_card_link", False) and config.CARD_LINK_FALLBACK_ENABLED:
        return "prefers_links"
    from sms import _resolve_channel
    if _resolve_channel(user.id) != "imessage":
        return "sms"
    return None


LINE_ASK = (
    "Code just sent {name} a card in the thread, right under your last text: a picture of their week{numbers} that "
    "opens their page when they tap it. Their page is where their workouts and their food totals will live.\n\n"
    "Write the ONE short line that goes under the card, as their coach, in your own words: {what} "
    "Never say install, download, App Store, app, extension, or the name of any app or company. No question, no "
    "numbers, no greeting. Output the line only."
)
LINE_NEW = ("tap it once; it opens right here in Messages, and nothing goes on their home screen. Say what they'll "
            "find there, in a few words.")
LINE_HAS_IT = "they already open cards in Messages, so just say what it is, in a few words."


def coach_line(user_id: int, st: dict) -> str:
    """The coach's line under the card, or "" (then the card goes alone)."""
    from models import get_session, User
    from onboarding_agent import _build_system_prompt, _generate
    numbers = " (their training days and their daily numbers)" if st.get("calories") else (
        " (their training days)" if st.get("lift_days") else "")
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return ""
        what = LINE_HAS_IT if getattr(user, "card_opened_at", None) else LINE_NEW
        ask = LINE_ASK.format(name=getattr(user, "name", None) or "them", numbers=numbers, what=what)
        system = _build_system_prompt(user)
    finally:
        session.close()
    text = _generate(system, ask, user_id=user_id) or ""
    parts = [p.strip() for p in text.replace("\r", "").split("\n\n") if p.strip()]
    return parts[-1] if parts else ""


def send(user_id: int, *, close: str | None = None, numbers: bool = True, now: datetime | None = None) -> str:
    """Send the plan card (and the coach's line) once. → what happened: "sent", "sent_captions", or why not."""
    from models import get_session, User, Message
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is not None:
            session.expunge(user)
    finally:
        session.close()
    reason = why_not(user, close=close)
    if reason:
        logger.info("PLAN_CARD_SKIPPED user=%s reason=%s", user_id, reason)
        return reason
    import profile_page
    from photon_cards import send_card, CardError
    from stat_cards import _card_args
    st = state(user, now=now, numbers=numbers)
    url = profile_page.profile_url(user)
    how = "sent"
    try:
        from card_theme import theme_for
        r = send_card(user.phone, url, **_card_args("image", st, theme=theme_for(user_id)))
    except CardError as e:
        logger.warning("PLAN_CARD_IMAGE_REFUSED user=%s err=%s — captions instead", user_id, e)
        try:
            r = send_card(user.phone, url, live=False, layout=dict(CAPTION))
            how = "sent_captions"
        except CardError as e2:
            logger.warning("PLAN_CARD_REFUSED user=%s err=%s", user_id, e2)
            return "refused"
    bits = [f"{st['lift_days']} training days" if st["lift_days"] else None,
            f"{st['calories']:,} cal" if st.get("calories") else None,
            f"{st['protein_g']}g protein" if st.get("protein_g") else None]
    session = get_session()
    try:
        session.add(Message(user_id=user_id, direction="out", message_type=MESSAGE_TYPE, channel="imessage",
                            body="[plan card: your week" + "".join(f" · {b}" for b in bits if b) + "]",
                            provider_sid=r.get("provider_message_id"), delivery_status="sent"))
        session.commit()
    finally:
        session.close()
    _mark(user_id)
    logger.info("PLAN_CARD_SENT user=%s how=%s days=%s numbers=%s id=%s", user_id, how, st["lift_days"],
                bool(st.get("calories")), r.get("provider_message_id"))
    try:
        line = coach_line(user_id, st)
    except Exception as e:  # noqa: BLE001 — the card has gone; the line is the coach's or nothing
        logger.warning("PLAN_CARD_LINE_FAILED user=%s err=%s", user_id, e)
        line = ""
    if line:
        from sms import send_sms
        send_sms(user.phone, line, user_id=user_id, message_type=LINE_TYPE)
    else:
        logger.info("PLAN_CARD_NO_LINE user=%s", user_id)
    return how


# ─── the page: their next workout before its card exists ────────────────────────────────────────────────────────

def next_session(session, user, *, now: datetime | None = None) -> dict | None:
    """Their next workout as the page shows it under today, before its card is sent: the day, the time, the session
    and its lifts with sets and reps. Weights are 0 until a card has ever gone (the first card's 0s are theirs to fill
    in); after that the card sets them, so the page leaves them out. None when off, with no program, or when that
    day's card already exists."""
    if not on(user):
        return None
    prog = getattr(user, "program", None)
    days = (prog or {}).get("days") if isinstance(prog, dict) else None
    if not isinstance(days, dict) or not days:
        return None
    from zoneinfo import ZoneInfo
    from models import WorkoutSession
    from workouts.start import infer_template, trained_today, _when
    from workouts.templates import day_template, day_label
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    local = now.astimezone(tz)
    when = None
    for i in range(0, 8):
        d = local.date() + timedelta(days=i)
        k = WEEKDAYS[d.weekday()]
        if k in days and not (i == 0 and trained_today(user, now=now)):
            when = (d, k)
            break
    if when is None:
        return None
    d, k = when
    lo = datetime.combine(d, datetime.min.time(), tz).astimezone(timezone.utc).replace(tzinfo=None)
    hi = lo + timedelta(days=1)
    exists = (session.query(WorkoutSession.id)
              .filter(WorkoutSession.user_id == user.id, WorkoutSession.date >= lo, WorkoutSession.date < hi,
                      WorkoutSession.status.in_(("planned", "active", "done"))).first())
    if exists:
        return None
    key = infer_template(user, now=now) or days[k]
    try:
        rows = day_template(user, key)
    except KeyError:
        rows = []
    first = not session.query(WorkoutSession.id).filter(WorkoutSession.user_id == user.id).first()
    times = (prog or {}).get("times") or {}
    return {
        "date": d.isoformat(), "weekday": k, "today": d == local.date(),
        "time": _when(times.get(k)) or None, "key": key, "label": day_label(key),
        "first": first,
        "exercises": [{"name": r.label, "sets": r.sets, "reps": r.reps, **({"weight": 0} if first else {})}
                      for r in rows],
    }
