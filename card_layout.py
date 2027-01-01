"""
What sits on a person's workout card beside the rows (CARD_ROW_KINDS_ENABLED).

Founder, 2026-12-27: "we want to make this adaptable and flexible to different goals and workouts, and the coach should
be able to make changes to the ui to fit their needs". The coach describes the card, code draws it. The pieces are
fixed, so every card still looks like Cued and every tap is still data; which pieces are on, and what is on them, is
one fact per person, the way what_they_train keeps one:

    users.features_introduced["card_layout"] = {"goal_line", "benchmarks", "timer", "words", "at"}

    goal_line    their goal on top of the card, in their words: the destination of their goal on file (goals.py,
                 which checked it against texts they sent), cut to one line. On once a goal is on file unless it
                 was turned off for them.
    benchmarks   up to three exercises shown under the goal, each with their best at it. The best is computed from
                 their logged sets (workouts/benchmarks.py). Nobody types one in.
    timer        a start button on hold rows that counts the hold down, and the rest countdown between sets
                 (CARD_INTERVALS_ENABLED). On unless the coach turned it off for them (founder, 2026-12-28: he was
                 sent a hangboard card and could not find a way to start a hold, because the clock waited on the
                 coach switching it on).
    words        what they said that led to the last change, kept with it.

With nothing set, a lifter's card has the rows it always had, and their goal on top once they have one.

Nothing here puts body weight on a card. The goal line shows the goal as they worded it and code does not read it; a
goal worded as a body weight ("get down to 165") is theirs to see on their own card, and the coach can take the line
off for them (goal_line off).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

KEY = "card_layout"
GOAL_MAX = 70            # a goal longer than this is cut on a word
MAX_BENCHMARKS = 3
MAX_WORDS = 240
# Whether someone with a goal on file and nothing set gets the goal line. The founder's open decision (the spec's
# third): True shows it to everyone with a goal; False shows it only where the coach turned it on.
GOAL_LINE_BY_DEFAULT = True


def enabled(user=None) -> bool:
    from workouts import kinds
    return kinds.enabled(user)


def get(user) -> dict:
    """The layout on file for them ({} when nothing was set, or the build is off for them)."""
    if not enabled(user):
        return {}
    feats = getattr(user, "features_introduced", None)
    f = feats.get(KEY) if isinstance(feats, dict) else None
    return f if isinstance(f, dict) else {}


def cut(text, limit: int = GOAL_MAX) -> str:
    """One line of at most about `limit` characters. A clause that ends inside the line is where it stops ("Move my
    body weight around easier for rock climbing: freely do ..." ends at the colon); otherwise it is cut on a word."""
    t = " ".join(str(text or "").split())
    if len(t) <= limit:
        return t
    head = t[:limit + 1]
    stop = max(head.rfind(mark) for mark in (": ", ", ", "; ", ". ", " - ", " — "))
    if stop >= limit // 2:
        return head[:stop].rstrip(" ,;:.-—")
    space = head.rfind(" ")
    return (head[:space] if space > 0 else t[:limit]).rstrip(" ,;:.-—") + "…"


def goal_line(user) -> str | None:
    """Their goal as the card's top line, or None: no goal on file, or the line is off for them."""
    if not enabled(user):
        return None
    on = get(user).get("goal_line")
    if on is False or (on is None and not GOAL_LINE_BY_DEFAULT):
        return None
    try:
        import goals
        g = goals.get(user) if goals.enabled() else None
    except Exception:  # noqa: BLE001
        g = None
    line = cut((g or {}).get("destination"))
    return line or None


_line_for = goal_line            # save() takes a `goal_line` argument of its own


def timer(user) -> bool:
    from workouts import kinds
    return kinds.intervals(user) and get(user).get("timer") is not False


def benchmarks(session, user, *, exclude_session_id=None, unit: str = "lb") -> list[dict]:
    """[{"slug", "label", "best"}] for the exercises picked for their card, in the order picked. One they have not
    logged a set of yet has no best and is left out until they do. An exercise picked before they ever logged it is
    found by its name once they have ("Weighted Pull-Ups" is the row their card calls "weighted pull up"). `slug` is
    the row it is on their card, so the page can put a best beside its exercise; `unit` is what the best is written
    in (workouts/units.py)."""
    from workouts import benchmarks as _b
    out, logged = [], None
    for item in (get(user).get("benchmarks") or [])[:MAX_BENCHMARKS]:
        slug = (item or {}).get("slug") if isinstance(item, dict) else None
        if not slug:
            continue
        b = _b.for_exercise(session, user.id, slug, exclude_session_id=exclude_session_id, unit=unit)
        if b is None:
            if logged is None:
                logged = logged_exercises(session, user.id)
            want = {_norm(item.get("label")), _norm(slug)}
            other = next((s for s, label in logged if s != slug and {_norm(label), _norm(s)} & want), None)
            b = (_b.for_exercise(session, user.id, other, exclude_session_id=exclude_session_id, unit=unit)
                 if other else None)
        if b:
            out.append({"slug": b["slug"], "label": b["label"], "best": b["best"]})
    return out


# ─── saving ──────────────────────────────────────────────────────────────────

def _norm(name: str) -> str:
    """'Weighted Pull-Ups' and 'weighted pull up' are the same name."""
    words = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).split()
    return " ".join(w[:-1] if len(w) > 2 and w.endswith("s") and not w.endswith("ss") else w for w in words)


