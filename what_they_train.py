"""
What someone trains and where, in their words (WHAT_THEY_TRAIN_ENABLED).

Production 2026-12-22 (user 135): a climber, 8 to 10 hours a week on the wall, a weighted pull-up at +60 lb. The
sign-up form has no place to say that: its goals are fat loss, muscle, strength, fitness or endurance, and its
equipment is a kind of gym or "bodyweight". He picked "strength", experience "none", "bodyweight". On every turn
after that, the coach was told

    THEIR ROUTINE: none — they're a BEGINNER following you. The workout card IS the program you prescribe ...
    NEVER ask what they run ... they have nothing to give you.
    KNOWN GAPS: no known split day yet — hasn't logged a workout
    (unused) i keep your training log and track where you are in your split

and its first reply told him weighted pull-ups "come after a solid set of strict bodyweight ones". The founder:
"this is a gap in our system about how we treat people who arent just trying to do lifting in the gym ... we need
to broaden our scope to cover more then just gym people". He also wants the coach to know where someone trains.

Not a mode per sport and no list of sports. One fact, set by the coach with one tool when they say it:

  set_what_they_train(their_words, what=, where=, lifting_program=, experienced=)

    what             the activity and how often, short, their words
    where            the place they named (a gym, a wall, a studio, a pool, a court)
    lifting_program  said whenever `what` is, and described to the coach by what code does with it. True: a weekly
                     gym split and workout cards fit what they do or asked for. False: their training is something
                     else; strength work for it is the coach's to give in words. Not on file (only a place was
                     saved): everything stays as it is today.
    experienced      True / False, only from what they said about their own level at it

Everything code writes that assumes a lifter following a program reads lifting(user) first: the no-routine blocks
in the coach's context, the "no known split day" gap, the split clause of the unused-feature hint, the split and
equipment questions of setup, the default split written at the close, and the lifting week the close builds.
experienced(user) is read by workouts.start.is_novice. With no fact on file, every one of those is as before.

State: users.features_introduced["what_they_train"] = {"what", "where", "words", "lifting_program", "experienced",
"at"}.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

KEY = "what_they_train"
MAX_WHAT, MAX_WHERE, MAX_WORDS = 160, 120, 240


def enabled(user=None) -> bool:
    """On for everyone (the switch), or for this person (the trial list, trial.py). Takes a user or an id."""
    import trial
    return trial.on("WHAT_THEY_TRAIN_ENABLED", user)


def get(user) -> dict | None:
    """The fact on file, or None (switched off for them, nothing saved)."""
    if not enabled(user):
        return None
    feats = getattr(user, "features_introduced", None)
    f = feats.get(KEY) if isinstance(feats, dict) else None
    return f if isinstance(f, dict) and (f.get("what") or f.get("where")) else None


def lifting(user) -> bool:
    """Code may assume a lifting program for them: True unless they have said their training is something else."""
    f = get(user)
    return not (f is not None and f.get("lifting_program") is False)


def experienced(user) -> bool | None:
    """Their own account of their level at what they train: True, False, or None when they have not said."""
    f = get(user)
    v = f.get("experienced") if f else None
    return v if isinstance(v, bool) else None


def _hours_on_file(user, place: str) -> bool:
    """Their place is the one gym whose hours code reads (gym_beats.rsf_hours_line is in their context)."""
    try:
        from gym_on_file import names_the_rsf, trains_at_rsf
        return trains_at_rsf(user) and names_the_rsf(place)
    except Exception:  # noqa: BLE001
        return False


NOTHING_ON_FILE = "its hours, what it has and how busy it gets are known only by looking it up"


def _clean(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


# What their lifting is done with: the one column (users.equipment) that picks every workout card's lifts, the
# program's days and the next workout on their page (workouts.templates.templates_for). The form sets it with one
# tap; what they say after that is the coach's to read. Production 2026-12-29 (a simulated sign-up on the live path):
# the form said a full gym, she then texted "mostly machines with a friend", the coach planned her leg press, leg curl,
# chest press and seated row in words, and her page, her program and her first card all showed barbell squat, bench,
# row, overhead press and RDL. The coach had no way to change the one thing all three read.
EQUIPMENT_CHOICES = ("full_gym", "machines", "bodyweight")


def _clean_equipment(value) -> str | None:
    v = str(value or "").strip().lower()
    return v if v in EQUIPMENT_CHOICES else None


def save(user_id: int, *, their_words: str, what=None, where=None, lifting_program=None, experienced=None,
         equipment=None) -> dict:
    """Merge what they said into the fact. A field left out keeps what is on file. `equipment` is written to
    users.equipment (not into the fact) and, when they have a program, the program is built again from it."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    words = _clean(their_words, MAX_WORDS)
    if len(words) < 2:
        return {"ok": False, "error": "their_words is what they said, verbatim and short"}
    if equipment is not None and not _clean_equipment(equipment):
        return {"ok": False, "error": "equipment is one of full_gym, machines, bodyweight"}
    eq = _clean_equipment(equipment)
    what_c, where_c = _clean(what, MAX_WHAT), _clean(where, MAX_WHERE)
    given = {k: v for k, v in (("what", what_c or None), ("where", where_c or None),
                               ("lifting_program", lifting_program if isinstance(lifting_program, bool) else None),
                               ("experienced", experienced if isinstance(experienced, bool) else None))
             if v is not None}
    if not given and not eq:
        return {"ok": False, "error": "nothing to save: give what they train, where, or both"}
    session = get_session()
    rebuild_days = None
    try:
        user = session.get(User, user_id)
        if not user:
            return {"ok": False, "error": "user not found"}
        feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        before = dict(feats.get(KEY) or {})
        if given and not (before.get("what") or before.get("where") or "what" in given or "where" in given):
            return {"ok": False, "error": "nothing is on file yet: give what they train or where, in their words"}
        if "what" in given and "lifting_program" not in given and not isinstance(before.get("lifting_program"), bool):
            return {"ok": False, "error": "with what they train, say lifting_program too: true when a weekly gym "
                                          "split with workout cards fits what they do or asked for, false when "
                                          "their training is something else"}
        fact = before
        if given:
            fact = {**before, **given, "words": words,
                    "at": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()}
            feats[KEY] = fact
            user.features_introduced = feats
            flag_modified(user, "features_introduced")
        equipment_was = None
        if eq:
            from workouts.program import equipment_of
            equipment_was = equipment_of(user)
            if equipment_was != eq:
                user.equipment = eq
                given["equipment"] = eq
                prog = user.program if isinstance(user.program, dict) else None
                if prog and prog.get("days"):
                    rebuild_days = [d for d in prog["days"]]
        session.commit()
        form_experience = (getattr(user, "experience", None) or "").strip().lower()
        hours_known = bool(fact.get("where")) and _hours_on_file(user, fact["where"])
    finally:
        session.close()
    rebuilt = None
    if rebuild_days:
        try:
            from workouts.program import apply_program
            rebuilt = apply_program(user_id, weekdays=rebuild_days, source="equipment")
        except Exception:  # noqa: BLE001
            logger.exception("WHAT_THEY_TRAIN program rebuild failed user=%s", user_id)
    logger.info("WHAT_THEY_TRAIN user=%s set=%s what=%r where=%r lifting_program=%s experienced=%s equipment=%s->%s "
                "rebuilt=%s", user_id, sorted(given), fact.get("what"), fact.get("where"), fact.get("lifting_program"),
                fact.get("experienced"), equipment_was, eq, bool(rebuilt))
    return {"ok": True, "fact": fact, "changed": sorted(given), "form_experience": form_experience,
            "hours_known": hours_known, "equipment": eq, "equipment_was": equipment_was, "program": rebuilt}


