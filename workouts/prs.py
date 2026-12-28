"""PR detection — a higher Epley e1RM than any prior COMPLETED set for the
exercise, or more reps at the same-or-higher weight. Returns the previous best
so the message can say "last time was 185 × 3"."""

from __future__ import annotations

from dataclasses import dataclass


def epley_1rm(weight: float, reps: int) -> float:
    if reps <= 0 or weight <= 0:
        return 0.0
    return weight * (1 + reps / 30.0)


@dataclass(frozen=True)
class PR:
    exercise: str
    weight: float
    reps: int
    prev_weight: float | None
    prev_reps: int | None
    kind: str  # "e1rm" | "reps_at_weight" | "first"

    @property
    def message(self) -> str:
        """The site's exact line: `190 × 4 is a PR 🎉 last time was 185 × 3.`"""
        return self.said()

    def said(self, unit: str = "lb") -> str:
        """The same line with the weights in the reader's unit (workouts/units.py): pounds unless told."""
        me = f"{_fmt(self.weight, unit)} × {self.reps} is a PR 🎉"
        if self.prev_weight is None:
            return f"{me} first time logged."
        return f"{me} last time was {_fmt(self.prev_weight, unit)} × {self.prev_reps}."


def _fmt(w: float, unit: str = "lb") -> str:
    if unit != "lb":
        from workouts import units
        w = units.show(w, unit)
    return f"{w:g}"


def prior_completed_sets(session, user_id: int, exercise: str, *, exclude_session_id=None) -> list[tuple[float, int]]:
    """(weight, reps) of every DONE set for this exercise in the user's PREVIOUS
    sessions. "Prior" means last time, not earlier today: the site's example
    (185×5 · 185×5 · 190×4 — "190 × 4 is a PR, last time was 185 × 3") only
    holds if today's other sets don't count, and a set must never be judged
    against sets logged after it."""
    from models import SetLog, WorkoutSession
    q = (session.query(SetLog.actual_weight, SetLog.actual_reps)
         .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
         .filter(WorkoutSession.user_id == user_id, SetLog.exercise == exercise, SetLog.done.is_(True), SetLog.warmup.isnot(True),
                 SetLog.actual_weight.isnot(None), SetLog.actual_reps.isnot(None),
                 # a loaded lift is judged against loaded sets: weight added to a pull-up is not a lift of that weight
                 SetLog.kind.is_(None) | (SetLog.kind == "load")))
    if exclude_session_id is not None:
        q = q.filter(SetLog.session_id != exclude_session_id)
    return [(float(w), int(r)) for w, r in q.all() if w and r]


@dataclass(frozen=True)
class KindPR:
    """A PR on a row that is not a loaded lift (workouts/kinds.py): added weight, a hold, an interval."""
    exercise: str
    message: str
    text: str          # the set itself, as the card writes it ("12 s")
    prev_text: str = ""        # what it beat, written the same way ("10 s")
    at: int | None = None      # which of the session's done sets of this exercise it was (0 is the first)
    prev_weight = None         # a loaded lift's PR carries these two; nothing here is a weight × reps to compare
    prev_reps = None


def prior_kind_sets(session, user_id: int, exercise: str, kind: str, *, exclude_session_id=None) -> list[dict]:
    """The numbers of every done set of this exercise and kind in the user's previous sessions."""
    from models import SetLog, WorkoutSession
    from workouts import kinds
    q = (session.query(SetLog).join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
         .filter(WorkoutSession.user_id == user_id, SetLog.exercise == exercise, SetLog.done.is_(True), SetLog.warmup.isnot(True),
                 WorkoutSession.status != "deleted", SetLog.kind == kind))
    if exclude_session_id is not None:
        q = q.filter(SetLog.session_id != exclude_session_id)
    return [kinds.values(r) for r in q.all() if kinds.did(r)]


def check_kind_pr(session, user_id: int, exercise: str, rows: list, *, exclude_session_id=None,
                  unit: str = "lb") -> KindPR | None:
    """The best PR among one exercise's done sets of a session (in the order they were done), or None. A longer
    hang is a PR as much as a heavier bench: '12 s is a PR 🎉 last time was 9 s.' `unit`: what its words are
    written in (workouts/units.py); the judging is on what is stored."""
    from workouts import kinds
    kind = kinds.of(rows)
    if kind not in ("added", "hold", "dist"):
        return None
    prior = prior_kind_sets(session, user_id, exercise, kind, exclude_session_id=exclude_session_id)
    if not prior:
        return None
    best, earlier = None, []
    for r in rows:
        if not kinds.did(r):
            continue
        v = kinds.values(r)
        prev = kinds.beaten(kind, v, prior, earlier)
        if prev and (best is None or kinds.rank(kind, v) > kinds.rank(kind, best[0])):
            best = (v, prev, len(earlier))
        earlier.append(v)
    if not best:
        return None
    v, prev, at = best
    said = lambda x: kinds.text(kind, x["weight"], x["reps"], x["seconds"], x["distance_m"], spaced=True,  # noqa: E731
                                unit=unit)
    return KindPR(exercise, kinds.pr_message(kind, v, prev, unit), said(v), prev_text=said(prev), at=at)


def check_pr(session, user_id: int, exercise: str, weight: float, reps: int, *, exclude_session_id=None) -> PR | None:
    """Judge one set against previous sessions. Pass the CURRENT session's id so
    today's other sets are excluded."""
    if not weight or not reps:
        return None
    prior = prior_completed_sets(session, user_id, exercise, exclude_session_id=exclude_session_id)
    if not prior:
        return None  # a first-ever set is a baseline, not a PR to celebrate
    best_e1rm = max(prior, key=lambda p: epley_1rm(*p))
    if epley_1rm(weight, reps) > epley_1rm(*best_e1rm) + 1e-9:
        return PR(exercise, weight, reps, best_e1rm[0], best_e1rm[1], "e1rm")
    # More reps at the SAME weight (a heavier weight with more reps is already an
    # e1RM PR; a lighter weight with more reps is not a PR — 175×4 vs 185×3).
    same = [p for p in prior if p[0] == weight]
    if same:
        best_reps = max(same, key=lambda p: p[1])
        if reps > best_reps[1]:
            return PR(exercise, weight, reps, best_reps[0], best_reps[1], "reps_at_weight")
    return None
