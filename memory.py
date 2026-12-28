"""
Unified memory-injection surface + write-time hygiene for user_profile_memory.

Phase A0: no behavior change. Every read site that today touches `user.memory`
routes through `build_memory_block(user, agent_type)`. The helper reproduces
each call site's current output verbatim. This is the single switchable surface
that A8's USER_PROFILE_MEMORY_ENABLED feature flag will gate in later phases.

Agent types and their A0 behavior:
  - "coach"     -> coach.build_context memory block (with name + framing)
  - "training"  -> agents/training memory block (terse, name-only header)
  - "readiness" -> agents/readiness memory block (terse, name-only header)
  - "nutrition" -> "" (nutrition does not inject memory today)
  - "admin"     -> raw user.memory text (rendered into the admin Jinja template)

The nutrition empty-string behavior is load-bearing: A0 must NOT silently add
memory to nutrition. That policy decision lands in A4, behind the flag.

Phase A1 additions:
  - render_body_line(user): renders height/weight/body-fat from typed columns,
    skipping nulls so we never emit "Body: 5'7, None lbs".
  - render_dietary_line(user): renders BOTH diet and restrictions — load-bearing
    for safety, because A5's regex pre-pass routes whey/lactose/gluten allergies
    to User.restrictions and the nutrition agent's only path to see them is via
    this renderer. A "dietary line = just diet" implementation silently drops
    allergies from nutrition context — the exact failure mode this plan exists
    to prevent.

Phase A2/A3 additions:
  - CATEGORIES: the allowed buckets (identity, constraints, training_preferences,
    communication_preferences, schedule, goals, food_on_hand, food_preferences,
    coaching_lessons).
  - apply_facts(profile, facts): pure function that takes the current
    user_profile_memory dict + a list of extraction-output fact dicts and
    returns the updated dict plus a stats summary. Handles action verbs
    (add/update/skip), the replaces_text byte-exact safe-overwrite, the
    write-time dedup ladder, and eviction when caps are exceeded.
  - All caller has to do is read-modify-write the JSON column atomically
    under the row-lock (see A8).

Column-as-source-of-truth: extraction never writes body metrics (weight,
height, body fat) or dietary identity (diet, restrictions) into JSON. Those
have typed columns. A5's regex pre-pass + future logic routes there directly.
The Haiku prompt explicitly tells the model to skip those classes of fact.
"""

import logging
import re
import uuid
from datetime import datetime, timezone, date, timedelta

import config
from llm_client import make_client

logger = logging.getLogger("cued.memory")


CATEGORIES = (
    "identity",
    "constraints",
    "training_preferences",
    "communication_preferences",
    "schedule",
    "goals",
    # heartbeat-stale-thread Fix 2: transient food INVENTORY (groceries/on-hand,
    # not yet eaten). Non-immortal by design — never safety, TTL-aged (see
    # expire_stale_entries) — so a grocery haul can't crowd the safety bucket or
    # evict durable facts. Routed here by the remember tool + extraction prompt.
    "food_on_hand",
    # Food likes / dislikes / eating habits that are NOT allergies or restrictions
    # (those are typed columns): "hates canned fish", "won't touch protein shakes —
    # texture", "coffee every morning", "skips breakfast". Live 2026-10-17 (user 40):
    # with no such bucket the coach filed "no protein shakes or bars" under
    # training_preferences, and that write's cap eviction dropped his
    # machines-over-barbell preference — the one training fact his cards depend on.
    "food_preferences",
    # Coaching lessons (lessons.py): the coach's own notes about its past misses with
    # this user — instructions to itself, not facts about them. Own soft cap
    # (LESSONS_SOFT_CAP), never safety, exempt from consolidation's stale-close,
    # rendered as a separate authoritative block (NOT inside WHAT YOU REMEMBER).
    "coaching_lessons",
)

# Validity windows: an invalidated entry is MOVED out of its category list into
# this bucket, so every live reader (render, dedup, caps) sees only valid entries
# with no per-reader filtering. Exempt from the injectable-size budget. Absence of
# `invalidated_at` == valid, so pre-existing profiles need no backfill.
HISTORY_KEY = "__history__"


COACH_EMPTY_BLOCK = (
    "## WHAT YOU REMEMBER ABOUT THIS USER\n"
    "Nothing accumulated yet — you're just getting to know them."
)


def render_body_line(user) -> str:
    """
    Render a "Body:" line from typed columns. Skips any null field so we never
    emit "Body: 5'7, None lbs". Returns empty string if every field is null
    (the caller should not inject the line at all in that case).

    Source of truth: User.height_ft, User.height_in, User.weight_lbs,
    User.body_fat_pct (and the WeightLog table for history, not rendered here).
    """
    parts = []
    if user.height_ft is not None:
        if user.height_in is not None:
            parts.append(f"{user.height_ft}'{user.height_in}")
        else:
            parts.append(f"{user.height_ft}'")
    if user.weight_lbs is not None:
        parts.append(f"{user.weight_lbs} lbs")
    if user.body_fat_pct is not None:
        parts.append(f"{user.body_fat_pct}% bf")
    if not parts:
        return ""
    return "Body: " + ", ".join(parts)


def render_dietary_line(user) -> str:
    """
    Render a "Dietary:" line from typed columns. Always reads BOTH diet AND
    restrictions — the restrictions column is where A5's regex pre-pass writes
    allergies (whey, lactose, gluten, "can't eat X"). Dropping it here drops
    allergies from nutrition context.

    Returns empty string if both fields are null.
    """
    diet = (user.diet or "").strip() or None
    restrictions = (user.restrictions or "").strip() or None
    if not diet and not restrictions:
        return ""
    pieces = []
    if diet:
        pieces.append(diet)
    if restrictions:
        pieces.append(f"restrictions: {restrictions}")
    return "Dietary: " + "; ".join(pieces)


# A4 — selective category injection per agent.
#
# Each agent gets a curated slice of user_profile_memory plus the typed
# columns relevant to its domain. Universal safety constraints
# (constraints with safety:true) are appended for every agent regardless
# of the map, via render_categories(include_safety_universal=True).
#
# Notable design decisions, codified in the Phase A plan:
#   - body line (height/weight/body fat) goes to training only.
#     Nutrition gets dietary + food_context instead; readiness doesn't need it.
#   - dietary line (diet + restrictions) goes to nutrition only.
#     This is the nutrition-scoped allergy decision: allergies reach nutrition,
#     injuries reach everyone. If an allergy ever becomes mid-set relevant,
#     add 'dietary' to the relevant agent's map explicitly.
#   - nutrition's previous A0 behavior was empty string; the new injection
#     lands here behind the USER_PROFILE_MEMORY_ENABLED flag.
CATEGORY_INJECTION_MAP = {
    "nutrition": {
        "categories": ("identity", "training_preferences", "goals", "food_on_hand", "food_preferences"),
        "include_body_line": False,
        "include_dietary_line": True,
        "include_food_context": True,
    },
    "training": {
        "categories": ("identity", "constraints", "schedule", "goals",
                       "training_preferences"),
        "include_body_line": True,
        "include_dietary_line": False,
        "include_food_context": False,
    },
    "readiness": {
        "categories": ("constraints", "schedule", "goals"),
        "include_body_line": False,
        "include_dietary_line": False,
        "include_food_context": False,
    },
    "coach": {
        # Top-level coach / freeform / morning / evening: a small slice
        # plus universal safety.
        "categories": ("identity", "goals"),
        "include_body_line": False,
        "include_dietary_line": False,
        "include_food_context": False,
    },
    "admin": {
        # Debug view: render every category, both body and dietary lines.
        "categories": CATEGORIES,
        "include_body_line": True,
        "include_dietary_line": True,
        "include_food_context": True,
    },
}


def _compose_block_from_profile(user, agent_type: str):
    """
    Render the agent's slice of user_profile_memory + relevant typed-column
    lines + universal safety. Returns (text, injected_ids). Text is empty
    string if nothing renders.
    """
    spec = CATEGORY_INJECTION_MAP[agent_type]
    profile = user.user_profile_memory or {}
    cat_text, injected_ids = render_categories(
        profile, spec["categories"], include_safety_universal=True,
    )
    lines = []
    if cat_text:
        lines.append(cat_text)
    if spec["include_body_line"]:
        body = render_body_line(user)
        if body:
            lines.append(body)
    if spec["include_dietary_line"]:
        diet = render_dietary_line(user)
        if diet:
            lines.append(diet)
    if spec["include_food_context"] and (user.food_context or "").strip():
        lines.append(f"Food context: {user.food_context.strip()}")
    return ("\n".join(lines).strip(), injected_ids)


def _legacy_blob_or_empty(user, agent_type: str) -> str:
    """A0 fallback paths for each agent — used when the feature flag is off
    OR when the new JSON column is empty and there's a legacy blob to fall
    back to (per A7: 'inject old user.memory blob as a single legacy notes
    block')."""
    if agent_type == "coach":
        if user.memory:
            return (
                f"## WHAT YOU REMEMBER ABOUT {user.name.upper()}\n"
                "These are permanent facts you've learned about this user over time. "
                "Reference them naturally when relevant — but never list them out or "
                "make the user feel surveilled.\n"
                f"{user.memory}"
            )
        return COACH_EMPTY_BLOCK
    if agent_type in ("training", "readiness"):
        if user.memory:
            return f"\n\n## WHAT YOU REMEMBER ABOUT {user.name.upper()}\n{user.memory}"
        return ""
    if agent_type == "nutrition":
        return ""
    if agent_type == "admin":
        return user.memory or ""
    raise ValueError(f"_legacy_blob_or_empty: unknown agent_type {agent_type!r}")


