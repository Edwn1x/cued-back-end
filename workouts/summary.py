"""finish_session — total volume (Σ actual_weight × actual_reps over done sets), PR
list, duration, per-exercise lines `name — 185×5 · 185×5 · 190×4 · 185×5`, and the
honest tap/text counts for the closer."""

from __future__ import annotations

from datetime import datetime, timezone

from models import get_session, SetLog, WorkoutSession
from workouts.prs import check_pr
from workouts.templates import session_name, title_of
from plain_voice import cap_first


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fmt(w) -> str:
    return f"{float(w):g}"


def session_prs(session, ws: WorkoutSession, sets: list[SetLog], unit: str = "lb") -> list:
    """At most one PR per exercise: this session's HEAVIEST done set (then most
    reps) — the set a lifter calls the PR — judged against PREVIOUS sessions only.
    (Weight-first, not e1RM-first: on the site's card 185×5 edges 190×4 on Epley,
    but the story is "190 × 4 is a PR".)"""
    from workouts import kinds
    from workouts.prs import check_kind_pr
    best: dict = {}
    other: dict = {}                     # rows that are not loaded lifts: their PR is their own kind's
    for s in sets:
        if kinds.stored(s) not in (None, "load"):
            other.setdefault(s.exercise, []).append(s)
            continue
        if s.done and s.actual_weight and s.actual_reps:
            cur = best.get(s.exercise)
            if cur is None or (float(s.actual_weight), int(s.actual_reps)) > (float(cur.actual_weight), int(cur.actual_reps)):
                best[s.exercise] = s
    prs = []
    for ex, s in best.items():
        pr = check_pr(session, ws.user_id, ex, float(s.actual_weight), int(s.actual_reps), exclude_session_id=ws.id)
        if pr:
            prs.append(pr)
    for ex, rows in other.items():
        pr = check_kind_pr(session, ws.user_id, ex, rows, exclude_session_id=ws.id, unit=unit)
        if pr:
            prs.append(pr)
    return prs


