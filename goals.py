"""
A goal on file for every person (build plan step 2.1).

Founder, 2026-12-04: "we also want clear goals for each person, so that should be something
established and talked well through early on ... 'by the end of the semester/quarter what is
your goal vs 1 month in vs by the end of week 1' and starting off small and reasonable and
making the plan that actually sticks."

One record per person (users.goal_record), three horizons:

  destination   in THEIR words, with a date and the date's name ("end of spring semester")
  month         the one-month milestone  — the coach's
  week          this week's target       — the coach's, small enough to be hard to miss

"Their destination, the coach's milestones": setting or changing the destination needs words
the person actually sent in the last few days (checked here against their texts, not taken on
the model's say-so). The milestones the coach can move freely. Every replaced version is kept.

Data and tools only. Nothing in this module texts anyone; the conversation that fills it in is
step 3.1. With GOAL_RECORD_ENABLED off there is no block and no tool.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.goals")

HISTORY_LIMIT = 12
# What week one starts with. Founder, 2026-12-04: "not everything should be about getting them into
# the gym right away. a good coach would reason about what is the best way to approach their goal,
# whether its food, being more active in general, getting more steps, sleeping more or better".
FOCI = ("food", "movement", "sleep", "training")
# The category the calorie math reads (users.goal). The form asks it, but what they say in the goal
# conversation wins: the form's tick is a starting guess ("building muscle" ticked, then "tbh i just
# wanna lose like 15 lbs"). The setup extractor usually catches such a change; this makes it certain.
GOAL_KINDS = ("fat_loss", "muscle_building", "strength", "general_fitness", "endurance")
WORDS_WINDOW_DAYS = 3          # how far back "something they said" may be
MAX_YEARS_OUT = 2


def enabled() -> bool:
    return bool(getattr(config, "GOAL_RECORD_ENABLED", False))


def get(user) -> dict | None:
    g = getattr(user, "goal_record", None)
    return g if isinstance(g, dict) and g.get("destination") else None


def focus(user) -> list[str] | None:
    """What they are starting with (one or two of FOCI), or None when no goal / none chosen."""
    g = get(user) if enabled() else None
    f = [x for x in ((g or {}).get("focus") or []) if x in FOCI]
    return f or None


def food_now(user) -> bool:
    """Food is part of what they are working on right now: it is in the focus, or no focus has been chosen
    (everyone without a goal on file, as before). The mirror of trains_now.

    Production 2026-12-12 (user 120): "im just here to track my workouts". The coach put training alone in the
    focus and said "Got it, I'll stop asking about food", and the next bubble, written by code, was "2950 cal and
    80g protein a day to start ... Text me what you eat or send a pic". Training outside the focus has always kept
    code from pushing sessions; food outside the focus kept nothing from pushing food. With FOCUS_HONOURED_ENABLED
    every text code writes or prompts about food reads this first."""
    if not bool(getattr(config, "FOCUS_HONOURED_ENABLED", False)):
        return True
    f = focus(user)
    return f is None or "food" in f


def trains_now(user) -> bool:
    """Training is part of what they are doing right now: it is in the focus, or no focus has
    been chosen (everyone without a goal on file, as before)."""
    f = focus(user)
    return f is None or "training" in f


def _focus(value) -> list[str] | None:
    if value in (None, "", []):
        return None
    items = [value] if isinstance(value, str) else list(value)
    items = [str(x).strip().lower() for x in items if str(x).strip()]
    bad = [x for x in items if x not in FOCI]
    if bad or not items:
        raise ValueError(f"focus must be one or two of: {', '.join(FOCI)}")
    if len(set(items)) > 2:
        raise ValueError("focus is one thing, two at most: pick what moves their goal most right now")
    return list(dict.fromkeys(items))


def _goal_kind(value) -> str | None:
    if value in (None, "", []):
        return None
    items = [value] if isinstance(value, str) else list(value)
    items = [str(x).strip().lower() for x in items if str(x).strip()]
    if not items or [x for x in items if x not in GOAL_KINDS] or len(set(items)) > 2:
        raise ValueError(f"goal_kind must be one or two of: {', '.join(GOAL_KINDS)}")
    return ",".join(dict.fromkeys(items))


def _today(user) -> date:
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("America/Los_Angeles")
    return datetime.now(timezone.utc).astimezone(tz).date()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (text or "").lower().replace("’", "").replace("'", "")).strip()


def _they_said(session, user_id: int, their_words: str) -> bool:
    """`their_words` (at least two words) appears in a text they sent in the last few days."""
    want = _norm(their_words)
    if len(want.split()) < 2:
        return False
    from models import Message
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=WORDS_WINDOW_DAYS)
    rows = (session.query(Message.body)
            .filter(Message.user_id == user_id, Message.direction == "in", Message.created_at >= since)
            .order_by(Message.id.desc()).limit(60).all())
    return any(want in _norm(b or "") for (b,) in rows)


def _date(value, name: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except Exception:
        raise ValueError(f"{name} must be a date like 2027-05-14") from None


def _week_by(today: date) -> date:
    """The Sunday that ends the week being planned (the coming Sunday, or the one after when
    fewer than five days of this week are left)."""
    to_sunday = (6 - today.weekday()) % 7
    return today + timedelta(days=to_sunday if to_sunday >= 5 else to_sunday + 7)


SESSION_KINDS = ("lifting", "cardio", "any")


def session_kind(user, week: dict | None = None) -> str:
    """What counts as a session toward this week's number. The coach says when it sets the week (week_counts).
    With nothing said: a week that is not about training counts any session (a walk toward "3 brisk walks");
    a training week, or no goal at all, counts strength sessions, as before."""
    g = get(user) if enabled() else None
    week = week if week is not None else (g or {}).get("week") or {}
    said = week.get("counts")
    if said in SESSION_KINDS:
        return said
    f = focus(user)
    return "any" if (f and "training" not in f) else "lifting"


def _week(text, sessions, food_days, today: date, by: date | None = None, counts: str | None = None) -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("week_target is missing: what they will do this week, small enough to be hard to miss")
    if len(text) > 200:
        raise ValueError("week_target is too long (200 characters at most)")
    for name, v, top in (("week_sessions", sessions, 7), ("week_food_days", food_days, 7)):
        if v is not None and not (isinstance(v, int) and 0 <= v <= top):
            raise ValueError(f"{name} must be a whole number from 0 to {top}")
    out = {"text": text, "by": (by or _week_by(today)).isoformat(), "sessions": sessions, "food_days": food_days}
    if counts not in (None, ""):
        counts = str(counts).strip().lower()
        if counts not in SESSION_KINDS:
            raise ValueError("week_counts must be one of: " + ", ".join(SESSION_KINDS))
        out["counts"] = counts
    return out


def _snapshot(goal: dict, reason: str | None) -> dict:
    snap = {k: goal.get(k) for k in ("destination", "by", "by_label", "why", "month", "week", "focus", "approach")}
    snap["replaced_at"] = _now_iso()
    snap["reason"] = (reason or "").strip()[:200] or None
    return snap


def _save(session, user, goal: dict) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    goal["history"] = (goal.get("history") or [])[-HISTORY_LIMIT:]
    user.goal_record = goal
    flag_modified(user, "goal_record")
    session.commit()


def set_goal(user_id: int, *, destination: str, by_date: str, by_label: str | None = None, why: str | None = None,
             month_milestone: str | None = None, month_by: str | None = None, week_target: str | None = None,
             week_sessions: int | None = None, week_food_days: int | None = None, their_words: str | None = None,
             change_reason: str | None = None, focus=None, approach: str | None = None, goal_kind=None,
             tried_before: str | None = None, week_counts: str | None = None, today: date | None = None) -> dict:
    """Set the goal, or replace it. → {"ok": True, "goal": …} or {"ok": False, "error": …}."""
    if not enabled():
        return {"ok": False, "error": "goals are not switched on"}
    from models import get_session, User
    session = get_session()
    try:
        user = session.query(User).filter(User.id == user_id).with_for_update().one_or_none()
        if not user:
            return {"ok": False, "error": "user not found"}
        today = today or _today(user)
        try:
            destination = (destination or "").strip()
            if not destination:
                raise ValueError("destination is missing: what they want, in their words")
            if len(destination) > 240:
                raise ValueError("destination is too long (240 characters at most): keep it to what they said")
            by = _date(by_date, "by_date")
            if by <= today:
                raise ValueError("by_date must be in the future")
            if (by - today).days > 365 * MAX_YEARS_OUT:
                raise ValueError("by_date is more than two years out: pick the nearer endpoint (goal_dates helps)")
            m_by = _date(month_by, "month_by") if month_by else min(today + timedelta(days=30), by)
            if not (today < m_by <= by):
                raise ValueError("the one-month mark (month_by) must fall between today and by_date")
            week = _week(week_target, week_sessions, week_food_days, today, counts=week_counts)
            foc = _focus(focus)
            kind = _goal_kind(goal_kind)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        old = get(user)
        changing = bool(old) and (_norm(old["destination"]) != _norm(destination) or old.get("by") != by.isoformat())
        if (not old or changing) and not _they_said(session, user_id, their_words or ""):
            return {"ok": False, "error": (
                "the destination has to be in their own words: their_words must quote something they texted in the "
                "last few days, and nothing they sent matches it. " + (
                    # Simulated 2026-12-05: "Yeah do that / May 12" to a new date, and the coach asked them to type
                    # their whole goal out again. For the date alone, their yes is the quote.
                    "Only the date is changing: quote their agreement to the new date exactly as they texted it "
                    "(their last message, e.g. 'yeah do that') and call again now. Do NOT ask them to restate the goal."
                    if (old and _norm(old["destination"]) == _norm(destination)) else
                    "They have not agreed to change the goal on file; ask, then call again with what they say."
                    if old else "Ask what they want, then call again with what they say."))}
        goal = {
            "destination": destination, "by": by.isoformat(), "by_label": (by_label or "").strip()[:80] or None,
            "why": (why or "").strip()[:240] or None,
            "month": {"text": (month_milestone or "").strip()[:200] or None, "by": m_by.isoformat()},
            "week": week, "status": "active",
            "focus": foc if foc is not None else (old or {}).get("focus"),
            "approach": (approach or "").strip()[:240] or (old or {}).get("approach"),
            "tried_before": (tried_before or "").strip()[:240] or (old or {}).get("tried_before"),
            "set_at": (old or {}).get("set_at") if old and not changing else _now_iso(),
            "reviewed_at": _now_iso(),
            "their_words": (their_words or "").strip()[:240] or None,
            "history": list((old or {}).get("history") or []),
        }
        if old:
            goal["history"].append(_snapshot(old, change_reason or ("destination changed" if changing else "updated")))
        if kind and kind != (user.goal or ""):
            # What they said wins over what the form had: the calorie math reads this column.
            logger.info("GOAL_KIND_CHANGED user=%s from=%s to=%s", user_id, user.goal, kind)
            goal["kind_before"] = user.goal
            user.goal = kind
        _save(session, user, goal)
        logger.info("GOAL_SET user=%s by=%s label=%s changed=%s", user_id, goal["by"], goal["by_label"], changing)
        try:
            import commitments                       # a "later" to the goal talk is moot now: the goal is set
            commitments.close_by_source(user_id, "goal_invite", "the goal got set before the time came")
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "goal": goal}
    finally:
        session.close()


def update_milestones(user_id: int, *, week_target: str | None = None, week_sessions: int | None = None,
                      week_food_days: int | None = None, month_milestone: str | None = None,
                      month_by: str | None = None, note: str | None = None, focus=None, approach: str | None = None,
                      week_counts: str | None = None, today: date | None = None) -> dict:
    """The coach's side: a new target for the week, and/or a new one-month milestone."""
    if not enabled():
        return {"ok": False, "error": "goals are not switched on"}
    from models import get_session, User
    session = get_session()
    try:
        user = session.query(User).filter(User.id == user_id).with_for_update().one_or_none()
        old = get(user) if user else None
        if not old:
            return {"ok": False, "error": "no goal on file yet: set_goal first, with what they said they want"}
        today = today or _today(user)
        goal = {**old, "history": list(old.get("history") or [])}
        try:
            if week_target is not None:
                goal["week"] = _week(week_target, week_sessions, week_food_days, today, counts=week_counts)
            if month_milestone is not None or month_by is not None:
                m_by = _date(month_by, "month_by") if month_by else date.fromisoformat(old["month"]["by"])
                if m_by <= today:
                    m_by = min(today + timedelta(days=30), date.fromisoformat(old["by"]))
                goal["month"] = {"text": (month_milestone if month_milestone is not None else old["month"].get("text") or "").strip()[:200] or None,
                                 "by": m_by.isoformat()}
            foc = _focus(focus)
            if foc is not None:
                goal["focus"] = foc
            if approach is not None:
                goal["approach"] = approach.strip()[:240] or None
            if week_target is None and month_milestone is None and month_by is None and foc is None and approach is None:
                raise ValueError("nothing to change: give week_target, month_milestone and/or focus")
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        goal["history"].append(_snapshot(old, note or "milestones moved"))
        goal["reviewed_at"] = _now_iso()
        _save(session, user, goal)
        logger.info("GOAL_MILESTONES user=%s week=%r", user_id, goal["week"]["text"][:60])
        return {"ok": True, "goal": goal}
    finally:
        session.close()


