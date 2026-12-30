"""
Routine capture — a pasted program becomes the user's own card templates.

Live 2026-09-22 (user 42): a six-day PPL with every exercise, set and rep was pasted
during onboarding and survived only as current_split="ppl". The card would have shown
the generic bench/incline/fly day. users.custom_templates (PR #86) is the home; this
module fills it — from the onboarding path (no tools there: a code trigger on
routine-shaped text) and from the coach loop (save_routine tool).

Parsing is a small Sonnet JSON call (the model reads "Tue/pull (back and bi/tri)" and
"Pull up 4x5 (goal x10)" better than any regex); everything it returns is validated
by code: split keys must be real, sets/reps positive ints, and weights are NEVER taken
from the model — a known movement gets the global template's default, anything else
gets a conservative starting load, and bodyweight/timed work gets 0 with rep-progression.
Those stored loads are the REFERENCE numbers (a male novice's); the card calibrates
them to the person at build time (workouts/calibrate.py — their stated lifts, a
related lift they've done, else sex × bodyweight × level), and their real numbers
replace everything the first time they log a set.
"""

from __future__ import annotations

import json
import logging
import re

import config
from sqlalchemy.orm.attributes import flag_modified

from models import User, get_session
from workouts.templates import TEMPLATES, PART_TEMPLATES, custom_templates_for, normalize_template_key, day_key_from_phrase, parse_day_list

logger = logging.getLogger("cued.routine")

# Routine-shaped text: several lines carrying a sets×reps token, or a split-day heading.
_SETS_REPS_RE = re.compile(r"\b\d{1,2}\s*[x×]\s*\d{1,3}\b|\b\d{1,2}\s*sets?\b", re.IGNORECASE)
_DAY_HEAD_RE = re.compile(r"^\s*(?:\w{3,9}\s*[/:\-–]\s*)?(push|pull|legs?|upper|lower|full\s*body)\b", re.IGNORECASE | re.MULTILINE)
MIN_ROUTINE_LINES = 4


def looks_like_routine(text: str) -> bool:
    """≥4 lines with a sets×reps token, or ≥2 split-day headings and ≥2 such lines."""
    if not text or "\n" not in text:
        return False
    lines = [ln for ln in text.splitlines() if ln.strip()]
    sr = sum(1 for ln in lines if _SETS_REPS_RE.search(ln))
    heads = len(_DAY_HEAD_RE.findall(text))
    return sr >= MIN_ROUTINE_LINES or (heads >= 2 and sr >= 2)


_PARSE_PROMPT = """Parse this workout routine the user pasted into structured split days. Return ONLY JSON.

Routine text:
\"\"\"{text}\"\"\"

Rules:
- Split each day's exercises under a day key. Use one of push, pull, legs, upper, lower, full_body when the heading names it ("Mon/Push (chest and shoulders)" → push, "Tue/pull" → pull, "Wed/Legs" → legs). When the heading is BODY PARTS instead (a bro split: "chest and biceps", "back/tris", "shoulders", "arms"), join the part names with underscores in the order written using ONLY these part words: chest, back, shoulders, biceps, triceps, arms, legs, core — e.g. "chest_biceps", "back_triceps", "legs_shoulders", "chest", "arms". Never turn body parts into push/pull. Days that fit neither form are dropped.
- Keep the days in the ORDER they were written.
- If the same key appears twice (a high-volume and a low-volume week), keep the FIRST occurrence.
- For each exercise: name (as written, cleaned), sets (int), reps (int; for a range like "8-10" use the low end; for a time like "1 min" or "3 min song" give seconds as reps and set "timed": true), and "bodyweight": true for pull ups, planks, dead hangs, dips, push ups, hanging/ab work with no load, forearm squeezes.
- ALTERNATIVES ARE ONE MOVEMENT, NOT SEVERAL. When the user lists options for a single slot — "ez bar curls OR seated db curls OR cable curls", "either lat pulldown or pull ups", "rotate between X and Y", "X / Y / Z (pick one)" — they do ONE of them per session, so return a SINGLE exercise object: set "name" to the first option and add "options": ["<first option>", "<second>", "<third>", ...] listing every alternative in order. Do NOT emit one object per option. This is different from a comma/newline LIST of distinct exercises they all do ("lat pulldown, seated rows, back extensions") — those are separate objects.
- A movement the user names as a WARM-UP is still an exercise: "start off with pull ups to warm up", "begin with face pulls", "warm up with light rows" → keep it as the FIRST object of that day (use 2 sets and, if reps aren't given, 10 reps). Only DROP vague warm-up lines with no named movement ("warm up first", "5 min bike", "stretch, then lift") and "(warmup)"/"(goal x10)" tags appended to another exercise.
- If sets or reps aren't stated for a movement, leave them out (omit the key) rather than guessing — code fills a sensible default. Ignore "(goal x10)", runs, swims, and "rest day" lines.
- Keep the order as written.

Return: {{"days": {{"push": [{{"name": "...", "sets": 3, "reps": 10, "bodyweight": false, "timed": false}}, ...], "pull": [{{"name": "ez bar curl", "options": ["ez bar curl", "seated db curl", "cable curl"], "sets": 3, "reps": 10}}, ...], ...}}}}"""


