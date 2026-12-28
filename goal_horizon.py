"""
The date a goal aims at, reasoned (build plan step 2.2).

Founder, 2026-12-04: "since its almost the end of the semester, it can go with 'by the start of
spring semester' but that would only actually give like a month and a half, so instead it should
reason that in this case a clear better deadline would be end of next semester."

suggest() returns the next natural endpoint that leaves real runway, and shows its work so the
coach can say the reasoning out loud:

  - an event the person names wins, however near (the helper says how little runway that is)
  - a student whose place has term dates on file: the first term end at least MIN_RUNWAY_WEEKS
    away; nearer ones are listed as skipped, with the weeks they would have left
  - anyone else: the end of the month about three and a half months out, and for a student the
    question worth asking ("when does ur term end") so the coach can do better than a default

It also gives the one-month mark with what sits between now and then (finals, a break), and the
Sunday that ends their first full week. Pure: dates in, dates out. The term dates are data in the
place profile (profiles/places/*.json, academic_calendar), entered from the school's own calendar.
"""
from __future__ import annotations

from datetime import date, timedelta

MIN_RUNWAY_WEEKS = 10
DEFAULT_DAYS = 105                 # about three and a half months
TERM_QUESTION = "when does your term end (and are you on semesters or quarters)"
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december")


def _d(iso: str) -> date:
    return date.fromisoformat(iso)


