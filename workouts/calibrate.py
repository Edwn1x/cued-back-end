"""
Starting loads calibrated to the person, not the template.

Live 2026-09-15 (user 33): a 5'0", 137 lb woman who had never trained got the
generic push card — bench 135 × 5 — and did 35. Users 32 and 43 opened a
first card with the same fixed numbers and abandoned it. The template defaults
(bench 135, squat 155, deadlift 185) are one man's novice numbers; everyone got
them.

This module answers "what should the FIRST card say for THIS person" in three
layers, strongest first:

  1. What they've told us or logged for THAT lift (users.lift_anchors — stated
     numbers via set_lift_anchors / onboarding capture — or a completed set).
     Converted to the template's rep target with Epley.
  2. Their level on a RELATED lift: bench history scales incline / fly / pushdown,
     a stated squat scales leg press / leg curl / calf raise. Each loaded movement
     belongs to one of five families (bench, ohp, row, squat, deadlift); the
     family's estimated 1RM comes from the strongest evidence in it, and the
     accessory is a fixed fraction of it.
  3. Strength standards from the profile: 1RM as a fraction of bodyweight by sex
     and training level (untrained / novice / intermediate / advanced ≈ the
     signup radio none / beginner / intermediate / advanced), then the working
     load for the template's reps, then a first-session buffer — start lighter
     than you think.

Loads are always plate-loadable: barbell lifts round to 5 and never below the
bar (45); dumbbells to 5 per hand; stacks and sleds to 5 / 10. A user with NO
profile at all (no sex, no bodyweight) keeps the template default — the old
behaviour, now the explicit fallback rather than the rule.
"""

from __future__ import annotations

import logging
import config
import re
from datetime import datetime, timezone

from workouts.prs import epley_1rm

logger = logging.getLogger("cued.workouts")

BAR = 45.0
FIRST_SESSION_FACTOR = 0.9          # standards are "can do"; the first card should feel doable
DEFAULT_BODYWEIGHT = {"male": 170.0, "female": 140.0}
_LEVELS = ("untrained", "novice", "intermediate", "advanced")
_EXPERIENCE_TO_LEVEL = {"none": "untrained", "beginner": "novice", "intermediate": "intermediate", "advanced": "advanced"}

# Estimated 1RM as a fraction of bodyweight, by sex and level (rounded from the
# usual population strength standards). Families: the barbell lift each accessory
# hangs off. Unknown sex → the mean of the two.
_STANDARDS: dict[str, dict[str, tuple[float, float, float, float]]] = {
    "bench":    {"male": (0.50, 0.75, 1.00, 1.50), "female": (0.25, 0.40, 0.60, 0.85)},
    "squat":    {"male": (0.65, 1.00, 1.40, 1.90), "female": (0.45, 0.70, 1.05, 1.45)},
    "deadlift": {"male": (0.90, 1.25, 1.75, 2.25), "female": (0.55, 0.85, 1.25, 1.65)},
    "ohp":      {"male": (0.35, 0.50, 0.70, 0.90), "female": (0.20, 0.30, 0.45, 0.60)},
    "row":      {"male": (0.45, 0.65, 0.90, 1.15), "female": (0.30, 0.45, 0.65, 0.85)},
}

# slug → (family, fraction, unit). fraction=None: the lift IS the family's barbell
# movement, working load = Epley(1RM, reps). Otherwise the working load at the
# template's reps is `fraction × family 1RM` (already a working-set number — an
# accessory's rep target doesn't move it much). unit: rounding + floor class.
#   barbell → 5 lb, floor 45 · dumbbell → 5 lb per hand, floor 5
#   stack   → 5 lb, floor 10  · sled → 10 lb, floor 45
_LIFTS: dict[str, tuple[str, float | None, str]] = {
    # bench family
    "bench_press": ("bench", None, "barbell"),
    "incline_db_press": ("bench", 0.28, "dumbbell"),
    "cable_fly": ("bench", 0.15, "stack"),
    "pec_deck": ("bench", 0.45, "stack"),
    "tricep_pushdown": ("bench", 0.30, "stack"),
    "skullcrusher": ("bench", 0.30, "barbell_light"),
    "overhead_tricep_extension": ("bench", 0.22, "dumbbell"),
    # ohp family
    "overhead_press": ("ohp", None, "barbell"),
    "lateral_raise": ("ohp", 0.12, "dumbbell"),
    "front_raise": ("ohp", 0.12, "dumbbell"),
    "rear_delt_fly": ("ohp", 0.15, "dumbbell"),
    # row family (pull)
    "barbell_row": ("row", None, "barbell"),
    "lat_pulldown": ("row", 0.80, "stack"),
    "seated_cable_row": ("row", 0.70, "stack"),
    "face_pull": ("row", 0.25, "stack"),
    "barbell_curl": ("row", 0.35, "barbell_light"),
    "hammer_curl": ("row", 0.20, "dumbbell"),
    "preacher_curl": ("row", 0.30, "barbell_light"),
    # squat family
    "squat": ("squat", None, "barbell"),
    "leg_press": ("squat", 1.50, "sled"),
    "leg_curl": ("squat", 0.30, "stack"),
    "leg_extension": ("squat", 0.40, "stack"),
    # machine counterparts (templates.MACHINE_TEMPLATES)
    "chest_press_machine": ("bench", 0.80, "stack"),
    "shoulder_press_machine": ("ohp", 0.80, "stack"),
    "dumbbell_curl": ("row", 0.15, "dumbbell"),
    "cable_curl": ("row", 0.30, "stack"),
    "calf_raise": ("squat", 0.60, "sled"),
    # deadlift family
    "deadlift": ("deadlift", None, "barbell"),
    "romanian_deadlift": ("deadlift", 0.65, "barbell"),
}