# Conservative starting loads for movements the global templates don't know. Plate-
# loadable, beginner-safe; the first logged set replaces them. Keys are substrings of
# the lowercased exercise name; first match wins (order matters: longer first).
_STARTING_LOADS: list[tuple[str, float, float]] = [
    ("bulgarian", 25, 5), ("split squat", 25, 5), ("smith", 95, 10), ("hack squat", 90, 10),
    ("goblet", 35, 5), ("front squat", 95, 10), ("sumo", 135, 10), ("hip thrust", 135, 10),
    ("leg extension", 70, 5), ("quad extension", 70, 5), ("extension", 70, 5),
    ("adductor", 70, 5), ("abductor", 70, 5), ("hamstring", 70, 5), ("leg curl", 70, 5),
    ("toe press", 180, 10), ("calf", 90, 10),
    ("shoulder press", 30, 5), ("arnold", 25, 5), ("lateral raise", 10, 5), ("front raise", 10, 5),
    ("rear delt", 15, 5), ("reverse fly", 15, 5), ("y raise", 10, 5), ("upright row", 45, 5),
    ("shrug", 50, 5), ("face pull", 30, 5), ("pullover", 30, 5),
    ("incline", 40, 5), ("decline", 95, 5), ("chest press", 90, 5), ("pec deck", 60, 5),
    ("fly", 20, 5), ("flye", 20, 5), ("crossover", 20, 5), ("dip", 0, 0),
    ("skull", 40, 5), ("overhead", 30, 5), ("pushdown", 40, 5), ("pulldown", 40, 5),
    ("kickback", 10, 5), ("tricep", 30, 5),
    ("hammer", 25, 5), ("preacher", 40, 5), ("concentration", 20, 5), ("curl", 30, 5),
    ("seated row", 80, 5), ("cable row", 80, 5), ("t-bar", 70, 10), ("pendlay", 95, 5),
    ("dumbbell row", 40, 5), ("db row", 40, 5), ("row", 60, 5),
    ("lat", 100, 5), ("chin", 0, 0), ("pull up", 0, 0), ("pullup", 0, 0), ("pull-up", 0, 0),
    ("press", 40, 5), ("squat", 95, 10), ("deadlift", 135, 10), ("rdl", 135, 10), ("lunge", 25, 5),
    ("abs", 10, 5), ("crunch", 10, 5), ("leg raise", 0, 0), ("plank", 0, 0), ("hang", 0, 0),
]


