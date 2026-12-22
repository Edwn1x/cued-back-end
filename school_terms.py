"""school_terms — one school's term dates, looked up once from its own site and shared by every student there.

Founder, 2026-12-21: "cant we search it up and have it under the info for the school profile? that way other students
from the same school dont run into the same problem." Berkeley's dates are written into its place profile by hand.
Students at seven other schools (UC Merced, UC Irvine, NYU, UPenn, Brown, De Anza, Berkeley City College) had none:
a reminder set for the semester could not know the semester had ended, and the only other way in was asking each
student to confirm their own school's dates (school_calendar.py), one person at a time.

A school here is one row (models.School), keyed by its official web domain, so "UC Merced" and "University of
California, Merced" are one school: the first name is looked up, the lookup lands on ucmerced.edu, and every later
spelling that lands there joins as another name.

  calendar_for(user)    the shared calendar for their school (goal_horizon reads it after Berkeley's profile and a
                        calendar the person confirmed themselves)
  refresh_due()         daily: schools of active students with no dates, or whose dates are running out, get
                        looked up (a few a day)
  lookup(name)          a bounded research run: web search + reading pages, ending in save_dates or not_found. Code
                        keeps only dates read on the school's own site, in this run, that pass the same checks a
                        student's confirmed dates pass (school_calendar._clean).

SCHOOL_TERMS_ENABLED off = nothing is looked up and nothing is read.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import config

logger = logging.getLogger("cued.school_terms")

LOOKUPS_PER_RUN = 3
RETRY_NOT_FOUND_DAYS = 14
REFRESH_WHEN_LAST_TERM_ENDS_WITHIN = timedelta(days=45)
REFRESH_EVERY = timedelta(days=120)
MAX_STEPS = 10
BROWSER_WAIT = timedelta(minutes=6)


def enabled() -> bool:
    return bool(getattr(config, "SCHOOL_TERMS_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def name_key(name: str | None) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"^the ", "", " ".join(s.split()))
    return s


def official_host(url: str) -> str | None:
    """The host when it is a school's own site (.edu, or an academic domain abroad), else None."""
    host = (urlparse(url or "").hostname or "").lower()
    return host if re.search(r"(\.edu|\.ac\.[a-z]{2}|\.edu\.[a-z]{2})$", host) else None


def school_domain(host: str) -> str:
    """ucmerced.edu from registrar.ucmerced.edu; ox.ac.uk from www.ox.ac.uk."""
    parts = host.split(".")
    keep = 3 if len(parts) >= 3 and parts[-2] in ("ac", "edu") else 2
    return ".".join(parts[-keep:])


# ── reading ──────────────────────────────────────────────────────────────────

def _school_row(session, user_or_name):
    from models import School
    key = name_key(user_or_name if isinstance(user_or_name, str) else getattr(user_or_name, "school", None))
    if not key:
        return None
    hits = [r for r in session.query(School).all() if key in (r.aliases or [])]   # a handful of rows
    return next((r for r in hits if r.status == "ok"), hits[0] if hits else None)


def calendar_for(user) -> dict | None:
    if not enabled() or not getattr(user, "school", None):
        return None
    from models import get_session
    session = get_session()
    try:
        row = _school_row(session, user)
        cal = row.academic_calendar if row and row.status == "ok" else None
        return cal if isinstance(cal, dict) and cal.get("terms") else None
    finally:
        session.close()


# ── looking it up ────────────────────────────────────────────────────────────

READ_PAGE_TOOL = {
    "name": "read_page",
    "description": "Open one page (or PDF) and read it.",
    "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
}
SAVE_DATES_TOOL = {
    "name": "save_dates",
    "description": ("Save the dates you READ on the school's own academic calendar page (its registrar or "
                    "official calendar, on its own .edu site). The current term and the next one, with finals "
                    "when given, and the breaks between."),
    "input_schema": {"type": "object", "properties": {
        "official_name": {"type": "string", "description": "the school's full name, e.g. 'University of California, Merced'"},
        "source_url": {"type": "string", "description": "the page you read the dates on"},
        "terms": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string", "description": "'fall semester', 'winter quarter', 'spring semester'"},
            "starts": {"type": "string", "description": "YYYY-MM-DD, first day of the term (or of classes)"},
            "ends": {"type": "string", "description": "YYYY-MM-DD, the last day of finals"},
            "finals_start": {"type": "string"}, "finals_end": {"type": "string"}},
            "required": ["name", "starts", "ends"]}},
        "breaks": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"}},
            "required": ["name", "from", "to"]}}},
        "required": ["official_name", "source_url", "terms"]},
}
NOT_FOUND_TOOL = {
    "name": "not_found",
    "description": "You could not find the dates on the school's own site.",
    "input_schema": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]},
}

