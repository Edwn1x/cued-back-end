"""
The coach fixes which exercise a name is, for one person (the fix_exercise_match tool, 2026-12-30).

Code links a name to a library lift only when it is exactly that lift (workouts/exercise_names.py). That is right
for most names and wrong for some people: someone's "db bench" is the dumbbell bench press; someone's "calf raise"
is a seated machine, not the library's standing one; someone logged "rear delt pull" and "dumbbell rear delt pull"
and they are one exercise. The coach reads that from the conversation; code cannot. So the coach says it, and code
does the rest:

  link    the name is this library lift (their words stay on the card)
  unlink  the name is their own exercise, not the library lift code took it for
  rename  the exercise they call this is called something else from now on
  merge   the name is the same exercise as another one of theirs, and shows as that one

What code does with it, all in one write:

  1. users.exercise_links: {key(name): {"name", "id", "label", "action", "code_had", "was", "why", "at"}}. The one
     matcher reads it first (exercise_names.coach_link), wherever a name is turned into an exercise for them: the
     coach's card lists and saved routine days, a pasted routine, a name added or swapped on the card, their texts
     while a card is open, stated weights, charts, the card's own extras, and the legacy log readers.
  2. Their history under that name moves to the exercise it is now:
     set_logs   every set of theirs whose name (or own id) is this name, the open card's included; on a card that
                already has the exercise it joins, its sets follow that exercise's (set numbers do not collide)
     workouts   the logged-workout entries under this name get the exercise's id (and the new name, for a rename
                or a merge)
     routine    the rows of their saved days (users.custom_templates), and the names on their program
     weights    a stated weight (users.lift_anchors) and a planned next target (users.training_decisions) kept
                under the name's own id move with it. One kept under a library lift's id stays: it may have been
                said about another name for that lift, and the result says so.
  3. The result says what code had, what it is now, and what moved. The coach's `why` is kept on the fix and logged.

Nothing here changes a safety limit: the card's and the tools' caps on weights, reps, sets and rest stay as they
were, and no weight is invented. A link to a library lift gives the name that lift's history and estimates; it does
not rewrite a number anyone logged.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

logger = logging.getLogger("cued.exercise_links")

ACTIONS = ("link", "unlink", "rename", "merge")
_SEC = " (sec)"


def _words(name) -> str:
    return re.sub(r"\s+", " ", str(name or "").strip().lower())


def _bare(label) -> str:
    """A row's name without the "(sec)" a hold carries: "plank (sec)" is the name "plank"."""
    return re.sub(r"\s*\(sec\)\s*$", "", str(label or ""))


def _with_sec(old_label: str | None, new_label: str) -> str:
    """The new name, keeping the "(sec)" a hold's old name carried."""
    old = str(old_label or "")
    if old.endswith(_SEC) and not re.search(r"\bsec", new_label):
        return (new_label[:60 - len(_SEC)] + _SEC)
    return new_label[:60]


def _describe(slug: str | None, label: str | None) -> str:
    from workouts.exercise_names import is_catalog
    from workouts.templates import label_for_slug
    if not slug:
        return "nothing"
    if is_catalog(slug):
        lib = label_for_slug(slug)
        shown = _words(label)
        return (f"the built-in lift '{lib}'" + (f", shown as '{shown}'" if shown and shown != lib else ""))
    return f"their own exercise '{_words(label) or slug.replace('_', ' ')}'"


def _library_names() -> str:
    from workouts.templates import _all_templates
    seen: list[str] = []
    for day in _all_templates():
        for t in day:
            n = _bare(t.label)
            if n not in seen:
                seen.append(n)
    return ", ".join(seen)


def _their_names(session, user_id: int, limit: int = 40) -> list[tuple[str, str]]:
    """[(id, name)] of the exercises they have sets of, newest first."""
    from models import SetLog, WorkoutSession
    rows = (session.query(SetLog.exercise, SetLog.exercise_label, WorkoutSession.date)
            .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
            .filter(WorkoutSession.user_id == user_id, WorkoutSession.status != "deleted")
            .order_by(WorkoutSession.date.desc(), SetLog.id.desc()).limit(2000).all())
    out: dict[str, str] = {}
    for ex, label, _d in rows:
        if ex not in out:
            out[ex] = _bare(label) or ex.replace("_", " ")
        if len(out) >= limit:
            break
    return list(out.items())


