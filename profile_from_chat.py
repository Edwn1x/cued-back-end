"""Filling the empty profile fields from what someone says in passing, with proof.

After an exchange, a small model reads it and proposes values for the profile fields that are still EMPTY. Code keeps
a proposal only when it carries the person's own words (the quote has to be in what they just texted) and is about how
things are for them in general, not about one day, one meal or one event.

Production 2026-12-20 (user 128): "the pasta at 1am should count for Tuesday" went on file as her bedtime (01:00).
Her food day follows her bedtime, so a day's totals changed under the coach in the middle of the conversation about
them. The same writer had twice stored a one-off day as someone's training week (2026-10-19, 2026-12-13); that field
was removed by hand. The fix is the general one: every value has to say what it stands on.

  FIELDS          what can be filled, how each is described to the model, and what a valid value is
  missing(user)   the ones still empty: only those are asked about (none left = no call)
  prompt(...)     the reading instructions
  accept(...)     the proposals that hold up, as {column: value}
"""
from __future__ import annotations

import json
import logging
import re

logger = logging.getLogger("cued.profile_from_chat")


def _number(lo: float, hi: float, whole: bool = True):
    def parse(v):
        try:
            n = float(v)
        except (TypeError, ValueError):
            return None
        if not lo <= n <= hi:
            return None
        return int(round(n)) if whole else n
    return parse


def _one_of(*allowed: str):
    def parse(v):
        v = str(v or "").strip().lower()
        return v if v in allowed else None
    return parse


def _clock(v):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(v or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _text(v):
    return " ".join(str(v or "").split())[:500] or None


# field → (column on users, what it means, how a value is checked)
FIELDS = {
    "age": ("age", "their age in years", _number(10, 110)),
    "goal_priority": ("confirmed_goal_priority", "cutting, building or recomp: the goal they are training for",
                      _one_of("cutting", "building", "recomp")),
    "calorie_target": ("calorie_target", "the calories a day they are aiming for", _number(800, 8000)),
    "protein_target": ("protein_target", "the grams of protein a day they are aiming for", _number(20, 500)),
    "training_split": ("confirmed_training_split", "ppl, upper_lower, full_body or bro_split: the split they run",
                       _one_of("ppl", "upper_lower", "full_body", "bro_split")),
    "workout_time": ("confirmed_workout_time", "the time of day they usually train, HH:MM", _clock),
    "height_ft": ("height_ft", "the feet part of their height", _number(3, 8)),
    "height_in": ("height_in", "the inches part of their height", _number(0, 11)),
    "weight_lbs": ("weight_lbs", "their body weight in lb", _number(60, 800, whole=False)),
    "activity_level": ("activity_level", "sedentary, lightly_active, active or very_active: a normal day outside training",
                       _one_of("sedentary", "lightly_active", "active", "very_active")),
    "wake_time": ("wake_time", "the time they usually wake up, HH:MM", _clock),
    "sleep_time": ("sleep_time", "the time they usually go to sleep, HH:MM", _clock),
    "food_context": ("food_context", "one short line on how they eat in general: cook, dining hall, order in, what they "
                                     "have most days", _text),
}


def missing(user) -> list[str]:
    """The fields with nothing on file (0 inches is a height, so only None counts for it)."""
    return [f for f, (col, _d, _p) in FIELDS.items()
            if getattr(user, col, None) is None or (f != "height_in" and not getattr(user, col, None))]


def prompt(fields: list[str], before: str, theirs: str, after: str) -> str:
    wanted = "\n".join(f"- {f}: {FIELDS[f][1]}" for f in fields)
    return f"""Read this short exchange between a coach and one person. Their profile is missing the fields below. \
If the person states one of them, return it. Most exchanges state none.

MISSING FIELDS
{wanted}

THE EXCHANGE
The coach, before: {json.dumps(before or "")}
The person: {json.dumps(theirs or "")}
The coach, after: {json.dumps(after or "")}

For each value you return, also give:
- "said": the person's exact words that state it, copied from THEIR message. If they are only agreeing with something \
the coach asked just before ("yeah", "that's right"), copy that.
- "holds": "usually" when it is true of them in general (their usual bedtime, their height, the goal they have), \
"once" when it is about one day, one meal, one night, one session or one event.

A time, a number or a day mentioned while talking about something else is not a statement about them: when they ate \
something, when a thing happened or is due, how late they were up last night. Those are "once" at most, and usually \
nothing at all. Do not work a value out from hints, and do not take one from what the coach says after.

Return ONLY JSON: {{"facts": [{{"field": "...", "value": ..., "said": "...", "holds": "usually"}}]}}. \
Nothing stated: {{"facts": []}}."""


def _words(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", "", (s or "").lower().replace("’", "'").replace("\n", " ")).split())


def parse(text: str) -> list[dict]:
    """The proposals in the model's answer; [] when it is not the JSON asked for. Reads the first object and ignores
    anything written after it (the model sometimes explains itself)."""
    a = (text or "").find("{")
    if a < 0:
        return []
    try:
        data, _end = json.JSONDecoder().raw_decode(text[a:])
    except ValueError:
        return []
    facts = data.get("facts") if isinstance(data, dict) else None
    return [f for f in facts if isinstance(f, dict)] if isinstance(facts, list) else []


def accept(facts: list[dict], fields: list[str], theirs: str) -> tuple[dict, list[str]]:
    """({column: value}, [why each of the others was not kept])."""
    said_by_them = f" {_words(theirs)} "
    keep, dropped = {}, []
    for f in facts:
        name = str(f.get("field") or "")
        if name not in fields:
            continue
        quote = _words(str(f.get("said") or ""))
        value = FIELDS[name][2](f.get("value"))
        if value is None:
            dropped.append(f"{name}: not a usable value")
        elif not quote or f" {quote} " not in said_by_them:
            dropped.append(f"{name}: the quote is not in what they said")
        elif str(f.get("holds") or "").strip().lower() != "usually":
            dropped.append(f"{name}: about one time, not about them")
        else:
            keep[FIELDS[name][0]] = value
    return keep, dropped
