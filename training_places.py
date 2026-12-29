"""The places someone trains, and which one each workout is for (TRAINING_PLACES_ENABLED, founder first).

Before this, a person had ONE gym (users.which_gym, written only by gym_on_file when a text said "rsf", never
changed after) and ONE equipment setting (users.equipment). Someone home for break kept getting RSF hours and
full-gym cards. Founder, 2026-12-28, agreeing to this design over a first one that kept "one gym marked current":
"i agree with this".

  - Places, not gyms: a short list per person (what is there, when they tend to go), in the coach's words.
  - Each workout is built for a place. The coach picks it when it plans the card (start_workout_session `place`),
    from what it knows; when it is unclear it asks. A one-off place goes on that card alone.
  - No "current gym" setting: where they are is the place of their latest card, and what they have said since.
    Nothing to flip, nothing to go stale.
  - Things tied to a place follow that: the RSF's hours and beats are for someone whose latest place is the RSF.
  - Their sign-up equipment (and an RSF on file) is their first place until the coach saves one.

The list lives in users.features_introduced["training_places"]; the session's place in workout_sessions.place.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.training_places")

KEY = "training_places"
MAX_PLACES = 6
NAME_MAX = 60
TEXT_MAX = 160
# What a place is, for the code that picks a day's exercises (workouts.templates): bodyweight and machines have their
# own days; the rest take the usual ones. "limited_gym" and "home_gym" take the usual days too, so a card for one is
# the coach's list (start_workout_session `exercises`), and the tool says so.
EQUIPMENT = ("full_gym", "limited_gym", "home_gym", "machines", "bodyweight")
# A card older than this says little about where they are now.
RECENT_DAYS = 21


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def on(user) -> bool:
    import trial
    return trial.on("TRAINING_PLACES_ENABLED", user)


def _clean(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n].strip()


def is_rsf(name: str | None) -> bool:
    from gym_on_file import names_the_rsf
    return bool(name) and names_the_rsf(name)


# ── the list ─────────────────────────────────────────────────────────────────

def saved(user) -> list[dict]:
    feats = getattr(user, "features_introduced", None) or {}
    rows = feats.get(KEY) if isinstance(feats, dict) else None
    return [r for r in (rows or []) if isinstance(r, dict) and r.get("name")]


def from_signup(user) -> dict | None:
    """Their first place, from what sign-up put on file, until the coach saves one."""
    eq = (getattr(user, "equipment", None) or "").strip().lower()
    gym = (getattr(user, "which_gym", None) or "").strip().lower()
    if gym == "rsf":
        return {"name": "RSF", "equipment": eq if eq in EQUIPMENT else "full_gym", "from": "sign-up"}
    if not eq:
        return None
    names = {"bodyweight": "no gym (bodyweight)", "home_gym": "home gym", "limited_gym": "their gym",
             "machines": "their gym", "full_gym": "their gym"}
    return {"name": names.get(eq, "their gym"), "equipment": eq if eq in EQUIPMENT else "full_gym", "from": "sign-up"}


def places(user) -> list[dict]:
    rows = saved(user)
    if rows:
        return rows
    first = from_signup(user)
    return [first] if first else []


def find(user, name: str | None) -> dict | None:
    want = _clean(name, NAME_MAX).lower()
    if not want:
        return None
    for p in places(user):
        if (p.get("name") or "").strip().lower() == want:
            return p
    return None


# ── where they are: the latest card's place ──────────────────────────────────

def latest(user_id: int, *, now: datetime | None = None, session=None) -> tuple[str, datetime] | None:
    """The place of their latest card from the last RECENT_DAYS that had one, with its date."""
    from models import get_session, WorkoutSession
    own = session is None
    s = session or get_session()
    try:
        since = (now or _now()) - timedelta(days=RECENT_DAYS)
        row = (s.query(WorkoutSession.place, WorkoutSession.date)
               .filter(WorkoutSession.user_id == user_id, WorkoutSession.place.isnot(None),
                       WorkoutSession.place != "", WorkoutSession.date >= since)
               .order_by(WorkoutSession.date.desc(), WorkoutSession.id.desc()).first())
        return (row[0], row[1]) if row else None
    finally:
        if own:
            s.close()


def now_place(user, *, now: datetime | None = None) -> str | None:
    """Where they are as far as code can tell: their latest card's place, else their first place. None: nothing."""
    got = latest(user.id, now=now)
    if got:
        return got[0]
    ps = places(user)
    return ps[0]["name"] if ps else None


def at_rsf(user) -> bool:
    return is_rsf(now_place(user))


def equipment_for(user, place: str | None) -> str | None:
    """The equipment of a place on their list, or None (a one-off place, or no place)."""
    p = find(user, place)
    eq = (p or {}).get("equipment")
    return eq if eq in EQUIPMENT else None


class AtPlace:
    """The person, with the equipment of the place a card is for: what workouts.templates reads to pick the day.
    Away from their usual equipment their own routine days are not used (they are written for the usual place)."""

    def __init__(self, user, equipment: str):
        self._user = user
        self.equipment = equipment
        if (getattr(user, "equipment", None) or "").strip().lower() != equipment:
            self.custom_templates = None

    def __getattr__(self, name):
        return getattr(self._user, name)


def for_card(user, place: str | None):
    """The person as the day's exercises should see them for a card at `place`."""
    eq = equipment_for(user, place) if place else None
    return AtPlace(user, eq) if eq else user


# ── what the coach reads ─────────────────────────────────────────────────────