# Unknown movements (a pasted routine's own slugs) get the generic starting load
# scaled by how the user's profile compares to the man the defaults were written
# for (male novice) — an untrained woman's "shoulder press 30" becomes 15, not 30.
_REFERENCE = ("male", "novice")

_UNIT_STEP = {"barbell": 5.0, "barbell_light": 5.0, "dumbbell": 5.0, "stack": 5.0, "sled": 10.0}
_UNIT_FLOOR = {"barbell": BAR, "barbell_light": 20.0, "dumbbell": 5.0, "stack": 10.0, "sled": BAR}

# Name hints for movements outside _LIFTS (custom routine slugs): family for the
# layer-2 scale. Longest hint wins.
_FAMILY_HINTS: list[tuple[str, str]] = [
    ("romanian", "deadlift"), ("rdl", "deadlift"), ("hip_thrust", "deadlift"), ("sumo", "deadlift"), ("deadlift", "deadlift"),
    ("leg_press", "squat"), ("hack", "squat"), ("goblet", "squat"), ("bulgarian", "squat"), ("split_squat", "squat"),
    ("lunge", "squat"), ("leg_ext", "squat"), ("leg_curl", "squat"), ("hamstring", "squat"), ("calf", "squat"), ("squat", "squat"),
    ("shoulder_press", "ohp"), ("arnold", "ohp"), ("lateral", "ohp"), ("front_raise", "ohp"), ("rear_delt", "ohp"),
    ("reverse_fly", "ohp"), ("upright", "ohp"), ("shrug", "ohp"), ("overhead_press", "ohp"), ("ohp", "ohp"), ("military", "ohp"),
    ("incline", "bench"), ("decline", "bench"), ("chest", "bench"), ("pec", "bench"), ("fly", "bench"), ("crossover", "bench"),
    ("skull", "bench"), ("pushdown", "bench"), ("tricep", "bench"), ("kickback", "bench"), ("bench", "bench"), ("press", "bench"),
    ("pulldown", "row"), ("pullover", "row"), ("lat", "row"), ("curl", "row"), ("row", "row"), ("face_pull", "row"),
]


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ─── profile → level / sex / bodyweight ──────────────────────────────────────

def profile_of(user) -> dict:
    """{"sex": male|female|None, "level": one of _LEVELS, "bodyweight": lbs or None,
    "age": int|None, "blind": bool}. blind == no sex AND no bodyweight → the
    caller keeps the template default."""
    g = (getattr(user, "gender", None) or "").strip().lower()
    sex = "male" if g == "male" else "female" if g == "female" else None
    bw = getattr(user, "weight_lbs", None)
    try:
        bw = float(bw) if bw else None
    except (TypeError, ValueError):
        bw = None
    if bw is not None and not (60 <= bw <= 500):
        bw = None
    exp = (getattr(user, "experience", None) or "").strip().lower()
    level = _EXPERIENCE_TO_LEVEL.get(exp, "novice")
    age = getattr(user, "age", None)
    try:
        age = int(age) if age else None
    except (TypeError, ValueError):
        age = None
    return {"sex": sex, "level": level, "bodyweight": bw, "age": age, "blind": sex is None and bw is None}


def _age_factor(age: int | None) -> float:
    if not age:
        return 1.0
    if age >= 60:
        return 0.75
    if age >= 50:
        return 0.85
    if age >= 40:
        return 0.92
    return 1.0


def standard_1rm(family: str, sex: str | None, level: str, bodyweight: float | None, *, age: int | None = None) -> float:
    """Population-standard estimated 1RM for a family, from the profile."""
    li = _LEVELS.index(level if level in _LEVELS else "novice")
    table = _STANDARDS[family]
    if sex in table:
        ratio = table[sex][li]
    else:
        ratio = (table["male"][li] + table["female"][li]) / 2.0
    bw = bodyweight or (DEFAULT_BODYWEIGHT[sex] if sex in DEFAULT_BODYWEIGHT else 155.0)
    return ratio * bw * _age_factor(age)


def working_load_from_1rm(one_rm: float, reps: int) -> float:
    """Epley inverse: the load you can do for `reps`."""
    if reps <= 0:
        return one_rm
    return one_rm / (1.0 + reps / 30.0)


def round_load(x: float, unit: str, *, evidence: bool = False) -> float:
    """Plate-loadable. `evidence` = derived from a weight they stated or lifted: no
    unit floor then (a person who benches 35 on a fixed bar gets 35, not the 45 bar)."""
    step = _UNIT_STEP.get(unit, 5.0)
    floor = step if evidence else _UNIT_FLOOR.get(unit, 5.0)
    return max(floor, step * round(x / step))


def family_for_slug(slug: str) -> str | None:
    if slug in _LIFTS:
        return _LIFTS[slug][0]
    s = (slug or "").lower()
    for hint, fam in sorted(_FAMILY_HINTS, key=lambda h: -len(h[0])):
        if hint in s:
            return fam
    return None


def unit_for_slug(slug: str, default_weight: float, plate_step: float) -> str:
    if slug in _LIFTS:
        return _LIFTS[slug][2]
    s = (slug or "").lower()
    if any(k in s for k in ("db", "dumbbell", "hammer", "lateral", "raise", "arnold", "goblet", "bulgarian", "lunge", "kickback")):
        return "dumbbell"
    if any(k in s for k in ("leg_press", "hack", "sled", "calf")):
        return "sled"
    if any(k in s for k in ("cable", "machine", "pulldown", "pushdown", "extension", "curl_machine", "pec", "fly", "face_pull", "seated", "lat_")):
        return "stack"
    if plate_step >= 10 or default_weight >= 95:
        return "barbell"
    return "barbell_light" if default_weight >= 40 else "dumbbell"