_PROMPT = ("Find the academic calendar of the school a student calls \"{name}\" and save its term dates. Today is "
           "{today}. Use the school's OWN site only (its registrar or official academic calendar, on its .edu domain), "
           "never a third-party site, and never dates from memory: read the page, then save what it says. Save the "
           "regular term that is on now (or just ended) and the next one or two, with finals and the breaks between "
           "them. A term is one most students take (fall and spring semesters, or fall, winter and spring quarters); "
           "an optional winter session or summer session is NOT a term, the time it covers is a break. Name each break "
           "in a few words ('winter break'). If the name could be more than one school, or you can't find the official "
           "calendar, call not_found.")


def lookup(name: str, *, user_id: int | None = None) -> dict:
    """{"ok": True, "domain", "official_name", "calendar"} or {"ok": False, "reason"}. Never raises."""
    import school_calendar
    import webfetch
    from agent_loop import _join_text
    from llm_client import make_client
    from place_profiles import web_search_tool
    today = date.today()
    tools = [web_search_tool(None), READ_PAGE_TOOL, SAVE_DATES_TOOL, NOT_FOUND_TOOL]
    messages = [{"role": "user", "content": _PROMPT.format(name=name, today=today.isoformat())}]
    read: set[str] = set()
    browsers = 0
    client = make_client()
    try:
        for _ in range(MAX_STEPS):
            resp = client.messages.create(model=config.AGENT_LOOP_MODEL, max_tokens=6000, thinking={"type": "adaptive"},
                                          output_config={"effort": "medium"}, tools=tools, messages=messages)
            if user_id:
                try:
                    from cost_tracking import track
                    track(user_id, "school_terms.lookup", config.AGENT_LOOP_MODEL, resp)
                except Exception:  # noqa: BLE001
                    pass
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if not uses:
                return {"ok": False, "reason": "no answer: " + (_join_text(resp.content) or "")[:120]}
            results = []
            for b in uses:
                ti = b.input or {}
                if b.name == "not_found":
                    return {"ok": False, "reason": str(ti.get("reason") or "not found")[:200]}
                if b.name == "save_dates":
                    src = str(ti.get("source_url") or "")
                    host = official_host(src)
                    why = (None if host else "that page is not on the school's own site (.edu): find the official one")
                    if not why and src.rstrip("/") not in read:
                        why = "read that page with read_page first, then save what it says"
                    if not why:
                        try:
                            cal = school_calendar._clean(ti, today)
                        except ValueError as e:
                            why = str(e)
                    if why:
                        results.append({"type": "tool_result", "tool_use_id": b.id, "content": f"error: {why}"})
                        continue
                    return {"ok": True, "domain": school_domain(host), "calendar": cal,
                            "official_name": " ".join(str(ti.get("official_name") or name).split())[:120]}
                if b.name == "read_page":
                    url = str(ti.get("url") or "")
                    res = webfetch.fetch_page(url)
                    if res.ok:
                        read.update(u.rstrip("/") for u in (res.url, res.final_url) if u)
                        content = webfetch.render_for_model(res)
                    else:
                        seen = None
                        if official_host(url) and browsers < 2:      # a real browser, at most twice a lookup
                            browsers += 1
                            seen = _read_in_browser(url, user_id=user_id)
                        if seen:
                            read.add(url.rstrip("/"))
                            content = f"(read in a real browser; the dates as they appear on {url})\n\n{seen}"
                        else:
                            content = webfetch.render_for_model(res)
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": content})
            messages += [{"role": "assistant", "content": resp.content}, {"role": "user", "content": results}]
        return {"ok": False, "reason": "ran out of steps"}
    except Exception as e:  # noqa: BLE001
        logger.warning("SCHOOL_TERMS_LOOKUP_FAILED name=%r err=%s", name, e)
        return {"ok": False, "reason": e.__class__.__name__}


_BROWSER_BRIEF = ("Open {url} in the browser (it blocks plain downloads, so use the real browser) and copy out its "
                  "academic calendar: every term with its first day of classes, last day of instruction, finals dates "
                  "and last day, and every break or holiday, exactly as the page writes them, with the year. Copy, "
                  "don't summarize or fill gaps. If the page will not open or has no dates, say so in one line.")


