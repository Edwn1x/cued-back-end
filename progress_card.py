"""
The week at a glance: a small card of the goal's week against its target (build plan step 4.1).

state() turns week_progress.progress() and the goal on file into what the card shows:

  this week                                  4 days left
  swap the gatorade and sprite for zero versions
  [M][T][W][T][F][S][S]      one cell a day: a session, food logged, both, nothing logged, not yet
  2 of 3 sessions · food logged 3 of 4 days

A day with nothing logged is drawn as unknown (a dim cell), never as a miss. Days that have not
happened yet are outlined. Someone whose first change is not about training is not shown a
session count until they do one.

This module only builds the state and stat_card_image draws it. Nothing sends it yet: the
nightly recap (step 4.2) will.
"""
from __future__ import annotations

from datetime import date, timedelta

LETTERS = ("M", "T", "W", "T", "F", "S", "S")
KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def state(progress: dict, goal: dict | None, *, today: date) -> dict:
    """Pure: the card's state from a progress dict (week_progress.progress) and the goal record."""
    start = date.fromisoformat(progress["from"])
    s, f = progress["sessions"], progress["food"]
    week = (goal or {}).get("week") or {}
    measured = week.get("by") == progress["to"]            # the goal's own week, not a plain Mon-Sun
    cells = []
    for i in range(7):
        day = start + timedelta(days=i)
        key = KEYS[day.weekday()]
        if day > today:
            kind = "future"
        elif key in s["days"] and key in f["days"]:
            kind = "both"
        elif key in s["days"]:
            kind = "session"
        elif key in f["days"]:
            kind = "food"
        else:
            kind = "unknown"
        cells.append({"dow": LETTERS[day.weekday()], "state": kind, "today": day == today})
    focus = progress.get("focus")
    quiet_sessions = bool(focus) and "training" not in focus and s["target"] is None and s["done"] == 0
    stats = []
    if not quiet_sessions:
        stats.append({"value": f"{s['done']} of {s['target']}" if s["target"] is not None else str(s["done"]),
                      "label": "sessions" if (s["target"] is not None or s["done"] != 1) else "session"})
    stats.append({"value": f"{f['days_logged']} of {f['target']}" if f["target"] is not None else str(f["days_logged"]),
                  "label": "days of food logged" if (f["target"] is not None or f["days_logged"] != 1) else "day of food logged"})
    left = progress["days_left"]
    foot = "last day" if left == 0 else f"{left} day{'' if left == 1 else 's'} left"
    headline = (week.get("text") if measured else None) or "no target set for this week"
    # A target that runs past the week shown. Someone who signs up on a weekend gets a first week that ends the NEXT
    # Sunday, and it is the target they are already working on. Production 2026-12-06 (users 103 and 108): the night
    # after agreeing one, the card read "no target set for this week" with "last day" under it. Show their target,
    # and count the days to ITS end. The counts stay plain until the week lines up on Monday.
    if not measured and week.get("text") and week.get("by"):
        try:
            ends = date.fromisoformat(week["by"])
            if ends > date.fromisoformat(progress["to"]):
                headline = week["text"]
                togo = (ends - today).days
                foot = "last day" if togo <= 0 else f"{togo} day{'' if togo == 1 else 's'} left"
        except (TypeError, ValueError):
            pass
    sub = " · ".join(f"{x['value']} {x['label']}" for x in stats)
    return {"kind": "progress", "label": "this week", "foot": foot, "headline": headline, "cells": cells, "stats": stats,
            "available": True, "caption": "this week", "subcaption": f"{headline} · {sub}"}


def state_for(user_id: int, *, now=None) -> dict:
    """The card for a real user, read from their rows."""
    import goals
    import week_progress
    from models import get_session, User
    session = get_session()
    try:
        user = session.get(User, user_id)
        p = week_progress.progress(user, session, now=now)
        return state(p, goals.get(user) if goals.enabled() else None, today=week_progress._local_today(user, now))
    finally:
        session.close()