# ─── evidence: anchors + history ─────────────────────────────────────────────

def anchors_of(user) -> dict[str, dict]:
    """users.lift_anchors validated: {slug: {"weight": float, "reps": int, ...}}."""
    raw = getattr(user, "lift_anchors", None)
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for slug, v in raw.items():
        if not isinstance(v, dict):
            continue
        try:
            w, r = float(v.get("weight") or 0), int(v.get("reps") or 5)
        except (TypeError, ValueError):
            continue
        if w > 0 and r > 0:
            out[str(slug)] = {**v, "weight": w, "reps": r}
    return out


def _history_best(session, user_id: int, slug: str, *, verified_only: bool = False) -> tuple[float, int] | None:
    """Best completed (weight, reps) for a slug across card sessions and legacy rows.

    `verified_only` (the FAMILY inference): a set tapped through at the planned number on
    a lift we had only GUESSED is a confirmed guess, not evidence of their strength — live
    2026-10-14 (user 53) one seated-row set ticked at the swap's default 15 lb re-anchored
    the whole row family, and her next card opened lat pulldown at 15 (the profile had
    said 65). A set counts as verified when they touched the number (actual ≠ planned),
    typed it (source text), or the lift has done sets across two or more sessions (the
    second session repeats the number on purpose). Typed legacy rows always count."""
    from models import SetLog, WorkoutSession, Workout, active
    from workouts.templates import slug_for_name
    best: tuple[float, int] | None = None
    q = (session.query(SetLog.actual_weight, SetLog.actual_reps, SetLog.planned_weight, SetLog.source,
                       SetLog.session_id)
         .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
         .filter(WorkoutSession.user_id == user_id, SetLog.exercise == slug, SetLog.done.is_(True), SetLog.warmup.isnot(True),
                 SetLog.actual_weight.isnot(None), SetLog.actual_reps.isnot(None)))
    rows = q.all()
    repeated = len({sid for *_x, sid in rows}) >= 2
    for w, r, planned, src, _sid in rows:
        if verified_only and not repeated:
            touched = planned is None or float(w or 0) != float(planned or 0)
            if not touched and (src or "") != "text":
                continue
        if w and r and (best is None or epley_1rm(float(w), int(r)) > epley_1rm(*best)):
            best = (float(w), int(r))
    rows = (active(session, Workout, user_id=user_id).filter(Workout.exercises.isnot(None))
            .order_by(Workout.date.desc(), Workout.id.desc()).limit(30).all())
    for wk in rows:
        for e in (wk.exercises or []):
            if not isinstance(e, dict) or not e.get("weight") or not e.get("reps"):
                continue
            if slug_for_name(e.get("name")) == slug or str(e.get("slug") or "") == slug:
                try:
                    cand = (float(e["weight"]), int(e["reps"]))
                except (TypeError, ValueError):
                    continue
                if cand[0] > 0 and cand[1] > 0 and (best is None or epley_1rm(*cand) > epley_1rm(*best)):
                    best = cand
    return best


def family_1rm_evidence(session, user, family: str) -> tuple[float, str] | None:
    """The family's estimated 1RM from the strongest evidence in it: a completed
    set or a stated anchor on any lift of the family, mapped back to the family
    barbell lift through the accessory fraction. → (1rm, "history"|"anchor") or None."""
    anchors = anchors_of(user)
    cands: list[tuple[float, str]] = []
    for slug, (fam, frac, _unit) in _LIFTS.items():
        if fam != family:
            continue
        ev: list[tuple[tuple[float, int], str]] = []
        if session is not None and getattr(user, "id", None):
            h = _history_best(session, user.id, slug, verified_only=True)
            if h:
                ev.append((h, "history"))
        a = anchors.get(slug)
        if a:
            ev.append(((a["weight"], a["reps"]), "anchor"))
        for (w, r), src in ev:
            if frac is None:
                cands.append((epley_1rm(w, r), src))
            elif frac > 0:
                cands.append((w / frac, src))       # accessory working load → family 1RM
    if not cands:
        return None
    # history beats a stated number when both exist; within a source, the strongest lift.
    cands.sort(key=lambda c: (c[1] == "history", c[0]), reverse=True)
    return cands[0]


# ─── the answer ──────────────────────────────────────────────────────────────