def _read_in_browser(url: str, *, user_id: int | None = None) -> str | None:
    """A school page that turns away plain downloads, read in the coach's own computer's browser. The worker copies
    the dates out; None when the computer is off, the page will not open, or it takes too long. Blocks up to
    BROWSER_WAIT: only the daily sweep calls this."""
    import time
    import computer
    if not (config.COMPUTER_ENABLED and computer.configured()):
        return None
    sid = None
    try:
        client = computer._client()
        sid = client.beta.sessions.create(
            agent=config.COMPUTER_AGENT_ID, environment_id=config.COMPUTER_ENVIRONMENT_ID,
            title=f"cued school dates {urlparse(url).hostname}", metadata={"cued_job": "school_terms"},
            extra_body={"budget": {"type": "limit", "max_list_cost": {
                "amount": str(int(config.COMPUTER_JOB_BUDGET_CENTS)), "currency": "USD"}}}).id
        client.beta.sessions.events.send(session_id=sid, events=[
            {"type": "user.message", "content": [{"type": "text", "text": _BROWSER_BRIEF.format(url=url)}]}])
        deadline = _utcnow() + BROWSER_WAIT
        while _utcnow() < deadline:
            time.sleep(10)
            got = computer.poll(sid)
            if got["state"] == "stopped":
                text = (got.get("report") or "").strip()
                logger.info("SCHOOL_TERMS_BROWSER url=%s chars=%d", url, len(text))
                return text if len(text) > 80 and re.search(r"\b20\d\d\b", text) else None
        computer.interrupt(sid)
        logger.info("SCHOOL_TERMS_BROWSER_TIMEOUT url=%s", url)
        return None
    except Exception as e:  # noqa: BLE001
        logger.warning("SCHOOL_TERMS_BROWSER_FAILED url=%s err=%s", url, e.__class__.__name__)
        return None
    finally:
        if sid and user_id:
            computer._record_cost(user_id, sid, {})


def remember(name: str, found: dict) -> None:
    """Keep a lookup's result: on the school's row (made, or joined by this spelling), or as not found."""
    from models import get_session, School
    key = name_key(name)
    session = get_session()
    try:
        row = _school_row(session, name)
        if found.get("ok"):
            same = session.query(School).filter(School.domain == found["domain"]).first()
            if same is not None and row is not None and row is not same:
                if row.domain.startswith("unknown:"):
                    session.delete(row)                    # a spelling not found before: it is this school
                else:
                    row.aliases = [a for a in (row.aliases or []) if a != key]
            row = same or row
            if row is None:
                row = School(domain=found["domain"], aliases=[])
                session.add(row)
            row.domain, row.name = found["domain"], found["official_name"]
            row.academic_calendar = {**found["calendar"], "system": "looked up", "checked": date.today().isoformat()}
            row.source_url, row.status, row.note = found["calendar"].get("source"), "ok", None
        else:
            if row is None:
                row = School(domain=f"unknown:{key}"[:120], name=name[:120], aliases=[])
                session.add(row)
            if row.status != "ok":                         # a good calendar is never replaced by a failed refresh
                row.status, row.note = "not_found", found.get("reason")
        row.aliases = sorted(set(row.aliases or []) | {key, name_key(row.name)})
        row.checked_at = _utcnow()
        session.commit()
        logger.info("SCHOOL_TERMS_SAVED name=%r domain=%s status=%s", name, row.domain, row.status)
    finally:
        session.close()


def _needs_lookup(row, today: date) -> bool:
    if row is None:
        return True
    age = _utcnow() - (row.checked_at or datetime(2000, 1, 1))
    if row.status != "ok":
        return age > timedelta(days=RETRY_NOT_FOUND_DAYS)
    ends = max((date.fromisoformat(t["ends"]) for t in (row.academic_calendar or {}).get("terms") or []), default=today)
    return ends - today < REFRESH_WHEN_LAST_TERM_ENDS_WITHIN or age > REFRESH_EVERY


def refresh_due() -> int:
    """Daily: look up the schools of active students that have no dates on file, or whose dates are running out."""
    if not enabled():
        return 0
    import goal_horizon
    import place_profiles
    from models import get_session, User
    session = get_session()
    try:
        since = _utcnow() - timedelta(days=30)
        names: dict[str, tuple[str, int]] = {}
        for u in session.query(User).filter(User.archived_at.is_(None), User.school.isnot(None)).all():
            if not u.school.strip() or (u.last_active_at and u.last_active_at < since):
                continue
            if not goal_horizon._is_student(u) or (place_profiles.place_for(u) or {}).get("academic_calendar"):
                continue                                   # Berkeley's dates are in its profile
            names.setdefault(name_key(u.school), (u.school.strip(), u.id))
        today = date.today()
        due = [(n, uid) for k, (n, uid) in sorted(names.items()) if _needs_lookup(_school_row(session, n), today)]
    finally:
        session.close()
    done = 0
    for name, uid in due[:LOOKUPS_PER_RUN]:
        found = lookup(name, user_id=uid)
        remember(name, found)
        done += 1
        logger.info("SCHOOL_TERMS_LOOKUP name=%r ok=%s %s", name, found.get("ok"), found.get("domain") or found.get("reason"))
    return done
