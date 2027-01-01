"""
Session operations shared by the card, the text path (Phase 4), the tapback path
(Phase 5), the coach tool (Phase 3), and log_workout: find the active session,
apply a text deviation, close, mirror to the legacy workouts table + split
pointer, and the 6-hour abandon sweep.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone, timedelta

import config

from models import get_session, User, WorkoutSession, SetLog, Workout
from card_page import apply_set_update, build_state
from workouts.parse import parse_set_text, SetUpdate
from workouts.exercise_names import links_for

logger = logging.getLogger("cued.workouts")

ABANDON_AFTER_H = 6
UNTOUCHED_KEEP_DAYS = 7      # a card with no set logged stays open this long (UNOPENED_CARD_KEEPS_ENABLED)
SWAPPED = "Swapped it in."


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def active_session_id(user_id: int) -> int | None:
    session = get_session()
    try:
        ws = (session.query(WorkoutSession)
              .filter(WorkoutSession.user_id == user_id, WorkoutSession.status.in_(("planned", "active")))
              .order_by(WorkoutSession.id.desc()).first())
        return ws.id if ws else None
    finally:
        session.close()


def recently_closed_session_id(user_id: int, *, within_min: int | None = None) -> int | None:
    """The session this user closed within the last `within_min` minutes (status done),
    for a text that lands right after the card: "I also did crunches 100x10". Live
    2026-10-18 00:54 (user 40): one minute after closing, the sets went to the legacy
    row and the session + summary disagreed. None when the window is 0 or nothing qualifies."""
    import config as _cfg
    within = int(getattr(_cfg, "WORKOUT_STRAGGLER_WINDOW_MIN", 20) if within_min is None else within_min)
    if within <= 0:
        return None
    session = get_session()
    try:
        ws = (session.query(WorkoutSession)
              .filter(WorkoutSession.user_id == user_id, WorkoutSession.status == "done",
                      WorkoutSession.finished_at.isnot(None),
                      WorkoutSession.finished_at >= _utcnow() - timedelta(minutes=within))
              .order_by(WorkoutSession.finished_at.desc()).first())
        return ws.id if ws else None
    finally:
        session.close()


def refresh_closed_session(session_id: int) -> dict:
    """After sets are added to an already-closed session: recompute totals/PRs (the
    finish stamp stays), refresh the card bubble, and rewrite the legacy mirror row
    in place (never a second row). Returns the summary dict."""
    from workouts.summary import summarize
    from workouts.card import refresh_card_async
    session = get_session()
    try:
        ws = session.get(WorkoutSession, session_id)
        s = summarize(session, ws)
        ws.total_volume_lb = s["volume_lb"]
        ws.pr_count = s["pr_count"]
        session.commit()
    finally:
        session.close()
    refresh_card_async(session_id)
    refresh_legacy_mirror(session_id)
    return s


def _mirror_rows(session, ws_id: int) -> list:
    """The done sets a closed session writes to its `workouts` row: every loaded set, as always, and every done set
    of a row that has a kind of its own (a hold has no reps and no pounds, and it still happened)."""
    from workouts import kinds
    from workouts.warmups import WORK
    # A warm-up is not history: the written row holds the working sets, as the bests and the charts read them.
    rows = session.query(SetLog).filter(SetLog.session_id == ws_id, SetLog.done.is_(True), WORK).order_by(SetLog.id).all()
    return [s for s in rows if ((s.actual_weight and s.actual_reps) if kinds.stored(s) in (None, "load") else kinds.did(s))]


def _mirror_exercises(done: list) -> list[dict]:
    """The `workouts.exercises` entries for those sets. A loaded lift is written as it always was. A row of another
    kind is written with its sets as text and no weight: 45 lb added to a pull-up must not read as a 45 lb lift."""
    from workouts import kinds
    exercises, order = {}, []
    for s in done:
        kind = kinds.stored(s)
        if kind in (None, "load"):
            if s.exercise not in exercises:
                exercises[s.exercise] = {"name": s.exercise_label or s.exercise, "sets": 0, "reps": 0, "weight": 0.0, "detail": []}
                order.append(s.exercise)
            e = exercises[s.exercise]
            e["sets"] += 1
            e["detail"].append([float(s.actual_weight), int(s.actual_reps)])
            if (float(s.actual_weight), int(s.actual_reps)) > (e["weight"], e["reps"]):
                e["weight"], e["reps"] = float(s.actual_weight), int(s.actual_reps)
            continue
        if s.exercise not in exercises:
            d = kinds.clean_detail(s.detail)
            exercises[s.exercise] = {"name": (s.exercise_label or s.exercise) + (f" ({d})" if d else ""), "sets": 0,
                                     "kind": kind, "texts": []}
            order.append(s.exercise)
        e = exercises[s.exercise]
        e["sets"] += 1
        e["texts"].append(kinds.set_text(s))
        if kind == "reps":                           # plain reps keep the count the old readers know
            e["reps"] = max(int(e.get("reps") or 0), int(s.actual_reps or 0))
    for e in exercises.values():
        if "texts" in e:
            e["text"] = kinds.folded(e.pop("texts"))
    return [exercises[k] for k in order]


def refresh_legacy_mirror(session_id: int) -> int | None:
    """Rebuild the legacy `workouts` row that mirrors this session (user_notes
    'card session #N') from its done sets; create it if the close never mirrored."""
    session = get_session()
    try:
        ws = session.get(WorkoutSession, session_id)
        if not ws:
            return None
        w = (session.query(Workout).filter(Workout.user_id == ws.user_id,
                                            Workout.user_notes == f"card session #{ws.id}",
                                            Workout.deleted_at.is_(None)).order_by(Workout.id.desc()).first())
        if not w:
            session.close()
            return mirror_to_legacy(session_id)
        w.exercises = _mirror_exercises(_mirror_rows(session, ws.id))
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(w, "exercises")
        session.commit()
        logger.info("WORKOUT_MIRROR_REFRESHED user=%s session=%s workout_id=%s", ws.user_id, ws.id, w.id)
        return w.id
    finally:
        session.close()


def has_logged_sets(session, ws_id: int) -> bool:
    """Real logged work on the session: any done set (card / text / tapback / coach).
    The line between FINALIZE (keep it) and abandon (nothing to keep)."""
    return session.query(SetLog.id).filter(SetLog.session_id == ws_id, SetLog.done.is_(True)).first() is not None


RESET_SUMMARY_MIN_SETS = 3


def reset_active_session(user_id: int) -> dict:
    """Clear the user's ACTIVE workout session so a fresh card can go out on demand
    (the gym-deadlock fix). NEVER discards logged work: a session with any done set is
    FINALIZED (status='done' + legacy mirror); an empty one is abandoned. The summary
    BUBBLE goes out only when there was a session worth summarising (≥ RESET_SUMMARY_
    MIN_SETS done sets): "give me a back workout instead" after one tapped set used to
    land "legs · thu · 11 min / romanian deadlift — 75×10 / 750 lb total · 0 PRs" in the
    thread right before the new card (live 2026-10-14, user 53). The set is kept either
    way; the tool result names it. Returns {"status": "finalized"|"abandoned"|"none",
    "session_id", "template_key", "sets_logged", "summary_sent"}."""
    ws_id = active_session_id(user_id)
    if not ws_id:
        return {"status": "none", "session_id": None, "template_key": None, "sets_logged": 0}
    session = get_session()
    try:
        ws = session.get(WorkoutSession, ws_id)
        key = ws.template_key if ws else None
        from workouts.templates import title_of
        named = {"title": title_of(ws)} if ws is not None and title_of(ws) else {}   # the name on its card, if any
        logged = has_logged_sets(session, ws_id)
        n = (session.query(SetLog.id).filter(SetLog.session_id == ws_id, SetLog.done.is_(True)).count()
             if logged else 0)
    finally:
        session.close()
    if logged:
        # finalize — the normal close path (card refresh + legacy mirror); the summary
        # bubble only for a real session. Work is kept either way.
        quiet = n < RESET_SUMMARY_MIN_SETS
        close_session(ws_id, via="reset", quiet=quiet)
        logger.info("WORKOUT_SESSION_RESET_FINALIZED user=%s session=%s key=%s sets=%s summary=%s",
                    user_id, ws_id, key, n, not quiet)
        return {"status": "finalized", "session_id": ws_id, "template_key": key, "sets_logged": n,
                "summary_sent": not quiet, **named}
    session = get_session()
    try:
        ws = session.get(WorkoutSession, ws_id)
        if ws and ws.status in ("planned", "active"):
            ws.status = "abandoned"
            ws.closed_via = "replaced"
            ws.finished_at = _utcnow()
            session.commit()
    finally:
        session.close()
    logger.info("WORKOUT_SESSION_RESET_ABANDONED user=%s session=%s key=%s", user_id, ws_id, key)
    return {"status": "abandoned", "session_id": ws_id, "template_key": key, "sets_logged": 0, **named}


def _set_text(weight, reps) -> str:
    """'45×8', or '12 reps' with no load."""
    return f"{float(weight):g}×{reps}" if weight else f"{reps} reps"


def _run_lengths(items: list[str]) -> str:
    """['45×8', '45×8', '35×15'] → '2 of 45×8, 35×15': order kept, equal neighbours together."""
    out: list[list] = []
    for it in items:
        if out and out[-1][0] == it:
            out[-1][1] += 1
        else:
            out.append([it, 1])
    return ", ".join(f"{n} of {it}" if n > 1 else it for it, n in out)


def card_lines(session, ws_id: int, *, closed: bool = False) -> str:
    """Every lift on a card as it stands: the sets they DID with the numbers they did, and what is still only a
    plan. An untouched lift reads as before ('bench press 3×8 @ 135').

    Production 2026-12-20 (user 51): the block carried only the plan and a count of finished sets, so the coach told
    them they had done 4×8 at 45 when the card held 35×15, 35×10, 45×7 and 45×6.

    closed=True is a card that has ended: nothing on it is still to come, so a lift with no set ticked reads as NOT
    DONE and the sets left over read as skipped. Production 2026-12-30: a leg card ended with an incline walk row
    nobody touched; it read like the plan of a lift ('incline walk (incline 12, speed 3.0) 1 × ...'), and the coach
    told her she had done it, then, after she logged a real incline walk, that she had done two."""
    from workouts import kinds
    lifts: dict[str, dict] = {}
    for s in session.query(SetLog).filter(SetLog.session_id == ws_id).order_by(SetLog.id):
        e = lifts.setdefault(s.exercise, {"label": s.exercise_label or s.exercise.replace("_", " "),
                                          "done": [], "todo": [], "todo_text": None, "rest": None,
                                          "warm_done": [], "warm_todo": 0})
        if s.warmup:
            # A warm-up reads as one, beside the lift: never as a set DONE, and not in what is still planned.
            if s.done:
                w = s.actual_weight if s.actual_weight is not None else s.planned_weight
                e["warm_done"].append(f"{float(w or 0):g}×{s.actual_reps if s.actual_reps is not None else s.planned_reps}")
            else:
                e["warm_todo"] += 1
            continue
        e["rest"] = e["rest"] or kinds.clean_rest(s.rest_seconds)
        # A row that is not a loaded lift or plain reps reads as its kind does ("+35×5", "10 s"), with its detail.
        other = kinds.stored(s) in ("added", "hold", "dist")
        if other and s.detail and "(" not in e["label"]:
            e["label"] = f"{e['label']} ({kinds.clean_detail(s.detail)})"
        if s.done:
            w = s.actual_weight if s.actual_weight is not None else s.planned_weight
            r = s.actual_reps if s.actual_reps is not None else s.planned_reps
            e["done"].append(kinds.set_text(s) if other else _set_text(w, r))
        else:
            e["todo"].append((s.planned_weight, s.planned_reps))
            if other and e["todo_text"] is None:
                e["todo_text"] = kinds.set_text(s, planned=True)
    out = []
    for e in lifts.values():
        plan = ""
        if e["todo"] and e["todo_text"]:
            plan = f"{len(e['todo'])} × {e['todo_text']}"
        elif e["todo"]:
            w, r = e["todo"][0]
            plan = f"{len(e['todo'])}×{r}" + (f" @ {w:g}" if w else "")
        if plan and e["rest"]:
            plan += f" ({kinds.rest_text(e['rest'])})"       # the rest planned between its sets, which the card counts
        label = e["label"]
        if e["warm_done"]:
            label += f" (warm-up {', '.join(e['warm_done'])} done" + (f", {e['warm_todo']} to go)" if e["warm_todo"] else ")")
        elif e["warm_todo"]:
            label += f" ({e['warm_todo']} warm-up{'s' if e['warm_todo'] > 1 else ''} first)"
        if not e["done"] and closed:
            out.append(f"{label} NOT DONE" + (f" (it was planned as {plan}; no set was ticked)" if plan else ""))
        elif not e["done"]:
            out.append(f"{label} {plan}".rstrip())
        elif closed:
            out.append(f"{label} DID {_run_lengths(e['done'])}" + (f" (skipped: {plan})" if plan else ""))
        else:
            out.append(f"{label} DID {_run_lengths(e['done'])}" + (f" (still planned: {plan})" if plan else ""))
    return ("; " if closed or any(e["done"] for e in lifts.values()) else ", ").join(out)


def active_session_brief(user) -> str | None:
    """A compact loop-context block naming the CURRENT in-progress session's REAL type,
    start time, and logged-set count — so the coach stops confabulating the day (it called
    a pull session 'push'). None when nothing is open. Read-only."""
    from workouts.templates import day_label, title_of
    ws_id = active_session_id(user.id)
    if not ws_id:
        return None
    session = get_session()
    try:
        ws = session.get(WorkoutSession, ws_id)
        if not ws:
            return None
        n = session.query(SetLog.id).filter(SetLog.session_id == ws_id, SetLog.done.is_(True)).count()
        key = ws.template_key
        named = title_of(ws)                # the name the coach gave this card, when it gave one
        started = ws.started_at or ws.date
        # The card's actual lifts (live 2026-10-28: the coach said "dumbbell rows" — its own promise —
        # while the card it had built said barbell row 100 lb), and what they actually did on each.
        on_card = card_lines(session, ws_id)
    finally:
        session.close()
    when = ""
    try:
        import config as _cfg
        if started and getattr(_cfg, "CONTEXT_LOCAL_TIME_ENABLED", True):
            from timefmt import render_time
            when = f", started {render_time(started, user, relative=False)}"
    except Exception:  # noqa: BLE001 — a time-format hiccup must not drop the block
        when = ""
    logged = f"{n} set{'s' if n != 1 else ''} logged" if n else "no sets logged yet"
    swap = ""
    if getattr(config, "SWAP_CARD_EXERCISE_TOOL_ENABLED", True):
        swap = (" To change a lift on it (they ask, or you told them a different one), use "
                "swap_card_exercise — not reset_workout_session.")
    return ("## ACTIVE WORKOUT SESSION\n"
            + (f"{named} ({day_label(key)} day, session #{ws_id})" if named else f"{day_label(key)} day (session #{ws_id})")
            + f"{when} — {logged}."
            + (f" on the card: {on_card}." if on_card else " The card is blank: they add the lifts as they go.")
            + (" DID is what they really lifted (weight×reps, set by set): use those numbers, never the plan's, when "
               "you talk about a set they have done." if n else "")
            + f" This is the in-progress "
            f"session RIGHT NOW; refer to it as {named or day_label(key)}, never a different day. To send a "
            f"fresh card you must clear it first with reset_workout_session (it finalizes the session "
            f"if sets are logged so nothing is lost, else clears the empty one)." + swap)


RECENT_CLOSE_MINUTES = 45
# With CARD_WORDS_FROM_COACH_ENABLED nothing is texted when a card is finished, so the finished session stays in the
# coach's context the rest of their day: what they did is whatever the coach says about it.
RECENT_DONE_HOURS = 8
CLOSE_REASON = {
    "card": "they tapped Finish on the card themselves",
    "text": "they texted that they were done",
    "reset": "you replaced it with a new card at their request (the logged sets were kept)",
    "replaced": "you replaced it with a new card at their request (nothing had been logged)",
    "stale": f"it sat idle for {ABANDON_AFTER_H}h and auto-closed",
}


def recent_close_brief(user, *, now=None) -> str | None:
    """The most recently CLOSED session, when it closed in the last RECENT_CLOSE_MINUTES:
    its type, when, HOW (closed_via) and what got logged. The coach never saw any of
    this — live 2026-10-14 (user 53) she tapped Finish on a 3-minute pull card, asked
    "why did my workout stop", and the coach invented a cause ("u asked for back so i
    swapped the card") instead of the true one. Read-only; None when nothing closed
    recently."""
    from workouts.templates import day_label, title_of
    now = now or _utcnow()
    quiet_finish = bool(getattr(config, "CARD_WORDS_FROM_COACH_ENABLED", False))
    session = get_session()
    try:
        ws = (session.query(WorkoutSession)
              .filter(WorkoutSession.user_id == user.id,
                      WorkoutSession.status.in_(("done", "abandoned")),
                      WorkoutSession.finished_at.isnot(None),
                      WorkoutSession.finished_at >= now - (timedelta(hours=RECENT_DONE_HOURS) if quiet_finish
                                                           else timedelta(minutes=RECENT_CLOSE_MINUTES)))
              .order_by(WorkoutSession.finished_at.desc(), WorkoutSession.id.desc()).first())
        if not ws:
            return None
        if (quiet_finish and ws.status != "done"
                and ws.finished_at < now - timedelta(minutes=RECENT_CLOSE_MINUTES)):
            return None                  # the longer window is for a finished workout, not a card set aside
        n = session.query(SetLog.id).filter(SetLog.session_id == ws.id, SetLog.done.is_(True)).count()
        sid, key, via, fin, vol = ws.id, ws.template_key, ws.closed_via, ws.finished_at, ws.total_volume_lb
        status, prs = ws.status, ws.pr_count
        named = title_of(ws)
        did = card_lines(session, ws.id, closed=True) if n else ""
        decided = {k: v for k, v in ((getattr(user, "training_decisions", None) or {}).items())
                   if isinstance(v, dict) and v.get("session_id") == sid and not v.get("consumed")}
    finally:
        session.close()
    how = CLOSE_REASON.get(via or "", "it was closed")
    when = ""
    try:
        import config as _cfg
        if getattr(_cfg, "CONTEXT_LOCAL_TIME_ENABLED", True):
            from timefmt import render_time
            when = f" at {render_time(fin, user, relative=False)}"
    except Exception:  # noqa: BLE001 — a time-format hiccup must not drop the block
        when = ""
    logged = (f"{n} set{'s' if n != 1 else ''} logged" + (f", {vol:,} lb" if vol else "")
              + (f" ({did})" if did else ""))
    head = (f"{named} ({day_label(key)} day, session #{sid})" if named else f"{day_label(key)} day (session #{sid})")
    if quiet_finish and status == "done":
        nxt = "; ".join(f"{k.replace('_', ' ')} {float(v['weight']):g}×{v['reps']}"
                        + (f" ({v['why']})" if v.get("why") else "") for k, v in decided.items())
        return ("## LAST WORKOUT SESSION (finished)\n"
                + head + f" finished{when} — {how}; {logged}"
                + (f"; {prs} PR{'s' if prs != 1 else ''}" if prs else "") + "."
                + (f" Next time's numbers, from your read of it: {nxt}." if nxt else "")
                + " Nothing was texted to them about it when it finished: no summary, no review. What they did is "
                "above; when they bring it up, or it matters to what they say, it is yours to talk about. If they ask "
                "why it ended or stopped, the reason above is the real one.")
    return ("## LAST WORKOUT SESSION (just closed)\n"
            + head
            + f" closed{when} — {how}; {logged}. If they ask why "
            "it ended or stopped, THIS is the reason — say it plainly and offer a fresh card; never "
            "guess at a different cause.")


def _session_exercises(session, ws_id: int) -> list[tuple[str, str]]:
    seen, out = set(), []
    for s in session.query(SetLog).filter(SetLog.session_id == ws_id).order_by(SetLog.id).all():
        if s.exercise not in seen:
            seen.add(s.exercise); out.append((s.exercise, s.exercise_label or s.exercise))
    return out


def _resolve_exercise(session, ws_id: int, upd: SetUpdate) -> str | None:
    rows = session.query(SetLog).filter(SetLog.session_id == ws_id).order_by(SetLog.id).all()
    ex = upd.exercise
    if ex:
        return ex
    done = [r for r in rows if r.done and r.done_at]
    if done:
        return max(done, key=lambda r: r.done_at).exercise
    first_undone = next((r for r in rows if not r.done), None)
    return first_undone.exercise if first_undone else None


def _apply_multi(session, ws, ws_id: int, upd: SetUpdate) -> int:
    """A structured "135 for 3 sets 7 reps" report: fill/create that many sets of the
    exercise at the given weight/reps. Supersedes this exercise's prior TEXT sets in
    the session (an earlier terse mis-parse), keeping card/tapback/coach sets."""
    from card_page import apply_set_update
    from workouts import kinds as _kinds
    ex = _resolve_exercise(session, ws_id, upd)
    if not ex:
        return 0
    if any(_kinds.stored(r) not in (None, "load", "reps")
           for r in session.query(SetLog).filter(SetLog.session_id == ws_id, SetLog.exercise == ex)):
        return 0                     # a hold or added-weight row: the coach reads the text, not this pattern
    label = next((r.exercise_label for r in session.query(SetLog).filter(SetLog.session_id == ws_id, SetLog.exercise == ex)), None) or ex
    for r in session.query(SetLog).filter(SetLog.session_id == ws_id, SetLog.exercise == ex,
                                          SetLog.source == "text", SetLog.done.is_(True)).all():
        session.delete(r)
    session.flush()
    from workouts.warmups import WORK
    # "3 sets of 135" are working sets: they fill the working rows, never a warm-up waiting at the top of the lift.
    undone = session.query(SetLog).filter(SetLog.session_id == ws_id, SetLog.exercise == ex, WORK,
                                          SetLog.done.is_(False)).order_by(SetLog.set_index).all()
    existing = session.query(SetLog).filter(SetLog.session_id == ws_id, SetLog.exercise == ex, WORK).count()
    applied = 0
    for i in range(upd.sets or 1):
        if i < len(undone):
            apply_set_update(session, ws, undone[i], done=True, actual_weight=upd.weight, actual_reps=upd.reps, source="text")
        else:
            new = SetLog(session_id=ws_id, exercise=ex, exercise_label=label, set_index=existing + i,
                         planned_weight=upd.weight, planned_reps=upd.reps)
            session.add(new); session.flush()
            apply_set_update(session, ws, new, done=True, actual_weight=upd.weight, actual_reps=upd.reps, source="text")
        applied += 1
    return applied


def _target_set(session, ws_id: int, upd: SetUpdate) -> SetLog | None:
    from workouts.warmups import WORK
    # "set 2" and "did 185 for 5" are working sets (a warm-up keeps a set_index under 0, so set numbers still match).
    rows = session.query(SetLog).filter(SetLog.session_id == ws_id, WORK).order_by(SetLog.id).all()
    ex = upd.exercise
    if not ex:
        done = [r for r in rows if r.done and r.done_at]
        if done:
            ex = max(done, key=lambda r: r.done_at).exercise
        else:
            first_undone = next((r for r in rows if not r.done), None)
            ex = first_undone.exercise if first_undone else None
    if not ex:
        return None
    mine = [r for r in rows if r.exercise == ex]
    if upd.set_index is not None:
        return next((r for r in mine if r.set_index == upd.set_index), None)
    return next((r for r in mine if not r.done), None) or (mine[-1] if mine else None)


_FINISHED_FOR_COACH = "\x00finished-for-coach"


def apply_text_update(user_id: int, text: str) -> str | None:
    """If the user has an open session and `text` is a set/skip/close, apply it and
    return the ONE reply line (or "" for a close, which sends its own summary).
    None → not a workout input, or a finish the coach answers; the normal turn proceeds."""
    out = _apply_text(user_id, text)
    return None if out == _FINISHED_FOR_COACH else out


def _apply_text(user_id: int, text: str) -> str | None:
    ws_id = active_session_id(user_id)
    if not ws_id:
        return None
    # Texts sent seconds apart arrive as one message, a line each. Code answers alone only when it understands
    # every line. One line it cannot read (production 2026-12-07, user 110: "i ended up doing goblet squat 25lbs
    # 3 sets 12 reps each" / "and now im done!!": the first line was logged, the second was dropped, and the
    # session sat open for four hours) and the whole burst goes to the coach, who sees the open session and has
    # the tools to log what they did and to finish it.
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) > 1:
        session = get_session()
        try:
            known = _session_exercises(session, ws_id)
            links = links_for(user_id, session)
        finally:
            session.close()
        if any(parse_set_text(ln, known, links) is None for ln in lines):
            logger.info("WORKOUT_TEXT_BURST_TO_COACH user=%s session=%s lines=%s", user_id, ws_id, len(lines))
            return None
        reply = None
        for ln in lines:
            r = _apply_text(user_id, ln)
            if r == _FINISHED_FOR_COACH:
                return r         # the burst finished the card: the coach answers the whole burst, sets and finish
            if r is None:
                break
            reply = r
            if r == "":          # closed: the summary is on its way
                break
        return reply
    session = get_session()
    try:
        upd = parse_set_text(text, _session_exercises(session, ws_id), links_for(user_id, session))
        if not upd:
            return None
        ws = session.get(WorkoutSession, ws_id)
        if upd.kind == "close":
            # A card with no set ticked has nothing to finish: "done" is the coach's to read (production 2026-12-30:
            # the coach had asked him to say when he had finished his sister's leftovers; he texted "Done", and code
            # closed an upper card he had never opened, logged nothing and nobody answered).
            ticked = (session.query(SetLog.id).filter(SetLog.session_id == ws_id, SetLog.done.is_(True)).first()
                      is not None)
            session.close()
            if not ticked:
                logger.info("WORKOUT_TEXT_CLOSE_TO_COACH user=%s session=%s reason=nothing_ticked", user_id, ws_id)
                return None
            close_session(ws_id, via="text")
            if getattr(config, "CARD_WORDS_FROM_COACH_ENABLED", False):
                # Code sends no summary when a card finishes (the coach's words do), so the coach takes this turn:
                # it sees the finished card and their "done". Before, a text finish went out to silence.
                return _FINISHED_FOR_COACH
            return ""
        if upd.kind == "skip":
            n = 0
            for r in session.query(SetLog).filter(SetLog.session_id == ws_id, SetLog.exercise == upd.exercise,
                                                  SetLog.done.is_(False)).all():
                session.delete(r); n += 1
            session.commit()
            logger.info("WORKOUT_TEXT_SKIP user=%s session=%s exercise=%s removed=%s", user_id, ws_id, upd.exercise, n)
            return "Skipped it." if n else "Nothing left to skip there."
        if (upd.sets or 1) > 1:
            n = _apply_multi(session, ws, ws_id, upd)
            logger.info("WORKOUT_TEXT_MULTISET user=%s session=%s exercise=%s sets=%s w=%s r=%s",
                        user_id, ws_id, upd.exercise, n, upd.weight, upd.reps)
            reply = f"Logged {n} sets." if n else None
            if reply is None:
                return None
            session.close()
            from workouts.card import refresh_card_async
            refresh_card_async(ws_id)
            return reply
        row = _target_set(session, ws_id, upd)
        if not row:
            return None
        from workouts import kinds as _kinds
        if _kinds.stored(row) not in (None, "load", "reps"):
            # "190x4" is a weight and reps. The set it would land on is a hold or added weight, where those words
            # mean something else, so the coach reads the text (it sees the card and has the tools).
            logger.info("WORKOUT_TEXT_TO_COACH user=%s session=%s set=%s kind=%s", user_id, ws_id, row.id, row.kind)
            return None
        weight = upd.weight if upd.weight is not None else (row.actual_weight or row.planned_weight)
        reps = upd.reps if upd.reps is not None else (row.actual_reps or row.planned_reps)
        pr = apply_set_update(session, ws, row, done=True, actual_weight=weight, actual_reps=reps, source="text")
        logger.info("WORKOUT_TEXT_SET user=%s session=%s set=%s w=%s r=%s pr=%s", user_id, ws_id, row.id, weight, reps, bool(pr))
    finally:
        session.close()
    from workouts.card import refresh_card_async
    refresh_card_async(ws_id)
    return pr or SWAPPED


def apply_tapback(user_id: int, target_message_id: str, emoji: str) -> bool:
    """👍 on a per-exercise message (Phase 5) → all its sets done at plan."""
    if emoji not in ("👍", "like", "❤️", "love", "‼️", "emphasize"):
        return False
    session = get_session()
    try:
        rows = (session.query(SetLog).join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
                .filter(WorkoutSession.user_id == user_id, WorkoutSession.status.in_(("planned", "active")),
                        SetLog.provider_message_ref == target_message_id).all())
        if not rows:
            return False
        ws = session.get(WorkoutSession, rows[0].session_id)
        for r in rows:
            if not r.done:
                apply_set_update(session, ws, r, done=True, source="tapback")
        logger.info("WORKOUT_TAPBACK user=%s session=%s exercise=%s sets=%s", user_id, ws.id, rows[0].exercise, len(rows))
        return True
    finally:
        session.close()


def mirror_to_legacy(session_id: int, *, confirm_today: bool = True) -> int | None:
    """The rest of the system (RECENT WORKOUTS, profile page, split pointer,
    training-day inference) reads the legacy `workouts` table. A closed session
    writes one completed row there and advances the pointer — sessions are the
    truth; the legacy row mirrors them."""
    from split_pointer import advance_split_pointer, SPLIT_CYCLES, _normalize_system
    from models import confirm_workout_today
    session = get_session()
    try:
        ws = session.get(WorkoutSession, session_id)
        if not ws:
            return None
        done = _mirror_rows(session, ws.id)
        if not done:
            return None
        user = session.get(User, ws.user_id)
        w = Workout(user_id=ws.user_id, workout_type=ws.template_key or "logged", completed=True,
                    date=ws.finished_at or ws.date, exercises=_mirror_exercises(done),
                    user_notes=f"card session #{ws.id}")
        session.add(w)
        session.commit()
        wid, uid, key = w.id, ws.user_id, ws.template_key
        split = user.current_split or user.confirmed_training_split
    finally:
        session.close()
    if confirm_today:              # not when a session from an earlier day is being closed after the fact
        confirm_workout_today(uid)
    cycle = SPLIT_CYCLES.get(_normalize_system(split or "")) or []
    advance_split_pointer(uid, named_day=key if key in cycle else None)
    logger.info("WORKOUT_MIRRORED user=%s session=%s workout_id=%s", uid, session_id, wid)
    return wid


def close_session(session_id: int, *, via: str = "card", fill_as_planned: bool = False,
                  quiet: bool = False) -> dict | None:
    """Finish + bubble refresh + summary text + legacy mirror. `fill_as_planned`
    (text 'done' on the tapback/SMS path): undone sets are marked done at plan
    with source='coach' — assumed, not tapped, so they never count as taps.
    `quiet`: finalize and mirror but send no summary / review / first-workout line
    (a tiny session swept aside by a reset — see reset_active_session)."""
    from workouts.summary import finish_session
    from workouts.close import send_session_summary
    from workouts.card import refresh_card
    session = get_session()
    try:
        ws = session.get(WorkoutSession, session_id)
        if not ws:
            return None
        if ws.status == "done":
            return None
        if fill_as_planned:
            for r in session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(False)).all():
                apply_set_update(session, ws, r, done=True, source="coach")
        ws.closed_via = via
        uid = ws.user_id
        session.commit()
    finally:
        session.close()
    s = finish_session(session_id)
    logger.info("WORKOUT_CLOSED user=%s session=%s via=%s volume=%s prs=%s", uid, session_id, via, s["volume_lb"], s["pr_count"])

    def _after():
        refresh_card(session_id)
        if quiet:
            logger.info("WORKOUT_SUMMARY_SKIPPED user=%s session=%s reason=quiet_reset", uid, session_id)
        elif getattr(config, "CARD_WORDS_FROM_COACH_ENABLED", False):
            # Nothing texted when a card is finished (founder, 2026-12-28): no summary, no review, no first-workout
            # line. The review still reads the session, silently, so the next card's numbers move; what they did is
            # in the coach's context (recent_close_brief) for whenever they text.
            from workouts.review import post_session_review
            post_session_review(session_id, send=False)
            logger.info("WORKOUT_SUMMARY_SKIPPED user=%s session=%s reason=coach_words", uid, session_id)
            try:
                from workouts.share_send import after_session
                after_session(session_id)
            except Exception as e:  # noqa: BLE001 — the card is extra; the mirror below must still run
                logger.warning("SHARE_CARD_HOOK_FAILED user=%s session=%s err=%s", uid, session_id, e)
        elif send_session_summary(session_id):
            from workouts.review import post_session_review
            if not post_session_review(session_id):
                from workouts.close import send_first_workout_line
                send_first_workout_line(session_id)
            # Last, so it never sits between the summary and the coach's note: the picture for their story, for
            # the people it is on for (workouts/share_send.py). Returns at once for everyone else.
            try:
                from workouts.share_send import after_session
                after_session(session_id)
            except Exception as e:  # noqa: BLE001 — the card is extra; the mirror below must still run
                logger.warning("SHARE_CARD_HOOK_FAILED user=%s session=%s err=%s", uid, session_id, e)
        mirror_to_legacy(session_id)
    threading.Thread(target=_after, daemon=True).start()
    return s


def last_activity_at(session, ws) -> datetime | None:
    """When the session was last touched: the newest done set, else when it started
    (or was sent). A card tapped 20 minutes ago is in progress whatever the start time."""
    last_set = (session.query(SetLog.done_at).filter(SetLog.session_id == ws.id, SetLog.done.is_(True),
                                                      SetLog.done_at.isnot(None))
                .order_by(SetLog.done_at.desc()).first())
    cands = [t for t in (ws.started_at or ws.date, last_set[0] if last_set else None) if t]
    return max(cands) if cands else None


def session_in_progress(user_id: int, *, session=None, now: datetime | None = None, within_min: int | None = None):
    """The user's active session touched within `within_min` (default
    HEARTBEAT_SESSION_GUARD_MINUTES), as (session_id, minutes_since_last_activity), else None."""
    import config as _cfg
    now = now or _utcnow()
    within = int(_cfg.HEARTBEAT_SESSION_GUARD_MINUTES if within_min is None else within_min)
    own = session is None
    session = session or get_session()
    try:
        ws = (session.query(WorkoutSession)
              .filter(WorkoutSession.user_id == user_id, WorkoutSession.status == "active")
              .order_by(WorkoutSession.id.desc()).first())
        if not ws:
            return None
        last = last_activity_at(session, ws)
        if not last:
            return None
        mins = int((now - last).total_seconds() // 60)
        return (ws.id, mins) if mins <= within else None
    finally:
        if own:
            session.close()


def _has_done_set(session, session_id: int) -> bool:
    return session.query(SetLog.id).filter(SetLog.session_id == session_id, SetLog.done.is_(True)).first() is not None


def abandon_stale(now: datetime | None = None) -> int:
    """Scheduler: a session still open ABANDON_AFTER_H after it was LAST TOUCHED (a
    done set, else when it started / was sent) → abandoned. No message, ever. Live
    2026-10-19 00:01 PT (user 40): a card built at 18:38 for a session he got to at
    23:55 would have been swept mid-workout at 00:38 on the old start-time clock."""
    now = now or _utcnow()
    cutoff = now - timedelta(hours=ABANDON_AFTER_H)
    session = get_session()
    happened = []
    try:
        n = 0
        import config as _cfg
        keep_untouched = bool(getattr(_cfg, "UNOPENED_CARD_KEEPS_ENABLED", False))
        for ws in session.query(WorkoutSession).filter(WorkoutSession.status.in_(("planned", "active"))).all():
            anchor = last_activity_at(session, ws)
            if keep_untouched and anchor and not _has_done_set(session, ws.id):
                # Nothing logged on it yet: it waits for them (live 2026-12-15, user 120: "just open it whenever you
                # get a lift in", and the card would have closed six hours later). A new card replaces it anyway
                # (start_workout_session reuses an empty open session); a week on, it goes.
                if anchor < now - timedelta(days=UNTOUCHED_KEEP_DAYS):
                    ws.status = "abandoned"; ws.closed_via = "stale"; ws.finished_at = now; n += 1
                    logger.info("WORKOUT_ABANDONED user=%s session=%s started=%s untouched=1", ws.user_id, ws.id, anchor)
                continue
            if anchor and anchor < cutoff:
                if (getattr(_cfg, "STALE_SESSION_WITH_SETS_COUNTS_ENABLED", True)
                        and _has_logged_set(session, ws.id)):
                    happened.append((ws.id, ws.user_id, anchor))      # closed below, as the workout it was
                    continue
                ws.status = "abandoned"; ws.closed_via = "stale"; ws.finished_at = now; n += 1
                logger.info("WORKOUT_ABANDONED user=%s session=%s started=%s", ws.user_id, ws.id, anchor)
        session.commit()
    finally:
        session.close()
    for sid, uid, anchor in happened:
        try:
            _close_as_happened(sid, uid, anchor, now)
            n += 1
        except Exception as e:  # noqa: BLE001 — one session must not stop the sweep
            logger.warning("WORKOUT_STALE_CLOSE_FAILED user=%s session=%s err=%s", uid, sid, e)
    return n


def _has_logged_set(session, session_id: int) -> bool:
    """A done set with a weight and reps on it: what the workouts table can hold (mirror_to_legacy)."""
    return (session.query(SetLog.id).filter(SetLog.session_id == session_id, SetLog.done.is_(True),
                                            SetLog.actual_weight.isnot(None), SetLog.actual_reps.isnot(None))
            .first() is not None)


def _close_as_happened(session_id: int, user_id: int, last_set_at: datetime, now: datetime) -> None:
    """A session left open with sets on it: done, as of its last set. No text, no card refresh, no review (the sweep
    never messages anyone). The workouts row and the split pointer follow, as for any closed session; "trained
    today" is marked only when the last set was on their current day."""
    from workouts.summary import finish_session
    from models import User
    session = get_session()
    try:
        ws = session.get(WorkoutSession, session_id)
        if not ws or ws.status not in ("planned", "active"):
            return
        ws.closed_via = "stale"
        tz_name = getattr(session.get(User, user_id), "user_timezone", None) or "America/Los_Angeles"
        session.commit()
    finally:
        session.close()
    s = finish_session(session_id, now=last_set_at)
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(tz_name)
    same_day = (last_set_at.replace(tzinfo=timezone.utc).astimezone(tz).date()
                == now.replace(tzinfo=timezone.utc).astimezone(tz).date())
    wid = mirror_to_legacy(session_id, confirm_today=same_day)
    logger.info("WORKOUT_CLOSED_STALE user=%s session=%s workout_id=%s volume=%s sets_at=%s", user_id, session_id, wid,
                s.get("volume_lb"), last_set_at)


