"""
A person's best at an exercise, computed from their logged sets (set_logs). Never supplied by the model.

Read by the card's "best" line (card_layout.py: up to three exercises the coach picked for them) and by the session
facts the review is given. For an exercise: the best ever and the best of their last session of it, each written the
way its row reads (workouts/kinds.py): '+45 × 5', '10 s', '185 × 5'.

"Best" is the set a person would name: the heaviest and then the most reps for a lift or an added-weight move, the
most reps for a reps row, the heaviest and then the longest for a hold, the fastest for an interval. A hold is
compared at the detail it was last done with (a 10 s hang on a 20 mm edge is not held against 40 s on a bar), an
interval at the distance last run.
"""
from __future__ import annotations

from models import SetLog, WorkoutSession
from workouts import kinds


def _done_rows(session, user_id: int, slug: str, exclude_session_id=None) -> list:
    """Every done set of the exercise, oldest session first, each with its session's id."""
    q = (session.query(SetLog, WorkoutSession.id, WorkoutSession.date, WorkoutSession.finished_at)
         .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
         .filter(WorkoutSession.user_id == user_id, SetLog.exercise == slug, SetLog.done.is_(True), SetLog.warmup.isnot(True),
                 WorkoutSession.status != "deleted"))
    if exclude_session_id is not None:
        q = q.filter(WorkoutSession.id != exclude_session_id)
    rows = [(r, sid, (fin or date)) for r, sid, date, fin in q.order_by(WorkoutSession.date, WorkoutSession.id, SetLog.id).all()
            if kinds.did(r)]
    return rows


def _text(kind, v: dict, unit: str = "lb") -> str:
    return kinds.text(kind, v["weight"], v["reps"], v["seconds"], v["distance_m"], spaced=True, unit=unit)


def sessions(session, user_id: int, slug: str, *, exclude_session_id=None, limit: int = 3) -> list[dict]:
    """Their last `limit` sessions of the exercise, newest first: [{"date", "kind", "detail", "best", "sets"}], the
    sets and the best as text."""
    by: dict = {}
    for r, sid, when in _done_rows(session, user_id, slug, exclude_session_id):
        by.setdefault(sid, {"when": when, "rows": []})["rows"].append(r)
    out = []
    for sid in sorted(by, key=lambda k: (by[k]["when"], k), reverse=True)[:limit]:
        rows = by[sid]["rows"]
        kind = kinds.stored(rows[0])
        vals = [kinds.values(r) for r in rows]
        out.append({"date": by[sid]["when"].strftime("%b %-d"), "kind": kind, "detail": kinds.detail_of(rows),
                    "best": _text(kind, max(vals, key=lambda v: kinds.rank(kind, v))),
                    "sets": [_text(kind, v) for v in vals]})
    return out


def for_exercise(session, user_id: int, slug: str, *, exclude_session_id=None, unit: str = "lb") -> dict | None:
    """{"slug", "label", "kind", "detail", "best", "last"} or None when they have never logged a set of it. `best`
    is their best ever among sets that can be held against their last session of it, `last` that session's best.
    `unit`: what the two are written in (workouts/units.py), pounds unless the reader's card is in kilograms."""
    rows = _done_rows(session, user_id, slug, exclude_session_id)
    if not rows:
        return None
    last_sid = rows[-1][1]
    last_rows = [r for r, sid, _ in rows if sid == last_sid]
    kind = kinds.stored(last_rows[0])
    ref = kinds.values(max(last_rows, key=lambda r: kinds.rank(kind, kinds.values(r))))
    same = [kinds.values(r) for r, _, _ in rows if kinds.stored(r) == kind]
    same = [v for v in same if kinds.comparable(kind, ref, v)]
    best = max(same, key=lambda v: kinds.rank(kind, v))
    return {"slug": slug, "label": last_rows[0].exercise_label or slug.replace("_", " "), "kind": kind,
            "detail": ref["detail"], "best": _text(kind, best, unit), "last": _text(kind, ref, unit)}