# Only these phrases map onto a GLOBAL template slug (keeping its default load, plate step
# and any history). A qualifier that makes it a different movement blocks the alias:
# "squats smith" is not the barbell squat, "rkc plank" is not the plank, "hammer curls"
# are not barbell curls. Everything else gets its own slug + a starting load.
_GLOBAL_ALIASES: list[tuple[str, str]] = [
    ("incline dumbbell press", "incline_db_press"), ("dumbbell incline press", "incline_db_press"),
    ("incline db press", "incline_db_press"), ("incline press", "incline_db_press"),
    ("bench press", "bench_press"), ("flat bench", "bench_press"),
    ("cable fly", "cable_fly"), ("cable flye", "cable_fly"), ("cable crossover", "cable_fly"),
    ("tricep pushdown", "tricep_pushdown"), ("tricep pulldown", "tricep_pushdown"), ("rope pushdown", "tricep_pushdown"),
    ("romanian deadlift", "romanian_deadlift"), ("rdl", "romanian_deadlift"),
    ("deadlift", "deadlift"), ("barbell row", "barbell_row"), ("bent over row", "barbell_row"),
    ("lat pulldown", "lat_pulldown"), ("pulldown", "lat_pulldown"),
    ("face pull", "face_pull"), ("barbell curl", "barbell_curl"), ("bb curl", "barbell_curl"),
    ("overhead press", "overhead_press"), ("ohp", "overhead_press"), ("military press", "overhead_press"),
    ("leg press", "leg_press"), ("leg curl", "leg_curl"), ("calf raise", "calf_raise"),
    ("back squat", "squat"), ("barbell squat", "squat"), ("squat", "squat"),
    ("push up", "pushup"), ("pushup", "pushup"), ("plank", "plank"),
]
_ALIAS_BLOCKERS = {"smith", "hack", "front", "goblet", "bulgarian", "split", "sumo", "pause", "paused",
                   "pin", "box", "zercher", "landmine", "trap", "rkc", "weighted", "decline", "reverse",
                   "hammer", "preacher", "spider", "overhead", "toe", "single", "one", "pistol", "sissy",
                   "jump", "wall", "side", "copenhagen", "nordic", "glute", "seated", "lying", "kickback"}
# ("seated"/"lying" block leg_curl aliasing on purpose: the machine differs; they keep their own slug.)


def _norm_words(name: str) -> list[str]:
    words = re.findall(r"[a-z]+", (name or "").lower())
    out = []
    for w in words:
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def _global_slug_for(name: str) -> str | None:
    words = _norm_words(name)
    if not words or set(words) & _ALIAS_BLOCKERS:
        return None
    joined = " ".join(words)
    for phrase, slug in _GLOBAL_ALIASES:
        pw = " ".join(_norm_words(phrase))
        if re.search(rf"(?<![a-z]){re.escape(pw)}(?![a-z])", joined):
            return slug
    return None


def _slugify(name: str) -> str:
    """The id a routine row the library does not have is saved under; it becomes the card row's id, so it fits
    set_logs.exercise (workouts.templates.exercise_id)."""
    from workouts.templates import exercise_id
    return exercise_id(name) or "exercise"


def _global_default(slug: str):
    for exs in (*TEMPLATES.values(), *PART_TEMPLATES.values()):
        for e in exs:
            if e.slug == slug:
                return e.default_weight, e.plate_step
    return None


def _starting_load(name: str) -> tuple[float, float]:
    n = (name or "").lower()
    for key, w, step in _STARTING_LOADS:
        if key in n:
            return float(w), float(step)
    return 30.0, 5.0


# set_logs.exercise_label is VARCHAR(60); keep the folded-alternatives label under it so a
# session card can be built (a longer label would fail the INSERT). Extras elide with "…".
_ALT_LABEL_MAX = 56