def calibrated_load(session, user, slug: str, reps: int, default_weight: float, plate_step: float) -> tuple[float, str]:
    """(planned_weight, source) for a loaded lift with no direct history.
    source ∈ anchor | family | profile | template."""
    if default_weight == 0:
        return 0.0, "template"
    prof = profile_of(user)
    unit = unit_for_slug(slug, default_weight, plate_step)
    fam = family_for_slug(slug)
    known = _LIFTS.get(slug)
    frac = known[1] if known else None

    # 1. a stated anchor for THIS lift
    a = anchors_of(user).get(slug)
    if a:
        return round_load(working_load_from_1rm(epley_1rm(a["weight"], a["reps"]), reps), unit, evidence=True), "anchor"

    # 2. a related lift's evidence
    if fam:
        ev = family_1rm_evidence(session, user, fam)
        if ev:
            one_rm, _src = ev
            if known and frac is not None:
                return round_load(frac * one_rm, unit, evidence=True), "family"
            if known:
                return round_load(working_load_from_1rm(one_rm, reps), unit, evidence=True), "family"
            # custom slug in a known family: scale the generic default by evidence vs. standard
            std = standard_1rm(fam, prof["sex"], prof["level"], prof["bodyweight"], age=prof["age"])
            ref = standard_1rm(fam, _REFERENCE[0], _REFERENCE[1], DEFAULT_BODYWEIGHT["male"])
            evidence = max(0.4 * std, min(2.5 * std, one_rm))     # sanity-clamped around their standard
            return round_load(default_weight * evidence / ref, unit), "family"

    # 3. the profile (no stats at all → template default, the old behaviour)
    if prof["blind"]:
        return float(default_weight), "template"
    if known:
        std = standard_1rm(fam, prof["sex"], prof["level"], prof["bodyweight"], age=prof["age"])
        raw = (frac * std) if frac is not None else working_load_from_1rm(std, reps)
        return round_load(raw * FIRST_SESSION_FACTOR, unit), "profile"
    fam_for_scale = fam or "bench"
    std = standard_1rm(fam_for_scale, prof["sex"], prof["level"], prof["bodyweight"], age=prof["age"])
    ref = standard_1rm(fam_for_scale, _REFERENCE[0], _REFERENCE[1], DEFAULT_BODYWEIGHT["male"])
    return round_load(default_weight * (std / ref) * FIRST_SESSION_FACTOR, unit), "profile"


def has_any_lift_evidence(session, user) -> bool:
    """True once the user has told us or logged ANY loaded lift."""
    if anchors_of(user):
        return True
    if session is None or not getattr(user, "id", None):
        return False
    from models import SetLog, WorkoutSession, Workout, active
    q = (session.query(SetLog.id).join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
         .filter(WorkoutSession.user_id == user.id, SetLog.done.is_(True), SetLog.actual_weight > 0))
    if session.query(q.exists()).scalar():
        return True
    rows = (active(session, Workout, user_id=user.id).filter(Workout.exercises.isnot(None))
            .order_by(Workout.date.desc()).limit(30).all())
    return any(isinstance(e, dict) and e.get("weight") and e.get("reps") for wk in rows for e in (wk.exercises or []))


# ─── stated anchors ("i bench 135") ─────────────────────────────────────────

_ANCHOR_ALIASES: list[tuple[str, str]] = [
    ("bench", "bench_press"), ("squat", "squat"), ("deadlift", "deadlift"), ("dl", "deadlift"),
    ("ohp", "overhead_press"), ("overhead press", "overhead_press"), ("shoulder press", "overhead_press"),
    ("military press", "overhead_press"), ("row", "barbell_row"), ("barbell row", "barbell_row"),
    ("rdl", "romanian_deadlift"), ("romanian", "romanian_deadlift"), ("leg press", "leg_press"),
    ("incline", "incline_db_press"), ("pulldown", "lat_pulldown"), ("curl", "barbell_curl"),
]


def anchor_slug(name: str) -> str | None:
    """Free text → an anchor-able slug (the family barbell lifts + a few common accessories)."""
    from workouts.templates import slug_for_name
    n = (name or "").strip().lower()
    if not n:
        return None
    if n in _LIFTS:
        return n
    # A variant is not the base lift (live 2026-12-13, user 108: "bulgarian split squat 40" went on file as her
    # squat, over the 60 she had just said). Same blocker words routine capture uses for its aliases.
    from workouts.routine import _ALIAS_BLOCKERS
    words = set(re.findall(r"[a-z]+", n))
    words |= {w[:-1] for w in words if w.endswith("s")}

    def _variant_of(slug: str) -> bool:
        return bool((words & _ALIAS_BLOCKERS) - set(slug.split("_")))
    s = slug_for_name(n)
    if s in _LIFTS and not _variant_of(s):
        return s
    for hint, slug in sorted(_ANCHOR_ALIASES, key=lambda h: -len(h[0])):
        if hint in n and not _variant_of(slug):
            return slug
    return None


def _own_slugs(user_id: int) -> dict[str, str]:
    """{slug: label} for every exercise on their own saved routine (users.custom_templates)."""
    try:
        from models import get_session, User
        from workouts.templates import custom_templates_for
        session = get_session()
        try:
            u = session.get(User, user_id)
            days = custom_templates_for(u) if u else {}
        finally:
            session.close()
        return {e.slug: e.label for rows in (days or {}).values() for e in rows}
    except Exception:  # noqa: BLE001
        return {}


def _own_slug(name: str, own: dict[str, str], *, exact: bool = False) -> str | None:
    """A lift on their own routine (2026-12-13, user 108: hip abduction and cable kickbacks were on her leg day
    and her stated weights for them were dropped). exact: the same slug, singular or plural; else word overlap
    that points at one exercise only."""
    if not own or not name.strip():
        return None
    from workouts.routine import _slugify

    def _sing(slug: str) -> str:
        return "_".join(w[:-1] if w.endswith("s") and len(w) > 3 else w for w in slug.split("_"))
    slug = _slugify(name)
    by_sing = {_sing(k): k for k in own}
    if slug in own or _sing(slug) in by_sing:
        return slug if slug in own else by_sing[_sing(slug)]
    if exact:
        return None
    from workouts.routine import _ALIAS_BLOCKERS
    words = set(_sing(slug).split("_"))
    hits = [k for k in own if words and (words <= set(_sing(k).split("_")) or set(_sing(k).split("_")) <= words)
            and not ((words & _ALIAS_BLOCKERS) - set(_sing(k).split("_")))]      # a front squat is not their squat
    return hits[0] if len(hits) == 1 else None