def summarize(session, ws: WorkoutSession, *, unit: str = "lb") -> dict:
    """`unit`: what the reader's card is in (workouts/units.py). Pounds, the default, gives the summary there always
    was, key for key: what the coach's facts and everything stored are built from. "kg" is for what the person is
    sent after a session (the summary text and picture, the story card): the weights in its lines, sets, PR words
    and `pr_details` are kilograms, and it carries `unit` and `volume`, the total in kilograms. `volume_lb` is
    pounds either way."""
    from workouts import units
    sets = (session.query(SetLog).filter(SetLog.session_id == ws.id)
            .order_by(SetLog.id).all())
    # A done set is a done set: bodyweight rows carry weight 0 and must still count
    # (live 2026-09: the `and s.actual_weight` gate made a bodyweight session read as
    # 0 sets done). Volume only sums loaded sets.
    # Each row is read by its kind (workouts/kinds.py): a done hold is a done set, and only a loaded lift adds to
    # the pounds. Nothing multiplies seconds by weight, and weight added to a pull-up is not a lift of that weight.
    from workouts import kinds
    from workouts.warmups import work
    started = [s for s in sets if kinds.did(s)]   # warm-ups included: the workout began with the first of them
    sets = work(sets)        # and nothing else here counts one: not the total, not a set, not a line, not a PR
    done = [s for s in sets if kinds.did(s)]
    volume = int(round(sum(kinds.lb(s) for s in done)))
    lines, seen, exercises = [], [], []
    for s in sets:
        if s.exercise not in seen:
            seen.append(s.exercise)
    prs = session_prs(session, ws, done, unit)
    pr_slugs = {getattr(p, "exercise", None) for p in prs}
    for ex in seen:
        ex_done = [s for s in done if s.exercise == ex]
        if not ex_done:
            continue
        label = next(s.exercise_label for s in sets if s.exercise == ex)
        kind = kinds.stored(ex_done[0])
        if kind in (None, "load", "reps"):
            lines.append(f"{label} — " + " · ".join(
                f"{_fmt(units.show(s.actual_weight, unit))}×{s.actual_reps}" if (s.actual_weight or 0) else f"{s.actual_reps}"
                for s in ex_done))
            # The same sets as data, for the picture card and the SMS layout (workouts/summary_card.py).
            exercises.append({"label": label, "slug": ex, "pr": ex in pr_slugs,
                              "sets": [(float(units.show(s.actual_weight or 0, unit)), int(s.actual_reps)) for s in ex_done]})
            if kind:
                exercises[-1]["kind"] = kind
            continue
        # Added weight, a hold, an interval: each set as its kind reads ("+45×5", "10 s"), with the detail the row
        # carries ("20 mm edge") beside the name.
        texts = [kinds.set_text(s, unit=unit) for s in ex_done]
        detail = kinds.detail_of(ex_done)
        lines.append(f"{label}{f' ({detail})' if detail else ''} — " + " · ".join(texts))
        exercises.append({"label": label, "slug": ex, "pr": ex in pr_slugs, "kind": kind, "detail": detail,
                          "sets": [(float(units.show(s.actual_weight or 0, unit)), int(s.actual_reps or 0)) for s in ex_done],
                          "seconds": [s.actual_seconds for s in ex_done], "texts": texts})
        at = next((p.at for p in prs if p.exercise == ex and getattr(p, "at", None) is not None), None)
        if at is not None and at < len(ex_done):
            exercises[-1]["pr_at"] = at          # the set that was the PR, for the story card's gold ball
    # Duration runs from the FIRST SET, not from when the card was built — a card sent
    # at 22:55 and first tapped at 23:58 is not a 118-minute workout (live 2026-10-18,
    # user 40). Falls back to started_at / date when no set carries a timestamp.
    first_tap = min((s.done_at for s in started if s.done_at), default=None)
    start, end = first_tap or ws.started_at or ws.date, ws.finished_at or _utcnow()
    minutes = max(int(round((end - start).total_seconds() / 60)), 0) if start else 0
    taps = sum(1 for s in done if s.source == "card")
    texts = sum(1 for s in done if s.source == "text")
    tapbacks = sum(1 for s in done if s.source == "tapback")
    from timefmt import to_local
    from models import User
    owner = session.get(User, ws.user_id)
    when = ws.date or start
    weekday = (to_local(when, owner) if (when and owner) else when).strftime("%a").lower() if when else ""
    out = {"template_key": ws.template_key, "weekday": weekday, "exercises": exercises,
           "minutes": minutes, "lines": lines, "volume_lb": volume, "pr_count": len(prs),
           "prs": [p.said(unit) if hasattr(p, "said") else p.message for p in prs],
           "sets_done": len(done), "sets_planned": len(sets),
           # The numbers behind `prs`, for the share card's "last time was 185 × 3." (workouts/share_card.py).
           # A PR on a row of another kind says itself in its own units instead ("12 s", last time "10 s").
           "pr_details": [{"slug": p.exercise, "prev_weight": units.show(p.prev_weight, unit), "prev_reps": p.prev_reps,
                           **({"text": p.text, "prev_text": p.prev_text} if hasattr(p, "prev_text") else {})}
                          for p in prs],
           "taps": taps, "texts": texts, "tapbacks": tapbacks}
    named = title_of(ws)
    if named:
        # The name the coach gave the card, when it gave one: every reader of this summary calls the session by it
        # (workouts.templates.session_name). No key when the session is called by its day.
        out["title"] = named
    if unit != "lb":
        # What they moved, as their card totalled it: each loaded set's weight as shown, times its reps.
        out.update(unit=unit, volume=sum(units.moved(s.actual_weight, s.actual_reps, unit) for s in done
                                         if kinds.stored(s) in (None, "load")))
    return out


def format_summary(s: dict) -> str:
    """The site card as a text:
        push · wed · 48 min
        bench press — 185×5 · 185×5 · 190×4 · 185×5
        …
        9,240 lb total · 1 PR
    """
    head = f"{session_name(s)} · {s['weekday']}" + (f" · {s['minutes']} min" if s["minutes"] else "")
    prs = f"{s['pr_count']} PR" + ("s" if s["pr_count"] != 1 else "")
    if s["volume_lb"]:
        from workouts import units
        n, unit = units.total(s)
        tail = f"{n:,} {unit} total · {prs}"
    else:  # bodyweight session: sets are the story, there is no load to total
        tail = f"{s['sets_done']} sets" + (f" · {prs}" if s["pr_count"] else "")
    return "\n".join(cap_first(ln) for ln in [head, *s["lines"], tail])


def finish_session(session_id: int, *, now=None) -> dict:
    now = now or _utcnow()
    session = get_session()
    try:
        ws = session.get(WorkoutSession, session_id)
        if not ws:
            raise ValueError("no such session")
        if ws.status != "done":
            ws.status = "done"
            ws.finished_at = now
        s = summarize(session, ws)
        ws.total_volume_lb = s["volume_lb"]
        ws.pr_count = s["pr_count"]
        session.commit()
        return s
    finally:
        session.close()