# ── the block ─────────────────────────────────────────────────────────────────

def _day(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%a %b %-d")


def context_block(user, *, today: date | None = None, session=None, now: datetime | None = None) -> str | None:
    """The GOAL block: what they are going for, the one-month mark, this week. None when there
    is no goal on file or goals are off."""
    if not enabled():
        return None
    g = get(user)
    if not g:
        return None
    try:
        today = today or _today(user)
        by = date.fromisoformat(g["by"])
        weeks = max(0, (by - today).days // 7)
        lines = ["## GOAL (the destination is theirs, in their words; the milestones are yours to size and move)",
                 f'- going for: "{g["destination"]}" by {by.strftime("%a %b %-d, %Y")}'
                 + (f" ({g['by_label']})" if g.get("by_label") else "") + f", {weeks} weeks out"]
        if g.get("why"):
            lines.append(f"- why: {g['why']}")
        if g.get("tried_before"):
            lines.append(f"- tried before: {g['tried_before']}")
        if g.get("focus"):
            lines.append(f"- starting with: {' and '.join(g['focus'])}" + (f" ({g['approach']})" if g.get("approach") else "")
                         + (". the first change is NOT about training: don't push gym sessions or a program on them. If "
                            "they train anyway, help when they bring it up (their card comes when they say they're heading "
                            "in). Add training to the focus when it becomes the next thing to change"
                            if "training" not in g["focus"] else ""))
            if bool(getattr(config, "FOCUS_HONOURED_ENABLED", False)):
                if "food" not in g["focus"]:
                    lines.append(
                        "- food is NOT part of what they are working on. Do not ask what they ate, do not bring up "
                        "calories, protein, targets or what is left, and do not push logging: nothing code sends "
                        "will either. If they send food, log it and say what it was, and that is all. Add food to "
                        "the focus when they ask for help with eating, or when it becomes the next thing to change")
                lines.append(
                    "- the focus is also where what they WANT from you is kept. When they tell you (\"im just here "
                    "to track my workouts\", \"stop the food stuff\", \"can you help me eat better too\"), run "
                    "with it: change the focus in that same turn (update_goal, with their words in the note), and "
                    "everything that goes out on its own follows it from then on")
        m = g.get("month") or {}
        if m.get("text"):
            lines.append(f"- one month in (by {_day(m['by'])}): {m['text']}")
        w = g.get("week") or {}
        if w.get("text") and date.fromisoformat(w["by"]) >= today:
            lines.append(f"- this week (by {_day(w['by'])}): {w['text']}")
        elif w.get("text"):
            lines.append(f"- last week's target (ended {_day(w['by'])}): {w['text']}. no target set for this week yet")
        if session is not None:
            # The week against its target, from what was actually logged (week_progress.py).
            try:
                import week_progress
                lines.append("- so far this week: " + week_progress.line(week_progress.progress(user, session, now=now)))
            except Exception as e:  # noqa: BLE001
                logger.warning("GOAL_PROGRESS_FAILED user=%s err=%s", getattr(user, "id", None), e)
        if g.get("reviewed_at"):
            lines.append(f"- last reviewed: {date.fromisoformat(g['reviewed_at'][:10]).strftime('%b %-d')}")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a block must never break a turn
        logger.warning("GOAL_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


# ── the tools ─────────────────────────────────────────────────────────────────

GOAL_DATES_TOOL = {
    "name": "goal_dates",
    "description": (
        "Work out the date a goal should aim at, before you propose one. Returns the next natural endpoint "
        "with real runway (for a student whose school calendar is on file: the first term end at least ten "
        "weeks away, with the nearer one it passed over), the one-month mark with what sits before it "
        "(finals, a break), the end of week one, and a question worth asking when the date depends on "
        "something you don't know. If they named an event or a date themselves, pass it: theirs wins. "
        "Say the reasoning out loud in a clause when you propose the date; don't just announce it."),
    "input_schema": {"type": "object", "properties": {
        "event_name": {"type": "string", "description": "what they named, in their words ('spring break trip')"},
        "event_date": {"type": "string", "description": "its date, YYYY-MM-DD"}}},
}
SET_GOAL_TOOL = {
    "name": "set_goal",
    "description": (
        "Put their goal on file, or replace it. The destination is THEIRS: write it in their words and quote "
        "the text where they said it in their_words (it is checked against what they actually sent; a goal "
        "they have not said is refused). The date comes from goal_dates or from them. The one-month "
        "milestone and this week's target are YOURS to propose: size them for what sits in between, and make "
        "week one small enough to be nearly impossible to miss. Changing a destination or date already on "
        "file needs their say-so too: ask first, then call this with what they said."),
    "input_schema": {"type": "object", "properties": {
        "destination": {"type": "string", "description": "what they want, in their words"},
        "by_date": {"type": "string", "description": "YYYY-MM-DD"},
        "by_label": {"type": "string", "description": "the date's name: 'end of spring semester', 'spring break trip'"},
        "why": {"type": "string", "description": "why it matters to them, if they said"},
        "month_milestone": {"type": "string", "description": "where they should be one month in"},
        "month_by": {"type": "string", "description": "YYYY-MM-DD; defaults to 30 days out"},
        "week_target": {"type": "string", "description": "this week's target, in a few words"},
        "week_sessions": {"type": "integer", "description": "sessions this week, when the target has a number"},
        "week_food_days": {"type": "integer", "description": "days with food logged this week, when the target has a number"},
        "week_counts": {"type": "string", "enum": list(SESSION_KINDS),
                        "description": "what counts as a session toward week_sessions: 'lifting' (a strength session), 'cardio' (walks, runs, rides, a class), or 'any'. Set it whenever the target is a number of walks, runs or classes, so their progress card counts them"},
        "their_words": {"type": "string", "description": "a quote from their own text stating the goal (or agreeing to the change)"},
        "focus": {"type": "array", "items": {"type": "string", "enum": list(FOCI)},
                  "description": "what week one starts with: ONE of these, two at most. Not training by default: pick what moves THIS goal most for THIS person"},
        "approach": {"type": "string", "description": "why this first, in one line ('the drinks are ~450 cal a day; swapping them is the cheapest change')"},
        "tried_before": {"type": "string", "description": "what they tried before and why it stopped working, in their words, when they have said ('keto twice, quit when school got busy')"},
        "goal_kind": {"type": "array", "items": {"type": "string", "enum": list(GOAL_KINDS)},
                      "description": "what kind of goal it is, one or two. Their calorie and protein numbers are computed from this, so set it from what they SAID, especially when it differs from the form (form says building muscle, they say lose 15 lbs → fat_loss)"},
        "change_reason": {"type": "string", "description": "when replacing a goal: why, in a few words"}},
        "required": ["destination", "by_date", "goal_kind", "week_target", "their_words"]},
}
UPDATE_GOAL_MILESTONES_TOOL = {
    "name": "update_goal_milestones",
    "description": (
        "Move the milestones under their goal: a new target for the week (each week, and whenever the week "
        "changes shape: finals, travel, a missed stretch) and/or a new one-month milestone. These are yours "
        "to set; the destination does not change here. Size the week from what they actually did, not from "
        "the plan."),
    "input_schema": {"type": "object", "properties": {
        "week_target": {"type": "string"}, "week_sessions": {"type": "integer"}, "week_food_days": {"type": "integer"},
        "week_counts": {"type": "string", "enum": list(SESSION_KINDS),
                        "description": "what counts as a session toward week_sessions: 'lifting' (a strength session), 'cardio' (walks, runs, rides, a class), or 'any'. Set it whenever the target is a number of walks, runs or classes, so their progress card counts them"},
        "month_milestone": {"type": "string"}, "month_by": {"type": "string", "description": "YYYY-MM-DD"},
        "focus": {"type": "array", "items": {"type": "string", "enum": list(FOCI)},
                  "description": "change what they are working on now (add training once food is steady, and so on)"},
        "approach": {"type": "string", "description": "why this now, in one line"},
        "note": {"type": "string", "description": "why it moved, in a few words ('finals', 'week one went well')"}}},
}


def tools() -> list[dict]:
    return [GOAL_DATES_TOOL, SET_GOAL_TOOL, UPDATE_GOAL_MILESTONES_TOOL] if enabled() else []


def _user_row(user_id: int):
    from models import get_session, User
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is not None:
            session.expunge(user)
        return user
    finally:
        session.close()


def handle_goal_dates(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: goals are not switched on"
    import goal_horizon
    user = _user_row(user_id)
    if user is None:
        return "error: user not found"
    try:
        h = goal_horizon.suggest(user, _today(user), event_name=tool_input.get("event_name"),
                                 event_date=tool_input.get("event_date"))
    except ValueError as e:
        return f"error: {e}"
    return goal_horizon.describe(h)


def _saved(goal: dict) -> str:
    w, m = goal["week"], goal["month"]
    return (f'saved. going for "{goal["destination"]}" by {_day(goal["by"])}'
            + (f" ({goal['by_label']})" if goal.get("by_label") else "")
            + (f"; one month in (by {_day(m['by'])}): {m['text']}" if m.get("text") else "")
            + f"; this week (by {_day(w['by'])}): {w['text']}"
            + (f"; starting with {' and '.join(goal['focus'])}" if goal.get("focus") else "")
            + ". Tell them in your own words; don't read this back as a list.")


def handle_set_goal(user_id: int, tool_input: dict, *, message_id=None) -> str:
    keys = ("destination", "by_date", "by_label", "why", "month_milestone", "month_by", "week_target",
            "week_sessions", "week_food_days", "their_words", "change_reason", "focus", "approach", "goal_kind",
            "tried_before", "week_counts")
    user = _user_row(user_id)
    if not tool_input.get("goal_kind"):
        # Their numbers are computed from it, so it is stated from what they said, not left to the form.
        return (f"error: goal_kind is missing. Say what kind of goal this is from what they SAID "
                f"(one or two of: {', '.join(GOAL_KINDS)}), then call again.")
    r = set_goal(user_id, **{k: tool_input.get(k) for k in keys}, today=_today(user) if user else None)
    if not r["ok"]:
        return f"error: {r['error']}"
    out = _saved(r["goal"])
    try:
        import goal_horizon
        import school_calendar
        if school_calendar.enabled() and user is not None and goal_horizon._is_student(user) and goal_horizon._calendar(user) is None:
            out += (" Their school's term dates are not on file. If this date came from their school's calendar, "
                    "save those dates too (save_term_dates) so next time they are simply there.")
    except Exception:  # noqa: BLE001
        pass
    return out


def handle_update_goal_milestones(user_id: int, tool_input: dict, *, message_id=None) -> str:
    keys = ("week_target", "week_sessions", "week_food_days", "month_milestone", "month_by", "note", "focus", "approach",
            "week_counts")
    user = _user_row(user_id)
    r = update_milestones(user_id, **{k: tool_input.get(k) for k in keys}, today=_today(user) if user else None)
    return _saved(r["goal"]) if r["ok"] else f"error: {r['error']}"