def set_anchors(user_id: int, items: list[dict], *, source: str) -> dict:
    """Store stated lifts on users.lift_anchors. items: [{"exercise","weight","reps"?}].
    Reps default to 5 (a "working weight"). Returns {"saved": {slug: "135×5"}, "rejected": [...]}."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    saved: dict[str, str] = {}
    rejected: list[str] = []
    clean: dict[str, dict] = {}
    own = _own_slugs(user_id)
    for it in items or []:
        if not isinstance(it, dict):
            continue
        name = str(it.get("exercise") or "")
        slug = _own_slug(name, own, exact=True) or anchor_slug(name) or _own_slug(name, own)
        try:
            w = float(it.get("weight") or 0)
            r = int(it.get("reps") or 5)
        except (TypeError, ValueError):
            w, r = 0.0, 0
        if not slug or w <= 0 or r <= 0 or w > 1000 or r > 30:
            rejected.append(str(it.get("exercise") or "?"))
            continue
        clean[slug] = {"weight": w, "reps": r, "source": source, "at": _utcnow().isoformat()}
        saved[slug] = f"{w:g}×{r}"
    if not clean:
        return {"saved": {}, "rejected": rejected}
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return {"error": "user not found"}
        merged = dict(u.lift_anchors or {})
        merged.update(clean)
        u.lift_anchors = merged
        flag_modified(u, "lift_anchors")
        session.commit()
    finally:
        session.close()
    return {"saved": saved, "rejected": rejected}


# Onboarding has no tools, so a stated lift in a reply is caught in code. Precision
# over recall: a stating form only ("i bench 135", "my squat is 185", "bench 135 for 5",
# "squat: 185x5"), never a goal ("wanna bench 225", "get my squat to 2 plates").
_ANCHOR_LIFT_WORDS = r"(?P<lift>bench|squat|deadlift|dl|ohp|overhead press|shoulder press|military press|barbell row|row|rdl|leg press|incline)"
# A number that is NOT a load: "open 24 hours", "45 min", "3 sets", "6pm", "500m" …
_NOT_A_LOAD = (r"(?!\s*(?:hours?|hrs?|mins?|minutes?|days?|weeks?|months?|years?|times|sets?|%|percent|"
               r"am\b|pm\b|cal\b|g\b|m\b|km\b|k\b|degrees?|°|th\b|st\b|nd\b|rd\b|o'?clock))")
_LOAD_TAIL = (r"(?<![\d])(?P<w>\d{2,3})\s*(?:lbs?|pounds?)?"
              r"(?:\s*(?:x|×|for)\s*(?P<r>\d{1,2})(?:\s*reps?)?)?(?![\d])" + _NOT_A_LOAD)
# Strict (onboarding capture, any message): lift word → a few known connectors → the number.
_STATED_ANCHOR_RE = re.compile(
    r"(?<![a-z])(?:i|my|current|currently)?\s*" + _ANCHOR_LIFT_WORDS +
    r"(?:es|s|'s|s'|ing)?(?:\s*(?::|is|was|at|around|about|like|currently|usually|rn|lwk|=|~))*\s*" + _LOAD_TAIL,
    re.IGNORECASE)
# Loose (the ANSWER to a first-card ask, where a lift number is what was asked for): anything
# short and digit-free may sit between the lift word and the number — "bench pr on flat bench
# was 185lb for 1", "squat, lwk i'm stuck between 135 and 150" (live 2026-10-05, user 48: the
# strict form read nothing, the turn fell to the model, and the card lost its setup mode).
_LOOSE_ANCHOR_RE = re.compile(
    r"(?<![a-z])" + _ANCHOR_LIFT_WORDS + r"(?:es|s|'s|s'|ing)?[^\d.!?\n]{0,30}?" + _LOAD_TAIL,
    re.IGNORECASE)
# "but i can do like 135 for 10" — a bare load WITH reps in a later clause belongs to the
# lift just named (loose mode only; reps required so a stray number never becomes a lift).
_BARE_LOAD_RE = re.compile(
    r"(?<![\d])(?P<w>\d{2,3})\s*(?:lbs?|pounds?)?\s*(?:x|×|for)\s*(?P<r>\d{1,2})(?:\s*reps?)?(?![\d])" + _NOT_A_LOAD,
    re.IGNORECASE)
# "between 135 and 150" / "135-150" / "135 to 150" → the midpoint, to the nearest 5.
_RANGE_RE = re.compile(
    r"(?:\b(?:between|from)\s+(?P<a>\d{2,3})\s+(?:and|to|or)\s+(?P<b>\d{2,3})\b"
    r"|(?<![\d])(?P<c>\d{2,3})\s*(?:-|–|to)\s*(?P<d>\d{2,3})(?![\d])(?!\s*(?:reps?|x|×|am\b|pm\b|min)))",
    re.IGNORECASE)
# A clause about a MAX ("my pr is 185", "maxed 225") with no reps stated is a 1-rep number,
# not a ~5-rep working weight (else a 185 max would seed a 185×5 card).
_MAX_WORDS_RE = re.compile(r"\b(pr|prs|max|maxed|maxes|1\s?rm|one[- ]rep|all[- ]time|best ever)\b", re.IGNORECASE)
_GOAL_WORDS_RE = re.compile(r"\b(want|wanna|goal|get to|hit|reach|hoping|trying to|one day|eventually|someday|target)\b", re.IGNORECASE)


def _collapse_ranges(text: str) -> str:
    def _mid(m):
        a = m.group("a") or m.group("c")
        b = m.group("b") or m.group("d")
        lo, hi = int(a), int(b)
        if 20 <= lo <= 900 and lo < hi <= lo + 100:
            return str(int((lo + hi) / 2 / 5.0 + 0.5) * 5)   # midpoint to the nearest 5, halves up
        return m.group(0)
    return _RANGE_RE.sub(_mid, text)


def parse_stated_anchors(text: str, *, loose: bool = False) -> list[dict]:
    """"i bench 135 and squat 185 for 5" → [{"exercise": "bench", "weight": 135}, {..., "reps": 5}].
    A clause carrying a goal word yields nothing (precision-biased). A range collapses to its
    midpoint; a max/PR clause without reps is a 1-rep number. `loose` (the first-card ask's
    answer) also accepts a short digit-free gap before the number and a bare "W for R" in a
    following clause as the lift just named."""
    out: list[dict] = []
    if not text:
        return out
    text = _collapse_ranges(text)
    rx = _LOOSE_ANCHOR_RE if loose else _STATED_ANCHOR_RE
    last_lift: str | None = None
    for clause in re.split(r"[.!?\n;]|,\s*(?:and|but)\s+|\band\b", text):
        if _GOAL_WORDS_RE.search(clause):
            continue
        maxish = bool(_MAX_WORDS_RE.search(clause))
        found = False
        for m in rx.finditer(clause):
            lift, w, r = m.group("lift"), int(m.group("w")), m.group("r")
            if 20 <= w <= 900 and anchor_slug(lift):
                item = {"exercise": lift, "weight": w}
                if r:
                    item["reps"] = int(r)
                elif maxish:
                    item["reps"] = 1
                out.append(item)
                last_lift, found = lift, True
        if loose and not found and last_lift:
            for m in _BARE_LOAD_RE.finditer(clause):
                w, r = int(m.group("w")), int(m.group("r"))
                if 20 <= w <= 900:
                    out.append({"exercise": last_lift, "weight": w, "reps": r})
    return out


# "I've never done any exercises using a bar", "no barbell", "scared of the bar", "machines
# only", "mainly machine exercises" — a stated preference for no barbell work. A "protein bar"
# is not a bar.
_MACHINES_ONLY_RE = re.compile(
    r"(?:\bnever (?:done|used|touched|tried|lifted|do|use)\b[^.!?,]{0,40}?(?:a |the )?(?<!protein )(?<!granola )(?<!candy )(?<!snack )(?<!energy )bar(?:bell)?s?\b"
    r"|\bno (?:bar|barbell)s?\b(?! tab)"
    r"|\b(?:scared|afraid|nervous|wary) of (?:the |a )?bar(?:bell)?s?\b"
    r"|\b(?:not|aren'?t|ain'?t|isn'?t) (?:really )?comfortable (?:with|using|on) (?:a |the )?bar(?:bell)?s?\b"
    r"|\b(?:don'?t|dont|do not|won'?t|wont) (?:want|wanna|like) (?:to )?(?:use |using |touch |do )?(?:a |the )?bar(?:bell)?s?\b"
    r"|\bmachines? only\b"
    r"|\b(?:only|just|mainly|mostly|stick(?:ing)? to|stay(?:ing)? on|prefer|rather (?:do|use|stick to)) (?:the |do |doing |use |using )?machines?\b)",
    re.I)
_EQUIPMENT_OVERRIDABLE = {None, "", "full_gym", "home_gym", "gym"}


def wants_machines_only(text: str) -> bool:
    return bool(_MACHINES_ONLY_RE.search(text or ""))


def maybe_capture_equipment_preference(user_id: int, text: str, *, source: str) -> str | None:
    """Code trigger: a text that says no-barbell / machines-only flips users.equipment to
    "machines" (templates.MACHINE_TEMPLATES) so every card from here on is machine-based,
    not just the one-off the coach replans. Only a gym-equipment row is overridden (a
    bodyweight user stays bodyweight). Returns the new value or None. Live 2026-10-17
    (user 40): "never done any exercises using a bar" → the barbell full-body card."""
    if not getattr(config, "EQUIPMENT_PREFERENCE_CAPTURE_ENABLED", True) or not wants_machines_only(text):
        return None
    from models import get_session, User
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return None
        cur = (user.equipment or "").strip().lower()
        if cur not in _EQUIPMENT_OVERRIDABLE:
            return None
        user.equipment = "machines"
        session.commit()
        logger.info("EQUIPMENT_PREFERENCE_CAPTURED user=%s from=%r to=machines source=%s text=%r",
                    user_id, cur, source, (text or "")[:60])
        return "machines"
    finally:
        session.close()


def maybe_capture_stated_anchors(user_id: int, text: str, *, source: str) -> dict | None:
    """Code trigger for tool-less surfaces (onboarding). Returns set_anchors' result or None."""
    items = parse_stated_anchors(text)
    if not items:
        return None
    return set_anchors(user_id, items, source=source)


