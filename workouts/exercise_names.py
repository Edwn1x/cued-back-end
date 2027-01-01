"""
Which exercise a name is: the one place code decides it.

A name links to an exercise in the library (the templates in workouts/templates.py) only when it IS that exercise:
its name ("lat pulldown"), its id read as words ("incline db press"), or a whole alias written down in ALIASES
("ohp", "back squat"). Before comparing, case, punctuation and plural endings are set aside: "Lat Pull-downs" is
"lat pulldown". Nothing else links. A word inside a longer name never
pulls it onto a library lift: "incline walk" is not the incline dumbbell press, "ring dip" is not the chair dip,
"ring row" is not the barbell row, "bulgarian split squat" is not the squat. Before 2026-12-30 a list of single hint
words did exactly that (workouts/templates.NAME_HINTS), and four other places kept lists of their own.

A name that does not link is the person's own exercise. It keeps their words on the card, is stored under an id
made from those words (templates.exercise_id), has no demo video, and its weight comes from their own history of
it or is left for them and the coach.

Code that needs a RELATED lift, to estimate a starting weight for a movement it has never seen them do, does that
as its own step and never renames anything: workouts/calibrate.family_for_slug and workouts/routine._starting_load.

The coach's word on a name wins over all of the above, for that person (2026-12-30). When code has a name wrong for
someone ("db bench" is their dumbbell bench press; their "calf raise" is a seated machine, not the library's), the
coach fixes it with the fix_exercise_match tool (workouts/exercise_links.py). The fix is kept on users.exercise_links,
{key(name): {"id", "label", ...}}, and every lookup here that is given those links reads them first (coach_link).
"""

from __future__ import annotations

import re

# Whole names that are a library exercise under another name. Matched only as the WHOLE name, after the same
# normalising as everything else (so plurals and punctuation need no entry of their own). Only a name that cannot be
# another movement belongs here: "bench" is the bench press, but "dumbbell bench" is not, and "row" could be any row.
ALIASES: dict[str, str] = {
    # bench press
    "bench": "bench_press", "flat bench": "bench_press", "flat bench press": "bench_press",
    "barbell bench": "bench_press", "barbell bench press": "bench_press",
    # incline dumbbell press
    "incline dumbbell press": "incline_db_press", "dumbbell incline press": "incline_db_press",
    "incline dumbbell bench press": "incline_db_press",
    # chest flies and presses on a stack
    "cable flye": "cable_fly", "cable crossover": "cable_fly", "pec dec": "pec_deck",
    "machine chest press": "chest_press_machine",
    # triceps
    "triceps pushdown": "tricep_pushdown", "tricep pressdown": "tricep_pushdown", "triceps pressdown": "tricep_pushdown",
    "tricep pulldown": "tricep_pushdown", "rope pushdown": "tricep_pushdown",
    "overhead triceps extension": "overhead_tricep_extension", "skull crusher": "skullcrusher",
    # deadlifts
    "rdl": "romanian_deadlift", "conventional deadlift": "deadlift", "barbell deadlift": "deadlift", "dl": "deadlift",
    # rows and pulldowns
    "bent over row": "barbell_row", "bent over barbell row": "barbell_row", "barbell bent over row": "barbell_row",
    "bb row": "barbell_row", "seated row": "seated_cable_row", "cable row": "seated_cable_row",
    "lat pull down": "lat_pulldown", "pulldown": "lat_pulldown", "cable face pull": "face_pull",
    "rope face pull": "face_pull",
    # curls
    "bb curl": "barbell_curl", "db curl": "dumbbell_curl", "dumbbell bicep curl": "dumbbell_curl",
    "dumbbell biceps curl": "dumbbell_curl", "dumbbell hammer curl": "hammer_curl", "db hammer curl": "hammer_curl",
    # shoulders
    "ohp": "overhead_press", "military press": "overhead_press", "barbell overhead press": "overhead_press",
    "machine shoulder press": "shoulder_press_machine", "dumbbell lateral raise": "lateral_raise",
    "db lateral raise": "lateral_raise", "side lateral raise": "lateral_raise", "dumbbell front raise": "front_raise",
    "rear delt flye": "rear_delt_fly",
    # legs
    "back squat": "squat", "barbell squat": "squat", "barbell back squat": "squat", "leg ext": "leg_extension",
    "standing calf raise": "calf_raise", "bodyweight squat": "air_squat",
    # bodyweight
    "push up": "pushup", "pike push up": "pike_pushup", "diamond push up": "diamond_pushup", "bench dip": "chair_dip",
}


