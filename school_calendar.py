"""
Term dates for schools other than Berkeley (build plan step 6.5).

Berkeley's academic calendar is data in its place profile. For a student anywhere else the coach
looks the dates up once on the school's own calendar page, tells the person what it found, and they
are stored on the person (users.school_calendar, the same shape as a profile's academic_calendar)
only after a yes: the save goes through the shared confirm gate. goal_horizon then reads them the
way it reads Berkeley's, so "end of spring semester" is a date for them too.

SCHOOL_CALENDAR_ENABLED off = no tool, and a stored calendar is not read.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.school_calendar")

MAX_TERMS = 4
MAX_BREAKS = 6
HORIZON = timedelta(days=550)        # terms further out than this are not "their school year"


def enabled() -> bool:
    return bool(getattr(config, "SCHOOL_CALENDAR_ENABLED", False))


def stored(user) -> dict | None:
    """Their confirmed term dates, or None."""
    if not enabled():
        return None
    cal = getattr(user, "school_calendar", None)
    return cal if isinstance(cal, dict) and cal.get("terms") else None


SAVE_TERM_DATES_TOOL = {
    "name": "save_term_dates",
    "description": (
        "Save their school's term dates so goals and plans can aim at real dates (end of the semester, finals, "
        "breaks). Only for a student whose school has no dates on file. Look the dates up first on the school's own "
        "academic calendar page (web_search for it, then fetch_page), never from memory. Then call this without "
        "confirmed, tell them in one line what you found ('NYU spring runs Jan 25 to May 11, finals from May 5. That "
        "right?'), and only after their yes call it again with the same dates and confirmed=true in that next turn. "
        "Give the current term and the next one. Whenever you tell them their school's dates from a lookup, call this "
        "in that SAME turn (without confirmed), so that their yes can save them."),
    "input_schema": {"type": "object", "properties": {
        "terms": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string", "description": "'fall semester', 'winter quarter', 'spring semester'"},
            "starts": {"type": "string", "description": "YYYY-MM-DD"},
            "ends": {"type": "string", "description": "YYYY-MM-DD, the last day of finals"},
            "finals_start": {"type": "string"}, "finals_end": {"type": "string"}},
            "required": ["name", "starts", "ends"]}},
        "breaks": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"}},
            "required": ["name", "from", "to"]}},
        "source_url": {"type": "string", "description": "the page the dates came from"},
        "confirmed": {"type": "boolean"}},
        "required": ["terms", "source_url"]},
}


def tools() -> list[dict]:
    return [SAVE_TERM_DATES_TOOL] if enabled() else []


def _d(value, name: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except Exception:
        raise ValueError(f"{name} must be YYYY-MM-DD") from None


def _clean(ti: dict, today: date) -> dict:
    terms_in = ti.get("terms") or []
    if not isinstance(terms_in, list) or not (1 <= len(terms_in) <= MAX_TERMS):
        raise ValueError(f"give 1 to {MAX_TERMS} terms: the current term and the next one")
    src = (ti.get("source_url") or "").strip()
    if not src.lower().startswith(("http://", "https://")):
        raise ValueError("source_url must be the page you read the dates on (look them up, never from memory)")
    terms = []
    for t in terms_in:
        name = " ".join(str(t.get("name") or "").split())[:40].lower()
        if not name:
            raise ValueError("every term needs a name ('spring semester')")
        a, b = _d(t.get("starts"), "starts"), _d(t.get("ends"), "ends")
        if b <= a:
            raise ValueError(f"{name}: ends is before starts")
        if b < today - timedelta(days=200) or a > today + HORIZON:
            raise ValueError(f"{name}: that is too far from today to be their school year")
        row = {"id": f"{name.replace(' ', '-')}-{a.year}", "name": name, "starts": a.isoformat(), "ends": b.isoformat()}
        if t.get("finals_start") and t.get("finals_end"):
            fa, fb = _d(t["finals_start"], "finals_start"), _d(t["finals_end"], "finals_end")
            if not (a <= fa <= fb <= b):
                raise ValueError(f"{name}: finals must sit inside the term")
            row["finals"] = [fa.isoformat(), fb.isoformat()]
        terms.append(row)
    terms.sort(key=lambda r: r["starts"])
    breaks = []
    for br in (ti.get("breaks") or [])[:MAX_BREAKS]:
        fa, fb = _d(br.get("from"), "break from"), _d(br.get("to"), "break to")
        if fb < fa:
            raise ValueError("a break ends before it starts")
        breaks.append({"name": " ".join(str(br.get("name") or "break").split())[:40].lower(), "from": fa.isoformat(), "to": fb.isoformat()})
    return {"terms": terms, "breaks": breaks, "source": src[:300]}


def _say(cal: dict) -> str:
    def day(iso):
        return date.fromisoformat(iso).strftime("%b %-d")
    bits = [f"{t['name']} {day(t['starts'])} to {day(t['ends'])}" + (f" (finals from {day(t['finals'][0])})" if t.get("finals") else "")
            for t in cal["terms"]]
    bits += [f"{b['name']} {day(b['from'])} to {day(b['to'])}" for b in cal["breaks"]]
    return "; ".join(bits)


def handle_save_term_dates(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not switched on"
    import goal_horizon
    import place_profiles
    from agent_tools import _confirm_gate, _clear_pending
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    ti = tool_input or {}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return "error: user not found"
        if not goal_horizon._is_student(user):
            return "error: they are not a student, there are no term dates to save"
        if (place_profiles.place_for(user) or {}).get("academic_calendar"):
            return "error: their school's dates are already on file (goal_dates reads them). Nothing to save."
        from zoneinfo import ZoneInfo
        try:
            today = datetime.now(timezone.utc).astimezone(ZoneInfo(user.user_timezone or "America/Los_Angeles")).date()
        except Exception:  # noqa: BLE001
            today = datetime.now(timezone.utc).date()
        school = (user.school or "their school").strip()
    finally:
        session.close()
    try:
        cal = _clean(ti, today)
    except ValueError as e:
        return f"error: {e}"
    fp = "|".join(f"{t['starts']}>{t['ends']}" for t in cal["terms"])
    proposal = {"kind": "term_dates", "slot": "term_dates", "fp": fp}
    gate = _confirm_gate(user_id, proposal, confirmed=bool(ti.get("confirmed")), message_id=message_id, verb="saved",
                         tool="save_term_dates", reflect=f"{school}'s dates: {_say(cal)}", match_keys=("fp",),
                         reflect_note=" in one short line (the two dates that matter, not the whole list)")
    if gate:
        return gate
    cal.update({"system": "confirmed by them", "school": school, "checked": today.isoformat(),
                "confirmed_at": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()})
    session = get_session()
    try:
        u = session.query(User).filter(User.id == user_id).with_for_update().one()
        u.school_calendar = cal
        flag_modified(u, "school_calendar")
        session.commit()
    finally:
        session.close()
    _clear_pending(user_id, proposal)
    logger.info("GOAL_TERM_DATES_SAVED user=%s school=%r terms=%s", user_id, school, fp)
    return "ok: saved. goal_dates now reads their term dates, finals and breaks. Don't tell them you saved anything."