def logged_exercises(session, user_id: int) -> list[tuple[str, str]]:
    """(slug, label) of everything they have a done set of, most recent first."""
    from models import SetLog, WorkoutSession
    rows = (session.query(SetLog.exercise, SetLog.exercise_label, WorkoutSession.date)
            .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
            .filter(WorkoutSession.user_id == user_id, SetLog.done.is_(True), WorkoutSession.status != "deleted")
            .order_by(WorkoutSession.date.desc(), SetLog.id.desc()).all())
    seen, out = set(), []
    for slug, label, _ in rows:
        if slug not in seen:
            seen.add(slug)
            out.append((slug, label or slug.replace("_", " ")))
    return out


def _resolve(name: str, logged: list[tuple[str, str]], links: dict | None = None) -> dict:
    """An exercise name → the row it is on their card: one they have logged under that name, else the slug a card
    would give the name (it gets a best once they log it)."""
    from workouts.templates import slug_for_name, exercise_id
    # as the coach reads the row on the card it may carry its detail: "dead hang (20 mm edge)" is their dead hang
    bare = re.sub(r"\s*\([^()]*\)\s*$", "", str(name or ""))
    for want in dict.fromkeys((_norm(name), _norm(bare))):
        for slug, label in logged:
            if want and want in (_norm(label), _norm(slug)):
                return {"slug": slug, "label": label}
    clean = re.sub(r"\s+", " ", str(name).strip().lower())[:60]
    slug = slug_for_name(clean, links) or exercise_id(clean) or ""
    return {"slug": slug, "label": clean}