def _alt_label(primary: str, options) -> str | None:
    """"A or B or C" → one slot's label: "a (or b / c)". The primary movement drives the
    slug/weights; the alternatives ride along in the label so the card, describe_routine and
    the reflect-back all show them, without exploding into N slots. Length-capped."""
    if not config.ROUTINE_ALTERNATIVES_ENABLED or not isinstance(options, list):
        return None
    seen, opts = set(), []
    for o in options:
        s = str(o or "").strip().lower()
        if s and s not in seen:
            seen.add(s)
            opts.append(s)
    alts = [o for o in opts if o != (primary or "").strip().lower()]
    if not alts:
        return None
    label = f"{(primary or '').strip().lower()} (or {' / '.join(alts)})"
    if len(label) > _ALT_LABEL_MAX:                       # keep as many alternatives as fit
        kept = []
        for a in alts:
            trial = f"{(primary or '').strip().lower()} (or {' / '.join(kept + [a])} …)"
            if len(trial) > _ALT_LABEL_MAX and kept:
                break
            kept.append(a)
        label = f"{(primary or '').strip().lower()} (or {' / '.join(kept)}{' …' if len(kept) < len(alts) else ''})"
    return label


def _int_or_default(raw, default: int):
    """Missing/None → the default (a dictated routine rarely states counts); a present but
    unparseable value ("lots") → None so the row is dropped as malformed."""
    if raw is None:
        return default if config.ROUTINE_DEFAULT_SETS_REPS_ENABLED else 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _row(ex: dict) -> dict | None:
    name = str(ex.get("name") or "").strip()
    if not name:
        return None
    bodyweight, timed = bool(ex.get("bodyweight")), bool(ex.get("timed"))
    # timed work is measured in seconds; don't invent a default duration.
    sets = _int_or_default(ex.get("sets"), config.ROUTINE_DEFAULT_SETS)
    reps = _int_or_default(ex.get("reps"), 0 if timed else config.ROUTINE_DEFAULT_REPS)
    if sets is None or reps is None or sets <= 0 or reps <= 0:
        return None
    alt = _alt_label(name, ex.get("options"))
    label = alt or name.lower()
    if timed and "sec" not in label:
        label = f"{label} (sec)"
    label = label[:60]                      # set_logs.exercise_label is VARCHAR(60); never overflow the card insert
    # A slug the global templates know keeps its history/plate-step contract — but
    # only through the explicit alias table (see _GLOBAL_ALIASES / _ALIAS_BLOCKERS).
    slug = _global_slug_for(name) or _slugify(name)
    if bodyweight or timed:
        return {"slug": slug, "label": label, "sets": sets, "reps": reps,
                "default_weight": 0, "plate_step": 0, "rep_step": 10 if timed else 1}
    known = _global_default(slug)
    weight, step = known if known else _starting_load(name)
    return {"slug": slug, "label": label, "sets": sets, "reps": reps,
            "default_weight": weight, "plate_step": step}


def _split_for(keys) -> str | None:
    keys = set(keys)
    if {"push", "pull", "legs"} <= keys:
        return "ppl"
    if {"upper", "lower"} <= keys:
        return "upper_lower"
    if "full_body" in keys:
        return "full_body"
    if keys and all(k not in TEMPLATES for k in keys):
        return "bro_split"          # every day is a body-part day
    return "custom" if keys else None


def _scan_json_string(raw: str, i: int):
    """Scan a JSON string starting at raw[i]=='\"'. Return (value, next_index) or
    (None, i) if the string never closes (truncation)."""
    assert raw[i] == '"'
    j = i + 1
    n = len(raw)
    buf = []
    while j < n:
        c = raw[j]
        if c == '\\':
            if j + 1 >= n:
                return None, i
            buf.append(raw[j:j + 2])
            j += 2
            continue
        if c == '"':
            return "".join(buf), j + 1
        buf.append(c)
        j += 1
    return None, i  # unterminated -> truncated