def _singular(w: str) -> str:
    if len(w) <= 2:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"                      # flies → fly
    if w.endswith(("sses", "ches", "shes", "xes")):
        return w[:-2]                            # presses → press, crunches → crunch
    if w.endswith(("ss", "us")):
        return w                                 # press, (no "u" plural)
    if w.endswith("s"):
        return w[:-1]                            # rows → row, triceps → tricep
    return w


def key(name: str | None) -> str:
    """A name as it is compared: lowercase words, every other character a space, plural endings off. "Lat
    Pull-Downs" → "lat pull down". Two names are the same name when their keys are equal. A note in brackets is
    part of the name ("dead hang (jug)" is not "dead hang (20 mm edge)")."""
    words = re.findall(r"[a-z0-9]+", str(name or "").lower())
    return " ".join(_singular(w) for w in words)


def _without_note(label: str) -> str:
    return re.sub(r"\([^()]*\)", " ", label)


_INDEX: dict[str, str] | None = None


def _index() -> dict[str, str]:
    """{key: library id}: every library exercise by its name (with and without the library's own note in brackets:
    "plank (sec)" and "plank") and by its id read as words, then ALIASES. When two library exercises share a name
    ("calf raise" is the gym one and the bodyweight one), the first in the library's order keeps it (the gym days
    come first)."""
    global _INDEX
    if _INDEX is None:
        from workouts.templates import _all_templates
        out: dict[str, str] = {}
        for day in _all_templates():
            for t in day:
                for k in (key(t.label), key(_without_note(t.label)), key(t.slug.replace("_", " "))):
                    if k:
                        out.setdefault(k, t.slug)
        for alias, slug in ALIASES.items():
            out.setdefault(key(alias), slug)
        _INDEX = out
    return _INDEX


def catalog_slug(name: str | None) -> str | None:
    """The library exercise this name IS (see the module's docstring), or None: then it is their own exercise."""
    k = key(name)
    return _index().get(k) if k else None


def is_catalog(slug: str | None) -> bool:
    """The id is a library exercise's (not one made from a person's own words)."""
    return bool(slug) and slug in _ids()


_IDS: frozenset | None = None


def _ids() -> frozenset:
    global _IDS
    if _IDS is None:
        _IDS = frozenset(_index().values())
    return _IDS


def on_card(name: str | None, rows, links: dict | None = None) -> str | None:
    """The id of the row on an open card this name is, from rows [(id, label)]: the same name as the row's label or
    id, or the library exercise the row is. None when no row is that exercise; a name is never placed on a row that
    only shares a word with it ("leg press wide" is not the card's "leg press"). With their `links`, a name the coach
    fixed is the row of the exercise it was fixed to, and no longer the library lift code would have taken it for."""
    k = key(name)
    if not k:
        return None
    hit = coach_link(name, links)
    from workouts.templates import exercise_id
    ids = (hit["id"],) if hit else (catalog_slug(name), exercise_id(name))
    for slug, label in rows or []:
        if k in (key(label), key((slug or "").replace("_", " "))) or slug in ids:
            return slug
    return None


# ─── the coach's fixes, per person (workouts/exercise_links.py writes them) ──────────────────────────────────────

def coach_link(name: str | None, links: dict | None) -> dict | None:
    """The coach's fix for this name, from one person's users.exercise_links, or None. {"id": the exercise the name
    is for them, "label": the name it shows as (None: their own words), ...}."""
    if not links:
        return None
    k = key(name)
    hit = links.get(k) if k and isinstance(links, dict) else None
    return hit if isinstance(hit, dict) and hit.get("id") else None


def links_of(user) -> dict:
    """users.exercise_links as a dict ({} when there are none, or for no user)."""
    v = getattr(user, "exercise_links", None) if user is not None else None
    return dict(v) if isinstance(v, dict) else {}


def links_for(user_id: int | None, session=None) -> dict:
    """users.exercise_links for one person, read on its own (for code that has their id and not their row)."""
    if not user_id:
        return {}
    from models import User, get_session
    own = session is None
    s = get_session() if own else session
    try:
        v = s.query(User.exercise_links).filter(User.id == user_id).scalar()
    except Exception:  # noqa: BLE001 — a lookup that cannot read the fixes answers as it did before them
        return {}
    finally:
        if own:
            s.close()
    return dict(v) if isinstance(v, dict) else {}


def own_id(name: str | None) -> str | None:
    """The id a name is stored under as their OWN exercise: its words (templates.exercise_id), and never a library
    lift's id. "calf raise" taken off the library's calf raise for someone cannot be "calf_raise", the library's
    id, so it is "calf_raise_own"."""
    from workouts.templates import exercise_id
    s = exercise_id(name)
    if s and is_catalog(s):
        s = exercise_id(f"{key(name)} own")
    return s
