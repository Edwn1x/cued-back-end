"""
parse_set_text — the terse forms a person actually types mid-set.

  190 x4 · 190x4 · 190 for 4 · bench 190 x4 · set 3 190x4 · did 4 at 190 ·
  only got 3 · skipped incline · done / that's it / finished

Returns a SetUpdate (kind: set | skip | close) or None when it isn't a set —
the normal coaching turn proceeds. Targets the next undone set of the exercise
named, else of the exercise most recently referenced (last done set), else the
first exercise with an undone set.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


CLOSE_RE = re.compile(r"^\s*(done|finished|finish|that'?s it|thats it|all done|im done|i'?m done|wrapped|wrapped up)\W*$", re.I)
SKIP_RE = re.compile(r"^\s*(skip(?:ped|ping)?|no|dropped)\s+(.+?)\W*$", re.I)
SET_IDX_RE = re.compile(r"\bset\s*(\d+)\b", re.I)
W_X_R = re.compile(r"(\d+(?:\.\d+)?)\s*(?:x|×|\*|for)\s*(\d+)\b", re.I)          # 190x4 · 190 x4 · 190 for 4
R_AT_W = re.compile(r"(?:did|got|hit)?\s*(\d+)\s*(?:at|@)\s*(\d+(?:\.\d+)?)\b", re.I)  # did 4 at 190
ONLY_R = re.compile(r"^\s*(?:only|just|barely)\s+(?:got|did|hit|made|managed\s+)?\s*(\d+)\W*$", re.I)  # only got 3 (a MISS at planned weight)
LB_R = re.compile(r"(\d+(?:\.\d+)?)\s*(?:lb|lbs)\b", re.I)
# structured multi-set forms (capture weight, sets, reps) — the sentences a person types when
# they narrate a whole exercise, not a single terse deviation.
W_S_R = re.compile(r"(\d+(?:\.\d+)?)\s*(?:lbs?)?\s*(?:for|x|×|@)?\s*(\d+)\s*sets?\s*(?:of|x|×|@|for)?\s*(\d+)\s*(?:reps?)?", re.I)  # 135 for 3 sets 7 reps / 3 sets of 8
S_R_AT_W = re.compile(r"(\d+)\s*(?:sets?\s*(?:of\s*)?|x|×)\s*(\d+)\s*(?:reps?\s*)?(?:at|@)\s*(\d+(?:\.\d+)?)", re.I)  # 3 sets of 7 at 135 / 3x7 at 135
W_X_S_X_R = re.compile(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+)\s*[x×]\s*(\d+)\b", re.I)  # 135x3x8 (weight × sets × reps)
SETS_OR_REPS_WORD = re.compile(r"\b(?:sets?|reps?)\b", re.I)


@dataclass
class SetUpdate:
    kind: str                      # "set" | "skip" | "close"
    exercise: str | None = None    # slug when named
    set_index: int | None = None   # 0-based when "set 3" was said
    weight: float | None = None
    reps: int | None = None
    sets: int = 1                  # >1 for a structured multi-set report ("135 for 3 sets 7 reps")
    raw: str = ""


# Words in a terse set report that are not an exercise's name: what is left once they and the numbers are gone is
# the name, if one was given ("did squats with 135 for 3 sets 7 reps each" → "squats").
_NOT_A_NAME = {"i", "im", "my", "me", "the", "a", "an", "and", "then", "also", "now", "today", "again", "more",
               "did", "do", "done", "got", "get", "hit", "made", "managed", "only", "just", "barely", "on", "at", "for",
               "with", "of", "each", "every", "x", "set", "sets", "rep", "reps", "lb", "lbs", "kg", "kgs", "pound",
               "pounds", "last", "first", "second", "third", "fourth", "final", "next", "one", "another"}
UNKNOWN = "?"          # a name was given that is neither on the card nor a library exercise: the coach reads it


def _name_left(text: str) -> str:
    words = re.findall(r"[a-z]+", re.sub(r"\d+(?:\.\d+)?", " ", (text or "").lower()))
    return " ".join(w for w in words if w not in _NOT_A_NAME)


def _exercise_in(text: str, known: list[tuple[str, str]], links: dict | None = None) -> str | None:
    """The exercise a terse report names: None when it names none (the numbers go on the exercise in progress),
    the id of a card row when it is that row (workouts.exercise_names.on_card), or when it is the first word of
    exactly one row's name ("incline 40x10" with an incline db press on the card), else the library lift it is.
    A name that is none of those is UNKNOWN: code does not guess, the coach reads it. Before 2026-12-30 any hint
    word in the text picked a library lift ("dips 10" → chair dip). A name the coach fixed for them (their `links`,
    workouts/exercise_links.py) is the exercise the coach made it."""
    from workouts.exercise_names import on_card, coach_link
    from workouts.templates import slug_for_name
    name = _name_left(text)
    if not name:
        return None
    hit = on_card(name, known, links)
    if hit:
        return hit
    if coach_link(name, links):
        return slug_for_name(name, links)
    if " " not in name and len(name) >= 4:
        heads = [slug for slug, label in known if (label or "").lower().split(" ")[:1] == [name]]
        if len(heads) == 1:
            return heads[0]
    return slug_for_name(name) or UNKNOWN


def parse_set_text(text: str, session_exercises: list[tuple[str, str]] | None = None,
                   links: dict | None = None) -> SetUpdate | None:
    """`session_exercises`: [(slug, label)] of the active session, for name matching. `links`: the person's
    users.exercise_links (the coach's fixes for their names)."""
    if not text or len(text) > 120:
        return None
    t = text.strip()
    known = session_exercises or []
    if CLOSE_RE.match(t):
        return SetUpdate("close", raw=t)
    m = SKIP_RE.match(t)
    if m:
        ex = _exercise_in(m.group(2), known, links)
        if ex and ex != UNKNOWN:
            return SetUpdate("skip", exercise=ex, raw=t)
        return None
    ex = _exercise_in(t, known, links)
    if ex == UNKNOWN:
        return None
    idx = SET_IDX_RE.search(t)
    set_index = int(idx.group(1)) - 1 if idx else None
    body = SET_IDX_RE.sub(" ", t)

    # Structured multi-set forms FIRST (weight, sets, reps), so "135 for 3 sets 7 reps"
    # is never misread by the greedy terse WxR as "135 for 3".
    m = W_X_S_X_R.search(body)
    if m:
        return SetUpdate("set", exercise=ex, set_index=set_index, weight=float(m.group(1)), sets=int(m.group(2)), reps=int(m.group(3)), raw=t)
    m = W_S_R.search(body)
    if m:
        return SetUpdate("set", exercise=ex, set_index=set_index, weight=float(m.group(1)), sets=int(m.group(2)), reps=int(m.group(3)), raw=t)
    m = S_R_AT_W.search(body)
    if m:
        return SetUpdate("set", exercise=ex, set_index=set_index, weight=float(m.group(3)), sets=int(m.group(1)), reps=int(m.group(2)), raw=t)

    # A bare "set(s)"/"rep(s)" word that didn't match a structured form is a whole-exercise
    # narration the terse parser can't safely structure ("Got 7 for my second set", "3 sets
    # today"). Hand it to the model, which has the conversational weight — never guess.
    if SETS_OR_REPS_WORD.search(body):
        return None

    m = W_X_R.search(body)
    if m:
        return SetUpdate("set", exercise=ex, set_index=set_index, weight=float(m.group(1)), reps=int(m.group(2)), raw=t)
    m = R_AT_W.search(body)
    if m:
        return SetUpdate("set", exercise=ex, set_index=set_index, weight=float(m.group(2)), reps=int(m.group(1)), raw=t)
    m = ONLY_R.match(body)
    if m:
        # A MISS at the planned weight ("only got 3"). Plain "got 5" is NOT here — its weight
        # was set in conversation, which code can't see, so the model logs it instead.
        return SetUpdate("set", exercise=ex, set_index=set_index, weight=None, reps=int(m.group(1)), raw=t)
    return None