# The first-card ask, remembered: when start_workout_session refuses a trained user's
# first card and asks for their numbers, the day is parked here so the ANSWER sends
# the card in code. Live 2026-09-23 (3/3): the model saved the anchors and replied
# "got it" without calling start_workout_session again — offering the tool wasn't
# enough; the second half of the ask has to be code's. Lives inside lift_anchors
# under a reserved key (anchors_of() skips it: no weight).
_PENDING_KEY = "_pending_card"
PENDING_CARD_TTL_S = 3 * 3600


def set_pending_card(user_id: int, template_key: str, *, setup: bool = False, rows: list | None = None,
                     title: str | None = None) -> None:
    """Park the day whose card the ask's answer will send. `setup` = the ask came from
    the onboarding setup step (workouts/card_setup.py), so the card goes out in setup
    mode (framing + 'tap it now' intro + tour). `rows` = the list the coach wrote for this
    card (see pending_rows): kept, so the answer sends that list and not the day's defaults.
    `title` = the name the coach gave the card (see pending_title): kept with it."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return
        merged = dict(u.lift_anchors or {})
        merged[_PENDING_KEY] = {"key": template_key, "at": _utcnow().isoformat(), "setup": bool(setup)}
        if rows:
            merged[_PENDING_KEY]["rows"] = [dict(r) for r in rows if isinstance(r, dict)]
        if title:
            merged[_PENDING_KEY]["title"] = title
        u.lift_anchors = merged
        flag_modified(u, "lift_anchors")
        session.commit()
    finally:
        session.close()


def pop_pending_card(user_id: int) -> str | None:
    """The parked day key if the ask is still fresh (≤ TTL), clearing it either way."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u or not isinstance(u.lift_anchors, dict) or _PENDING_KEY not in u.lift_anchors:
            return None
        entry = u.lift_anchors.get(_PENDING_KEY) or {}
        merged = {k: v for k, v in u.lift_anchors.items() if k != _PENDING_KEY}
        u.lift_anchors = merged
        flag_modified(u, "lift_anchors")
        session.commit()
        if not entry.get("key"):
            return None
        return str(entry["key"]) if (entry.get("setup") or _entry_is_fresh(entry)) else None
    finally:
        session.close()


