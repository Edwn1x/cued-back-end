"""
What the school calendar says about THIS week (and the next one), as a fact beside the day's events.

Founder's own thread, 2026-12-10: the morning briefing listed "discussion at 12:30, CS70 at 3:30 and seminar at 6,
and the CS70 quiz is tomorrow at 4" during Reading/Review/Recitation week. The events are real rows: a synced
calendar keeps repeating a lecture until the semester's last day, and nothing told the coach that formal classes
had ended the Friday before. Corrected ("It's RRR week"), it made up a reason ("those were last week's classes").
The same week a user said "this week is berkeley's dead week/rrr week" (12-07, user 56) and another asked whether
the gym is open over winter break (12-09, user 120).

The dates are data in the place profile's academic_calendar (formal_classes_end, reading_week, finals, the gap
between terms, named breaks). This module only says what those dates mean for the days in front of the coach. It
does not hide or drop any event: the coach reads the calendar and this note together and decides what is on.

Who gets it (founder, 2026-12-10: "this fact should only apply to the people with the uc berkeley profile since
this is only a berkeley thing"): only a student whose place profile carries the calendar, which today is
Berkeley. Term dates another school's student confirmed (school_calendar.py) still aim their goal dates, but they
do not produce this note.

SCHOOL_WEEK_FACT_ENABLED off = no note.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

import config

logger = logging.getLogger("cued.school_week")

LOOK_AHEAD_DAYS = 7          # the UPCOMING EVENTS block shows the next 7 days


def enabled() -> bool:
    return bool(getattr(config, "SCHOOL_WEEK_FACT_ENABLED", False))


def _d(iso) -> date:
    return date.fromisoformat(str(iso))


def _span(a: date, b: date) -> str:
    return f"{a.strftime('%a %b')} {a.day} to {b.strftime('%a %b')} {b.day}"


def periods(cal: dict | None) -> list[dict]:
    """Every stretch the calendar names when regular classes are not meeting: [{from, to, name, means}]."""
    if not cal:
        return []
    out = []
    terms = sorted(cal.get("terms") or [], key=lambda t: t["starts"])
    for t in terms:
        try:
            rw, ended = t.get("reading_week"), t.get("formal_classes_end")
            if rw:
                a, b = _d(rw[0]), _d(rw[1])
                out.append({"from": a, "to": b, "name": "reading/review week (RRR week, 'dead week')",
                            "means": ("formal classes ended " + (f"{_d(ended).strftime('%a %b')} {_d(ended).day}" if ended else "the week before")
                                      + ", so lectures, discussions, labs and seminars that repeat on their calendar are "
                                        "most likely not meeting (some sections run optional review sessions)")})
            f = t.get("finals") or ([t["finals_start"], t["finals_end"]] if t.get("finals_start") and t.get("finals_end") else None)
            if f:
                out.append({"from": _d(f[0]), "to": _d(f[1]), "name": "finals week",
                            "means": "regular classes do not meet; only the exams and due dates on their calendar apply"})
        except Exception as e:  # noqa: BLE001 — one malformed term must not hide the others
            logger.warning("SCHOOL_WEEK_TERM_SKIPPED term=%s err=%s", t.get("id") or t.get("name"), e)
    for a, b in zip(terms, terms[1:]):
        try:
            gap_from, gap_to = _d(a["ends"]) + timedelta(days=1), _d(b.get("instruction_starts") or b["starts"]) - timedelta(days=1)
            if gap_to > gap_from:
                out.append({"from": gap_from, "to": gap_to, "name": f"the break before {b['name']}",
                            "means": "no classes; repeating class events on their calendar are not meeting, and campus "
                                     "places often run shorter hours"})
        except Exception:  # noqa: BLE001
            continue
    for br in cal.get("breaks") or []:
        try:
            out.append({"from": _d(br["from"]), "to": _d(br["to"]), "name": br["name"],
                        "means": "no classes those days"})
        except Exception:  # noqa: BLE001
            continue
    return sorted(out, key=lambda p: p["from"])


def _profile_calendar(user) -> dict | None:
    """The calendar written into this student's place profile (Berkeley's). Not a calendar they confirmed for
    another school: this note is only for the place whose weeks we have entered ourselves."""
    import goal_horizon
    import place_profiles
    if not goal_horizon._is_student(user):
        return None
    cal = (place_profiles.place_for(user) or {}).get("academic_calendar")
    return cal if isinstance(cal, dict) and cal.get("terms") else None


def note(user, today: date) -> str | None:
    """The lines for the coach's context, or None when the calendar has nothing to say about the next week."""
    if not enabled():
        return None
    try:
        cal = _profile_calendar(user)
        if not cal:
            return None
        horizon = today + timedelta(days=LOOK_AHEAD_DAYS)
        lines = []
        for p in periods(cal):
            if p["to"] < today or p["from"] > horizon:
                continue
            when = "NOW, " if p["from"] <= today else "COMING, "
            lines.append(f"- {when}{p['name']}, {_span(p['from'], p['to'])}: {p['means']}.")
        if not lines:
            return None
        return ("## THEIR SCHOOL'S CALENDAR THIS WEEK (from the school's published calendar; their own calendar does "
                "not know this, so a repeating class can still be listed on a day it is not held)\n" + "\n".join(lines)
                + "\nRead the events below with this in mind: an exam, a due date or a one-off event still stands; a class "
                  "that only repeats may not. If it matters and you are not sure a class is meeting, ask them.")
    except Exception as e:  # noqa: BLE001 — a note must never break a turn
        logger.warning("SCHOOL_WEEK_NOTE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