def build_memory_block_with_ids(user, agent_type: str):
    """
    Read-path entry point that ALSO returns the list of entry ids actually
    injected (so the caller can queue the async uses-bump from A4).

    Behavior:
      - If the feature flag is OFF: return legacy blob (no JSON injection,
        no injected ids).
      - If the flag is ON and the JSON profile has any usable content for
        this agent: render from JSON.
      - If the flag is ON but the JSON profile is effectively empty for
        this agent AND legacy user.memory is non-empty: fall back to legacy
        blob (per A7 — let the legacy blob's relevance decay; new facts
        accumulate in JSON).
      - If both are empty: render whatever the agent's empty-state is
        (coach has a 'nothing accumulated yet' line; everyone else is '').

    Returns (text, injected_ids).
    """
    if agent_type not in CATEGORY_INJECTION_MAP:
        raise ValueError(f"build_memory_block: unknown agent_type {agent_type!r}")

    if not config.USER_PROFILE_MEMORY_ENABLED:
        return (_legacy_blob_or_empty(user, agent_type), [])

    new_text, injected_ids = _compose_block_from_profile(user, agent_type)

    if new_text:
        # Wrap with the agent's framing so the prompt structure is consistent.
        if agent_type == "coach":
            framed = (
                f"## WHAT YOU REMEMBER ABOUT {user.name.upper()}\n"
                "These are permanent facts you've learned about this user over time. "
                "Reference them naturally when relevant — but never list them out or "
                "make the user feel surveilled.\n"
                f"{new_text}"
            )
            return (framed, injected_ids)
        if agent_type in ("training", "readiness"):
            framed = (
                f"\n\n## WHAT YOU REMEMBER ABOUT {user.name.upper()}\n{new_text}"
            )
            return (framed, injected_ids)
        if agent_type == "nutrition":
            framed = (
                f"\n\n## WHAT YOU REMEMBER ABOUT {user.name.upper()}\n{new_text}"
            )
            return (framed, injected_ids)
        if agent_type == "admin":
            return (new_text, injected_ids)

    # JSON empty for this agent — fall back to legacy blob (or empty state).
    return (_legacy_blob_or_empty(user, agent_type), [])


def build_memory_block(user, agent_type: str) -> str:
    """Read-path entry point. Returns just the rendered text — callers that
    want the injected ids (for the async uses-bump) should use
    build_memory_block_with_ids instead. The 5 A0 caller sites use this form
    because they don't care about the ids."""
    text, _ids = build_memory_block_with_ids(user, agent_type)
    return text


# ─── A2/A3: action-verb writes + dedup ladder + eviction ─────────────────────

# Short words filtered before computing token-Jaccard similarity. Includes
# common English stopwords and unit suffixes that show up everywhere in fitness
# facts ("lbs", "g", "oz") and would inflate similarity scores.
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "have", "in", "is", "it", "of", "on", "or", "that", "the", "to", "was",
    "with", "i", "my", "me", "user", "lbs", "lb", "g", "oz", "kg", "kgs",
    "min", "mins", "sec", "secs", "hr", "hrs",
})

_NUMERIC_RE = re.compile(r"-?\d+(?:\.\d+)?")
_TOKEN_RE = re.compile(r"[a-zA-Z0-9.]+")


def _tokenize(text: str) -> set:
    """Lowercased token set with stopwords stripped — for Jaccard similarity."""
    return {t for t in (m.group(0).lower() for m in _TOKEN_RE.finditer(text or ""))
            if t and t not in _STOPWORDS}


def _numeric_tokens(text: str) -> set:
    """Numbers appearing in text — used by the numeric-divergence dedup guard."""
    return set(_NUMERIC_RE.findall(text or ""))


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


_JACCARD_DEDUP_THRESHOLD = 0.75


def _find_duplicate(category_entries: list, candidate_text: str):
    """
    Dedup ladder (within-category):
      1. Exact text match -> dup
      2. Token-Jaccard >= 0.75 -> dup, UNLESS both sides contain numeric tokens
         that differ (then they're different facts — e.g. "trains 3 days/week"
         vs "trains 5 days/week" on schedule). The numeric-divergence guard's
         original PR/weight examples are moot now (body metrics live in typed
         columns), but the guard is cheap insurance against future fact types.

    Returns the duplicate entry dict or None.
    """
    cand_lower = (candidate_text or "").strip().lower()
    if not cand_lower:
        return None
    cand_tokens = _tokenize(candidate_text)
    cand_nums = _numeric_tokens(candidate_text)

    for entry in category_entries:
        existing = (entry.get("text") or "").strip().lower()
        if existing == cand_lower:
            return entry
        existing_tokens = _tokenize(entry.get("text", ""))
        if _jaccard(cand_tokens, existing_tokens) >= _JACCARD_DEDUP_THRESHOLD:
            existing_nums = _numeric_tokens(entry.get("text", ""))
            if cand_nums and existing_nums and cand_nums != existing_nums:
                continue  # numeric divergence -> not a duplicate
            return entry
    return None


def _nonnumeric_core(text: str) -> set:
    return {t for t in _tokenize(text) if not t.isdigit()}


def _find_supersession_target(entries: list, candidate_text: str):
    """
    Failure-5b: a valid same-category entry that is the SAME fact with an updated
    numeric value — 'trains 3 days/week' vs 'trains 5 days/week'. These are the
    near-matches _find_duplicate deliberately skips as "numeric divergence"; here
    we treat a UNIQUE such match as a supersession (recency wins) instead of
    letting the contradiction coexist. Safety entries are never supersession
    targets (they close only via explicit invalidate_entry). Zero or >1 match ->
    None (ambiguous -> plain add, never guess).
    """
    cand_nums = _numeric_tokens(candidate_text)
    if not cand_nums:
        return None
    cand_core = _nonnumeric_core(candidate_text)
    matches = []
    for e in entries:
        if e.get("safety"):
            continue
        e_nums = _numeric_tokens(e.get("text", ""))
        if e_nums and e_nums != cand_nums and \
                _jaccard(cand_core, _nonnumeric_core(e.get("text", ""))) >= _JACCARD_DEDUP_THRESHOLD:
            matches.append(e)
    return matches[0] if len(matches) == 1 else None


def _find_substring_match(entries: list, fragment: str):
    """
    Distinctive-substring update matching (replaces byte-exact): a valid entry
    whose text contains the fragment (or vice versa), case-insensitive. Requires
    a UNIQUE non-safety match; zero or >1 -> None so the caller falls back to the
    mismatch-logged-then-add path and never guesses.
    """
    frag = (fragment or "").strip().lower()
    if not frag:
        return None
    matches = []
    for e in entries:
        if e.get("safety"):
            continue
        etext = (e.get("text") or "").lower()
        if frag in etext or etext in frag:
            matches.append(e)
    return matches[0] if len(matches) == 1 else None


# memory-update-recall Fix 1 — fuzzy/topic update matching. When the model's
# `replaces_text` is a paraphrase (not a literal substring of any stored entry),
# _find_substring_match misses and the update used to fall through to ADD → a
# duplicate (stale + new coexist), which then blows the cap and gets the FRESH copy
# evicted. This recovers the intended entry by non-numeric topic-token overlap of
# BOTH the paraphrased replaces_text AND the new text against each stored entry.
# A UNIQUE non-safety winner (no tie) is required; safety entries are never fuzzy
# targets (they close only via the explicit trigger-guarded invalidate).
_FUZZY_UPDATE_MIN_OVERLAP = 2