def _weeks(a: date, b: date) -> int:
    return max(0, (b - a).days // 7)


def _is_student(user) -> bool:
    import person
    if person.declared(user):
        return "student" in person.roles(user)
    try:
        from connect_offers import is_student
        return bool(is_student(user))
    except Exception:  # noqa: BLE001
        return False


def _calendar(user) -> dict | None:
    """The academic calendar of this person's place, when they are a student and one is on file."""
    if not _is_student(user):
        return None
    try:
        import place_profiles
        cal = (place_profiles.place_for(user) or {}).get("academic_calendar")
    except Exception:  # noqa: BLE001
        cal = None
    if not (isinstance(cal, dict) and cal.get("terms")):
        try:
            import school_calendar           # another school: the dates they confirmed, when on file
            cal = school_calendar.stored(user)
        except Exception:  # noqa: BLE001
            cal = None
    if not (isinstance(cal, dict) and cal.get("terms")):
        try:
            import school_terms              # dates read once on their school's own site, shared by its students
            cal = school_terms.calendar_for(user)
        except Exception:  # noqa: BLE001
            cal = None
    return cal if isinstance(cal, dict) and cal.get("terms") else None


def _month_end(day: date) -> date:
    nxt = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def _default_endpoint(today: date) -> tuple[date, str]:
    target = today + timedelta(days=DEFAULT_DAYS)
    end = _month_end(target)
    if (end - today).days > 124:                      # past four months: the end of the month before
        end = date(target.year, target.month, 1) - timedelta(days=1)
    return end, f"end of {MONTHS[end.month - 1]}"


def _between(cal: dict | None, start: date, end: date) -> list[str]:
    """What the school calendar puts between two dates: finals, the gap between terms, a recess."""
    if not cal:
        return []
    out = []
    terms = sorted(cal.get("terms") or [], key=lambda t: t["starts"])
    for t in terms:
        f = t.get("finals")
        if f and _d(f[0]) <= end and _d(f[1]) >= start:
            out.append(f"finals {_d(f[0]).strftime('%b %-d')} to {_d(f[1]).strftime('%b %-d')}")
    for a, b in zip(terms, terms[1:]):
        gap_from, gap_to = _d(a["ends"]) + timedelta(days=1), _d(b["starts"]) - timedelta(days=1)
        if gap_from <= end and gap_to >= start and gap_to > gap_from:
            out.append(f"break between terms, {gap_from.strftime('%b %-d')} to {gap_to.strftime('%b %-d')}")
    for br in cal.get("breaks") or []:
        if _d(br["from"]) <= end and _d(br["to"]) >= start:
            out.append(f"{br['name']} {_d(br['from']).strftime('%b %-d')} to {_d(br['to']).strftime('%b %-d')}")
    return out


def suggest(user, today: date, *, event_name: str | None = None, event_date: str | None = None) -> dict:
    """The endpoint to propose and the reasoning behind it. Raises ValueError on an event date
    that is unreadable or not in the future."""
    cal = _calendar(user)
    skipped: list[dict] = []
    ask = None
    if event_date or event_name:
        try:
            by = _d(str(event_date))
        except Exception:
            raise ValueError("event_date must be YYYY-MM-DD") from None
        if by <= today:
            raise ValueError("event_date is not in the future")
        label = (event_name or "").strip() or "the date they named"
        weeks = _weeks(today, by)
        why = f"they named it. {weeks} weeks of runway" + (
            ", which is short: size the goal to what fits in that time" if weeks < MIN_RUNWAY_WEEKS else "")
    else:
        by = label = None
        if cal:
            for t in sorted(cal["terms"], key=lambda t: t["ends"]):
                end = _d(t["ends"])
                if end <= today:
                    continue
                name = f"end of {t['name']}"
                if _weeks(today, end) >= MIN_RUNWAY_WEEKS:
                    by, label = end, name
                    break
                skipped.append({"label": name, "by": end.isoformat(), "weeks": _weeks(today, end)})
        if by is None:
            # No term on file far enough out (no calendar, or the last one entered has passed).
            by, label = _default_endpoint(today)
            skipped = [] if not cal else skipped
            if _is_student(user):
                ask = TERM_QUESTION
            why = "no term dates on file for them, so about three and a half months out"
            if cal:
                why = "their school's calendar on file does not reach that far, so about three and a half months out"
        else:
            why = f"{_weeks(today, by)} weeks of runway"
            if skipped:
                s = skipped[-1]
                why = (f"{s['label']} is only {s['weeks']} weeks away ({_d(s['by']).strftime('%b %-d')}), too soon to "
                       f"change much, so the one after it: {why}")
        weeks = _weeks(today, by)

    month_by = min(today + timedelta(days=30), by)
    # The Sunday that ends their first FULL week: this coming Sunday, or the one after when fewer
    # than five days are left in this one.
    to_sunday = (6 - today.weekday()) % 7
    week_one_by = today + timedelta(days=to_sunday if to_sunday >= 5 else to_sunday + 7)
    return {
        "by": by.isoformat(), "label": label, "weeks": weeks, "why": why, "skipped": skipped, "ask": ask,
        "month_by": month_by.isoformat(), "before_month_mark": _between(cal, today, month_by),
        "week_one_by": min(week_one_by, by).isoformat(),
        "before_the_date": _between(cal, today, by),
    }


def describe(h: dict) -> str:
    """The suggestion as the few lines a tool result gives the coach."""
    lines = [f"aim for: {h['label']} ({_d(h['by']).strftime('%a %b %-d, %Y')}), {h['weeks']} weeks out. {h['why']}."]
    for s in h["skipped"]:
        lines.append(f"passed over: {s['label']} ({s['weeks']} weeks out).")
    lines.append(f"one-month mark: {_d(h['month_by']).strftime('%a %b %-d')}"
                 + (f". between now and then: {'; '.join(h['before_month_mark'])}" if h["before_month_mark"] else "") + ".")
    lines.append(f"end of week one: {_d(h['week_one_by']).strftime('%a %b %-d')}.")
    if h["ask"]:
        try:
            import school_calendar
            lookup = school_calendar.enabled()
        except Exception:  # noqa: BLE001
            lookup = False
        if lookup:
            lines.append("no term dates on file for their school. Do not ask them when the semester ends: look up the "
                         "school's own academic calendar (web_search, then fetch_page), tell them the two dates that "
                         "matter in one line and ask if that is right, then save_term_dates after their yes.")
        else:
            lines.append(f"worth asking before you settle the date: {h['ask']}.")
    return "\n".join(lines)