def _target(session, user, action: str, name: str, to: str, links: dict):
    """(id, label or None, error or None) the name becomes. label None = the rows keep their own words."""
    from workouts.exercise_names import catalog_slug, is_catalog, own_id, key
    from workouts.templates import slug_for_name, exercise_id, custom_templates_for
    if action == "unlink":
        return own_id(name), None, None
    if not _words(to):
        return None, None, f"error: `to` is required for {action}"
    if action == "link":
        t = _words(to)
        lib = catalog_slug(t) or (t.replace(" ", "_") if is_catalog(t.replace(" ", "_")) else None)
        if not lib:
            return None, None, (f"error: '{to}' is not one of the built-in lifts, so nothing was changed. Built-in lifts: "
                                f"{_library_names()}. To make it the same as another exercise of theirs use merge; "
                                "to give it another name use rename")
        return lib, None, None
    if action == "rename":
        new = _words(to)[:60]
        if key(new) == key(name):
            return None, None, f"error: '{to}' is the same name as '{name}': nothing to rename"
        return slug_for_name(new, links) or exercise_id(new), new, None
    # merge: into an exercise they already have
    into = _words(to)
    if key(into) == key(name):
        return None, None, f"error: '{to}' and '{name}' are the same name: nothing to merge"
    into_id = slug_for_name(into, links) or exercise_id(into)
    theirs = dict(_their_names(session, user.id, limit=400))
    routine = {t.slug: _bare(t.label) for rows in (custom_templates_for(user) or {}).values() for t in rows}
    label = theirs.get(into_id) or routine.get(into_id)
    if not label:
        on_file = ", ".join(n for _i, n in _their_names(session, user.id)) or "none yet"
        return None, None, (f"error: they have nothing on file called '{to}', so nothing was merged. Exercises on "
                            f"file for them: {on_file}. Merge into one of those; to give it a new name use rename; to "
                            "make it a built-in lift use link")
    return into_id, label, None