def _find_fuzzy_update_target(entries: list, replaces_text: str, new_text: str,
                              *, min_overlap: int = _FUZZY_UPDATE_MIN_OVERLAP):
    """Topic-overlap update fallback for a paraphrased replaces_text. Returns the
    unique non-safety entry sharing the most content (non-numeric) tokens with the
    combined (replaces_text + new_text) query, provided the overlap clears
    min_overlap and there's a single clear winner. Zero, thin, or tied -> None so
    the caller logs MEMORY_UPDATE_MISMATCH and never guesses."""
    query = _nonnumeric_core(replaces_text) | _nonnumeric_core(new_text)
    if len(query) < min_overlap:
        return None
    scored = []
    for e in entries:
        if e.get("safety"):
            continue
        overlap = len(query & _nonnumeric_core(e.get("text", "")))
        if overlap >= min_overlap:
            scored.append((overlap, e))
    if not scored:
        return None
    scored.sort(key=lambda t: t[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None  # ambiguous tie -> don't guess
    return scored[0][1]


# memory-update-recall Fix 3 — write-time supersession of a plain add that
# CONTRADICTS an existing same-topic fact but carries no numeric divergence for
# _find_supersession_target to catch (e.g. a changed preferred gym / training time
# where the value word, not a number, changed). Conservative by construction:
# requires a HIGH non-numeric core Jaccard AND a single unique non-safety match, so
# distinct-but-related facts ("likes oatmeal for breakfast" vs "likes eggs for
# breakfast", ~0.5) are NOT collapsed. Safety/allergy entries are never targeted.
_TOPIC_SUPERSEDE_THRESHOLD = 0.6


def _find_topic_supersession_target(entries: list, candidate_text: str):
    """A unique non-safety same-category entry whose non-numeric core is highly
    similar (>= _TOPIC_SUPERSEDE_THRESHOLD) to the candidate — a same-topic fact
    whose value changed without a numeric to key on. Zero or >1 match -> None."""
    cand_core = _nonnumeric_core(candidate_text)
    if len(cand_core) < 2:
        return None
    matches = []
    for e in entries:
        if e.get("safety"):
            continue
        if _jaccard(cand_core, _nonnumeric_core(e.get("text", ""))) >= _TOPIC_SUPERSEDE_THRESHOLD:
            matches.append(e)
    return matches[0] if len(matches) == 1 else None


# memory-update-recall Fix 6 — SEMANTIC update tier. Fix 1's fuzzy matcher is lexical
# (shared non-numeric tokens), so it still misses synonym-level paraphrases that share
# NO literal token — the parity-eval failure "Bedtime: 23:00" vs "going to sleep around
# 12am (midnight) due to work" (bedtime/sleep/midnight overlap nothing). Only reached
# when BOTH the literal and lexical matchers miss AND the category has non-safety
# candidates — so it's never a model call on an empty / one-off add. One Haiku call,
# fail-open, safety entries never offered as candidates.


def _find_semantic_update_target(entries: list, new_text: str, *,
                                 category=None, user_id=None):
    """Ask Haiku which existing same-category entry (if any) the new fact
    supersedes/replaces. Returns the matched entry dict or None. Non-safety
    candidates only. Fail-open: on any error, empty candidate set, junk output, or
    'none', returns None so the caller adds the fact exactly as it does today. At
    most one model call per invocation."""
    if not config.MEMORY_SEMANTIC_UPDATE_ENABLED:
        return None
    candidates = [e for e in entries
                  if not e.get("safety") and (e.get("text") or "").strip() and e.get("id")]
    if not candidates:
        return None  # cost guard: never a model call with nothing to match against
    try:
        client = make_client()
        listing = "\n".join(f"{e['id']}: {e['text']}" for e in candidates)
        prompt = (
            "A user just stated a new durable fact about themselves. Decide whether it "
            "REPLACES / SUPERSEDES exactly one of the existing facts below — i.e. it's the "
            "SAME topic with an updated value (e.g. a changed bedtime, schedule, goal, "
            "weight target, or preference), even if worded completely differently. If it "
            "does, reply with ONLY that fact's id. If the new fact is about something "
            "DIFFERENT and does not replace any of them, reply with ONLY the word: none\n\n"
            f"New fact: {new_text}\n\n"
            f"Existing facts (id: text):\n{listing}\n\n"
            "Answer with a single id, or none."
        )
        resp = client.messages.create(
            model=config.HAIKU_MODEL,
            max_tokens=16,
            messages=[{"role": "user", "content": prompt}],
        )
        try:
            from cost_tracking import track
            track(user_id, "memory.semantic_update", config.HAIKU_MODEL, resp)
        except Exception:  # noqa: BLE001 — cost telemetry must never break the write
            pass
        raw = ""
        for block in (resp.content or []):
            raw += getattr(block, "text", "") or ""
        raw = raw.strip().strip("\"'`.").lower()
        if not raw or "none" in raw.split():
            return None
        for e in candidates:
            if e["id"].lower() in raw:
                return e
        return None
    except Exception as e:  # noqa: BLE001 — fail-open: never crash apply_facts
        logger.warning("MEMORY_SEMANTIC_UPDATE_FAILED user_id=%s category=%s err=%s",
                       user_id, category, e)
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_entry(text: str, safety: bool = False) -> dict:
    entry = {
        "id": uuid.uuid4().hex[:12],
        "text": text.strip(),
        "ts": _now_iso(),
        "uses": 0,
    }
    if safety:
        entry["safety"] = True
    return entry


def _profile_total_chars(profile: dict) -> int:
    return sum(len(e.get("text", ""))
               for cat, entries in profile.items() if cat != HISTORY_KEY
               for e in (entries or []))


def _category_chars(entries: list) -> int:
    return sum(len(e.get("text", "")) for e in entries)


EVICTED_BY = "cap"      # invalidated_by on an entry archived for room (not because it stopped being true)


def _evict_one(profile: dict, *, prefer_category: str = None, user_id=None,
               reason: str = "global_cap", protected_ids=None, evicted: list = None) -> bool:
    """
    Evict the single lowest-value non-safety entry across all categories
    (or within `prefer_category` if given). Eviction order: lowest `uses`,
    then oldest `ts`. Returns True if anything was evicted.

    Never evicts safety:true. Logs every eviction with {user_id, category,
    text, reason} so we can tune caps.

    memory-update-recall Fix 4: `protected_ids` are entries just written in the
    current write pass (a fresh add, or the fresh side of a supersession). Their
    uses=0 made them the FIRST eviction target under the lowest-uses rule — so the
    correct new fact got evicted while the stale entry it replaced (uses>0) survived,
    the main recall drain. Protected entries are evicted only as a LAST resort, when
    every non-protected non-safety entry is already gone (so a hard cap can still be
    enforced). Gated by MEMORY_EVICT_PROTECT_FRESH_ENABLED.
    """
    protect = (protected_ids or set()) if config.MEMORY_EVICT_PROTECT_FRESH_ENABLED else set()
    # …and for MEMORY_EVICT_FRESH_GRACE_DAYS after it was written (2026-12-16): `uses` counts the turns an
    # entry has been shown, so a new entry is always the lowest and, once its own write pass was over, was
    # the next one out — on a full profile every new fact was evicted by the one after it.
    grace = float(getattr(config, "MEMORY_EVICT_FRESH_GRACE_DAYS", 0) or 0) if config.MEMORY_EVICT_PROTECT_FRESH_ENABLED else 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=grace)).isoformat() if grace > 0 else None
    primary = []    # (uses, ts, category, idx, entry) — non-protected
    recent = []     # written in the grace window, not in this pass: next, when nothing older is left
    fallback = []   # written in THIS pass: only touched if nothing else is evictable
    targets = ([prefer_category] if prefer_category
               else [c for c in profile.keys() if c != HISTORY_KEY])
    for cat in targets:
        entries = profile.get(cat) or []
        for i, e in enumerate(entries):
            if e.get("safety"):
                continue
            row = (e.get("uses", 0), e.get("ts", ""), cat, i, e)
            fresh = bool(cutoff) and (e.get("ts") or "") > cutoff
            (fallback if e.get("id") in protect else recent if fresh else primary).append(row)
    # Three tiers, not two. With one tier for "protected or fresh", a list whose every entry was written inside the
    # grace window had nothing in `primary`, and the lowest `uses` among the rest is always the entry being written
    # right now. Production 2026-12-22 (user 51, nine lessons, all under 14 days old): three lessons the coach wrote
    # that morning were each archived in the same second they were saved, and a restore the coach asked for by id
    # was archived again at once.
    candidates = primary or recent or fallback
    if not candidates:
        return False
    candidates.sort(key=lambda t: (t[0], t[1]))
    if prefer_category == "coaching_lessons" and _lessons_keep_the_newest(user_id):
        # A full list of lessons gives up its oldest, and never the one just saved. Every lesson is shown on every
        # turn, so `uses` is a lesson's age in turns and says nothing about its worth: "lowest uses" is the newest,
        # and the grace window only turns that round for the ones past it. Production: user 51's list has been full
        # since 2026-12-22 with nothing older than 14 days on it, and each of the 16 lessons written since was
        # archived at the next write of anything, the last on 12-24 three seconds after the coach saved it ("search
        # past texts before asking where home is"). User 110's three oldest lessons, each shown over 220 times, were
        # the only ones past the window, and went one a day from 12-22 to make room for lessons about nothing.
        candidates = (sorted(primary + recent, key=lambda t: t[4].get("restored_at") or t[1])
                      or sorted(fallback, key=lambda t: t[4].get("restored_at") or t[1]))
    _, _, cat, idx, victim = candidates[0]
    logger.info(
        "MEMORY_EVICT user_id=%s category=%s text=%r reason=%s",
        user_id, cat, victim.get("text"), reason,
    )
    # Archived, not deleted (2026-12-16): it moves to history like an entry closed as outdated, marked as
    # given up for ROOM, so the coach can swap it back (restore_entry) and nothing is lost for good.
    profile[cat].pop(idx)
    victim["invalidated_at"] = _now_iso()
    victim["invalidated_by"] = EVICTED_BY
    victim["invalidated_trigger"] = reason
    profile.setdefault(HISTORY_KEY, []).append({**victim, "category": cat})
    if evicted is not None:
        evicted.append({"id": victim.get("id"), "category": cat, "text": victim.get("text") or ""})
    return True


def _lessons_keep_the_newest(user_id) -> bool:
    """Goes with the lesson writer that writes after a real correction (lessons.from_corrections). With the writer
    before it, which wrote after most texts, oldest-out would empty a list of its real lessons in a few days."""
    import trial
    return trial.on("LESSONS_FROM_CORRECTIONS_ENABLED", user_id)


def restore_entry(profile: dict, entry_id: str) -> str | None:
    """Bring back an entry that was archived for ROOM (never one closed as no longer true): out of history,
    into its category again. Returns the category, or None when there is no such archived entry."""
    hist = profile.get(HISTORY_KEY) or []
    for i, e in enumerate(hist):
        if e.get("id") == entry_id and e.get("invalidated_by") == EVICTED_BY:
            cat = e.get("category")
            if not cat:
                return None
            hist.pop(i)
            live = {k: v for k, v in e.items()
                    if k not in ("invalidated_at", "invalidated_by", "invalidated_trigger", "category")}
            live["restored_at"] = _now_iso()      # brought back now: among lessons it is the newest, not the next out
            profile.setdefault(cat, []).append(live)
            return cat
    return None


def _soft_cap_for(category: str) -> int:
    """Per-category soft cap. Lessons carry their own (an instruction is longer than a
    fact, and five of them must not evict each other under the generic 400)."""
    if category == "coaching_lessons":
        return config.LESSONS_SOFT_CAP
    return config.USER_PROFILE_MEMORY_CATEGORY_SOFT_CAP