def summary_lines(user, *, now: datetime | None = None) -> list[str]:
    """For the person's summary, in place of the old "Equipment:" and "Gym:" lines."""
    ps = places(user)
    if not ps:
        return ["Places they train: none on file yet (they have not said where)."]
    bits = []
    for p in ps:
        what = p.get("has") or (p.get("equipment") or "").replace("_", " ")
        when = f"; {p['when']}" if p.get("when") else ""
        src = " (from the sign-up form)" if p.get("from") == "sign-up" else ""
        bits.append(f"{p['name']} ({what}{when}){src}")
    lines = ["Places they train: " + " · ".join(bits)]
    got = latest(user.id, now=now)
    if got:
        lines.append(f"Their latest card was for: {got[0]} ({got[1]:%a %b %-d}). No setting says where they are; go by "
                     "that and what they have said since.")
    return lines


# ── the coach's tool ─────────────────────────────────────────────────────────

SAVE_PLACE_TOOL = {
    "name": "save_place",
    "description": (
        "Keep the list of places they train: the campus gym, a gym at home, their apartment's gym, a climbing "
        "wall, a pool, a park. Call it when they name a place they train at regularly, when what is there or when "
        "they go changes (bought dumbbells, home for break), and with remove when they stop going. One entry per "
        "place, in a few words; up to six. A place they go once (a hotel gym, a friend's garage) is not for the "
        "list: give it as `place` on start_workout_session for that card alone. Nothing here says where they are "
        "today: that is the place on their latest card and what they have said since."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "their_words": {"type": "string", "description": "What they said, verbatim and short."},
            "name": {"type": "string", "description": "The place as they call it (\"RSF\", \"home\", \"apartment gym\")."},
            "has": {"type": "string", "description": "What is there, short (\"dumbbells to 50, a bench, a bar\")."},
            "equipment": {"type": "string", "enum": list(EQUIPMENT),
                          "description": "full_gym, limited_gym (a small gym: some machines, dumbbells), home_gym "
                                         "(what someone keeps at home), machines (they only use machines), "
                                         "bodyweight (no equipment)."},
            "when": {"type": "string", "description": "When they tend to go, short (\"during the term\", \"weekends\", "
                                                       "\"over breaks\"). Leave out when they have not said."},
            "remove": {"type": "boolean", "description": "true takes this place off the list."},
        },
        "required": ["their_words", "name"],
    },
}

_PLACE_FIELD = {"type": "string", "description": (
    "The place this card is for: a name from their list (Places they train), or a few words for a one-off place "
    "(\"hotel gym\"). Leave out when it is their usual place.")}
_PLACE_SENTENCE = (
    " `place`: where this session happens, from their list or a one-off; a card for a place on their list takes that "
    "place's equipment, and where nothing like their usual days fits (dumbbells only, a small gym) give `exercises`. "
    "When you can't tell where they are today, ask in one line first.")


def start_tool(user, tool: dict) -> dict:
    """start_workout_session as this person is offered it: with `place` when places are on for them."""
    if not on(user):
        return tool
    import copy
    t = copy.deepcopy(tool)
    t["description"] = t["description"].rstrip() + _PLACE_SENTENCE
    t["input_schema"]["properties"]["place"] = _PLACE_FIELD
    return t


def tools(user) -> list[dict]:
    return [SAVE_PLACE_TOOL] if on(user) else []


def save(user_id: int, tool_input: dict) -> dict:
    """→ {"ok": True, "places": [...], "changed": "added"|"updated"|"removed"} or {"error": str}."""
    from sqlalchemy.orm.attributes import flag_modified
    from models import get_session, User
    name = _clean(tool_input.get("name"), NAME_MAX)
    if not name:
        return {"error": "a place needs a name"}
    eq = (tool_input.get("equipment") or "").strip().lower() or None
    if eq and eq not in EQUIPMENT:
        return {"error": f"equipment is one of {', '.join(EQUIPMENT)}"}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return {"error": "no such person"}
        # The first save starts from what sign-up put on file, so the place they had is not lost.
        rows = [dict(r) for r in saved(user)] or [r for r in [from_signup(user)] if r]
        rows = [{k: v for k, v in r.items() if k != "from"} for r in rows]
        i = next((n for n, r in enumerate(rows) if r["name"].strip().lower() == name.lower()), None)
        if tool_input.get("remove"):
            if i is None:
                return {"error": f"{name} is not on their list"}
            rows.pop(i)
            changed = "removed"
        else:
            row = dict(rows[i]) if i is not None else {"name": name}
            row["name"] = name
            for field in ("has", "when"):
                if tool_input.get(field):
                    row[field] = _clean(tool_input[field], TEXT_MAX)
            if eq:
                row["equipment"] = eq
            row.setdefault("equipment", "full_gym")
            row["words"] = _clean(tool_input.get("their_words"), TEXT_MAX)
            row["at"] = _now().replace(microsecond=0).isoformat()
            if i is None:
                if len(rows) >= MAX_PLACES:
                    return {"error": f"their list is full ({MAX_PLACES}); remove one first"}
                rows.append(row)
                changed = "added"
            else:
                rows[i] = row
                changed = "updated"
        feats = dict(user.features_introduced or {})
        feats[KEY] = rows
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
    finally:
        session.close()
    logger.info("TRAINING_PLACE user=%s %s name=%r", user_id, changed, name)
    return {"ok": True, "places": rows, "changed": changed}


def handle_save_place(user_id: int, tool_input: dict, **_kw) -> str:
    r = save(user_id, tool_input or {})
    if "error" in r:
        return f"error: {r['error']}"
    names = ", ".join(p["name"] for p in r["places"]) or "none"
    return f"ok: {r['changed']}. Places they train now: {names}."
