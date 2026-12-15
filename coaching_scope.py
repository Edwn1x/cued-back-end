"""
What someone has asked the coach to leave out, in their words (FOCUS_HONOURED_ENABLED).

Production 2026-12-12 (user 120), mid-setup: "im just here to track my workouts". The coach replied "Got it, I'll
stop asking about food", and the next bubble, written by code, was "2950 cal and 80g protein a day to start ...
Text me what you eat or send a pic". Nothing recorded what he had asked for, so nothing could follow it. The
founder: "why dont we have this? should this even be hard coded?"

Not a mode and not the focus. The focus on a goal (goals.py) is where the COACH chose to start; someone whose focus
is training may log every meal and want the protein feedback (user 103 does). This is what THEY asked to be left
out of, kept in their words, set and lifted by the coach with one tool:

  set_coaching_scope(area, wanted, their_words)

Everything code writes or prompts about an area reads wants(user, area) first: for food, the setup close's numbers
and "text me what you eat", the intake poll, the meal-gap and evening check-ins, the briefing's totals line, the
recap's targets, the day's "remaining" lines, the card setup line, the off-plan floors. Food they send is still
logged. For training, goals.trains_now (which already keeps code from pushing sessions) reads it too.

State: users.features_introduced["left_out"] = {"food": {"words": "...", "at": iso}}.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

KEY = "left_out"
AREAS = ("food", "training")


def enabled() -> bool:
    return bool(getattr(config, "FOCUS_HONOURED_ENABLED", False))


def left_out(user) -> dict:
    feats = getattr(user, "features_introduced", None)
    lo = feats.get(KEY) if isinstance(feats, dict) else None
    return {a: v for a, v in lo.items() if a in AREAS and isinstance(v, dict)} if isinstance(lo, dict) else {}


def wants(user, area: str) -> bool:
    """They have not asked to be left out of this. Always True with the switch off."""
    return not enabled() or area not in left_out(user)


def set_scope(user_id: int, area: str, wanted: bool, their_words: str) -> dict:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    area = str(area or "").strip().lower()
    if area not in AREAS:
        return {"ok": False, "error": f"area must be one of: {', '.join(AREAS)}"}
    words = " ".join(str(their_words or "").split())[:200]
    if len(words) < 2:
        return {"ok": False, "error": "their_words is what they said, verbatim and short"}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"ok": False, "error": "user not found"}
        feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        lo = dict(feats.get(KEY) or {})
        was = area in lo
        if wanted:
            lo.pop(area, None)
        else:
            lo[area] = {"words": words, "at": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()}
        feats[KEY] = lo
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
    finally:
        session.close()
    logger.info("COACHING_SCOPE user=%s area=%s wanted=%s was_left_out=%s words=%r", user_id, area, wanted, was, words[:80])
    return {"ok": True, "area": area, "wanted": bool(wanted), "changed": was == bool(wanted)}


SET_COACHING_SCOPE_TOOL = {
    "name": "set_coaching_scope",
    "description": (
        "Record what they have asked you to leave out, or bring back. Use it the moment they tell you: \"im just "
        "here to track my workouts\", \"stop the food stuff\", \"i dont want calorie numbers\" → area='food', "
        "wanted=false. \"im not lifting right now, just help me eat better\" → area='training', wanted=false. "
        "\"ok can you help with my eating too\" → area='food', wanted=true. Run with what they said: from then on "
        "nothing that goes out on its own (the setup close, recaps, check-ins, polls) raises that area, and you do "
        "not either. Food they send is still logged and a workout they ask for is still given. This is not the "
        "focus on their goal: the focus is where YOU chose to start; this is what THEY asked for. Do not use it "
        "because they went quiet about something or skipped a day."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "area": {"type": "string", "enum": list(AREAS)},
            "wanted": {"type": "boolean", "description": "false: they asked you to leave it out. true: they want it back."},
            "their_words": {"type": "string", "description": "What they said, verbatim and short."},
        },
        "required": ["area", "wanted", "their_words"],
    },
}


def handle_set_coaching_scope(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not available"
    ti = tool_input or {}
    r = set_scope(user_id, ti.get("area"), ti.get("wanted") is True, ti.get("their_words"))
    if not r.get("ok"):
        return f"error: {r.get('error')}"
    if r["wanted"]:
        return f"ok: {r['area']} is back in. You can bring it up again, and what goes out on its own will too."
    return (f"ok: {r['area']} is left out from now on. Nothing that goes out on its own will raise it and you do not "
            "either. " + ("If they send food, log it and say what it was, and that is all." if r["area"] == "food"
                          else "If they ask for a workout, give it."))


def tools() -> list[dict]:
    return [SET_COACHING_SCOPE_TOOL] if enabled() else []


def _day(iso) -> str:
    try:
        return datetime.fromisoformat(str(iso)).strftime("%b %-d")
    except (TypeError, ValueError):
        return "earlier"


def context_block(user) -> str | None:
    """What the coach is told on every turn while something is left out."""
    if not enabled():
        return None
    lo = left_out(user)
    if not lo:
        return None
    lines = ["## WHAT THEY ASKED YOU TO LEAVE OUT (their words; nothing code sends raises these, and you do not either)"]
    for area, v in lo.items():
        if area == "food":
            how = ("Do not ask what they ate, do not bring up calories, protein, targets or what is left, and do not "
                   "push logging. If they send food, log it and say what it was, and that is all.")
        else:
            how = "Do not push sessions, a program or the gym. If they ask for a workout, give it."
        lines.append(f"- {area}: \"{v.get('words')}\" ({_day(v.get('at'))}). {how}")
    lines.append("When they ask for it back, in any words, set_coaching_scope with wanted=true in that same turn.")
    return "\n".join(lines)


def note(user) -> str:
    """The block, or "" — for model-written texts built outside the coach's normal context (the nightly recap and
    its line, a reminder's wording). Live 2026-12-13 (user 119, food left out in his own words): the nightly recap
    ended "Tomorrow, just send me a pic of everything you eat", and the coach had to take it back in the morning."""
    try:
        block = context_block(user)
        return f"\n\n{block}\n" if block else ""
    except Exception:  # noqa: BLE001
        return ""