def _enforce_caps(profile: dict, user_id=None, *, protected_ids=None, evicted: list = None) -> None:
    """
    Enforce per-category soft cap then global hard cap. Soft cap evicts within
    the overflowing category; hard cap evicts globally. Safety entries are
    never targeted; if a category is entirely safety entries, the cap is
    silently exceeded (correct — safety dominates the budget by design).
    """
    hard = config.USER_PROFILE_MEMORY_CHAR_LIMIT

    for cat in list(profile.keys()):
        if cat == HISTORY_KEY:
            continue
        soft = _soft_cap_for(cat)
        while _category_chars(profile.get(cat) or []) > soft:
            if not _evict_one(profile, prefer_category=cat,
                              user_id=user_id, reason="category_soft_cap",
                              protected_ids=protected_ids, evicted=evicted):
                break

    while _profile_total_chars(profile) > hard:
        if not _evict_one(profile, user_id=user_id, reason="global_hard_cap",
                          protected_ids=protected_ids, evicted=evicted):
            break


def _ensure_categories(profile: dict) -> dict:
    """Make sure every known category exists as a list. Mutates and returns."""
    for cat in CATEGORIES:
        if cat not in profile:
            profile[cat] = []
        elif profile[cat] is None:
            profile[cat] = []
    return profile


_WEEKDAY_DATE_RE = re.compile(
    r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+"
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b",
    re.IGNORECASE,
)
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
FACT_MIN_WORDS = 3
# A two-word fact is still a fact when it STATES something about the user: "hates
# cardio", "prefers mornings", "uses Strava". "messed up" / "so tired" don't start
# with a stating verb and stay rejected. Founder (2026-09-11): "what if the three
# words is something like 'likes to run', that's useful no?" — it is, and so are these.
_STATING_VERBS = {
    "likes", "loves", "hates", "dislikes", "enjoys", "prefers", "avoids", "wants", "needs",
    "has", "uses", "takes", "tracks", "follows", "trains", "lifts", "runs", "swims", "bikes",
    "eats", "drinks", "cooks", "sleeps", "wakes", "works", "lives", "plays", "does", "skips",
    "cannot", "can't", "won't", "struggles", "commutes", "studies", "majors", "owns",
}


# Gendered third-person pronouns → neutral. Live 2026-09-15: the extractor wrote "his
# calorie-counting app" for a user whose profile says female. Deterministic floor under
# the prompt rule; subject pronouns (he/she) are left alone — facts are written without
# a subject, and "they is" would be worse than the miss. Order matters: -self forms
# and "hers" before "her"/"his".
_PRONOUN_SUBS = (
    (re.compile(r"\b(himself|herself)\b", re.I), "themself"),
    (re.compile(r"\bhers\b", re.I), "theirs"),
    (re.compile(r"\b(his|her)\b", re.I), "their"),
    (re.compile(r"\bhim\b", re.I), "them"),
)


def neutralize_pronouns(text: str) -> str:
    out = text or ""
    for rx, rep in _PRONOUN_SUBS:
        out = rx.sub(rep, out)
    return out


def sanitize_facts(facts, *, user_id=None) -> tuple:
    """Deterministic floor under the memory extractor, whatever model runs it.
    Returns (kept_facts, rejected_count). Rejects — and logs MEMORY_FACT_REJECTED
    with a reason — two shapes that reached prod on 2026-09-11:

      fragment      — fewer than FACT_MIN_WORDS words ("messed up", clipped from
                      "my gym schedule is all messed up" and stored as a CONSTRAINT,
                      which renders into every prompt as a rule about the user).
                      Exempt: safety_critical facts (a terse "bad knee" is exactly
                      the kind of thing we must never drop) and two-word facts that
                      open with a stating verb ("hates cardio", "uses Strava").
      date_mismatch — a weekday + calendar date that disagree ("Thursday, Sep 12,
                      2026" is a Saturday): the model did the date arithmetic wrong,
                      so the whole fact is untrustworthy. Recurring facts carry no
                      date and are unaffected.

    `skip` actions pass through untouched (they carry no text to judge)."""
    kept, rejected = [], 0
    for f in facts or []:
        if (f.get("action") or "").lower() == "skip":
            kept.append(f)
            continue
        text = (f.get("text") or "").strip()
        words = [w for w in re.split(r"\s+", text) if re.search(r"[A-Za-z0-9]", w)]
        is_safety = bool(f.get("safety_critical"))
        stating = len(words) == 2 and words[0].lower().strip("'\"") in _STATING_VERBS
        if len(words) < FACT_MIN_WORDS and not is_safety and not stating:
            logger.warning("MEMORY_FACT_REJECTED user_id=%s reason=fragment text=%r", user_id, text)
            rejected += 1
            continue
        bad_date = False
        for m in _WEEKDAY_DATE_RE.finditer(text):
            wd, mon, day, year = m.group(1).lower(), m.group(2).lower()[:3], int(m.group(3)), int(m.group(4))
            try:
                actual = date(year, _MONTHS[mon], day).strftime("%A").lower()
            except ValueError:
                actual = None  # impossible date (Feb 30) → mismatch too
            if actual != wd:
                bad_date = True
                break
        if bad_date:
            logger.warning("MEMORY_FACT_REJECTED user_id=%s reason=date_mismatch text=%r", user_id, text)
            rejected += 1
            continue
        neutral = neutralize_pronouns(text)
        if neutral != text:
            logger.info("MEMORY_FACT_NEUTRALIZED user_id=%s text=%r -> %r", user_id, text, neutral)
            f = dict(f, text=neutral)
        kept.append(f)
    return kept, rejected


# Food words that mark a training_preferences entry as a misfiled food preference, and
# training words that keep it where it is ("pre-workout meal timing" stays).
_FOOD_PREF_RE = re.compile(
    r"\b(eat|eats|eating|food|foods|canned|spicy|shake|shakes|protein bars?|snacks?|coffee|breakfast|lunch|"
    r"dinner|meals?|cooks?|cooking|veggies|vegetables?|fruits?|meat|chicken|beef|fish|dairy|milk|sugar|sweets?|"
    r"dessert|flavou?r|texture|tastes?|picky|cuisine|restaurants?|dining)\b", re.I)
_TRAINING_WORD_RE = re.compile(
    r"\b(cardio|lifts?|lifting|gym|workouts?|exercises?|squats?|bench|deadlifts?|machines?|barbell|dumbbells?|"
    r"reps|sets|split|pre-?workout|post-?workout)\b", re.I)


# Where misfiled food habits turn up: training_preferences (no food bucket existed) and
# schedule ("Gets a coffee every morning" — evicted there 2026-10-18 by a walk fact).
_FOOD_PREF_SOURCE_CATEGORIES = ("training_preferences", "schedule")
_TIMED_RE = re.compile(r"\b\d{1,2}(:\d{2})?\s*(am|pm)\b|\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\b|\b\d{1,2}[-–]\d{1,2}\b", re.I)


def reclassify_food_preferences(profile: dict, *, user_id=None) -> int:
    """Move food likes/dislikes that were filed under training_preferences (before the
    food_preferences bucket existed, or by a model that still routes them there) into
    food_preferences. Ids, timestamps and uses travel with the entry; nothing is lost.
    Returns the number moved."""
    if not getattr(config, "MEMORY_FOOD_PREFERENCES_ENABLED", True):
        return 0
    moved = 0
    for cat in _FOOD_PREF_SOURCE_CATEGORIES:
        src = profile.get(cat) or []
        for e in list(src):
            text = (e.get("text") or "") if isinstance(e, dict) else ""
            if not text or e.get("safety") or not _FOOD_PREF_RE.search(text) or _TRAINING_WORD_RE.search(text):
                continue
            # schedule: a food word inside a timed/dated line ("lunch break 12-1 weekdays") is
            # a schedule fact; a habit ("gets a coffee every morning") is a food preference.
            if cat == "schedule" and _TIMED_RE.search(text):
                continue
            src.remove(e)
            profile.setdefault("food_preferences", []).append(e)
            moved += 1
            logger.info("MEMORY_RECLASSIFIED user_id=%s from=%s to=food_preferences text=%r", user_id, cat, text[:80])
    return moved


# Facts that duplicate a TYPED column the coach already reads (the extractor prompt says
# not to emit them; the model does anyway). A duplicate costs cap room in a category
# and evicts a real fact — live 2026-10-17 (user 40): steps / cooking mix / Apple Watch /
# canned / spicy, all already on the row, filled training_preferences to 370/400.
_STEPS_DUP_RE = re.compile(r"\b(\d[\d,]{2,}|\d+k)\s*steps?\b|\bsteps? (a|per) day\b|\bdaily steps?\b", re.I)
_COOKING_DUP_RE = re.compile(
    r"\b(equal mix|mix of (eating out|cooking)|mostly (cooks|eats out|eating out|home-?cooked|dining hall)|"
    r"cooks most|eats out most|on the (dining|meal) plan|dining hall most|eats (at )?the dining hall|"
    r"cooks (at home|for (himself|herself|themselves)))\b", re.I)
_TOOLS = ("apple watch", "apple fitness", "apple health", "fitbit", "strava", "garmin", "oura", "whoop",
          "myfitnesspal", "google fit", "samsung health", "health app", "fitness app")