def fix(user_id: int, action: str, name: str, to: str | None = None, why: str | None = None, *, now=None) -> dict:
    """Apply the coach's fix for one of their names. → {"ok": True, "text": what to tell the coach, ...} or
    {"ok": False, "text": "error: ..."}. See the module docstring for what is written."""
    from sqlalchemy.orm.attributes import flag_modified
    from models import get_session, User, SetLog, WorkoutSession, Workout
    from workouts.exercise_names import key, catalog_slug, coach_link, links_of, is_catalog, own_id
    from workouts.templates import exercise_id, their_label

    action = _words(action)
    name = _words(name)[:60]
    why = re.sub(r"\s+", " ", str(why or "").strip())[:200]
    if action not in ACTIONS:
        return {"ok": False, "text": f"error: action must be one of {', '.join(ACTIONS)}"}
    if not key(name):
        return {"ok": False, "text": "error: `name` is required: the exercise's name as they say it or as it shows "
                                     "on their card"}
    if not why:
        return {"ok": False, "text": "error: `why` is required: a few words on what they said that makes this right"}
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    k = key(name)
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return {"ok": False, "text": "error: user not found"}
        links = links_of(user)
        prior = coach_link(name, links)
        code_id = catalog_slug(name) or exercise_id(name)
        code_label = their_label(name, code_id)
        before_id = prior["id"] if prior else code_id
        before_label = (prior or {}).get("label") or code_label
        to_id, to_label, err = _target(session, user, action, name, to, links)
        if err:
            return {"ok": False, "text": err}
        if to_id == before_id and (to_label is None or _words(to_label) == _words(before_label)):
            return {"ok": True, "changed": False,
                    "text": (f"ok: nothing changed: '{name}' is already {_describe(before_id, before_label)} for "
                             "them. Nothing to tell them unless they asked")}

        # The ids that are this name's own (its words, or the id an unlink gave it): rows and weights under them are
        # this exercise whatever their label says. An id an earlier rename or merge pointed the name at is not: it
        # is another exercise's, whose own rows stay where they are.
        own_ids = {i for i in (exercise_id(name), own_id(name)) if i and not is_catalog(i)} - {to_id}

        # ── set_logs: their sets under this name, the open card's too ──
        rows = (session.query(SetLog, WorkoutSession)
                .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
                .filter(WorkoutSession.user_id == user_id).all())
        mine = [(r, ws) for r, ws in rows
                if (key(_bare(r.exercise_label)) == k or r.exercise in own_ids) and
                not (r.exercise == to_id and (to_label is None or r.exercise_label == _with_sec(r.exercise_label, to_label)))]
        moved_ids = {r.id for r, _ws in mine}
        by_session: dict[int, list] = {}
        for r, ws in mine:
            by_session.setdefault(ws.id, []).append(r)
        open_sets, past_sets, open_sessions, past_sessions = 0, 0, [], set()
        for sid, srows in by_session.items():
            ws = next(w for r, w in mine if w.id == sid)
            there = [r for r, w in rows if w.id == sid and r.exercise == to_id and r.id not in moved_ids]
            if there:
                # The card already has the exercise this joins: its sets come after that exercise's own.
                work_top = max([r.set_index or 0 for r in there if (r.set_index or 0) >= 0] or [-1])
                warm_low = min([r.set_index for r in there if (r.set_index or 0) < 0] or [0])
                work = sorted([r for r in srows if (r.set_index or 0) >= 0], key=lambda r: (r.set_index or 0, r.id))
                warm = sorted([r for r in srows if (r.set_index or 0) < 0], key=lambda r: (r.set_index or 0, r.id))
                for i, r in enumerate(work):
                    r.set_index = work_top + 1 + i
                for i, r in enumerate(warm):
                    r.set_index = warm_low - len(warm) + i
            for r in srows:
                r.exercise = to_id
                if to_label:
                    r.exercise_label = _with_sec(r.exercise_label, to_label)
            if ws.status in ("planned", "active"):
                open_sets += len(srows)
                open_sessions.append(sid)
            elif ws.status != "deleted":
                past_sets += len(srows)
                past_sessions.add(sid)

        # ── workouts: the logged-workout entries under this name ──
        entries, workouts_touched = 0, 0
        for w in session.query(Workout).filter(Workout.user_id == user_id, Workout.exercises.isnot(None)).all():
            if not isinstance(w.exercises, list):
                continue
            changed, new_list = False, []
            for e in w.exercises:
                if isinstance(e, dict):
                    nm = str(e.get("name") or "")
                    m = re.match(r"^(.*?)(\s*\([^()]*\))?\s*$", nm) if e.get("kind") else None
                    base, tail = (m.group(1), m.group(2) or "") if m else (nm, "")
                    if key(base) == k and (e.get("slug") != to_id or (to_label and base.strip().lower() != to_label)):
                        e = dict(e)
                        e["slug"] = to_id
                        if to_label:
                            e["name"] = to_label + tail
                        changed = True
                        entries += 1
                new_list.append(e)
            if changed:
                w.exercises = new_list
                flag_modified(w, "exercises")
                workouts_touched += 1

        # ── their saved routine and the names on their program ──
        routine_rows, routine_days = 0, []
        ct = user.custom_templates if isinstance(user.custom_templates, dict) else None
        if ct:
            new_ct = {}
            for day, drows in ct.items():
                out = []
                for row in (drows if isinstance(drows, list) else []):
                    if isinstance(row, dict) and (key(_bare(row.get("label"))) == k or row.get("slug") in own_ids) \
                            and (row.get("slug") != to_id
                                 or (to_label and row.get("label") != _with_sec(row.get("label"), to_label))):
                        row = dict(row)
                        row["slug"] = to_id
                        if to_label:
                            row["label"] = _with_sec(row.get("label"), to_label)
                        routine_rows += 1
                        if day not in routine_days:
                            routine_days.append(day)
                    out.append(row)
                new_ct[day] = out if isinstance(drows, list) else drows
            if routine_rows:
                user.custom_templates = new_ct
                flag_modified(user, "custom_templates")
        prog = user.program if isinstance(user.program, dict) else None
        if to_label and prog and isinstance(prog.get("exercises"), dict):
            names = {d: [(_with_sec(n, to_label) if key(_bare(n)) == k else n) for n in (ns or [])]
                     for d, ns in prog["exercises"].items()}
            if names != prog["exercises"]:
                user.program = {**prog, "exercises": names}
                flag_modified(user, "program")

        # ── stated weights and planned next targets kept under this name's own id ──
        weights_moved, weights_left = [], []
        for col in ("lift_anchors", "training_decisions"):
            store = getattr(user, col)
            if not isinstance(store, dict):
                continue
            new = dict(store)
            for old in sorted(own_ids | ({before_id} if is_catalog(before_id) and before_id != to_id else set())):
                if not old or old.startswith("_") or old not in new:
                    continue
                if is_catalog(old):
                    weights_left.append((col, old))
                    continue
                v = new.pop(old)
                if to_id not in new or str((v or {}).get("at") or "") > str((new[to_id] or {}).get("at") or ""):
                    new[to_id] = v
                weights_moved.append((col, old))
            if new != store:
                setattr(user, col, new)
                flag_modified(user, col)

        # ── the fix itself ──
        links[k] = {"name": name, "id": to_id, "label": to_label, "action": action, "code_had": code_id,
                    "was": prior["id"] if prior else None, "why": why, "at": now.isoformat(timespec="seconds")}
        user.exercise_links = links
        flag_modified(user, "exercise_links")
        session.commit()
    finally:
        session.close()

    for sid in open_sessions:
        try:
            from workouts import card as _card
            _card.refresh_card_async(sid)
        except Exception as e:  # noqa: BLE001 — the card catches up on its next load
            logger.warning("EXERCISE_MATCH_CARD_REFRESH_FAILED user=%s session=%s err=%s", user_id, sid, e)

    changed = {"open_card_sets": open_sets, "past_sets": past_sets, "past_sessions": len(past_sessions),
               "logged_workout_entries": entries, "routine_rows": routine_rows, "routine_days": routine_days,
               "weights_moved": [c for c, _o in weights_moved], "weights_left": [o for _c, o in weights_left]}
    logger.info("EXERCISE_MATCH_FIXED user=%s action=%s name=%r code_had=%s was=%s now=%s label=%r why=%r changed=%s",
                user_id, action, name, code_id, prior["id"] if prior else None, to_id, to_label, why, changed)

    now_label = to_label or their_label(name, to_id)
    parts = []
    if open_sets:
        parts.append(f"{open_sets} set{'s' if open_sets != 1 else ''} on their open card")
    if past_sets:
        parts.append(f"{past_sets} set{'s' if past_sets != 1 else ''} in {len(past_sessions)} past "
                     f"workout{'s' if len(past_sessions) != 1 else ''}")
    if entries:
        parts.append(f"{entries} logged-workout entr{'ies' if entries != 1 else 'y'}")
    if routine_rows:
        parts.append(f"{routine_rows} row{'s' if routine_rows != 1 else ''} of their saved "
                     f"{', '.join(d.replace('_', ' ') for d in routine_days)} day{'s' if len(routine_days) != 1 else ''}")
    for col, _old in weights_moved:
        parts.append("their stated weight for it" if col == "lift_anchors" else "its planned next target")
    text = (f"ok: '{name}' was {_describe(code_id, code_label)} by code's own matching"
            + (f", and {_describe(prior['id'], prior.get('label') or code_label)} by an earlier fix" if prior else "")
            + f"; it is now {_describe(to_id, now_label)}. Moved: " + ("; ".join(parts) if parts else
                                                                         "nothing yet (nothing on file under that name)")
            + ".")
    if weights_left:
        from workouts.templates import label_for_slug
        text += (" Left as it was: the stated weight or planned target on file for the built-in "
                 + ", ".join(sorted({label_for_slug(o) for _c, o in weights_left}))
                 + " (it may have been said for another name of that lift); if it was for this one, set it again "
                   "under the new name.")
    text += (f" From now on '{name}' is this for them wherever they say it. Tell them in a few words what you "
             "changed, not how.")
    return {"ok": True, "changed": True, "text": text, "code_had": code_id, "was": prior["id"] if prior else None,
            "now": to_id, "label": to_label, **changed}