# --- reconstruct a routine from logged history (READ-ONLY) --------------------
# Coach affordance for the false-negative-affordance family (live incident user 31:
# 8 completed push sessions on record, no saved `push` custom_template, and the coach
# repeatedly told him it "didn't have the exercises off the old card" — a lie, the
# sets are right here in SetLog). These helpers rebuild what a user ACTUALLY did on a
# given day from their logged sets so the coach can reflect it back and offer to save
# it (save_routine). They only SELECT — they never write, never mutate a session.

# db/bb/ohp are how sets get logged tersely; expanded so "incline db press" and
# "incline dumbbell bench press" collapse to one lift.
_RECON_ABBREV = {"db": "dumbbell", "bb": "barbell", "ohp": "overhead press",
                 "sldl": "stiff leg deadlift", "rdl": "romanian deadlift"}
# Known garble seen in real logs ("single_are_tricep_pushdown" = "single arm …").
_RECON_GARBLE = {"are": "arm", "aer": "arm", "arn": "arm"}
# Pure noise words — dropped from a lift's signature. Kept deliberately SMALL: real
# movement words ("bench", "machine", "seated") distinguish lifts, so they stay.
_RECON_FILLER = {"the", "a", "an", "of", "x"}


def _recon_tokens(name: str) -> list[str]:
    import re
    out: list[str] = []
    for t in re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).split():
        t = _RECON_GARBLE.get(t, t)
        out.extend(_RECON_ABBREV.get(t, t).split())  # abbrev may expand to 2 words
    return out