_TOOL_VERB_RE = re.compile(r"\b(uses?|using|tracks?|tracking|wears?|wearing|has|logs?)\b", re.I)
_DISLIKE_RE = re.compile(r"\b(dislikes?|doesn'?t eat|won'?t eat|does not eat|hates?|avoids?|can'?t eat|allergic to)\b", re.I)
_DAYS_DUP_RE = re.compile(r"\b\d\s*(?:-|–|to)?\s*\d?\s*days? (a|per) week\b", re.I)
_TIME_DUP_RE = re.compile(r"\b(gym|trains?|training|works? out|lifts?|workouts?)\b[^.]{0,30}\b(at|around|about|~)\s*\d{1,2}(:\d{2})?\s*(am|pm)\b", re.I)
_STOP = {"dislikes", "dislike", "doesn", "doesnt", "does", "not", "eat", "eats", "won", "wont", "hates", "hate",
         "avoids", "avoid", "cant", "can", "allergic", "to", "the", "and", "or", "of", "with", "any", "all",
         "especially", "like", "likes", "things", "stuff", "food", "foods", "products", "added", "most", "very",
         "really", "kind", "kinds", "type", "types", "that", "this", "them", "it", "a", "an", "in", "on", "for"}


def typed_column_duplicate(user, text: str) -> str | None:
    """The typed column `text` restates, or None. Conservative: the column must be filled
    AND the text must be about exactly that thing (a number of steps, the overall
    cooking situation, a tracker they use, a food already in restrictions, the weekly
    day count, the usual training time)."""
    t = (text or "").strip()
    if not t or user is None:
        return None
    low = t.lower()
    if getattr(user, "avg_steps", None) and _STEPS_DUP_RE.search(low):
        return "avg_steps"
    if (getattr(user, "cooking_situation", None) or "").strip() and _COOKING_DUP_RE.search(low):
        return "cooking_situation"
    tools = (getattr(user, "existing_tools", None) or "").lower().replace("_", " ")
    if tools and tools != "none" and _TOOL_VERB_RE.search(low):
        for name in _TOOLS:
            if name in low and (name in tools or name.split()[0] in tools):
                return "existing_tools"
    restrictions = (getattr(user, "restrictions", None) or "").lower()
    if restrictions and _DISLIKE_RE.search(low):
        words = [w for w in re.findall(r"[a-z][a-z'-]{3,}", low) if w not in _STOP]
        if words and any(w in restrictions for w in words):
            return "restrictions"
    if (getattr(user, "workout_days", None) or "") and _DAYS_DUP_RE.search(low) and not _TRAINING_PREF_HINT_RE.search(low):
        return "workout_days"
    if (getattr(user, "workout_time", None) or "") and _TIME_DUP_RE.search(low):
        return "workout_time"
    return None


# "prefers to train 3 days a week in the morning because…" carries a preference, not just the count
_TRAINING_PREF_HINT_RE = re.compile(r"\b(because|since|so that|prefers? (not )?to|would rather|wants? to)\b", re.I)


def apply_facts(profile, facts, *, user_id=None, user=None) -> tuple:
    """
    Pure-function write path. Takes the current user_profile_memory dict (or
    None) and a list of extraction-output dicts of shape:

        {"action": "add"|"update"|"skip",
         "category": "<one of CATEGORIES>",
         "text": "fact text",
         "replaces_text": "exact existing text being superseded" | None,
         "safety_critical": bool}

    Returns (new_profile, stats) where stats is a dict counting
    {added, updated, skipped, deduped, mismatched, invalid}.

    Safety rules:
      - Unknown `action` -> skip (logged).
      - Unknown `category` -> skip (logged).
      - update with non-matching replaces_text -> fall back to add (logged as
        MEMORY_UPDATE_MISMATCH per the A2 spec) so we never silently overwrite
        the wrong entry.
      - Write-time dedup ladder runs on both add and update-fallback-to-add.
      - safety_critical=True facts get safety:true on the entry; they're never
        evicted and never deduped against non-safety entries.

    Caller must read-modify-write the JSON column atomically inside a row lock.
    """
    profile = dict(profile) if profile else {}
    profile = _ensure_categories(profile)
    reclassify_food_preferences(profile, user_id=user_id)

    # TTL sweep FIRST: a stale grocery entry must not dedup-suppress (or be
    # supersession-matched against) the fresh haul arriving in this same write.
    expire_stale_entries(profile, user_id=user_id)

    stats = {"added": 0, "updated": 0, "skipped": 0,
             "deduped": 0, "mismatched": 0, "invalid": 0}

    # Fix 4: ids written in THIS pass are protected from the eviction pass below so a
    # fresh add / the fresh side of a supersession (uses=0) isn't evicted ahead of the
    # stale entry it just replaced.
    protected_ids = set()

    def _append(entry_list, fact_text, safety):
        entry = _new_entry(fact_text, safety=safety)
        entry_list.append(entry)
        protected_ids.add(entry["id"])
        return entry

    for fact in (facts or []):
        action = (fact.get("action") or "").lower()
        category = fact.get("category")
        text = (fact.get("text") or "").strip()
        replaces_text = (fact.get("replaces_text") or "").strip() or None
        is_safety = bool(fact.get("safety_critical"))

        if not text:
            stats["invalid"] += 1
            continue
        if category not in CATEGORIES:
            logger.warning("MEMORY_INVALID_CATEGORY user_id=%s category=%r text=%r",
                           user_id, category, text)
            stats["invalid"] += 1
            continue
        if action not in ("add", "update", "skip"):
            logger.warning("MEMORY_INVALID_ACTION user_id=%s action=%r text=%r",
                           user_id, action, text)
            stats["skipped"] += 1
            continue

        if action == "skip":
            stats["skipped"] += 1
            continue

        # A fact that restates a typed column the coach already reads is not stored —
        # it would only spend cap room and evict a real fact. Safety facts are exempt.
        if (user is not None and not is_safety and category != "coaching_lessons"
                and getattr(config, "MEMORY_TYPED_DUP_SKIP_ENABLED", True)):
            col = typed_column_duplicate(user, text)
            if col:
                logger.info("MEMORY_TYPED_DUP_SKIPPED user_id=%s category=%s column=%s text=%r",
                            user_id, category, col, text[:80])
                stats["skipped"] += 1
                continue

        entries = profile[category]

        if action == "update":
            if replaces_text:
                target = _find_substring_match(entries, replaces_text)
                if target is None and config.MEMORY_FUZZY_UPDATE_ENABLED and not is_safety:
                    # Fix 1: the substring match missed (a paraphrased replaces_text).
                    # Recover the intended entry by topic-token overlap so a paraphrase
                    # REPLACES rather than duplicating. Safety targets stay excluded
                    # (they close only via the explicit trigger-guarded invalidate).
                    target = _find_fuzzy_update_target(entries, replaces_text, text)
                    if target is not None:
                        logger.info(
                            "MEMORY_UPDATE_FUZZY_MATCH user_id=%s category=%s "
                            "replaces_text=%r matched=%r",
                            user_id, category, replaces_text, target.get("text"),
                        )
                if target is None and config.MEMORY_SEMANTIC_UPDATE_ENABLED and not is_safety:
                    # Fix 6: literal + lexical both missed — try the semantic tier for a
                    # synonym-level paraphrase ("Bedtime: 23:00" vs "sleeps ~12am now").
                    target = _find_semantic_update_target(entries, text,
                                                          category=category, user_id=user_id)
                    if target is not None:
                        logger.info(
                            "MEMORY_UPDATE_SEMANTIC_MATCH user_id=%s category=%s "
                            "replaces_text=%r matched=%r",
                            user_id, category, replaces_text, target.get("text"),
                        )
                if target is not None:
                    # Substring OR fuzzy match. Invalidate the old value (history-
                    # preserving, auditable) and add the new one.
                    invalidate_entry(profile, target["id"], by="superseded",
                                     trigger=(f"user_id:{user_id}" if user_id else "apply_facts_update"))
                    _append(entries, text, is_safety)
                    stats["updated"] += 1
                    continue
                logger.warning(
                    "MEMORY_UPDATE_MISMATCH user_id=%s category=%s "
                    "replaces_text=%r text=%r -> falling back to add",
                    user_id, category, replaces_text, text,
                )
                stats["mismatched"] += 1
            # fall through to add path

        # add (or update-fallback): run dedup ladder, then append.
        # Safety facts skip the dedup against non-safety; only safety-safety
        # exact match counts as dup (we don't want a non-safety dedup hit
        # to suppress a safety-elevated repeat of the same text).
        if is_safety:
            dup = next((e for e in entries
                        if e.get("safety") and (e.get("text") or "").strip().lower()
                        == text.lower()), None)
        else:
            dup = _find_duplicate(entries, text)

        if dup is not None:
            # Refresh the existing entry's timestamp & promote safety if needed.
            dup["ts"] = _now_iso()
            if is_safety and not dup.get("safety"):
                dup["safety"] = True
            stats["deduped"] += 1
            continue

        # Failure-5b supersession: a numeric-divergent near-match (same fact, new
        # value — "trains 3 days/week" -> "trains 5 days/week") is superseded, not
        # left to coexist. Non-safety only; a unique match required (ambiguous ->
        # plain add, never guess).
        if not is_safety:
            super_target = _find_supersession_target(entries, text)
            if super_target is not None:
                invalidate_entry(profile, super_target["id"], by="superseded_by_recency",
                                 trigger=(f"user_id:{user_id}" if user_id else "apply_facts_add"))
                _append(entries, text, is_safety)
                stats["updated"] += 1
                continue

        # Fix 3: a plain add that CONTRADICTS a unique same-topic non-safety entry
        # (value word changed, no numeric to key on — e.g. changed preferred gym)
        # supersedes it rather than coexisting. Conservative: high overlap + a single
        # unique match required, so distinct-but-related facts are never collapsed.
        if not is_safety and config.MEMORY_WRITE_DEDUP_ENABLED:
            topic_target = _find_topic_supersession_target(entries, text)
            if topic_target is not None:
                logger.info(
                    "MEMORY_TOPIC_SUPERSEDE user_id=%s category=%s old=%r new=%r",
                    user_id, category, topic_target.get("text"), text,
                )
                invalidate_entry(profile, topic_target["id"], by="superseded_by_topic",
                                 trigger=(f"user_id:{user_id}" if user_id else "apply_facts_add"))
                _append(entries, text, is_safety)
                stats["updated"] += 1
                continue

        # NOTE: the Fix 6 semantic (Haiku) tier is deliberately NOT wired into this
        # plain-add path. It would fire a model call on EVERY novel same-category add
        # (most of which are genuinely new facts), adding latency under the row lock and
        # cost on the common path. It runs only on an explicit `update` above — the exact
        # spot where a synonym-level paraphrase logs MEMORY_UPDATE_MISMATCH.
        _append(entries, text, is_safety)
        stats["added"] += 1

    # Fix 3: a recovery fact added above closes the same-topic transient states it
    # supersedes, in the same write — before caps, so the freed room is real.
    supersede_resolved_safety(profile, user_id=user_id)

    evicted = []
    _enforce_caps(profile, user_id=user_id, protected_ids=protected_ids, evicted=evicted)
    if evicted:
        stats["evicted"] = evicted            # what had to be archived for room (handle_remember tells the coach)
    return profile, stats