def _scan_json_array(raw: str, i: int):
    """Scan a balanced JSON array starting at raw[i]=='['. Return (array_text,
    next_index) or (None, i) if it never closes (truncation). String-aware so
    brackets inside strings don't confuse the depth counter."""
    assert raw[i] == '['
    depth = 0
    j = i
    n = len(raw)
    in_str = False
    while j < n:
        c = raw[j]
        if in_str:
            if c == '\\':
                j += 2
                continue
            if c == '"':
                in_str = False
            j += 1
            continue
        if c == '"':
            in_str = True
        elif c == '[':
            depth += 1
        elif c == ']':
            depth -= 1
            if depth == 0:
                return raw[i:j + 1], j + 1
        j += 1
    return None, i  # never balanced -> truncated


def _salvage_partial_days(raw: str) -> dict:
    """Fix 5: recover the complete day-objects from a truncated parse_routine JSON
    blob. Walks the "days" object key-by-key, keeping each day whose exercise array
    closed fully before the truncation point; stops at the first array cut off
    mid-stream. Returns {"days": {key: [rows...]}} (only the recovered days) or {}
    when nothing is recoverable — so a truncated paste keeps the days that parsed
    instead of losing the whole routine."""
    if not raw:
        return {}
    m = re.search(r'"days"\s*:\s*\{', raw)
    if not m:
        return {}
    i = m.end()
    n = len(raw)
    days: dict = {}
    while i < n:
        while i < n and raw[i] in ' \t\r\n,':
            i += 1
        if i >= n or raw[i] == '}':
            break
        if raw[i] != '"':
            break  # malformed / truncated mid-key
        key, i = _scan_json_string(raw, i)
        if key is None:
            break
        while i < n and raw[i] in ' \t\r\n':
            i += 1
        if i >= n or raw[i] != ':':
            break
        i += 1
        while i < n and raw[i] in ' \t\r\n':
            i += 1
        if i >= n or raw[i] != '[':
            break
        arr_text, i = _scan_json_array(raw, i)
        if arr_text is None:
            break  # this day's array was cut off -> everything after is truncated
        try:
            rows = json.loads(arr_text)
        except Exception:  # noqa: BLE001
            break
        if isinstance(rows, list):
            days[key] = rows
    return {"days": days} if days else {}


def parse_routine(text: str, user_id: int | None = None) -> dict:
    """Sonnet JSON → validated custom_templates dict ({key: [rows]}); {} on failure."""
    try:
        from agent_loop import _join_text
        from cost_tracking import track
        from llm_client import make_client
        client = make_client()
        resp = client.messages.create(model=config.ONBOARDING_EXTRACTOR_MODEL,
                                      max_tokens=config.ROUTINE_PARSE_MAX_TOKENS,
                                      messages=[{"role": "user", "content": _PARSE_PROMPT.format(text=text[:6000])}])
        try:
            track(user_id, "routine.parse", config.ONBOARDING_EXTRACTOR_MODEL, resp)
        except Exception as e:  # noqa: BLE001
            logger.warning("ROUTINE_COST_TRACK_FAILED user=%s err=%s", user_id, e)
        raw = (_join_text(resp.content) or "").replace("```json", "").replace("```", "").strip()
        if getattr(resp, "stop_reason", None) == "max_tokens":
            logger.warning("ROUTINE_PARSE_TRUNCATED user=%s", user_id)
            if not config.ROUTINE_PARSE_SALVAGE_ENABLED:
                return {}
            data = _salvage_partial_days(raw)
            if not (isinstance(data, dict) and data.get("days")):
                return {}
            logger.warning("ROUTINE_PARSE_SALVAGED user=%s days=%d", user_id, len(data["days"]))
        else:
            data = json.loads(raw) if raw else {}
    except Exception as e:  # noqa: BLE001
        logger.warning("ROUTINE_PARSE_FAILED user=%s err=%s", user_id, e)
        return {}
    days = data.get("days") if isinstance(data, dict) else None
    if not isinstance(days, dict):
        return {}
    out: dict[str, list] = {}
    for key, exs in days.items():
        k = normalize_template_key(key)
        if not k or not isinstance(exs, list) or k in out:
            continue
        rows = [r for r in (_row(e) for e in exs if isinstance(e, dict)) if r]
        if rows:
            out[k] = rows
    return out