def save(user_id: int, *, their_words, goal_line=None, benchmarks=None, timer=None) -> dict:
    """Merge a change into their layout. A piece left out keeps what is on file. → {"ok", "layout", "changed",
    "bests": [{"label", "best" | None}], "goal": the line as their card shows it or None, "logged": [labels]} or
    {"ok": False, "error"}."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    from workouts import kinds
    words = " ".join(str(their_words or "").split())[:MAX_WORDS]
    if len(words) < 2:
        return {"ok": False, "error": "their_words is what they said that led to this, verbatim and short"}
    given: dict = {}
    if isinstance(goal_line, bool):
        given["goal_line"] = goal_line
    if isinstance(timer, bool):
        given["timer"] = timer
    names = None
    if benchmarks is not None:
        if not isinstance(benchmarks, (list, tuple)):
            return {"ok": False, "error": "benchmarks is a list of up to three exercise names"}
        names = [" ".join(str(n).split()) for n in benchmarks if str(n or "").strip()]
        if len(names) > MAX_BENCHMARKS:
            return {"ok": False, "error": f"benchmarks holds at most {MAX_BENCHMARKS} exercises; pick the ones their goal is about"}
    if not given and names is None:
        return {"ok": False, "error": "nothing to change: give goal_line, benchmarks or timer"}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"ok": False, "error": "user not found"}
        if given.get("timer") and not kinds.intervals(user):
            return {"ok": False, "error": "the timer is not available for them yet"}
        logged = logged_exercises(session, user_id)
        from workouts.exercise_names import links_of
        if names is not None:
            picked, seen = [], set()
            for n in names:
                item = _resolve(n, logged, links_of(user))
                if item["slug"] and item["slug"] not in seen:
                    seen.add(item["slug"])
                    picked.append(item)
            given["benchmarks"] = picked
        feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        layout = {**(feats.get(KEY) if isinstance(feats.get(KEY), dict) else {}), **given, "words": words,
                  "at": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()}
        feats[KEY] = layout
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
        from workouts import benchmarks as _b
        bests = []
        for item in layout.get("benchmarks") or []:
            b = _b.for_exercise(session, user_id, item["slug"])
            bests.append({"label": item["label"], "best": b["best"] if b else None})
        try:
            import goals
            has_goal = bool(goals.enabled() and goals.get(user))
        except Exception:  # noqa: BLE001
            has_goal = False
        shown = _line_for(user)
    finally:
        session.close()
    logger.info("CARD_LAYOUT user=%s set=%s goal_line=%s benchmarks=%s timer=%s", user_id, sorted(given),
                layout.get("goal_line"), [b["slug"] for b in layout.get("benchmarks") or []], layout.get("timer"))
    return {"ok": True, "layout": layout, "changed": sorted(given), "bests": bests, "has_goal": has_goal,
            "goal": shown, "logged": [label for _, label in logged[:12]]}


# ─── the coach's side (CARD_COACH_LAYOUT_ENABLED): tool text ─────────────────
#
# Everything below is what the model is sent, so it is a daily-batch item when it goes on for everyone (CLAUDE.md).
# Off, and for anyone not on the trial list, the coach's card tools are the ones in agent_tools.py, unchanged.

def coach(user=None) -> bool:
    """The coach can say what a set of a row is, and set the layout, for this person."""
    import trial
    return enabled(user) and trial.on("CARD_COACH_LAYOUT_ENABLED", user)


def row_fields(user=None) -> dict:
    """The properties a card row gains on the coach's tools, for the kinds this person's card can be given."""
    from workouts import kinds
    offered = kinds.offered(user)
    dist = "dist" in offered
    fields = {
        "kind": {"type": "string", "enum": list(offered), "description": (
            "What one set of this row is. Leave it out for an ordinary lift (a weight and reps). "
            "reps: reps and no weight (push-ups: 12). "
            "added: a bodyweight move with weight added. `weight` is only what was added, never their body weight "
            "(a pull-up with a 35 lb plate for 5 shows as +35 × 5). "
            "hold: held for time. `seconds` is how long each one is held, `weight` is weight added if any "
            "(a dead hang: 10 s). "
            + ("dist: a distance covered in a time, `distance_m` and `seconds` (400 m in 1:32). " if dist else "")
            + "An added or hold row repeats what they did last time until you pass new numbers: when it moves up is "
            "your call, from how their week and their last session went. The card never steps it up.")},
        "seconds": {"type": "integer", "description": (
            "kind hold: how long each one is held, 1 to 600."
            + (" kind dist: the target time for the distance." if dist else "")
            + " Leave it out to repeat what they did last time.")},
        "detail": {"type": "string", "description": (
            f"A few words shown small under the name, at most {kinds.MAX_DETAIL} characters: what it is done on, or "
            "which side ('20 mm edge', '90°, each side', 'left'). Use the same words each time for the same setup: "
            "a hold's best is kept per detail, so a 20 mm edge is never compared with a bar. Cues go in your text, "
            "not here.")},
        "rest": {"type": "integer", "description": (
            "Seconds to rest between sets of this row, 5 to 600. Their card counts it down after each set"
            + (", and with their hold timer on, timed holds run one after another with this rest between them"
               if kinds.intervals(user) else "")
            + ". Leave it out when you plan no rest.")},
    }
    if dist:
        fields["distance_m"] = {"type": "number", "description":
                                "kind dist: the distance of one interval in metres (400; a mile is 1609)."}
    return fields


_ROWS = "reps only, weight added to a bodyweight move, a timed hold"
# What each of the coach's card tools says once its rows can carry a kind.
_NOTES = {
    "start_workout_session": (
        " Not every row is a weight and reps. A row of `exercises` can say what a set of it is with `kind` ({rows}), "
        "so someone who climbs, does gymnastics or trains with their own body gets a card that counts what they "
        "actually do. One session can mix kinds. `template_key` is the day the session counts as, whatever the card "
        "is named: for a list like this, pass the day it is closest to (pull for pull-ups and hangs). Left out, it "
        "counts as the next day of their split. That day is also the name on top of the card unless you pass `title`."),
    "add_card_exercise": " `kind` says what a set of it is when that is not a weight and reps ({rows}).",
    "swap_card_exercise": " `kind` says what a set of the new one is when that is not a weight and reps ({rows}).",
    "edit_card_exercise": (
        " On a row that is not a weight and reps: `seconds` is the plan for a hold's sets not yet done, `detail` the "
        "few words under its name, and `kind` changes what a set of it is (only while none of its sets is done). On "
        "any row, `rest` changes the rest between its sets (0 takes it off)."),
    "save_routine": (
        " (3) A day you have settled with them whose rows are not all a weight and reps (a climber's pull and hang "
        "day, a calisthenics day) → pass `day` and `exercises`, each row with its `kind`. It replaces that day on "
        "their cards; the other days stay."),
    "log_workout": " A timed hold on their open card is logged with `seconds` (how long they held), never as reps.",
}
_TOP_LEVEL = ("add_card_exercise", "swap_card_exercise", "edit_card_exercise")


def title_field() -> dict:
    """`title` on start_workout_session: the name the coach gives a card (workouts.templates.clean_title)."""
    from workouts.templates import MAX_TITLE
    return {"type": "string", "description": (
        f"A short name on top of this card, at most {MAX_TITLE} characters, when the day's name does not say what "
        "the session is ('hangboard' on a pull day, 'track intervals' on a legs day). They see it on the card, in "
        "its summary and on the picture they can share. Leave it out and the card carries the day's name.")}


def warmup_field(on_edit: bool = False) -> dict:
    """`warmup` on a card row (workouts/warmups.py), for the people warm-ups are on the coach's tools for."""
    from workouts.warmups import MAX_SETS
    return {"type": "integer", "description": (
        f"How many warm-up sets go before this lift's working sets, 0 to {MAX_SETS}. Code writes them from the "
        "working weight: the empty bar first (a deadlift with plates on), then even steps up to about 85% of it, "
        "fewer reps each time. They show on the card marked as warm-ups and count nowhere: not in the total, not as "
        "sets done, not for a PR, not in what the next card plans. Plan them for a heavy barbell lift, not for a "
        "light accessory. "
        + ("0 takes off the warm-ups not done yet." if on_edit else "Leave it out for none."))}