def _recon_sig(name: str) -> frozenset:
    return frozenset(t for t in _recon_tokens(name) if t not in _RECON_FILLER)


def _recon_head(name: str) -> str:
    """The positional lead token ('incline', 'overhead', 'single', 'bench') — used so a
    subset merge only fires between variants of the SAME movement family."""
    toks = [t for t in _recon_tokens(name) if t not in _RECON_FILLER]
    return toks[0] if toks else ""


def _recon_same_lift(sig_a: frozenset, head_a: str, sig_b: frozenset, head_b: str) -> bool:
    """Two logged names are the same lift when their signatures are equal, or one is a
    subset of the other differing by exactly ONE token, they share a lead token, and the
    smaller has >=2 tokens. That collapses 'incline dumbbell bench press' / 'incline db
    press' without swallowing 'bench press' into an incline slot."""
    if sig_a == sig_b:
        return True
    small, big = (sig_a, sig_b) if len(sig_a) <= len(sig_b) else (sig_b, sig_a)
    return (small < big and len(big) - len(small) == 1 and len(small) >= 2
            and head_a == head_b)


def _recon_garble_score(name: str) -> int:
    import re
    return sum(1 for t in re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).split()
               if t in _RECON_GARBLE)


def _recon_clean_label(label: str, slug: str) -> str:
    """Display form: fix whole-word garble, unify separators, lowercase — never leave
    'single_are_tricep_pushdown' in front of the user."""
    import re
    base = re.sub(r"[_]+", " ", (label or slug or "").strip().lower())
    words = [_RECON_GARBLE.get(w, w) for w in base.split()]
    return re.sub(r"\s+", " ", " ".join(words)).strip() or "exercise"