def save_routine(user_id: int, text: str, *, source: str) -> dict:
    """Parse + merge into users.custom_templates (day-level replace; days not in the
    paste are kept). Sets current_split when it's unknown. Returns
    {"days": {key: n_exercises}, "split": ...} or {"error": ...}."""
    parsed = parse_routine(text, user_id)
    if not parsed:
        return {"error": "couldn't read a routine out of that"}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"error": "user not found"}
        merged = dict(user.custom_templates or {})
        merged.update(parsed)
        # Validate through the same reader the card uses — anything it drops, we drop.
        class _U:
            custom_templates = merged
        valid = custom_templates_for(_U())
        if not valid:
            return {"error": "no valid days"}
        user.custom_templates = {k: merged[k] for k in valid}
        flag_modified(user, "custom_templates")
        split = _split_for(user.custom_templates)
        if split and (user.current_split in (None, "", "none", "custom")):
            user.current_split = split
        # The pasted days are the cycle when they gave ≥2 and hadn't stated one already.
        parsed_keys = [k for k in parsed if k in user.custom_templates]
        if len(parsed_keys) >= 2 and not (user.split_days or []):
            user.split_days = parsed_keys
            flag_modified(user, "split_days")
        session.commit()
        summary = {k: len(v) for k, v in valid.items()}
        # The ACTUAL saved exercises per day (read back from the validated template, the same
        # reader the card uses) so the coach reflects the real list — a dropped warmup or a
        # collapsed set of alternatives is visible instead of a blind "that's your card now".
        exercises = {k: [e.label for e in valid[k]] for k in valid}
        logger.info("ROUTINE_SAVED user=%s source=%s days=%s split=%s cycle=%s",
                    user_id, source, summary, user.current_split, user.split_days)
        return {"days": summary, "split": user.current_split, "exercises": exercises}
    finally:
        session.close()


def save_day_rows(user_id: int, day: str, rows: list[dict], *, source: str) -> dict:
    """One day of their routine, given as rows (the coach's save_routine with `day` and `exercises`): each row a
    name, sets, and its numbers, with a `kind` where a set of it is not a weight and reps (workouts/kinds.py). It
    replaces that day; the other days are kept. No model reads it: the rows are saved as passed, through the same
    reader the card uses. → {"day": key, "rows": [each as the card will read it]} or {"error"}."""
    from workouts import kinds
    from workouts.start import one_off_templates
    key = day_key_from_phrase(day) or normalize_template_key(day)
    if not key:
        return {"error": f"'{day}' is not a day name: use push, pull, legs, upper, lower, full body, or body parts "
                         "(chest, back, shoulders, arms, legs, core)"}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"error": "user not found"}
        tmpls = one_off_templates(rows, user)
        if not tmpls:
            return {"error": "no rows could be read: each needs a name"}
        saved = []
        for t in tmpls:
            row = {"slug": t.slug, "label": t.label, "sets": t.sets, "reps": t.reps, "default_weight": t.default_weight,
                   "plate_step": t.plate_step, "rep_step": t.rep_step}
            if t.kind:
                row.update(kind=t.kind, seconds=t.seconds, detail=t.detail, distance_m=t.distance_m)
                if kinds.timed(t.kind) and not t.seconds:
                    return {"error": f"{t.label}: a saved hold needs seconds (1 to {kinds.MAX_HOLD_S}), and a saved "
                                     "interval its target time"}
            if t.rest:
                row["rest"] = t.rest         # the rest the coach planned between its sets: on every card of this day
            if t.warmup:
                row["warmup"] = t.warmup     # and its warm-ups, ramped on each card from that day's working weight
            saved.append(row)
        merged = dict(user.custom_templates or {})
        merged[key] = saved

        class _U:
            custom_templates = merged
        valid = custom_templates_for(_U())
        if key not in valid or len(valid[key]) != len(saved):
            return {"error": "a row could not be saved as given: check each row's sets and numbers"}
        user.custom_templates = {k: merged[k] for k in valid}
        flag_modified(user, "custom_templates")
        session.commit()
        said = [f"{t.label} " + kinds.plan_text(t.kind, t.sets, t.default_weight, t.reps, t.seconds, t.distance_m)
                + (f" ({t.detail})" if t.detail else "") + (f", {kinds.rest_text(t.rest)}" if t.rest else "")
                for t in valid[key]]
        logger.info("ROUTINE_DAY_SAVED user=%s source=%s day=%s rows=%s", user_id, source, key, len(saved))
        return {"day": key, "rows": said}
    finally:
        session.close()