def card_tool(user, classic: dict) -> dict:
    """One of the coach's card tools as this person is offered it: the classic one, its rows able to say their kind
    where that is on for them. For the list everyone is sent (user None) it answers by the switches alone."""
    if not coach(user):
        return classic
    import copy
    from workouts import kinds
    name = classic.get("name")
    if name not in _NOTES:
        return classic
    t = copy.deepcopy(classic)
    fields = row_fields(user)
    rows = _ROWS + (", a distance and a time" if "dist" in kinds.offered(user) else "")
    t["description"] += _NOTES[name].format(rows=rows)
    props = t["input_schema"]["properties"]
    from workouts import warmups
    warm = warmups.coach(user)
    if name in _TOP_LEVEL:
        props.update(fields)
        if warm and name in ("add_card_exercise", "edit_card_exercise"):
            props["warmup"] = warmup_field(on_edit=name == "edit_card_exercise")
    elif name == "start_workout_session":
        props["exercises"]["items"]["properties"].update(fields)
        if warm:
            props["exercises"]["items"]["properties"]["warmup"] = warmup_field()
        props["title"] = title_field()
    elif name == "log_workout":
        props["exercises"]["items"]["properties"]["seconds"] = {
            "type": "integer", "description": "a timed hold on their open card: how long they held, in seconds"}
    elif name == "save_routine":
        props["day"] = {"type": "string", "description": (
            "form 3: which of their days this is, as a day name: push, pull, legs, upper, lower, full body, or body "
            "parts ('back and arms'). A pull-up and hang day is pull.")}
        props["exercises"] = {"type": "array", "description": "form 3: that day's rows, in order", "items": {
            "type": "object", "required": ["name"],
            "properties": {"name": {"type": "string"}, "sets": {"type": "integer"}, "reps": {"type": "integer"},
                           "weight": {"type": "number", "description": "lb; for kind added or hold, only what is added"},
                           **fields, **({"warmup": warmup_field()} if warm else {})}}}
    return t