SET_WHAT_THEY_TRAIN_TOOL = {
    "name": "set_what_they_train",
    "description": (
        "Save what they train, where, and their level at it, in their own words. Call it the first time they say "
        "what their training actually is, even in passing while talking about their goal (\"easier for rock "
        "climbing\", \"mostly pilates and walking\", \"training for a half in march\", \"i lift 5 days, ppl\"), "
        "when they name where they do it (the gym, wall, studio, pool, track or court), when they tell you how "
        "experienced they are at it (numbers they gave, how long they have done it), and again when any of these "
        "changes. Whatever they do counts; nothing here is a list to pick from. "
        "what: the activity and how often, short, their words. "
        "lifting_program: say it whenever you say what. It is what code does with them. true: code plans a weekly "
        "gym split for them (upper/lower, push/pull/legs or their own days), sends a workout card for each of "
        "those days, and treats them as new to it when the form said so. That fits someone whose training is "
        "lifting in a gym, or who asked for a lifting program, also beside other training. false: code plans no "
        "gym split and sends no card unless they ask. That fits someone whose training is something else; "
        "strength work for it (pull-ups, hangs, a short session after practice) is yours to give in words. "
        "where: the place they named; leave it out until they name one. "
        "experienced: true or false, only from what they said about their own level; leave it out until they say. "
        "The sign-up form's experience answer is one tap on a general question, so it does not answer "
        "this. "
        "equipment: what their lifting is done with, from what they said: full_gym (barbells, dumbbells and "
        "machines), machines (machines and dumbbells, no barbell work) or bodyweight (no gym). Code picks every "
        "workout card's lifts, their program and the next workout on their page from it, and the sign-up form set "
        "it with one tap; give it when what they say tells you otherwise, and plan in your words with the same lifts. "
        "Fields you leave out keep what is on file. This saves what they said; it does not change their "
        "goal, their targets or what they asked you to leave out."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "their_words": {"type": "string", "description": "What they said, verbatim and short."},
            "what": {"type": "string", "description": "The activity and how often, short, their words."},
            "where": {"type": "string", "description": "The place they named, as they named it."},
            "lifting_program": {"type": "boolean",
                                "description": "Given with `what`. true: code plans a weekly gym split and workout "
                                               "cards for them. false: their training is something else; no gym "
                                               "split is planned."},
            "experienced": {"type": "boolean",
                            "description": "Their own account of their level at it. Leave out when they have not said."},
            "equipment": {"type": "string", "enum": list(EQUIPMENT_CHOICES),
                          "description": "What their lifting is done with. Every workout card, their program and "
                                         "their page follow it. Leave out when what is on file fits."},
        },
        "required": ["their_words"],
    },
}