def _entry_is_fresh(entry: dict) -> bool:
    try:
        age = (_utcnow() - datetime.fromisoformat(str(entry.get("at")))).total_seconds()
    except (TypeError, ValueError):
        return False
    return age <= PENDING_CARD_TTL_S


def peek_pending_card(user_id: int) -> str | None:
    """The parked day key if an ask is pending and fresh — without clearing it."""
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        entry = (u.lift_anchors or {}).get(_PENDING_KEY) if u and isinstance(u.lift_anchors, dict) else None
    finally:
        session.close()
    if not isinstance(entry, dict) or not entry.get("key"):
        return None
    # The SETUP ask (card_setup.py, the last setup step) never lapses: it is asked once
    # (setup_sequence._card_due reads peek_pending_setup) and the card must still land when
    # they answer the next afternoon — live 2026-10-28 22:32 (user 88): ask at 22:32, 3h TTL,
    # a next-day "no clue" would have gone to the model. Past the TTL only a STRONG answer
    # takes it (handle_pending_card_reply); a coach's mid-conversation ask lapses as before.
    return str(entry["key"]) if (entry.get("setup") or _entry_is_fresh(entry)) else None


def pending_rows(user_id: int, key: str | None = None) -> list | None:
    """The list the coach wrote for the card that is waiting on the first-card ask, while that ask is pending
    (the same rule as peek_pending_card), else None. `key` = only if the waiting card is this day.

    Until rows had kinds the waiting card was a day's name and nothing else, so a list the coach had written was
    forgotten at the question: the answer sent that day's default lifts. For a climber whose list was pull-ups,
    hangs and one row, that is a deadlift day in place of the card they were promised (workouts/kinds.py). The
    list is kept only for someone row kinds are on for (start_workout_session decides)."""
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        entry = (u.lift_anchors or {}).get(_PENDING_KEY) if u and isinstance(u.lift_anchors, dict) else None
    finally:
        session.close()
    if not isinstance(entry, dict) or not entry.get("key") or not isinstance(entry.get("rows"), list):
        return None
    if not (entry.get("setup") or _entry_is_fresh(entry)) or (key and str(entry["key"]) != key):
        return None
    return [dict(r) for r in entry["rows"] if isinstance(r, dict)] or None


def pending_title(user_id: int, key: str | None = None) -> str | None:
    """The name the coach gave the card that is waiting on the first-card ask, while that ask is pending (the same
    rule as pending_rows), else None. `key` = only if the waiting card is this day. Whoever sends the waiting card
    passes it on, so the card that goes out is the one that was written: its list and its name."""
    from models import get_session, User
    from workouts.templates import clean_title
    session = get_session()
    try:
        u = session.get(User, user_id)
        entry = (u.lift_anchors or {}).get(_PENDING_KEY) if u and isinstance(u.lift_anchors, dict) else None
    finally:
        session.close()
    if not isinstance(entry, dict) or not entry.get("key"):
        return None
    if not (entry.get("setup") or _entry_is_fresh(entry)) or (key and str(entry["key"]) != key):
        return None
    return clean_title(entry.get("title"))


def peek_pending_setup(user_id: int) -> bool:
    """True when the pending ask was parked by the onboarding setup step."""
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        entry = (u.lift_anchors or {}).get(_PENDING_KEY) if u and isinstance(u.lift_anchors, dict) else None
    finally:
        session.close()
    return bool(isinstance(entry, dict) and entry.get("setup"))


# "I don't have a number" answers to the first-card ask. Only consulted while an ask
# is pending (≤ TTL) and the text carries no digits. STRONG forms answer on their own;
# WEAK ones ("idk", "not sure") only as a short bare reply — "lol idk what should i
# eat before" is a food question, not an answer.
_NO_NUMBER_STRONG_RE = re.compile(
    r"\b(no (clue|idea|numbers?)|never (really |actually )?(lifted|touched|benched|squatted|done)"
    r"|haven'?t (really |ever )?(lifted|touched|benched|done)|(just )?(start|go) (me )?light|just start"
    r"|whatever (u|you) think|(u|you) (pick|choose|decide)|surprise me)\b", re.IGNORECASE)