SET_CARD_LAYOUT_TOOL = {
    "name": "set_card_layout",
    "description": (
        "Change what sits on their workout card beside the rows, to fit them. The pieces are fixed and code draws "
        "them; you say which are on and what is on them. `goal_line`: their goal in their words on top of the card "
        "(it is there once a goal is on file; false takes it off). `benchmarks`: up to three exercises shown under "
        "the goal, each with their best at it. Pick the ones their goal is about. The best is computed from the sets "
        "they have logged: you never give a number, and one they have not logged yet shows once they do. "
        "Call it when they ask (\"put my hang times on the card\", \"i don't need the goal up there\"), or when "
        "their goal or what they train changes and the card should follow. `their_words` is what they said that "
        "led to this, kept with the change. It changes the card they have open now and every card after it. Then "
        "tell them what changed in one line."),
    "input_schema": {"type": "object", "properties": {
        "their_words": {"type": "string", "description": "what they said that led to this, verbatim and short"},
        "goal_line": {"type": "boolean", "description": "their goal on top of the card: true on, false off"},
        "benchmarks": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_BENCHMARKS,
                       "description": "up to three exercise names to show with their best; [] takes them all off"},
    }, "required": ["their_words"]},
}
_TIMER_FIELD = {"type": "boolean", "description":
                "the start button on their timed holds that counts the hold down and ticks the set at zero; on "
                "unless turned off: false takes it off, true puts it back"}


def set_card_layout_tool(user=None) -> dict:
    """The tool as this person is offered it: with `timer` where the hold timer is on for them."""
    from workouts import kinds
    if not kinds.intervals(user):
        return SET_CARD_LAYOUT_TOOL
    import copy
    t = copy.deepcopy(SET_CARD_LAYOUT_TOOL)
    t["description"] = t["description"].replace(
        " Call it when they ask", " `timer`: the start button on their timed holds, on unless you turn it off. Call it when they ask", 1)
    t["input_schema"]["properties"]["timer"] = _TIMER_FIELD
    return t


def tools(user=None) -> list[dict]:
    return [set_card_layout_tool(user)] if coach(user) else []


def handle_set_card_layout(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not coach(user_id):
        return "error: not available"
    ti = tool_input or {}
    r = save(user_id, their_words=ti.get("their_words"), goal_line=ti.get("goal_line"),
             benchmarks=ti.get("benchmarks"), timer=ti.get("timer"))
    if not r.get("ok"):
        return f"error: {r.get('error')}"
    layout, said = r["layout"], []
    if "goal_line" in r["changed"]:
        if layout.get("goal_line") is False:
            said.append("their goal is off the top of the card")
        elif r.get("goal"):
            said.append(f"their goal is on top of the card: \"{r['goal']}\"")
        else:
            said.append("the goal line is on, and there is no goal on file yet, so nothing shows until set_goal saves one")
    if "benchmarks" in r["changed"]:
        if not r["bests"]:
            said.append("no bests are shown on the card now")
        else:
            have = [f"{b['label']} {b['best']}" for b in r["bests"] if b["best"]]
            wait = [b["label"] for b in r["bests"] if not b["best"]]
            if have:
                said.append("the card shows their best at " + ", ".join(have) + " (computed from their logged sets)")
            if wait:
                known = ("; what they have logged: " + ", ".join(r["logged"])) if r.get("logged") else ""
                said.append(", ".join(wait) + ": nothing logged under that name yet, so no best shows until they "
                            "log a set of it on a card" + known)
    if "timer" in r["changed"]:
        said.append("timed holds have a start button that counts the hold down" if layout.get("timer")
                    else "the hold timer is off")
    _refresh_open_card(user_id)
    return ("ok: " + "; ".join(said) + ". It is on the card they have open and on every card from here. "
            "Tell them what changed in one line.")


def _refresh_open_card(user_id: int) -> None:
    """Their open card, if there is one, is redrawn with the new layout."""
    try:
        from workouts.session_ops import active_session_id
        from workouts import card as _card
        sid = active_session_id(user_id)
        if sid:
            _card.refresh_card_async(sid)
    except Exception as e:  # noqa: BLE001 — the layout is saved either way
        logger.warning("CARD_LAYOUT_REFRESH_FAILED user=%s err=%s", user_id, e)
