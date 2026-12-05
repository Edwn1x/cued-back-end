"""
Place and role profiles: data, read from profiles/.

A PLACE profile is what Cued knows about the world around a person: the gym, the dining halls,
the study spaces, the school system, the names people use. A ROLE profile is what a kind of
life brings with it: which inputs matter, what a busy week is. Both are files of facts. Adding
a campus is adding a file to profiles/places/; no code and no prompt changes (coach rework,
handoff update 6, change 1).

A profile decides what the coach starts with, never what it can reach, and it never carries a
rule of behaviour: validate_place / validate_role refuse any key outside the lists below and
any value that reads as an instruction.

Who gets which place:
  - a row with a declared place (person.py) gets that place: Berkeley's file, or the blank
    place carrying their school's name;
  - a row from before the declared fields existed gets Berkeley, exactly as it always has.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import person

PROFILES_DIR = Path(__file__).resolve().parent / "profiles"
PLACE_KEYS = frozenset({"id", "name", "short_name", "timezone", "weather", "search_location", "gyms", "dining", "study",
                        "lms", "health", "academic_calendar", "glossary", "capability_groups", "knowledge_doc"})
ROLE_KEYS = frozenset({"id", "name", "capability_groups", "inputs", "review_sections", "vocabulary"})
# A fact names a thing. An instruction tells someone what to do. Profiles hold the first kind only.
_INSTRUCTION = re.compile(r"\b(always|never|must|should|make sure|tell them|push them|don't|do not|remind them)\b", re.I)
_cache: dict = {}


def reload() -> None:
    _cache.clear()


def _load(kind: str) -> dict:
    if kind not in _cache:
        out = {}
        folder = PROFILES_DIR / kind
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            body = json.loads(path.read_text(encoding="utf-8"))
            out[body.get("id") or path.stem] = body
        _cache[kind] = out
    return _cache[kind]


def all_places() -> dict:
    return _load("places")


def all_roles() -> dict:
    return _load("roles")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _validate(body: dict, allowed: frozenset) -> list[str]:
    errors = [f"key not allowed in a profile: {k}" for k in sorted(set(body) - allowed)]
    if not body.get("id"):
        errors.append("a profile needs an id")
    errors += [f"reads as an instruction, not a fact: {s[:60]!r}" for s in _strings(body) if _INSTRUCTION.search(s)]
    return errors


def validate_place(body: dict) -> list[str]:
    return _validate(body, PLACE_KEYS)


def validate_role(body: dict) -> list[str]:
    return _validate(body, ROLE_KEYS)


_schools_cache: list | None = None
# Words that can sit around a school's name without making it a different school. "college" is not one of them:
# Cornell College is in Iowa. A name that needs it has its own alias ("harvard college", "pomona college").
_SCHOOL_FILLER = frozenset(
    "student students at the of a an i im m go going to attend attending freshman sophomore junior senior grad "
    "graduate undergrad undergraduate phd masters year first second third fourth 1st 2nd 3rd 4th class "
    "university univ school main campus".split())


def school_city(text) -> dict | None:
    """The table row ({name, city, lat, lng}) for a school as someone typed it, or None. An alias is matched as a
    whole phrase inside the text ("student at ucla"), and only when nothing but filler is left around it: "Cornell
    College", "Northeastern Illinois", "Texas A&M Corpus Christi" and "Penn State Harrisburg" are other places, and
    no guess is better than another city's weather. An `exact` alias only when it is the whole text ("mit", "rice")."""
    import logging
    global _schools_cache
    t = " ".join(re.sub(r"[^a-z0-9&]+", " ", str(text or "").lower()).split())
    if not t:
        return None
    if _schools_cache is None:
        try:
            with open(Path(__file__).resolve().parent / "profiles" / "schools.json", encoding="utf-8") as f:
                _schools_cache = json.load(f).get("schools") or []
        except Exception as e:  # noqa: BLE001 — no table means no guess, never an error
            logging.getLogger("cued.place_profiles").warning("SCHOOLS_TABLE_FAILED err=%s", e)
            _schools_cache = []
    for row in _schools_cache:
        if t in row.get("exact", ()) or t in row.get("aliases", ()):
            return row
        for a in sorted(row.get("aliases", ()), key=len, reverse=True):
            m = re.search(rf"(?<![a-z0-9&]){re.escape(a)}(?![a-z0-9&])", t)
            if m and all(w in _SCHOOL_FILLER or w.isdigit() for w in (t[:m.start()] + " " + t[m.end():]).split()):
                return row
    return None


def uses_berkeley(user) -> bool:
    """Whether Berkeley's data and defaults are this person's. A declared row: only when their place
    is Berkeley. A row with nothing declared: yes, as it always was."""
    if user is not None and person.away(user):
        return False                     # home for break, travelling: the campus is not where they are
    if user is None:
        return True
    if not person.declared(user):
        # Nothing declared, but a school on file (sign-ups before the form asked): the school decides. Four people
        # at other schools were being read as Berkeley (production 2026-12-05). No school on file: as it always was.
        import config
        school = (getattr(user, "school", None) or "").strip()
        if school and getattr(config, "ROLE_PLACE_FIELDS_ENABLED", True):
            return person.place_for("student", school) == "berkeley"
        return True
    return person.place(user) == "berkeley"


def place_for(user) -> dict:
    """This person's place profile. Never None: the blank place stands in, carrying the name of
    their school when they gave one."""
    places = all_places()
    if user is not None and person.declared(user):
        pid = person.place(user)
        if pid in places and pid not in ("other", "none"):
            return places[pid]
        raw = getattr(user, "place_id", None)
        if raw in places:                              # a campus added as a file: its id is on the row
            return places[raw]
        school = (getattr(user, "school", None) or "").strip() or None
        return {**places.get("blank", {"id": "blank"}), "name": school if "student" in person.roles(user) else None}
    if user is not None and not uses_berkeley(user) and not person.away(user):
        # nothing declared, but a school on file that is not Berkeley: the blank place with its name, not
        # Berkeley's gyms, dining and term dates
        return {**places.get("blank", {"id": "blank"}), "name": (getattr(user, "school", None) or "").strip() or None}
    return places.get("berkeley") or places.get("blank") or {"id": "blank", "name": None}


def roles_for(user) -> list[dict]:
    roles = all_roles()
    return [roles[r] for r in ("student", "working") if r in person.roles(user) and r in roles]


def web_search_tool(user) -> dict:
    """The web search tool for this person: localized to Berkeley only when Berkeley is their place."""
    from agent_tools import WEB_SEARCH_TOOL
    if uses_berkeley(user):
        return WEB_SEARCH_TOOL
    return {k: v for k, v in WEB_SEARCH_TOOL.items() if k != "user_location"}


def web_search_tool_for_id(user_id) -> dict:
    """The same, for a path that holds an id. Any failure gives the shared definition."""
    from agent_tools import WEB_SEARCH_TOOL
    if not user_id:
        return WEB_SEARCH_TOOL
    try:
        from models import get_session, User
        session = get_session()
        try:
            return web_search_tool(session.get(User, user_id))
        finally:
            session.close()
    except Exception:  # noqa: BLE001 — the search must never fail on this read
        return WEB_SEARCH_TOOL