_NO_NUMBER_WEAK_RE = re.compile(r"\b(idk|dunno|not sure|nothing|none|nah|no)\b", re.IGNORECASE)


def is_no_number_answer(text: str, *, strong_only: bool = False) -> bool:
    t = (text or "").strip()
    if not t or re.search(r"\d", t):
        return False
    if _NO_NUMBER_STRONG_RE.search(t):
        return True
    if strong_only:
        return False
    return len(re.findall(r"[a-z']+", t.lower())) <= 4 and bool(_NO_NUMBER_WEAK_RE.search(t))


def pending_card_is_fresh(user_id: int) -> bool:
    """True while the parked ask is within PENDING_CARD_TTL_S (a setup ask is still
    pending past it — see peek_pending_card — but no longer fresh)."""
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        entry = (u.lift_anchors or {}).get(_PENDING_KEY) if u and isinstance(u.lift_anchors, dict) else None
    finally:
        session.close()
    return isinstance(entry, dict) and _entry_is_fresh(entry)


def handle_pending_card_reply(user_id: int, text: str) -> bool:
    """Code-answer to a pending first-card ask (live 2026-09-23, 3/3: told "no clue,
    never really lifted", the model chatted — "wanna start u today or just planning" —
    instead of sending the light card). A stated number → anchors + the card; a
    "no clue / start light" → the card from their stats. Anything else → False, the
    turn proceeds normally (the model can still set_lift_anchors on "just the bar").
    True = the card (intro + card / per-exercise texts) already went out."""
    key = peek_pending_card(user_id)
    if not key or not (text or "").strip():
        return False
    setup = peek_pending_setup(user_id)
    # A first card that goes out alone has the coach's reply as its only words, so the answer is the coach's to
    # read (set_lift_anchors sends the held card; start_workout_session no_anchors=true starts it light). Code
    # answering here sent the card with no reply at all, and could not hear "I don't bench" or "I'm lifting
    # today" (production 2026-12-27, user 137).
    try:
        from workouts.card_setup import first_card_goes_alone
        if first_card_goes_alone(user_id):
            logger.info("PENDING_CARD_LEFT_TO_COACH user=%s key=%s setup=%s", user_id, key, setup)
            return False
    except Exception as e:  # noqa: BLE001 — the code answer below is the fallback
        logger.warning("PENDING_CARD_ALONE_CHECK_FAILED user=%s err=%s", user_id, e)
    # The coach's own list for this card, read before the entry is cleared. With no list kept, the call below is
    # the one it always was.
    rows = pending_rows(user_id, key)
    listed = {"one_off": rows} if rows else {}
    named = pending_title(user_id, key)            # and the name it gave that card, when it gave one
    if named:
        listed["title"] = named
    from workouts.start import start_workout_session, send_defaults_note
    # "leg press 150, never done anything with a bar" — the preference lands BEFORE the
    # card is built, so the card is the machine day.
    maybe_capture_equipment_preference(user_id, text, source="card_reply")
    # The model reads the answer first (workouts/lift_answer.py): "i think heaviest squat was 135" is a one-time best,
    # not a five-rep working weight. The pattern reader is the fallback when there is no reading.
    items, model_no_number = None, False
    try:
        from workouts import lift_answer
        if lift_answer.enabled(user_id):
            from models import get_session as _gs, User as _User
            from workouts.card_setup import ask_text
            _s = _gs()
            try:
                _u = _s.get(_User, user_id)
            finally:
                _s.close()
            got = lift_answer.read(_u, ask_text(_u), text) if _u is not None else None
            if got is not None:
                items, model_no_number = (got["items"] or None), got["no_number"]
    except Exception as e:  # noqa: BLE001 — the pattern reader below is the fallback
        logger.warning("PENDING_CARD_MODEL_READ_FAILED user=%s err=%s", user_id, e)
    if items is None and not model_no_number:
        items = parse_stated_anchors(text, loose=True)
    if items:
        r = set_anchors(user_id, items, source="reply")
        if r.get("saved"):
            try:
                pop_pending_card(user_id)
                sr = start_workout_session(user_id, key, setup=setup, by_code=True, **listed)
                logger.info("PENDING_CARD_ANSWERED user=%s key=%s anchors=%s session=%s", user_id, key, r["saved"], sr["session_id"])
                send_defaults_note(user_id, sr)
                return True
            except Exception as e:  # noqa: BLE001 — fall through to the model with anchors saved
                logger.warning("PENDING_CARD_ANSWER_FAILED user=%s key=%s err=%s", user_id, key, e)
                return False
    # A stale setup ask (past the TTL, kept pending because it is the once-only setup step):
    # a bare "nah" / "idk" days later is an answer to whatever the coach just asked, not to
    # this. Only the strong forms ("no clue", "never lifted", "just start light") take it.
    if model_no_number or is_no_number_answer(text, strong_only=not pending_card_is_fresh(user_id)):
        try:
            sr = start_workout_session(user_id, key, no_anchors=True, setup=setup, by_code=True, **listed)
            logger.info("PENDING_CARD_NO_NUMBER user=%s key=%s session=%s", user_id, key, sr["session_id"])
            send_defaults_note(user_id, sr)
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("PENDING_CARD_NO_NUMBER_FAILED user=%s key=%s err=%s", user_id, key, e)
            return False
    return False


def describe_anchors(user) -> str | None:
    """'bench 135×5 (stated), squat 185×5 (stated)' for prompts, or None."""
    from workouts.templates import label_for_slug
    a = anchors_of(user)
    if not a:
        return None
    return ", ".join(f"{label_for_slug(s)} {v['weight']:g}×{v['reps']}" for s, v in a.items())
