"""build_session — the 'i remember' half. For each exercise in the template the
planned weight/reps come from the user's most recent completed sets for that
exercise (best completed set as the baseline; hit every planned rep last time →
bump weight by the plate step). No history → template defaults. Legacy
`Workout.exercises` rows (pre-card logs like "bench 135x3x8") count as history
too, so the first card isn't blind to what they told the coach last week."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from models import get_session, SetLog, WorkoutSession, Workout, active

logger = logging.getLogger("cued.workouts")
from workouts.templates import TEMPLATES, normalize_template_key, slug_for_name, plate_step_for_slug, templates_for, day_template


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _last_session_sets(session, user_id: int, exercise: str, label: str | None = None) -> list[SetLog]:
    """All SetLogs for this exercise from the user's most recent session that has
    at least one DONE set of it (the plan reads a whole session, not a lone set). Working sets only: a warm-up is
    not a lift of its weight, and one left unticked does not stop "hit every set, add weight" (workouts/warmups.py).

    `label`: the name on their card. For their own exercise (an id that is not a library lift's), sets logged under
    the same name (workouts/exercise_names.key: case, punctuation and plurals aside) are its history too, whatever
    id they were filed under: before 2026-12-30 a hint word filed "goblet squat" under the squat, and those rows keep
    that id (no data was moved), so its weight still carries over to the next card that says "goblet squats"."""
    from workouts.warmups import WORK
    same = _same_exercise(session, user_id, exercise, label)
    last = (session.query(WorkoutSession)
            .join(SetLog, SetLog.session_id == WorkoutSession.id)
            .filter(WorkoutSession.user_id == user_id, same, SetLog.done.is_(True), WORK,
                    WorkoutSession.status != "deleted")          # a session they had deleted is not history
            .order_by(WorkoutSession.date.desc(), WorkoutSession.id.desc()).first())
    if not last:
        return []
    return (session.query(SetLog).filter(SetLog.session_id == last.id, same, WORK)
            .order_by(SetLog.set_index).all())


def _same_exercise(session, user_id: int, exercise: str, label: str | None):
    """Rows of this exercise: its id, and for their own exercise also the rows of theirs whose name is the same name
    (see _last_session_sets). A library lift reads its own id only."""
    import re
    from sqlalchemy import and_, or_
    from workouts.exercise_names import is_catalog, key

    def bare(name):                    # a hold written the old way carries "(sec)" in its name
        return key(re.sub(r"\s*\(sec\)\s*$", "", str(name or ""), flags=re.I))
    want = bare(label)
    if not want or is_catalog(exercise):
        return SetLog.exercise == exercise
    pairs = (session.query(SetLog.exercise, SetLog.exercise_label)
             .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
             .filter(WorkoutSession.user_id == user_id, SetLog.exercise != exercise).distinct().all())
    same = [(e, lb) for e, lb in pairs if lb and bare(lb) == want]
    if not same:
        return SetLog.exercise == exercise
    return or_(SetLog.exercise == exercise, *[and_(SetLog.exercise == e, SetLog.exercise_label == lb) for e, lb in same])


def _legacy_baseline(session, user_id: int, exercise: str):
    """(weight, reps, sets_hit_all) from the newest legacy Workout row naming this
    exercise with a weight, or None."""
    rows = (active(session, Workout, user_id=user_id).filter(Workout.exercises.isnot(None))
            .order_by(Workout.date.desc(), Workout.id.desc()).limit(20).all())
    from workouts.exercise_names import links_for
    links = links_for(user_id, session) if rows else {}
    for w in rows:
        for e in (w.exercises or []):
            if not isinstance(e, dict):
                continue
            # the id the coach's fix wrote on the entry first (workouts/exercise_links.py), else the name read now
            if (e.get("slug") or slug_for_name(e.get("name"), links)) == exercise and e.get("weight") and e.get("reps"):
                return float(e["weight"]), int(e["reps"]), True
    return None


def _next_bodyweight_targets(session, user_id: int, tmpl) -> tuple[float, int, str]:
    """Bodyweight progression: reps, not plates. Hit every planned rep last time →
    +rep_step on the last plan; otherwise repeat it. A weight the user typed in
    (a vest, a backpack) is kept, never invented."""
    sets = _last_session_sets(session, user_id, tmpl.slug, tmpl.label)
    done = [s for s in sets if s.done and s.actual_reps]
    if not done:
        return 0.0, tmpl.reps, "template"
    base = max(int(s.planned_reps or tmpl.reps) for s in sets)
    hit_all = all(int(s.actual_reps or 0) >= int(s.planned_reps or tmpl.reps) for s in done) \
        and len(done) >= len(sets)
    weight = max(float(s.actual_weight or 0) for s in done)
    return weight, base + (tmpl.rep_step if hit_all else 0), "history"


def _as_they_do_it(session, user_id: int, tmpl):
    """A bodyweight move they add weight to is an added-weight row. A reps row (a pull-up, a dip) whose last session
    had weight on a done set is planned as `added` and repeats that set; done with their body alone, it stays reps
    and moves up in reps as it always did. Rows without a kind, and rows the coach gave numbers for, are untouched."""
    if tmpl.kind != "reps" or tmpl.given:
        return tmpl
    from dataclasses import replace
    if any(s.done and (s.actual_weight or 0) > 0 and s.actual_reps for s in _last_session_sets(session, user_id, tmpl.slug, tmpl.label)):
        return replace(tmpl, kind="added", rep_step=0)
    return tmpl


def next_plan(session, user_id: int, tmpl, user=None) -> dict:
    """What one exercise's sets are planned at: {"kind", "detail", "weight", "reps", "seconds", "distance_m",
    "source"}. A row without a kind, a loaded lift and a reps row are planned as they always were (next_targets).

    An added-weight row, a hold and an interval REPEAT what was done last time: the best set of their last session
    of it, at the detail it was done with. They move only when the coach passes new numbers (`tmpl.given`, a list on
    start_workout_session or an edit of the open card), which are then the plan as passed. Finger and tendon work is
    not stepped up by a rule; the coach knows their climbing days and how the last session felt."""
    from workouts import kinds
    kind = tmpl.kind
    if kind in (None, "load", "reps"):
        weight, reps, src = next_targets(session, user_id, tmpl, user=user)
        return {"kind": kind, "detail": tmpl.detail or None, "weight": weight, "reps": reps, "seconds": None,
                "distance_m": None, "source": src}
    timed = kinds.timed(kind)
    plan = {"kind": kind, "detail": tmpl.detail or None, "weight": float(tmpl.default_weight or 0),
            "reps": None if timed else tmpl.reps, "seconds": (tmpl.seconds or None) if timed else None,
            "distance_m": (tmpl.distance_m or None) if kind == "dist" else None,
            "source": "coach" if tmpl.given else "template"}
    if tmpl.given:
        return plan
    last = [s for s in _last_session_sets(session, user_id, tmpl.slug, tmpl.label) if kinds.stored(s) == kind and kinds.did(s)]
    if kind == "added" and not last:
        # The same move logged before it was an added-weight row (weight typed onto a bodyweight row): still last time.
        last = [s for s in _last_session_sets(session, user_id, tmpl.slug, tmpl.label)
                if kinds.stored(s) in (None, "reps") and s.done and s.actual_reps]
    if kind == "dist" and tmpl.distance_m:       # a different distance is a different interval
        last = [s for s in last if abs(float(s.actual_distance_m or s.planned_distance_m or 0) - tmpl.distance_m) < 0.5]
    if not last:
        return plan
    best = max(last, key=lambda s: kinds.rank(kind, kinds.values(s)))
    v = kinds.values(best)
    plan.update(weight=float(v["weight"] or 0), reps=None if timed else int(v["reps"] or tmpl.reps),
                seconds=int(v["seconds"]) if timed else None, distance_m=v["distance_m"] if kind == "dist" else None,
                detail=tmpl.detail or v["detail"] or None, source="history")
    return plan


def next_targets(session, user_id: int, tmpl, user=None) -> tuple[float, int, str]:
    """(planned_weight, planned_reps, source) for one exercise. With no direct
    history the load is CALIBRATED to the person (workouts/calibrate.py): a stated
    anchor for the lift, a related lift they've done, else strength standards from
    their sex / bodyweight / level. The bare template default is the last resort
    (no profile at all). Pass `user` to enable calibration."""
    if tmpl.default_weight == 0 and tmpl.rep_step:
        return _next_bodyweight_targets(session, user_id, tmpl)
    # A target the post-session review set ("start leg press at 155 next time") beats the
    # +1-step rule — once (consumed when the session is built; workouts/review.py).
    if user is not None:
        from workouts.review import pending_decision
        d = pending_decision(user, tmpl.slug)
        if d and d.get("weight") is not None:
            return float(d["weight"]), int(d.get("reps") or tmpl.reps), "review"
    sets = _last_session_sets(session, user_id, tmpl.slug, tmpl.label)
    done = [s for s in sets if s.done and s.actual_weight and s.actual_reps]
    if done:
        best = max(done, key=lambda s: (float(s.actual_weight), int(s.actual_reps)))
        hit_all = all((s.actual_reps or 0) >= (s.planned_reps or tmpl.reps) for s in sets if s.done) \
            and len(done) >= len(sets)
        weight = float(best.actual_weight) + (tmpl.plate_step if hit_all else 0.0)
        return weight, tmpl.reps, "history"
    legacy = _legacy_baseline(session, user_id, tmpl.slug)
    if legacy:
        w, r, _ = legacy
        return (w + tmpl.plate_step) if r >= tmpl.reps else w, tmpl.reps, "legacy"
    if user is not None and tmpl.default_weight:
        from workouts.calibrate import calibrated_load
        w, src = calibrated_load(session, user, tmpl.slug, tmpl.reps, tmpl.default_weight, tmpl.plate_step)
        return w, tmpl.reps, src
    return tmpl.default_weight, tmpl.reps, "template"


def build_session(user, template_key: str, *, now=None, exercises=None, title: str | None = None,
                  place: str | None = None) -> WorkoutSession:
    """`exercises` (list[ExerciseTemplate]) = a ONE-OFF plan for this session — used
    instead of the day's template and never saved as the user's routine (a night at a
    friend's apartment gym, a deload, a time-boxed session). An EMPTY list is a blank card: they add the lifts
    themselves. None = the day's own template. `title` = the name the coach gave this card, already cleaned
    (workouts.templates.clean_title); None = it is called by its day."""
    key = normalize_template_key(template_key)
    if not key:
        raise ValueError(f"unknown template {template_key!r}")
    now = now or _utcnow()
    session = get_session()
    try:
        ws = WorkoutSession(user_id=user.id, date=now, template_key=key, status="planned", title=title or None,
                            place=place or None)
        session.add(ws)
        session.flush()
        sources: dict[str, str] = {}
        from workouts.templates import for_person
        if exercises is None:
            # A card for a place on their list takes that place's equipment (training_places.py).
            import training_places
            day_user = training_places.for_card(user, place) if place else user
            exercises = day_template(day_user, key)
        for tmpl in exercises:
            tmpl = for_person(tmpl, user)        # a hold or an added-weight row, for those row kinds are on for
            tmpl = _as_they_do_it(session, user.id, tmpl)
            p = next_plan(session, user.id, tmpl, user=user)
            sources[tmpl.slug] = p["source"]
            if tmpl.warmup:
                # The warm-ups the coach planned, ramped from the weight planned today, ahead of the working sets.
                from workouts import warmups
                if warmups.enabled(user):
                    for w in warmups.rows_for(ws.id, tmpl.slug, tmpl.label, p["weight"], p["reps"], tmpl.warmup,
                                              kind=p["kind"]):
                        w.rest_seconds = tmpl.rest or None
                        session.add(w)
            for i in range(tmpl.sets):
                session.add(SetLog(session_id=ws.id, exercise=tmpl.slug, exercise_label=tmpl.label,
                                   set_index=i, planned_weight=p["weight"], planned_reps=p["reps"], done=False,
                                   kind=p["kind"], detail=p["detail"], planned_seconds=p["seconds"],
                                   planned_distance_m=p["distance_m"], rest_seconds=tmpl.rest or None))
        logger.info("PLAN_BUILT user=%s session=%s key=%s sources=%s", user.id, ws.id, key,
                    ",".join(f"{k}:{v}" for k, v in sources.items()))
        session.commit()
        session.refresh(ws)
        _ = ws.sets  # load before detaching
        session.expunge(ws)
    finally:
        session.close()
    used = [k for k, v in sources.items() if v == "review"]
    if used:
        from workouts.review import consume_decisions
        consume_decisions(user.id, used)
    return ws