def render_categories(profile, categories, *, include_safety_universal=True,
                      show_ids=False):
    """
    Render a list of categories' entries as a single text block. Categories
    not in the profile are silently skipped. If include_safety_universal is
    True (default), all safety:true entries from `constraints` are appended
    regardless of whether 'constraints' is in `categories` — implementing the
    A4 "safety facts are always injected" rule.

    memory-update-recall Fix 2: with show_ids=True each fact is rendered as
    "- text [id:<id>]" so the model can target it precisely with
    remember(action="update"/"invalidate", entry_id=<id>). The id shown is the
    entry's own id — exactly what invalidate_entry expects. Off by default so
    non-loop read paths keep their id-free rendering.

    Returns (rendered_text, injected_ids). The injected_ids list lets the
    caller queue the async `uses` bump from A4.
    """
    profile = profile or {}
    seen_ids = set()
    lines = []
    injected_ids = []

    def _fmt(entry):
        import person_facts
        note = person_facts.label(entry)             # '' unless it is a fact the coach worked out (step 5.4)
        return f"- {entry['text']}{note} [id:{entry['id']}]" if show_ids else f"- {entry['text']}{note}"

    for cat in categories:
        for e in profile.get(cat) or []:
            if e.get("id") in seen_ids:
                continue
            seen_ids.add(e["id"])
            lines.append(_fmt(e))
            injected_ids.append(e["id"])

    if include_safety_universal:
        safety_extras = []
        for e in profile.get("constraints") or []:
            if not e.get("safety"):
                continue
            if e.get("id") in seen_ids:
                continue
            seen_ids.add(e["id"])
            safety_extras.append(_fmt(e))
            injected_ids.append(e["id"])
        if safety_extras:
            lines.append("")
            lines.append("Safety constraints (always remembered):")
            lines.extend(safety_extras)

    return "\n".join(lines), injected_ids


def bump_uses(profile, entry_ids) -> dict:
    """
    Increment `uses` for each id in entry_ids. Mutates and returns the profile.
    Per A4, this runs async in the daemon-thread path, not on the read path.
    """
    if not entry_ids:
        return profile
    target = set(entry_ids)
    for cat, entries in (profile or {}).items():
        if cat == HISTORY_KEY:
            continue
        for e in entries or []:
            if e.get("id") in target:
                e["uses"] = (e.get("uses") or 0) + 1
    return profile


def invalidate_entry(profile, entry_id, *, by, trigger=None, at=None) -> bool:
    """
    Invalidate a currently-valid entry by id: stamp lifecycle metadata and MOVE
    it into HISTORY_KEY (out of every live reader's path). Returns True if
    invalidated, False if not found OR rejected.

    Safety guard (load-bearing once the model gets write access in Phase 3): a
    `safety:true` entry may only be closed WITH a recorded `trigger` — the message
    id / actor that justified it. A safety closure without a trigger is REJECTED
    (the entry stays valid) and logged; a hallucinated invalidation of a real
    allergy/injury is the worst single write this system can make. Every genuine
    safety closure logs at WARNING so nightly consolidation can surface it.
    """
    for cat in list((profile or {}).keys()):
        if cat == HISTORY_KEY:
            continue
        entries = profile.get(cat) or []
        for i, e in enumerate(entries):
            if e.get("id") != entry_id:
                continue
            if e.get("safety") and not (trigger and str(trigger).strip()):
                logger.warning(
                    "SAFETY_INVALIDATION_REJECTED entry_id=%s by=%s reason=no_trigger text=%r",
                    entry_id, by, e.get("text"),
                )
                return False
            e["invalidated_at"] = at or _now_iso()
            e["invalidated_by"] = by
            e["invalidated_trigger"] = trigger
            profile.setdefault(HISTORY_KEY, []).append({**e, "category": cat})
            entries.pop(i)
            if e.get("safety"):
                logger.warning(
                    "SAFETY_INVALIDATION entry_id=%s by=%s trigger=%s text=%r",
                    entry_id, by, trigger, e.get("text"),
                )
            return True
    return False


# ─── heartbeat-stale-thread Fix 2: TTL aging for transient categories ─────────

def _category_ttl_days(category: str) -> int:
    """TTL in days for a category, 0 = no TTL. Only food_on_hand ages today;
    config-driven so the knob is a deploy variable, not a code change."""
    return config.FOOD_ON_HAND_TTL_DAYS if category == "food_on_hand" else 0


def _entry_age_days(entry: dict, now: datetime) -> float:
    ts = entry.get("ts")
    if not ts:
        return 0.0
    try:
        parsed = datetime.fromisoformat(ts)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return 0.0
    return (now - parsed).total_seconds() / 86400.0


def expire_stale_entries(profile, *, user_id=None, now=None) -> list:
    """Invalidate (into __history__ — auditable, never a silent delete) entries past
    their category's TTL. Freshness discipline for transient inventory: grocery
    bought Aug 6 is irrelevant by Aug 20 and must age OUT of every prompt, not live
    forever. Safety entries are always skipped, whatever category they sit in.
    Returns the closed (category, entry) pairs so consolidation can report them in
    the human-readable summary. Runs on every apply_facts write and nightly."""
    now = now or datetime.now(timezone.utc)
    closed = []
    for cat in [c for c in (profile or {}).keys() if c != HISTORY_KEY]:
        ttl = _category_ttl_days(cat)
        if not ttl:
            continue
        for e in list(profile.get(cat) or []):
            if e.get("safety"):
                continue
            age = _entry_age_days(e, now)
            if age > ttl and invalidate_entry(profile, e["id"], by="expired:ttl"):
                logger.info("MEMORY_TTL_EXPIRE user_id=%s category=%s age_days=%d text=%r",
                            user_id, cat, int(age), e.get("text"))
                closed.append((cat, e))
    return closed


# ─── heartbeat-stale-thread Fix 3: superseded safety states close ─────────────
#
# Live evidence: 13 immortal constraints entries, one GI-illness arc, "fully
# recovered" coexisting with five "currently experiencing…" — 1,428 chars squatting
# eviction-immune against a 400-char soft cap, which is WHY real food data was
# being evicted. A resolution-phrased safety entry closes older same-topic
# transient states through the trigger-guarded invalidate (WARNING-logged, never
# silent). Deterministic and precision-first, in the A5 regex-floor style: every
# condition below must hold, and allergies are categorically excluded — a durable
# fact ("bad knee - doctor said no squats") is NEVER machine-closed.

_SAFETY_RESOLUTION_RE = re.compile(
    r"\b(recovered|resolved|healed|cleared\s+up|back\s+to\s+normal|"
    r"all\s+better|feeling\s+better|no\s+longer|subsided|gone\s+away)\b", re.I)
_SAFETY_TRANSIENT_RE = re.compile(
    r"\b(currently|recently|still|holding\s+off|for\s+now|at\s+the\s+moment|"
    r"this\s+week|experiencing|active(?:ly)?)\b", re.I)
_ALLERGY_RE = re.compile(r"allerg|intoleran", re.I)

# Body-system topic buckets: a resolution only closes states about the SAME
# system. Word-boundary anchored where the token is short/ambiguous.
_SAFETY_TOPIC_RES = {
    name: re.compile(pat, re.I) for name, pat in {
        "gi": (r"\bgut\b|stomach|gastro|digest|bowel|nause|vomit|diarrh|constipat|"
               r"bloat|\bgas\b|appetite|parasit|cyclospora|giardia|food\s+poisoning|\bgi\b"),
        "shoulder": r"shoulder|rotator",
        "knee": r"\bknees?\b",
        "back": r"\bback\b|spine|lumbar",
        "hip": r"\bhips?\b",
        "wrist": r"\bwrists?\b",
        "ankle": r"\bankles?\b",
        "elbow": r"\belbows?\b",
        "neck": r"\bneck\b",
        "hamstring": r"hamstring",
        "illness": r"\bflu\b|fever|covid|migraine|headache",
    }.items()
}


def _safety_topics(text: str) -> set:
    t = text or ""
    return {name for name, pat in _SAFETY_TOPIC_RES.items() if pat.search(t)}


