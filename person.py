"""
Role and place: what a person told us about their life, stored, and read in one place.

Two axes (coach rework, handoff update 6). ROLE is the kind of life: student, working, both or
neither. PLACE is the world around them: Berkeley (the one campus Cued has data for), another
school or city ("other"), or no campus at all ("none"). Both are DECLARED: they come from the
sign-up form's own answers, never guessed from wording. NULL means not on file.

Every "is this a student / is this a Berkeley student" question in the app is answered here for
a row that has a declared kind. A row from before 2026-12-04 has none, and its callers keep the
text reading they had (connect_offers.is_student and friends), unchanged.

Facts only. Nothing in this module decides how the coach behaves.
"""
from __future__ import annotations

import re

import config

KINDS = ("student", "working", "both", "other")
_ROLES = {"student": frozenset({"student"}), "working": frozenset({"working"}),
          "both": frozenset({"student", "working"}), "other": frozenset()}
PLACES = ("berkeley", "other", "none")
ADULT_AGE = 18

# Berkeley by the names people type for the university...
_BERKELEY_RE = re.compile(r"\b(?:uc ?berkeley|ucb|berkeley|cal)\b", re.I)
# ...and the schools that carry the word and are not it.
_NOT_UC_BERKELEY_RE = re.compile(
    r"\b(?:city college|community college|high ?school|highschool|middle ?school|college prep|"
    r"berkeley college|cal ?(?:poly|state|tech|arts|lutheran|baptist|maritime))\b|\bcsu\b", re.I)


def clean_kind(raw) -> str | None:
    """The form's value, or None for anything it never sends."""
    kind = str(raw or "").strip().lower()
    return kind if kind in KINDS else None


def place_for(kind: str | None, school: str | None) -> str | None:
    """The place a sign-up resolves to. A student who names no school is unknown (None): asked
    later, never assumed."""
    if kind not in KINDS:
        return None
    name = " ".join(str(school or "").split())
    if kind in ("working", "other") and not name:
        return "none"
    if not name:
        return None
    if _BERKELEY_RE.search(name) and not _NOT_UC_BERKELEY_RE.search(name):
        return "berkeley"
    return "other"


def declared(user) -> bool:
    """True when this row carries the form's own choice and the stored fields are in use."""
    if not getattr(config, "ROLE_PLACE_FIELDS_ENABLED", True):
        return False
    return getattr(user, "occupation_kind", None) in KINDS


def roles(user) -> frozenset:
    """{'student'}, {'working'}, both or neither. Empty for a row with nothing declared."""
    return _ROLES.get(getattr(user, "occupation_kind", None), frozenset())


def place(user) -> str | None:
    """berkeley | other | none, or None when it is not known."""
    p = getattr(user, "place_id", None)
    if p in PLACES:
        return p
    return "other" if p else None          # a campus that has its own profile file is still not Berkeley


def away(user) -> bool:
    """They are somewhere other than their usual place right now (where.py)."""
    try:
        import where
        return where.current(user) is not None
    except Exception:  # noqa: BLE001
        return False


def is_college_student(user) -> bool:
    """A declared student who is an adult: the campus and school-system surfaces are for them.
    Under 18 is a student too, at a school those surfaces are not built for."""
    if "student" not in roles(user):
        return False
    age = getattr(user, "age", None)
    return not (isinstance(age, int) and age < ADULT_AGE)


def at_berkeley(user) -> bool:
    return is_college_student(user) and place(user) == "berkeley"


def other_school_name(user) -> str | None:
    """For a declared college student who is not known to be at Berkeley: the school they named,
    or a plain stand-in when they named none. None for a Berkeley student or a non-student."""
    if not is_college_student(user) or place(user) == "berkeley":
        return None
    return (getattr(user, "school", None) or "").strip() or "their school"
