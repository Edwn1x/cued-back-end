"""
A person's card in pounds or kilograms (CARD_UNITS_ENABLED).

Founder, 2026-12-27: "can we add some sort of way to switch between lb system and kg system". The card has an lb / kg
switch, and the choice is kept here, one fact per person:

    users.features_introduced["card_unit"] = "kg" | "lb"

Pounds are what is stored, always: every set row, every plan, every total on file, and everything the coach's tools
take and give. This module is the one place that knows about kilograms. What a person on kg is shown (their card, its
PR lines and bests, the bubble, the summary after a session, the story card) goes through show(); a weight they type
on the card comes back through store(). Nobody has chosen kg, or the build is off for them: nothing here changes a
number or a word.

    show(lb, unit)          the number as their card reads. For kg: a weight that is a quarter kilo (to within 0.01,
                            which is what a typed 61.25 comes back as after being stored in pounds to 2 decimals) is
                            that quarter; anything else is rounded to the nearest half, so a plan of 135 lb reads 61.
    store(value, unit, like)  a number typed in their unit, as pounds to 2 decimals. When `like` (pounds already on the
                            row: what was planned, or what they did) shows as that same number, it is `like` itself:
                            saving what the card already showed never changes the row or marks the set as edited.
"""
from __future__ import annotations

import math

UNITS = ("lb", "kg")
KEY = "card_unit"
LB_PER_KG = 2.20462262


def enabled(user=None) -> bool:
    """The switch is on this person's card. Takes a user or an id."""
    import trial
    return trial.on("CARD_UNITS_ENABLED", user)


def of(user) -> str:
    """'kg' when the build is on for them and they chose it; 'lb' for everyone else."""
    if user is None or not enabled(user):
        return "lb"
    feats = getattr(user, "features_introduced", None)
    return "kg" if isinstance(feats, dict) and feats.get(KEY) == "kg" else "lb"


def of_id(session, user_id) -> str:
    from models import User
    return of(session.get(User, user_id)) if user_id is not None else "lb"


def save(session, user, unit: str) -> bool:
    """Keep their choice. False when it is not a unit or the build is off for them. Commits."""
    from sqlalchemy.orm.attributes import flag_modified
    if unit not in UNITS or user is None or not enabled(user):
        return False
    feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
    feats[KEY] = unit
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()
    return True


def show(lb, unit: str = "lb"):
    """Pounds on file → the number in their unit (pounds come back as they are)."""
    if lb is None or unit != "kg":
        return lb
    kg = float(lb) / LB_PER_KG
    quarter = round(kg * 4) / 4
    out = quarter if abs(kg - quarter) < 0.01 else round(kg * 2) / 2
    if out == 0 and float(lb) > 0:
        out = 0.25               # a weight that is on the row never reads as none
    return out


def store(value, unit: str = "lb", like=None):
    """A number in their unit → pounds (to 2 decimals). `like`: pounds already on the row, one number or several; the
    first that shows as `value` is returned as it is."""
    if value is None or unit != "kg":
        return value
    v = float(value)
    for known in (like if isinstance(like, (list, tuple)) else (like,)):
        if known is not None and show(known, unit) == v:
            return float(known)
    return round(v * LB_PER_KG, 2)


def fmt(lb, unit: str = "lb") -> str:
    """A weight as the card writes it: '135', '62.5', never '135.0'. '' for no weight."""
    return "" if lb is None else f"{float(show(lb, unit)):g}"


def moved(lb, reps, unit: str = "lb") -> int:
    """What one done weight × reps set adds to the total in their unit: the weight as it is shown, times the reps,
    to a whole number (a half goes up, as the page's own arithmetic rounds it)."""
    w, r = float(lb or 0), int(reps or 0)
    if unit != "kg":
        return int(round(w * r))
    return int(math.floor(float(show(w, unit)) * r + 0.5))


def total(s: dict) -> tuple[int, str]:
    """(number, unit) of a finished session's total as its owner reads it, from workouts.summary.summarize()'s dict
    or a card state: kilograms when it was built for someone on kg, else the pounds it always was."""
    if s.get("unit") == "kg" and s.get("volume") is not None:
        return int(s["volume"]), "kg"
    return s.get("volume_lb") or 0, "lb"