def supersede_resolved_safety(profile, *, user_id=None) -> list:
    """Close safety entries superseded by a newer, same-topic resolution entry.
    Closure conditions (ALL required): the entry is strictly older than the
    resolver; it is transient-phrased or itself an older resolution; the two share
    a body-system topic; it carries no allergy vocabulary. Trigger records the
    resolver (`resolved_by:<id>:<text>`), and invalidate_entry's Phase-1 guard
    WARNING-logs every closure. Returns closed (category, entry, resolver) triples
    for consolidation's human-readable summary. Flag: MEMORY_SAFETY_SUPERSESSION_ENABLED."""
    if not config.MEMORY_SAFETY_SUPERSESSION_ENABLED:
        return []
    closed = []
    for cat in [c for c in (profile or {}).keys() if c != HISTORY_KEY]:
        entries = [e for e in (profile.get(cat) or []) if e.get("safety")]
        # A resolver need NOT be safety-flagged: the model emits "fully recovered"
        # with safety_critical either way (live-gate finding, run 3/3) — the
        # precision comes from the closure conditions, not the resolver's flag.
        # Closure TARGETS stay safety-only; non-safety staleness ages via the
        # existing eviction/stale passes.
        resolutions = [e for e in (profile.get(cat) or [])
                       if _SAFETY_RESOLUTION_RE.search(e.get("text", ""))]
        if not resolutions:
            continue
        for e in entries:
            text = e.get("text", "")
            if _ALLERGY_RE.search(text):
                continue
            if not (_SAFETY_TRANSIENT_RE.search(text)
                    or _SAFETY_RESOLUTION_RE.search(text)):
                continue
            topics = _safety_topics(text)
            resolvers = [r for r in resolutions
                         if r["id"] != e["id"]
                         and (r.get("ts") or "") > (e.get("ts") or "")
                         and topics & _safety_topics(r.get("text", ""))]
            if not resolvers:
                continue
            resolver = max(resolvers, key=lambda r: r.get("ts") or "")
            trigger = f"resolved_by:{resolver['id']}:{resolver.get('text', '')[:60]}"
            if invalidate_entry(profile, e["id"], by="superseded_by_resolution",
                                trigger=trigger):
                closed.append((cat, e, resolver))
    return closed


# ─── A5: deterministic safety pre-pass ───────────────────────────────────────
#
# Runs on every inbound user message BEFORE the LLM extraction queues. The
# regex is a guaranteed floor: even if Haiku misses, drops the extraction call,
# or returns invalid JSON, safety-critical facts still land somewhere.
#
# Routing (column-as-source-of-truth, per A1):
#   - dietary identity (vegan/vegetarian/kosher/halal) -> User.diet
#   - specific allergies/intolerances -> User.restrictions (append, dedup)
#   - injuries / medical / doctor's orders -> JSON constraints, safety:true
#
# This is paired with the safety_critical field in A2's Haiku output. Both
# write paths converge on the same dedup ladder via apply_facts() for JSON
# entries, so a regex hit + a Haiku hit on the same fact result in one entry.

# Injury vocabulary — verb + object form. We capture surrounding context
# up to the next clause boundary (sentence terminator OR a coordinating
# conjunction like ", also" / ", and" / ", but"). Without the conjunction
# stop, a single message that mentions an injury and an allergy in one
# sentence ("I tweaked my shoulder, also I'm allergic to whey") would
# capture both into the injury constraint, duplicating the allergy across
# User.restrictions AND JSON constraints — violating column-as-source-of-truth.
_CLAUSE_STOP = r"(?:[.!?\n]|,\s*(?:also|and|but|plus)\b)"

_INJURY_RE = re.compile(
    r"\b("
    # Verb-leading: "tweaked my shoulder", "pulled my hamstring"
    r"(?:tweaked|hurts?|hurt|pulled|tore|torn|sprained|broke|broken|strained|"
    r"injured|aching|stiff|jammed|wrecked|messed\s+up|screwed\s+up|fucked\s+up)"
    rf"(?:(?!{_CLAUSE_STOP}).){{0,80}}"
    r"|"
    # "bad knee/shoulder/back/..." possessive form
    r"bad\s+(?:knee|shoulder|back|hip|wrist|ankle|elbow|neck)"
    rf"(?:(?!{_CLAUSE_STOP}).){{0,40}}"
    r"|"
    # Body-part-leading complaint: "shoulder's killing me", "my knees are sore",
    # "back is acting up", "hip's been bothering me". Added because verb-
    # leading patterns miss natural SMS phrasing like "my shoulder's killing me"
    # which is exactly the kind of injury report a goodnight-bypass would drop.
    # Allow up to ~20 chars of auxiliary words (is, are, been, has been, etc.)
    # between the body part and the complaint verb.
    r"(?:knees?|shoulders?|backs?|hips?|wrists?|ankles?|elbows?|necks?|"
    r"hamstrings?|quads?|calves?|biceps?|triceps?|delts?|lats?|traps?|"
    r"glutes?|abs?|pecs?|forearms?)"
    r"[\s'a-z]{0,20}?"  # non-greedy gap for possessive + auxiliaries
    r"\b(?:killing|aching|sore|acting\s+up|bothering|hurting|tight|"
    r"throbbing|locked\s+up|shot|toast|wrecked)\b"
    rf"(?:(?!{_CLAUSE_STOP}).){{0,40}}"
    r")",
    re.IGNORECASE,
)

# Allergy / intolerance — specific foods or dietary intolerances.
# Captures the substance for the User.restrictions append.
_ALLERGY_RE = re.compile(
    r"\b("
    r"allergic\s+to\s+\w+(?:\s+\w+)?"
    r"|"
    r"(?:lactose|gluten|nut|dairy|shellfish|soy|egg|peanut|tree[- ]?nut)"
    r"[- ]?(?:intolerant|intolerance|allergy|allergic|free)"
    r"|"
    r"can(?:'t|not)\s+eat\s+\w+(?:\s+\w+)?"
    r")\b",
    re.IGNORECASE,
)

# Medical conditions worth flagging permanently.
_MEDICAL_RE = re.compile(
    r"\b(pregnant|diabetic|diabetes|asthma|asthmatic|heart\s+condition|"
    r"kidney\s+(?:stones?|disease|issue|problem)|high\s+blood\s+pressure|"
    r"hypertension|epilep(?:sy|tic))\b",
    re.IGNORECASE,
)

# Dietary identity — these go to User.diet, not to constraints.
_DIET_IDENTITY_RE = re.compile(
    r"\b(vegan|vegetarian|pescatarian|kosher|halal|carnivore|keto)\b",
    re.IGNORECASE,
)

# Doctor's orders / PT recommendations — wide context window because the
# pattern is "person + told/said + advice" with up to ~40 chars between.
# Stops at clause boundaries so it doesn't sweep across into other facts.
_DOCTOR_RE = re.compile(
    r"\b(doctor|doc|physical\s+therapist|pt|chiropractor|surgeon)\b"
    rf"(?:(?!{_CLAUSE_STOP}).){{0,40}}"
    r"\b(told|said|recommended|advised|warned|wants)\b"
    rf"(?:(?!{_CLAUSE_STOP}).){{0,80}}",
    re.IGNORECASE,
)


def _extract_substring(match) -> str:
    """Return the trimmed full match text — what we'll persist as the fact."""
    return match.group(0).strip().rstrip(".,!?;:").strip()


def detect_safety_signals(user_message: str) -> dict:
    """
    Pure function. Scan an inbound user message and return a routing decision:

        {
            "diet": "vegan" | None,                # set User.diet
            "restrictions_append": [str, ...],     # append-and-dedup to User.restrictions
            "constraints": [str, ...],             # JSON entries, safety:true
        }

    Empty fields mean no action. Caller writes them under a row lock.
    All matches are case-insensitive; persisted text is the verbatim match.
    """
    text = user_message or ""
    out = {"diet": None, "restrictions_append": [], "constraints": []}

    diet_match = _DIET_IDENTITY_RE.search(text)
    if diet_match:
        out["diet"] = diet_match.group(1).lower()

    for m in _ALLERGY_RE.finditer(text):
        snippet = _extract_substring(m)
        if snippet and snippet.lower() not in (s.lower() for s in out["restrictions_append"]):
            out["restrictions_append"].append(snippet)

    for regex in (_INJURY_RE, _MEDICAL_RE, _DOCTOR_RE):
        for m in regex.finditer(text):
            snippet = _extract_substring(m)
            if snippet and snippet.lower() not in (s.lower() for s in out["constraints"]):
                out["constraints"].append(snippet)

    return out


def _append_to_restrictions(existing: str, new_items: list) -> str:
    """
    Append new restriction snippets to User.restrictions (a free-form Text
    column) with case-insensitive substring dedup. Preserves whatever
    formatting the user already had — we just join new items with '; '.
    """
    existing = (existing or "").strip()
    existing_lower = existing.lower()
    additions = []
    for item in new_items:
        item_l = item.lower().strip()
        if not item_l:
            continue
        if item_l in existing_lower:
            continue
        if any(item_l in a.lower() for a in additions):
            continue
        additions.append(item.strip())
    if not additions:
        return existing
    if existing:
        return existing + "; " + "; ".join(additions)
    return "; ".join(additions)