def completed_template_keys(user_id: int) -> list[str]:
    """Distinct template_keys the user has a DONE session for, newest activity first.
    Cheap DISTINCT — feeds the PRIOR SESSIONS context note. Read-only, fail-open."""
    session = get_session()
    try:
        rows = (session.query(WorkoutSession.template_key)
                .filter(WorkoutSession.user_id == user_id,
                        WorkoutSession.status == "done",
                        WorkoutSession.template_key.isnot(None))
                .order_by(WorkoutSession.id.desc()).all())
        seen: list[str] = []
        for (k,) in rows:
            if k and k not in seen:
                seen.append(k)
        return seen
    except Exception as e:  # noqa: BLE001 — a context note must never break the turn
        logger.warning("COMPLETED_TEMPLATE_KEYS_FAILED user=%s err=%s", user_id, e)
        return []
    finally:
        session.close()


def reconstruct_from_history(user_id: int, template_key: str | None = None) -> dict:
    """Rebuild what the user actually did on their most recent DONE session for
    `template_key` (or, if none matches / none given, their most recent done session
    of any key). READ-ONLY: only SELECTs run.

    Returns one of:
      {"status": "none", "requested_key": <norm key or None>}
      {"status": "ok"|"fallback", "template_key", "requested_key", "date_label",
       "exercises": [{"label": str, "sets": int}, ...]}
    'fallback' means the requested day had no session so a different day was used.
    """
    from sqlalchemy import func
    from workouts.templates import normalize_template_key, day_key_from_phrase

    raw = (template_key or "").strip()
    key = None
    if raw:
        key = normalize_template_key(raw) or day_key_from_phrase(raw)

    session = get_session()
    try:
        base = (session.query(WorkoutSession)
                .filter(WorkoutSession.user_id == user_id,
                        WorkoutSession.status == "done"))
        # Newest by when it was finished, falling back to the session date.
        recency = func.coalesce(WorkoutSession.finished_at, WorkoutSession.date).desc()

        ws = None
        used_fallback = False
        if key:
            ws = (base.filter(WorkoutSession.template_key == key)
                  .order_by(recency, WorkoutSession.id.desc()).first())
        if ws is None:
            ws = base.order_by(recency, WorkoutSession.id.desc()).first()
            used_fallback = ws is not None and bool(key)
        if ws is None:
            return {"status": "none", "requested_key": key}

        sets = (session.query(SetLog)
                .filter(SetLog.session_id == ws.id)
                .order_by(SetLog.set_index, SetLog.id).all())

        # Distinct exercises in first-appearance order, collapsing noisy variants:
        # two names merge when either signature is a subset of the other (after
        # abbrev-expansion + garble-fix + filler-drop). Representative label = the
        # cleanest (fewest garble tokens, then shortest).
        groups: list[dict] = []
        for s in sets:
            src = s.exercise_label or s.exercise
            sig = _recon_sig(src)
            if not sig:
                continue
            head = _recon_head(src)
            match = None
            for g in groups:
                if _recon_same_lift(sig, head, g["sig"], g["head"]):
                    match = g
                    break
            label = _recon_clean_label(s.exercise_label, s.exercise)
            score = (_recon_garble_score(s.exercise_label or s.exercise), len(label))
            if match is None:
                groups.append({"sig": sig, "head": head, "sets": 1, "label": label, "score": score})
            else:
                match["sig"] = match["sig"] | sig  # widen so later variants still catch
                match["sets"] += 1
                if score < match["score"]:
                    match["label"] = label
                    match["score"] = score

        when = ws.finished_at or ws.date
        date_label = when.strftime("%a %m-%d") if when else None
        return {
            "status": "fallback" if used_fallback else "ok",
            "template_key": ws.template_key,
            "requested_key": key,
            "date_label": date_label,
            "exercises": [{"label": g["label"], "sets": g["sets"]} for g in groups],
        }
    finally:
        session.close()