def handle_set_what_they_train(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled(user_id):
        return "error: not available"
    ti = tool_input or {}
    r = save(user_id, their_words=ti.get("their_words"), what=ti.get("what"), where=ti.get("where"),
             lifting_program=ti.get("lifting_program"), experienced=ti.get("experienced"),
             equipment=ti.get("equipment"))
    if not r.get("ok"):
        return f"error: {r.get('error')}; nothing saved"
    fact, changed = r["fact"], r["changed"]
    if not changed:
        return f"ok: nothing changed; equipment was already {r.get('equipment')}."
    out = ["ok: saved (" + ", ".join(changed) + "). It is in your context from the next turn."]
    if "equipment" in changed:
        line = f"Equipment is {r['equipment']} now (was {r['equipment_was']}): every card from here uses those lifts"
        prog = r.get("program")
        if prog and prog.get("exercises"):
            from workouts.templates import day_label
            days = "; ".join(f"{day_label(k)} = {', '.join(v)}" for k, v in prog["exercises"].items() if v)
            line += f", and their program was built again: {days}"
        out.append(line + ".")
    if "where" in changed and not r.get("hours_known"):
        out.append(f"Nothing is on file about {fact['where']}: {NOTHING_ON_FILE}.")
    if fact.get("lifting_program") is False and "lifting_program" in changed:
        out.append("No lifting split, program or workout card is assumed for them from here; one is built when they "
                   "ask for it.")
    if fact.get("lifting_program") is False and fact.get("experienced") is None:
        form = r.get("form_experience")
        out.append("What they can already do at it is not on file"
                   + (f": the form's experience answer (\"{form}\") was one tap on a general question, not about "
                      "this. " if form else ". ")
                   + "Until they tell you, where they are starting from is a guess. When they do, save it "
                     "(experienced).")
    return " ".join(out)


def tools(user=None) -> list[dict]:
    return [SET_WHAT_THEY_TRAIN_TOOL] if enabled(user) else []


def _day(iso, user=None) -> str:
    """The day it was said, on their clock (saved in UTC)."""
    try:
        at = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return "earlier"
    try:
        from timefmt import to_local
        at = to_local(at, user)
    except Exception:  # noqa: BLE001
        pass
    return at.strftime("%b %-d")


def context_block(user) -> str | None:
    """What the coach is told on every turn once the fact is on file."""
    f = get(user)
    if not f:
        return None
    lines = ["## WHAT THEY TRAIN (their words, saved by you with set_what_they_train)"]
    if f.get("what"):
        lines.append(f"- what: {f['what']} (said {_day(f.get('at'), user)}: \"{f.get('words')}\")")
    if f.get("where"):
        lines.append(f"- where: {f['where']}." + ("" if _hours_on_file(user, f["where"])
                                                   else f" Nothing is on file about that place: {NOTHING_ON_FILE}."))
    lp = f.get("lifting_program")
    if lp is False:
        lines.append("- a lifting program is not what they came for. No split, program or workout card is set up "
                     "for them, and code builds one only when they ask. Lifting beside what they do is an add-on you "
                     "may suggest.")
        lines.append("- the sign-up form's experience and equipment answers (in PROFILE) were single taps on general "
                     "questions. They say nothing about their level at what they train.")
    elif lp is True:
        lines.append("- they want a lifting program and workout cards from you.")
    exp = f.get("experienced")
    if exp is True:
        lines.append("- their level: experienced at it, by their own account.")
    elif exp is False:
        lines.append("- their level: new to it, by their own account.")
    elif lp is False:
        lines.append("- their level at it: not known yet. Where they are starting from is a guess until they tell "
                     "you; when they do, save it (set_what_they_train, experienced).")
    return "\n".join(lines)


def note(user) -> str:
    """The block, or "" — for model-written texts built outside the coach's normal context."""
    try:
        block = context_block(user)
        return f"\n\n{block}\n" if block else ""
    except Exception:  # noqa: BLE001
        return ""