def split_days_from_phrases(phrases: list[str]) -> list[str] | None:
    """Model- or extractor-given day phrases (one per day, in order) → day keys, or
    None if any phrase isn't a day. Code owns the mapping; the model owns the
    segmentation."""
    keys: list[str] = []
    for ph in phrases or []:
        k = day_key_from_phrase(str(ph)) if isinstance(ph, str) else None
        if not k:
            return None
        keys.append(k)
    return keys if len(keys) >= 2 else None


def save_split_days(user_id: int, days: list[str], *, source: str) -> dict:
    """Store the user's own day cycle (users.split_days). `days` are phrases in the
    user's words ("chest and bis") or day keys; each must map. Also labels the split
    when it's unknown. Returns {"days": [keys], "split": ...} or {"error": ...}."""
    keys = split_days_from_phrases(days)
    if not keys:
        return {"error": "couldn't read those as split days — each needs to be body parts "
                         "(chest, back, shoulders, biceps, triceps, arms, legs, core) or "
                         "push/pull/legs/upper/lower/full body, at least two days"}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"error": "user not found"}
        user.split_days = keys
        flag_modified(user, "split_days")
        split = _split_for(keys)
        if split and (user.current_split in (None, "", "none", "custom")):
            user.current_split = split
        # A pointer on a day outside the new cycle can't advance; clear it so the
        # next card is unambiguous (day one of their order).
        if user.split_pointer_day and user.split_pointer_day not in keys:
            user.split_pointer_day = None
            user.split_pointer_at = None
            user.split_pointer_source = None
        session.commit()
        logger.info("SPLIT_DAYS_SAVED user=%s source=%s days=%s split=%s", user_id, source, keys, user.current_split)
        return {"days": keys, "split": user.current_split}
    finally:
        session.close()


def maybe_capture_split_days(user_id: int, text: str, *, source: str) -> dict | None:
    """Code trigger for surfaces without tools (onboarding): a message that IS a day
    list ("chest and biceps, back and triceps, legs and shoulders") becomes the
    user's split. Precision-biased — anything else returns None untouched."""
    keys = parse_day_list(text)
    if not keys:
        return None
    return save_split_days(user_id, keys, source=source)


def describe_routine(custom_templates: dict | None) -> str | None:
    """One line per day for prompts/summaries: 'push: 10 exercises (dumbbell incline press, …)'."""
    class _U:
        pass
    _U.custom_templates = custom_templates or {}
    valid = custom_templates_for(_U())
    if not valid:
        return None
    lines = []
    order = [k for k in ("push", "pull", "legs", "upper", "lower", "full_body") if k in valid]
    order += [k for k in valid if k not in order]          # body-part days, in the order given
    for k in order:
        names = ", ".join(e.label for e in valid[k][:3])
        lines.append(f"{k}: {len(valid[k])} exercises ({names}{', …' if len(valid[k]) > 3 else ''})")
    return "\n".join(lines)