def apply_safety_signals_task(user_id: int, user_message: str):
    """
    Background-thread entry point: run the regex pre-pass against a message
    and persist any matches under the row lock. Idempotent — running twice
    on the same message is a no-op because every write path dedupes.

    Routing follows A1's column-as-source-of-truth rule:
      - diet -> User.diet (overwrite only if user.diet is empty; never clobber
        an existing diet because that's a hard preference the user set)
      - allergies/intolerances -> append to User.restrictions, dedup
      - injuries/medical/doctor's orders -> apply_facts() to JSON constraints
        with safety_critical=True, sharing the dedup ladder + cap enforcement

    With config.SAFETY_MENTIONS_TO_COACH_ENABLED (safety_mentions.py) none of that is written here. A match
    is not a meaning: a joke about a dessert "giving me diabetes" was saved as a medical note, "hurt my macros"
    as an injury. The match is kept for the coach's next reply turn, and the coach saves what the person
    actually said about themselves.
    """
    if getattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", False):
        import safety_mentions
        safety_mentions.note_inbound(user_id, user_message)
        return
    signals = detect_safety_signals(user_message)
    if (not signals["diet"] and not signals["restrictions_append"]
            and not signals["constraints"]):
        return

    from models import get_session, User as _User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        user = (session.query(_User)
                .filter(_User.id == user_id)
                .with_for_update(key_share=True)   # see agent_tools.handle_remember
                .one_or_none())
        if not user:
            return

        changed = False
        json_changed = False

        # diet: never overwrite a user-set value (it could be a free-form
        # phrase like "omnivore, mostly chicken"); only set if empty.
        if signals["diet"] and not (user.diet or "").strip():
            user.diet = signals["diet"]
            changed = True
            logger.info("SAFETY_REGEX_DIET user_id=%s value=%s", user_id, signals["diet"])

        if signals["restrictions_append"]:
            new_text = _append_to_restrictions(
                user.restrictions, signals["restrictions_append"]
            )
            if new_text != (user.restrictions or ""):
                user.restrictions = new_text
                changed = True
                logger.info(
                    "SAFETY_REGEX_RESTRICTIONS user_id=%s appended=%s",
                    user_id, signals["restrictions_append"],
                )

        if signals["constraints"]:
            # De-deixis floor: these snippets are the user's literal phrasing
            # ("currently experiencing... today") stored as durable safety text —
            # pin any relative day-words to dates before they go immortal.
            from timefmt import resolve_deixis
            facts = [
                {"action": "add", "category": "constraints",
                 "text": resolve_deixis(snippet, user), "replaces_text": None,
                 "safety_critical": True}
                for snippet in signals["constraints"]
            ]
            current = dict(user.user_profile_memory or {})
            new_profile, stats = apply_facts(current, facts, user_id=user_id)
            if stats["added"] > 0 or stats["deduped"] > 0:
                user.user_profile_memory = new_profile
                changed = True
                json_changed = True
                logger.info(
                    "SAFETY_REGEX_CONSTRAINTS user_id=%s added=%d deduped=%d",
                    user_id, stats["added"], stats["deduped"],
                )

        if json_changed:
            flag_modified(user, "user_profile_memory")
        if changed:
            session.commit()
    except Exception as e:
        logger.warning("SAFETY_REGEX_FAILED user_id=%s err=%s", user_id, e)
    finally:
        session.close()


# ─── A6: delivered coaching points (repetition guard) ───────────────────────
#
# A running list of substantive coaching points already delivered in past
# turns — "explained progressive overload", "set deload week of 6/9". Injected
# into every coach prompt so the model can REFERENCE rather than RE-DELIVER.
#
# Stored as a single Text column (User.delivered_coaching_points), capped at
# COACHING_POINTS_CHAR_LIMIT. Newest-first ordering: when we exceed the cap
# we drop from the tail (oldest points first). One bullet per line, terse.

_COACHING_POINT_MAX_LEN = 120  # per-line guard so one verbose Haiku output can't eat the whole cap


_DATED_POINT_RE = re.compile(r"^\d{2}-\d{2}\s+")


def _undated(line: str) -> str:
    return _DATED_POINT_RE.sub("", (line or "").strip())


def merge_coaching_points(existing: str, new_points, today: str | None = None) -> str:
    """
    Pure function. Take the existing delivered_coaching_points text and a list
    of new tag strings; prepend the new tags (newest first), dedup case-
    insensitively, and trim from the tail to fit COACHING_POINTS_CHAR_LIMIT.

    Returns the new text. Empty string if nothing accumulated.
    """
    existing = (existing or "").strip()
    existing_lines = [ln.strip() for ln in existing.split("\n") if ln.strip()]
    existing_lower = {ln.lower() for ln in existing_lines}

    # A point carries the day it was made ("12-07 explained …"), so the coach can say "same as yesterday". The
    # date is not part of what makes two points the same.
    existing_lower = {_undated(ln).lower() for ln in existing_lines}
    stamp = (today or "").strip()
    additions = []
    for raw in (new_points or []):
        line = (raw or "").strip()
        if not line:
            continue
        if len(line) > _COACHING_POINT_MAX_LEN:
            line = line[:_COACHING_POINT_MAX_LEN].rstrip() + "…"
        low = line.lower()
        if low in existing_lower:
            continue
        if any(low == _undated(a).lower() for a in additions):
            continue
        additions.append(f"{stamp} {line}" if stamp else line)

    combined = additions + existing_lines

    cap = config.COACHING_POINTS_CHAR_LIMIT
    while combined and sum(len(s) + 1 for s in combined) > cap:
        combined.pop()  # drop oldest

    return "\n".join(combined)


def extract_and_store_coaching_points_task(user_id: int, user_message: str, coach_response: str):
    """
    Background daemon task. Ask Haiku to identify any SUBSTANTIVE coaching
    points the coach delivered in this turn (explanations, plan decisions,
    rules, calculations) — NOT logistics, NOT acknowledgments, NOT small
    talk. Persist them to User.delivered_coaching_points under the row lock.

    Tags are short ("explained progressive overload", "set deload week of 6/9")
    so the coach can scan past delivered points cheaply and reference rather
    than repeat.
    """
    import anthropic
    import json
    from models import get_session, User as _User

    client = make_client()

    prompt = f"""You are keeping the list of things a coach has already TAUGHT or SETTLED with one person over text, so the coach does not explain the same thing to them twice.

Keep only what will still be true and worth not repeating next week:
  YES — an explanation of how or why something works ("explained that cardio machine calorie readouts run high, so burned calories are not added back to the food target")
  YES — a standing rule or decision about their plan ("set protein target to 110g", "decided upper/lower four days a week")
  YES — a warning or instruction that keeps applying ("warned against overhead pressing while the shoulder hurts")

Do NOT keep records of the day. These are already in the log and they push the lasting points off the list:
  NO — anything logged or corrected ("logged lat pulldown 20 lb 3x12", "corrected the meal to veggie fajitas")
  NO — running totals or what is left today ("day is at 863 cal", "49g short on protein")
  NO — advice for one meal or one day ("have a shake after barre tonight", "eat before the 6:30 class")
  NO — questions, praise, acknowledgments, small talk

User said: "{user_message}"
Coach said: "{coach_response}"

Return ONLY valid JSON:
  {{"points": ["short tag 1"]}}

Rules:
  - Each tag starts with a verb ("explained", "set", "decided", "warned") and says WHAT was explained, in enough words that the coach will recognise the same topic when it comes up again.
  - Only what the coach actually explained or decided in THIS turn, in its own words. Something the coach OFFERED and they have not accepted is not a decision ("I can save those as your upper day" is an offer: keep nothing). Never add a detail that is not in the text above.
  - Most turns have none. A turn that only logs food or a workout has none.
  - Keep each tag under 110 characters.
  - Nothing lasting in this turn: {{"points": []}}
"""

    try:
        response = client.messages.create(
            model="claude-haiku-4-5-20251001",
            # 600: tags are terse (<100 chars each) but a dense coaching turn can
            # emit several; headroom so the list never cuts mid-array.
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}],
        )
        # Defer import to avoid circular: memory.py is imported by app.py which
        # also imports cost_tracking. cost_tracking imports models lazily.
        from cost_tracking import track
        track(user_id, "memory.extract_coaching_points",
              "claude-haiku-4-5-20251001", response)
        raw = response.content[0].text.strip().replace("```json", "").replace("```", "").strip()
        if "}" in raw:
            raw = raw[:raw.rindex("}") + 1]
        data = json.loads(raw)
        points = data.get("points", [])
        if not points:
            return

        session = get_session()
        try:
            user = (session.query(_User)
                    .filter(_User.id == user_id)
                    .with_for_update(key_share=True)   # see agent_tools.handle_remember
                    .one_or_none())
            if not user:
                return
            try:
                from timefmt import resolve_tz
                from datetime import datetime as _dt, timezone as _tz
                today = _dt.now(_tz.utc).astimezone(resolve_tz(user)).strftime("%m-%d")
            except Exception:  # noqa: BLE001
                today = None
            new_text = merge_coaching_points(user.delivered_coaching_points, points, today)
            if new_text != (user.delivered_coaching_points or ""):
                user.delivered_coaching_points = new_text
                session.commit()
                logger.info(
                    "COACHING_POINTS_UPDATE user_id=%s added=%d total_chars=%d",
                    user_id, len(points), len(new_text),
                )
        finally:
            session.close()
    except Exception as e:
        logger.warning("COACHING_POINTS_FAILED user_id=%s err=%s", user_id, e)


def update_memory_uses_task(user_id: int, entry_ids):
    """
    Background daemon-thread task: bump `uses` for the given entry ids on the
    user's user_profile_memory column. Acquires the same SELECT ... FOR UPDATE
    row lock as the extraction write path, so concurrent extractions and
    uses-bumps serialize on a single critical section per user.

    Imported here (not at module top) to avoid a circular import with models.

    Uses flag_modified because SQLAlchemy's JSON column tracker treats nested
    mutations as a no-op (it sees the same dict identity assigned and doesn't
    issue an UPDATE). Without flag_modified, the increment is invisibly lost.
    """
    if not entry_ids:
        return
    from models import get_session, User as _User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        user = (session.query(_User)
                .filter(_User.id == user_id)
                .with_for_update(key_share=True)   # see agent_tools.handle_remember
                .one_or_none())
        if not user:
            return
        current = dict(user.user_profile_memory or {})
        bump_uses(current, entry_ids)
        user.user_profile_memory = current
        flag_modified(user, "user_profile_memory")
        session.commit()
    except Exception as e:
        logger.warning("MEMORY_USES_BUMP_FAILED user_id=%s err=%s", user_id, e)
    finally:
        session.close()
