"""The answer to the first-card question ("heaviest you've benched or squatted?"), read by a model, bounded by code.

The pattern reader (calibrate.parse_stated_anchors) reads numbers, not sentences. "like no clue i think heaviest squat
was 135" from a never-trained 115-lb student (u56, 2026-11-20) became squat 4x5 at 135: "heaviest" is not one of its
max words, so a one-time best became a five-rep working weight. "All time PRs: bench 185... this morning I did 3x10
of 135" (u77) started the card at 165. A list of words can't read a hedge, a max, or "this morning"; a model can.

read(user, ask, answer) asks one small model call what the text says. Code keeps only what it can check: a lift that
maps to an anchor, 20 to 900 lb, 1 to 30 reps, a max as one rep. Any failure (switched off, no model, no JSON) is
None, and the caller's pattern reader runs as before, so the card is never held up on this call.
(Idea and prompt from closed PR #347; the day-one target review in that PR was replaced by plan-together.)
"""
from __future__ import annotations

import json
import logging
import re

import config

logger = logging.getLogger("cued.lift_answer")

SITE = "card.lift_answer"

PROMPT = """You are reading ONE text from someone answering their coach's question about what they lift, so the coach can set the starting weights on their first workout card. Read it the way an experienced coach would.

THE COACH ASKED: "{ask}"
THEIR TRAINING: {level}
THEY REPLIED: "{answer}"

Return ONLY a JSON object:
{{"lifts": [{{"exercise": "<the lift, e.g. bench, squat, deadlift, overhead press, row, leg press, lat pulldown>", "weight": <lb, number>, "reps": <int or null>, "is_max": <true|false>}}], "no_number": <true|false>}}

How to read it:
- A one-time best is a max: "heaviest", "max", "PR", "all time", "most I've done", "once", "hit X one time". Set is_max true.
- "I do X for N", "sets of", "usually", "working weight", "X for N" is a working set: reps N, is_max false. If they give a max and a working set for the same lift, return both.
- A bare number answering a question about the HEAVIEST they've done is a max, unless they say it's what they do for reps.
- "no clue", "never lifted", "just start light", "idk" with no number: no_number true, lifts [].
- "just the bar" or "the empty bar" is 45 lb, and it is what they lift for sets, not a max: is_max false. Dumbbell numbers are per hand: keep them as said.
- A hedge ("i think", "like", "maybe", "around") keeps the number. A goal ("wanna bench 225") is not a lift: leave it out.
- Kilograms: convert to lb. Never invent a number that isn't in the text."""

_LEVELS = {"intermediate": "trains regularly", "advanced": "years of training", "beginner": "a little lifting",
           "none": "never trained"}
_WORTH_READING = re.compile(r"\d|\bbar\b|\b(bench|squat|dead|press|row|curl|pulldown)", re.I)


def enabled(user=None) -> bool:
    """On for everyone (the switch), or for this person (the trial list, trial.py). Takes a user or an id."""
    import trial
    return trial.on("LIFT_ANSWER_MODEL_READ_ENABLED", user)


def _ask_model(user_id, prompt: str) -> dict | None:
    from agent_loop import _join_text
    from cost_tracking import track
    from llm_client import make_client
    model = config.ONBOARDING_EXTRACTOR_MODEL
    resp = make_client().messages.create(model=model, max_tokens=700, messages=[{"role": "user", "content": prompt}])
    try:
        track(user_id, SITE, model, resp)
    except Exception as e:  # noqa: BLE001
        logger.warning("LIFT_ANSWER_COST_FAILED user=%s err=%s", user_id, e)
    raw = (_join_text(resp.content) or "").replace("```json", "").replace("```", "")
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except ValueError:
        data = None
    return data if isinstance(data, dict) else None


def bound(data: dict) -> dict:
    """What code keeps of the model's reading: {"items": [{"exercise","weight","reps"?}], "no_number": bool}."""
    from workouts.calibrate import anchor_slug
    items = []
    for it in data.get("lifts") or []:
        if not isinstance(it, dict):
            continue
        ex = " ".join(str(it.get("exercise") or "").split()).lower()
        try:
            w = float(it.get("weight"))
        except (TypeError, ValueError):
            continue
        if not ex or not anchor_slug(ex) or not (20 <= w <= 900):
            continue
        try:
            reps = int(it["reps"]) if it.get("reps") not in (None, "") else None
        except (TypeError, ValueError):
            reps = None
        if it.get("is_max") is True:
            reps = 1
        item = {"exercise": ex, "weight": int(w) if w == int(w) else w}
        if reps is not None and 1 <= reps <= 30:
            item["reps"] = reps
        items.append(item)
    return {"items": items, "no_number": bool(data.get("no_number")) and not items}


def read(user, ask: str, answer: str) -> dict | None:
    """The model's reading of the answer, bounded; None when it can't be had (the pattern reader decides)."""
    text = (answer or "").strip()
    if not enabled(user) or not text or not _WORTH_READING.search(text):
        return None
    lvl = (getattr(user, "experience", None) or "").strip().lower()
    prompt = PROMPT.format(ask=(ask or "").replace('"', "'")[:300], level=_LEVELS.get(lvl, "not known"),
                           answer=text.replace('"', "'")[:600])
    try:
        data = _ask_model(getattr(user, "id", None), prompt)
    except Exception as e:  # noqa: BLE001 — never hold the card up on this call
        logger.warning("LIFT_ANSWER_READ_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
    if data is None:
        return None
    out = bound(data)
    logger.info("LIFT_ANSWER_READ user=%s items=%s no_number=%s text=%r", getattr(user, "id", None),
                [(i["exercise"], i["weight"], i.get("reps")) for i in out["items"]], out["no_number"], text[:80])
    return out
