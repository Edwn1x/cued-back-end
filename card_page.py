"""
The workout card — Phase 2. A chromeless page rendered inside an iMessage bubble
(the Spectrum launcher's WebView). No login: a signed, expiring token in the URL
names (user, session). Taps and inline edits POST to /card/api/*; the page polls
so a text deviation (Phase 4) shows up without a resend.

The page itself is on the site (cued-site card.html, design tokens shared with
profile.html); this module is the token + the JSON API behind it. The bubble in
the thread is a static preview refreshed in place (workouts/card.py).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import threading
import time
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request, make_response

import config
from models import get_session, User, WorkoutSession, SetLog
from workouts import warmups

logger = logging.getLogger("cued.card")

card_bp = Blueprint("card", __name__)

TOKEN_TTL_S = 24 * 3600
_TOKEN_BYTES = 18


# ─── token ───────────────────────────────────────────────────────────────────

def _secret() -> bytes:
    return (config.CARD_TOKEN_SECRET or config.PROFILE_TOKEN_SECRET or config.FLASK_SECRET_KEY).encode("utf-8")


def _mac(user_id: int, session_id: int, exp: int) -> str:
    digest = hmac.new(_secret(), f"card:{user_id}:{session_id}:{exp}".encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:_TOKEN_BYTES]).decode("ascii").rstrip("=")


def card_token(user_id: int, session_id: int, *, exp: int | None = None, ttl_s: int = TOKEN_TTL_S) -> str:
    exp = int(exp if exp is not None else time.time() + ttl_s)
    return f"{int(user_id)}.{int(session_id)}.{exp}.{_mac(int(user_id), int(session_id), exp)}"


def verify_card_token(token: str | None, *, now: float | None = None) -> tuple[int, int] | None:
    """(user_id, session_id) or None — expired, tampered, malformed all → None."""
    if not token or token.count(".") != 3:
        return None
    u, s, e, mac = token.split(".")
    if not (u.isdigit() and s.isdigit() and e.isdigit()) or len(u) > 12 or len(s) > 12 or len(e) > 12:
        return None
    if int(e) < (now if now is not None else time.time()):
        return None
    if not hmac.compare_digest(mac, _mac(int(u), int(s), int(e))):
        return None
    return int(u), int(s)


def card_url(user_id: int, session_id: int, *, version: int | None = None) -> str:
    """The link users see: the site's card page (cued.fit/card.html?t=…), like
    profile.html. `v` busts the extension's cache on in-place updates."""
    url = f"{config.CARD_PAGE_URL}?t={card_token(user_id, session_id)}"
    return f"{url}&v={version}" if version else url


# ─── state ───────────────────────────────────────────────────────────────────

def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fmt(w) -> str:
    return f"{float(w):g}" if w is not None else ""


def _prior_by_exercise(session, user_id: int, session_id: int, exercises: list[str]) -> dict:
    """One query: (weight, reps) of every done set in PREVIOUS sessions, grouped by
    exercise — so state building is O(1) queries instead of one per set."""
    from models import WorkoutSession as WS
    if not exercises:
        return {}
    q = (session.query(SetLog.exercise, SetLog.actual_weight, SetLog.actual_reps)
         .join(WS, SetLog.session_id == WS.id)
         .filter(WS.user_id == user_id, SetLog.session_id != session_id, SetLog.done.is_(True), WS.status != "deleted",
                 SetLog.exercise.in_(exercises), SetLog.actual_weight.isnot(None), SetLog.actual_reps.isnot(None),
                 warmups.WORK,   # a warm-up is never the number a PR is measured against
                 # weight added to a bodyweight move is not a lift of that weight (workouts/kinds.py)
                 SetLog.kind.is_(None) | (SetLog.kind == "load")))
    out: dict = {}
    for ex, w, r in q.all():
        if w and r:
            out.setdefault(ex, []).append((float(w), int(r)))
    return out


def _prior_kind_sets(session, user_id: int, session_id: int, exercises: list[str]) -> dict:
    """{(exercise, kind): [the numbers of every done set of that kind in PREVIOUS sessions]}, for the rows that are
    not loaded lifts: added weight, holds, intervals (workouts/kinds.py)."""
    from workouts import kinds
    if not exercises:
        return {}
    q = (session.query(SetLog).join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
         .filter(WorkoutSession.user_id == user_id, SetLog.session_id != session_id, SetLog.done.is_(True),
                 WorkoutSession.status != "deleted", SetLog.exercise.in_(exercises), warmups.WORK,
                 SetLog.kind.in_(("added", "hold", "dist"))))
    out: dict = {}
    for row in q.all():
        if kinds.did(row):
            out.setdefault((row.exercise, row.kind), []).append(kinds.values(row))
    return out


def _last_by_exercise(session, user_id: int, session_id: int, rows_of: dict, unit: str = "lb") -> dict:
    """{exercise: what they did the last time it was on a card of theirs, in one line ('185 × 5, 5, 4')}. One query.
    Written by code from their own done sets (workouts/kinds.last_text). An exercise is left out when they have
    never done it, and when its last time cannot be held against today's rows: another kind of row, a hold with
    another detail (40 s on a bar says nothing about a 20 mm edge), an interval of another distance."""
    from workouts import kinds
    if not rows_of:
        return {}
    q = (session.query(SetLog, WorkoutSession.date, WorkoutSession.finished_at)
         .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
         .filter(WorkoutSession.user_id == user_id, SetLog.session_id != session_id, SetLog.done.is_(True),
                 WorkoutSession.status != "deleted", SetLog.exercise.in_(list(rows_of)), warmups.WORK)
         .order_by(SetLog.id))
    by: dict = {}
    for row, date, fin in q.all():
        if kinds.did(row):
            by.setdefault(row.exercise, {}).setdefault(row.session_id, {"when": fin or date, "rows": []})["rows"].append(row)
    out = {}
    for ex, earlier in by.items():
        newest = max(earlier, key=lambda sid: (earlier[sid]["when"], sid))
        then, today = earlier[newest]["rows"], warmups.work(rows_of[ex]) or rows_of[ex]
        kind = kinds.of(today)
        if kinds.of(then) != kind or not kinds.comparable(kind, kinds.values(today[0], planned=True), kinds.values(then[0])):
            continue
        line = kinds.last_text(then, unit)        # in the unit their card is in (workouts/units.py)
        if line:
            out[ex] = line
    return out


def _edited(s: SetLog, kind: str | None) -> bool:
    """A number on the set differs from the plan, done or not (the card marks it with a dot)."""
    if kind in ("hold", "dist"):
        if s.actual_seconds is None and s.actual_weight is None and s.actual_distance_m is None:
            return False
        return (int(s.actual_seconds if s.actual_seconds is not None else s.planned_seconds or 0) != int(s.planned_seconds or 0)
                or float(s.actual_weight if s.actual_weight is not None else s.planned_weight or 0) != float(s.planned_weight or 0)
                or float(s.actual_distance_m if s.actual_distance_m is not None else s.planned_distance_m or 0)
                != float(s.planned_distance_m or 0))
    if kind == "reps":
        return s.actual_reps is not None and int(s.actual_reps) != int(s.planned_reps or 0)
    return bool(s.actual_weight is not None and s.actual_reps is not None
                and (float(s.actual_weight) != float(s.planned_weight or 0) or int(s.actual_reps) != int(s.planned_reps or 0)))


def pr_for_set(prior: list[tuple[float, int]], session_best_before: tuple | None, weight: float, reps: int,
               unit: str = "lb"):
    """The badge/message rule: a set earns a PR when it beats PREVIOUS sessions
    (Epley e1RM, or more reps at the same weight) AND is a new best for TODAY
    (strictly heavier, or same weight and more reps, than every earlier done set
    of the exercise). Equal repeats — 185×5 three times — badge once, not thrice.
    Returns the message or None. Everything is judged in pounds; `unit` is only what
    the message is written in (workouts/units.py)."""
    from workouts.prs import epley_1rm, PR
    if not prior or not weight or not reps:
        return None
    if session_best_before is not None and (weight, reps) <= session_best_before:
        return None
    best = max(prior, key=lambda p: epley_1rm(*p))
    if epley_1rm(weight, reps) > epley_1rm(*best) + 1e-9:
        return PR("", weight, reps, best[0], best[1], "e1rm").said(unit)
    same = [p for p in prior if p[0] == weight]
    if same:
        br = max(same, key=lambda p: p[1])
        if reps > br[1]:
            return PR("", weight, reps, br[0], br[1], "reps_at_weight").said(unit)
    return None


def build_state(session, ws: WorkoutSession, *, pounds: bool = False) -> dict:
    """`pounds`: the state in pounds whatever their card reads, with nothing about units in it. For code that hands
    the card's numbers to the coach (workouts/start.py), whose tools and words are in pounds."""
    from workouts import kinds, units
    sets = session.query(SetLog).filter(SetLog.session_id == ws.id).order_by(SetLog.id).all()
    if any(warmups.is_warmup(s) for s in sets):
        # An exercise's warm-ups come first in it (workouts/warmups.py); exercises keep the order they came in.
        first = {}
        for s in sets:
            first.setdefault(s.exercise, len(first))
        sets.sort(key=lambda s: (first[s.exercise], not warmups.is_warmup(s), s.id))
    owner = session.get(User, ws.user_id)
    # Row kinds are on for them: the page is also sent each row's kind and detail, the seconds and metres of a set,
    # and the pieces on top of the card. Off: the state is what it always was, key for key.
    on = bool(owner) and kinds.enabled(owner)
    # The card in pounds or kilograms (workouts/units.py). On for them: the state says which (`unit`), every weight
    # and every line written here is in it, and `volume` is the total in it. Pounds stay what is stored and judged,
    # and `volume_lb` stays pounds. Off: none of it, and with pounds chosen every number is what it always was.
    units_on = bool(owner) and units.enabled(owner) and not pounds
    unit = units.of(owner) if units_on else "lb"
    exercises, order, rows_of = {}, [], {}
    for s in sets:
        if s.exercise not in exercises:
            exercises[s.exercise] = {"slug": s.exercise, "label": s.exercise_label or s.exercise, "sets": []}
            order.append(s.exercise)
        rows_of.setdefault(s.exercise, []).append(s)
    prior = _prior_by_exercise(session, ws.user_id, ws.id, order)
    kind_slugs = [ex for ex in order if kinds.of(rows_of[ex]) in ("added", "hold", "dist")]
    prior_kind = _prior_kind_sets(session, ws.user_id, ws.id, kind_slugs) if kind_slugs else {}
    best_so_far: dict = {}
    today_before: dict = {}
    volume, done_count, shown_volume = 0, 0, 0
    for s in sets:
        kind = kinds.stored(s)
        warm = warmups.is_warmup(s)
        # Edited whenever the actuals differ from planned — regardless of done state, so
        # a number pre-entered on an UNDONE set shows through (edited dot) instead of the
        # row still reading the planned number and looking like the edit didn't take.
        edited = _edited(s, kind)
        pr = None
        if warm:
            pass  # a warm-up is ticked like any set and counted nowhere: not done sets, not lb moved, never a PR
        elif kind in (None, "load"):
            if s.done and s.actual_reps:
                done_count += 1  # bodyweight (weight 0) done sets are done
            if s.done and s.actual_weight and s.actual_reps:
                w, r = float(s.actual_weight), int(s.actual_reps)
                volume += int(round(w * r))
                shown_volume += units.moved(w, r, unit)
                pr = pr_for_set(prior.get(s.exercise, []), best_so_far.get(s.exercise), w, r, unit)
                if best_so_far.get(s.exercise) is None or (w, r) > best_so_far[s.exercise]:
                    best_so_far[s.exercise] = (w, r)
        elif kinds.did(s):
            # A done set of another kind is a done set. It adds nothing to lb moved, and its PR is its own kind's.
            done_count += 1
            v = kinds.values(s)
            earlier = today_before.setdefault(s.exercise, [])
            prev = kinds.beaten(kind, v, prior_kind.get((s.exercise, kind), []), earlier)
            pr = kinds.pr_message(kind, v, prev, unit) if prev else None
            earlier.append(v)
        row = {
            "id": s.id, "index": s.set_index,
            "planned_weight": units.show(s.planned_weight, unit), "planned_reps": s.planned_reps,
            "actual_weight": units.show(s.actual_weight, unit), "actual_reps": s.actual_reps,
            "done": bool(s.done), "edited": edited, "source": s.source, "pr": pr,
        }
        if warm:
            row["warmup"] = True                     # no key on a working set
        if on:
            row.update(planned_seconds=s.planned_seconds, actual_seconds=s.actual_seconds,
                       planned_distance_m=s.planned_distance_m, actual_distance_m=s.actual_distance_m,
                       text=_row_text(s, unit))
        exercises[s.exercise]["sets"].append(row)
    # Reps-only contract for the site card: an exercise is bodyweight when no set
    # carries a planned load; the session is bodyweight when every exercise is. The
    # card hides the weight column on these (site follow-up reads this flag).
    for ex in exercises.values():
        ex["bodyweight"] = bool(ex["sets"]) and all(not (st["planned_weight"] or 0) for st in ex["sets"])
        if on:
            mine = warmups.work(rows_of[ex["slug"]]) or rows_of[ex["slug"]]
            ex["kind"] = kinds.of(mine)
            ex["detail"] = kinds.detail_of(mine)
            rest = kinds.rest_of(mine)
            if rest:
                ex["rest_seconds"] = rest            # the rest the coach planned between its sets; no key when none
    if on:
        # What they did the last time each exercise was on a card of theirs; no key when there is nothing to say.
        try:
            for slug, line in _last_by_exercise(session, ws.user_id, ws.id, rows_of, unit).items():
                exercises[slug]["last"] = line
        except Exception as e:  # noqa: BLE001  (a line of history never costs them the card)
            logger.warning("CARD_LAST_FAILED user=%s session=%s err=%s", ws.user_id, ws.id, e)
    when = ws.date or ws.started_at or _utcnow()
    # The weekday is THEIR weekday: ws.date is naive UTC, so a card built Sunday 6:31pm PT
    # read "· mon" (live 2026-10-18, user 40).
    from timefmt import to_local
    weekday = (to_local(when, owner) if owner else when).strftime("%a").lower()
    # The name the coach gave this card, for someone row kinds are on for. No key when the card is called by its day.
    from workouts.templates import title_of
    named = title_of(ws) if on else None
    state = {
        "session": {"id": ws.id, "template_key": ws.template_key, "status": ws.status,
                    "weekday": weekday, "started_at": ws.started_at.isoformat() if ws.started_at else None,
                    "finished_at": ws.finished_at.isoformat() if ws.finished_at else None,
                    **({"title": named} if named else {})},
        "exercises": [exercises[k] for k in order],
        "bodyweight": bool(order) and all(exercises[k]["bodyweight"] for k in order),
        "volume_lb": volume, "done_count": done_count, "set_count": len(warmups.work(sets)),
        "updated_at": _utcnow().isoformat(),
    }
    if units_on:
        state.update(unit=unit, volume=shown_volume)
    if on:
        state.update(_card_pieces(session, owner, ws, unit))
    if owner and warmups.enabled(owner):
        state["warmups"] = True       # the page may mark a set a warm-up and add a ramp; no key when it may not
    return state


def _row_text(s: SetLog, unit: str = "lb") -> str:
    """The row as the card reads, written by code: what a page that does not know the row's kind can still show."""
    from workouts import kinds, units
    if kinds.stored(s) in (None, "load"):
        w = s.actual_weight if s.actual_weight is not None else s.planned_weight
        r = s.actual_reps if s.actual_reps is not None else s.planned_reps
        return f"{_fmt(units.show(w, unit))} × {r if r is not None else ''}"
    return kinds.set_text(s, spaced=True, unit=unit)


def _card_pieces(session, owner, ws: WorkoutSession, unit: str = "lb") -> dict:
    """What sits on the card beside the rows, for someone row kinds are on for: the kinds their own '+ exercise' may
    add, their goal on top, and what the coach put there for them (card_layout.py). A piece with nothing to show is
    left out. A failure here never costs them the card."""
    from workouts import kinds
    out = {"kinds": list(kinds.offered(owner))}
    try:
        import card_layout
        goal = card_layout.goal_line(owner)
        if goal:
            out["goal"] = goal
        marks = card_layout.benchmarks(session, owner, exclude_session_id=None, unit=unit)
        if marks:
            out["benchmarks"] = marks
        if card_layout.timer(owner):
            out["timer"] = True
    except Exception as e:  # noqa: BLE001
        logger.warning("CARD_PIECES_FAILED user=%s session=%s err=%s", ws.user_id, ws.id, e)
    return out


def _auth() -> tuple[int, int] | None:
    tok = (request.headers.get("Authorization") or "").replace("Bearer ", "").strip() or request.args.get("t")
    return verify_card_token(tok)


def _load(session, ids) -> WorkoutSession | None:
    user_id, session_id = ids
    ws = session.get(WorkoutSession, session_id)
    if not ws or ws.user_id != user_id:
        return None
    return ws


# ─── routes ──────────────────────────────────────────────────────────────────

@card_bp.route("/card/workout/<token>", methods=["GET"])
def card_workout_page(token):
    """Legacy/dev entry: the page lives on the site now. Valid token → redirect to
    the site page with the token; bad/expired → 401 (no info leak)."""
    from flask import redirect
    ids = verify_card_token(token)
    if not ids:
        return make_response("link expired", 401)
    return redirect(f"{config.CARD_PAGE_URL}?t={token}", code=302)


@card_bp.route("/card/api/session", methods=["GET"])
def card_api_session():
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    session = get_session()
    try:
        ws = _load(session, ids)
        if not ws:
            return jsonify({"ok": False, "error": "not found"}), 404
        # First fetch of any card = the page rendered on their phone = the Spectrum
        # extension is installed. Read by workouts/card_setup.py: once this is set the
        # extension line is never sent again.
        u = session.get(User, ws.user_id)
        if (u is not None and not getattr(u, "card_opened_at", None)
                and not (getattr(u, "prefers_card_link", False) and config.CARD_LINK_FALLBACK_ENABLED)):
            u.card_opened_at = _utcnow()
            session.commit()
            logger.info("CARD_OPENED user=%s session=%s", u.id, ws.id)
        # Layered wake model: EVERY card open is "they're on their phone" — the per-event
        # stamp (card_opened_at above stays the one-time setup marker). Own session, fail-open.
        try:
            from wake_model import touch_last_active
            touch_last_active(ws.user_id, signal="card_open")
        except Exception:  # noqa: BLE001
            pass
        # The card follows their phone's light or dark; the site says which (card_theme.py). Own session, fail-open.
        if request.headers.get("X-Color-Scheme"):
            import card_theme
            card_theme.note_scheme(ws.user_id, request.headers.get("X-Color-Scheme"), via="workout_card")
        return jsonify({"ok": True, **build_state(session, ws)})
    finally:
        session.close()


def apply_set_update(session, ws: WorkoutSession, set_row: SetLog, *, done: bool | None,
                     actual_weight=None, actual_reps=None, source: str, actual_seconds=None,
                     actual_distance_m=None, unit: str = "lb") -> dict | None:
    """The one write path for a set (card tap/edit now; text + tapback in Phase 4).
    Returns the PR (message) if this update made one, else None. `actual_weight` is pounds, always; `unit` is
    only what the PR message is written in, for a card that reads kilograms (workouts/units.py)."""
    from workouts import kinds
    now = _utcnow()
    if actual_weight is not None:
        set_row.actual_weight = float(actual_weight)
    if actual_reps is not None:
        set_row.actual_reps = int(actual_reps)
    if actual_seconds is not None:
        set_row.actual_seconds = int(actual_seconds)
    if actual_distance_m is not None:
        set_row.actual_distance_m = float(actual_distance_m)
    # done omitted (edit-only) = pre-enter/adjust numbers WITHOUT completing: preserve
    # the current done state, don't touch done_at/source, don't null the actuals. A set
    # only completes (or un-completes) when done is explicitly true (or false). This is
    # what lets the card edit a weight without auto-checking the set.
    if done is not None:
        set_row.done = bool(done)
        if set_row.done:
            if set_row.actual_weight is None:
                set_row.actual_weight = set_row.planned_weight
            if set_row.actual_reps is None:
                set_row.actual_reps = set_row.planned_reps
            if set_row.actual_seconds is None:
                set_row.actual_seconds = set_row.planned_seconds
            if set_row.actual_distance_m is None:
                set_row.actual_distance_m = set_row.planned_distance_m
            set_row.done_at, set_row.source = now, source
            if ws.status in ("planned", None):
                ws.status = "active"
            if not ws.started_at:
                ws.started_at = now
        else:
            set_row.done_at, set_row.source = None, None
            set_row.actual_weight, set_row.actual_reps = None, None
            set_row.actual_seconds, set_row.actual_distance_m = None, None
    if kinds.stored(set_row) == "reps" and float(set_row.actual_weight or 0) > 0:
        # Weight on a bodyweight move is weight added. The row says so from this set on ("+45 × 5"), and it is
        # planned that way next time (workouts/plan.py); the pounds are not a lift and are not summed.
        for x in session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == set_row.exercise,
                                              SetLog.kind == "reps"):
            x.kind = "added"
    session.commit()
    if warmups.is_warmup(set_row):
        return None
    kind = kinds.stored(set_row)
    if kind in ("added", "hold", "dist"):
        if not kinds.did(set_row):
            return None
        prior = _prior_kind_sets(session, ws.user_id, ws.id, [set_row.exercise]).get((set_row.exercise, kind), [])
        earlier = [kinds.values(x) for x in
                   session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == set_row.exercise,
                                                SetLog.done.is_(True), SetLog.id != set_row.id, warmups.WORK).all()
                   if kinds.did(x) and x.done_at and set_row.done_at and x.done_at <= set_row.done_at]
        v = kinds.values(set_row)
        prev = kinds.beaten(kind, v, prior, earlier)
        return kinds.pr_message(kind, v, prev, unit) if prev else None
    if kind == "reps":
        return None
    if set_row.done and set_row.actual_weight and set_row.actual_reps:
        w, r = float(set_row.actual_weight), int(set_row.actual_reps)
        prior = _prior_by_exercise(session, ws.user_id, ws.id, [set_row.exercise]).get(set_row.exercise, [])
        earlier = [(float(x.actual_weight), int(x.actual_reps)) for x in
                   session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == set_row.exercise,
                                                SetLog.done.is_(True), SetLog.id != set_row.id, warmups.WORK).all()
                   if x.actual_weight and x.actual_reps and x.done_at and set_row.done_at and x.done_at <= set_row.done_at]
        best_before = max(earlier) if earlier else None
        return pr_for_set(prior, best_before, w, r, unit)
    return None


@card_bp.route("/card/api/set/<int:set_id>", methods=["POST"])
def card_api_set(set_id):
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    d = request.get_json(silent=True) or {}
    session = get_session()
    try:
        ws = _load(session, ids)
        row = session.get(SetLog, set_id)
        if not ws or not row or row.session_id != ws.id:
            return jsonify({"ok": False, "error": "not found"}), 404
        if ws.status in ("done", "abandoned", "deleted"):
            return jsonify({"ok": False, "error": "session closed"}), 409
        try:
            aw = float(d["actual_weight"]) if d.get("actual_weight") not in (None, "") else None
            ar = int(d["actual_reps"]) if d.get("actual_reps") not in (None, "") else None
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "weight/reps must be numbers"}), 400
        timed = _timed_input(d, row)
        if isinstance(timed, str):
            return jsonify({"ok": False, "error": timed}), 400
        # A weight typed on a card that reads kilograms is kilograms: pounds from here on. The number the row
        # already showed comes back as the pounds it stood for, so saving it changes nothing.
        from workouts import units
        unit = units.of_id(session, ws.user_id)
        aw = units.store(aw, unit, like=(row.actual_weight, row.planned_weight))
        was_planned = ws.status in ("planned", None)
        if isinstance(d.get("warmup"), bool) and warmups.enabled(ws.user_id) and kinds_load(row):
            row.warmup = True if d["warmup"] else None      # a working set carries no mark, as every set before did
        pr = apply_set_update(session, ws, row, done=d.get("done"), actual_weight=aw, actual_reps=ar, source="card",
                              unit=unit, **timed)
        logger.info("CARD_SET user=%s session=%s set=%s done=%s w=%s r=%s pr=%s",
                    ws.user_id, ws.id, row.id, row.done, row.actual_weight, row.actual_reps, bool(pr))
        state = build_state(session, ws)
        session_id, went_active = ws.id, (was_planned and ws.status == "active")
    finally:
        session.close()
    if went_active:
        # The bubble's captions follow the session: first set → "in progress".
        # (Not on every PR — each edit is a Photon round trip and a thread event.)
        from workouts.card import refresh_card_async
        refresh_card_async(session_id)
    return jsonify({"ok": True, "pr": pr, **state})


def _timed_input(d: dict, row: SetLog):
    """The seconds and metres of a set edit, for a row whose kind is timed: {"actual_seconds", "actual_distance_m"}
    (either may be absent), or a line saying what is allowed. Other rows take neither."""
    from workouts import kinds
    kind = kinds.stored(row)
    if not kinds.timed(kind):
        return {}
    out = {}
    try:
        if d.get("actual_seconds") not in (None, ""):
            out["actual_seconds"] = int(float(d["actual_seconds"]))
        if kind == "dist" and d.get("actual_distance_m") not in (None, ""):
            out["actual_distance_m"] = float(d["actual_distance_m"])
        if d.get("actual_weight") not in (None, "") and float(d["actual_weight"]) < 0:
            return "weight can't be negative"
    except (TypeError, ValueError):
        return "seconds must be a number"
    top = kinds.MAX_HOLD_S if kind == "hold" else kinds.MAX_DIST_S
    if "actual_seconds" in out and not (0 <= out["actual_seconds"] <= top):
        return f"seconds is 1 to {top}"
    if "actual_distance_m" in out and not (kinds.MIN_DIST_M <= out["actual_distance_m"] <= kinds.MAX_DIST_M):
        return "that distance is out of range"
    return out


def _next_plan_for(session, ws: WorkoutSession, exercise: str, label: str):
    """Planned (weight, reps) for a new set/exercise: this session's last set of it,
    else the user's history via the plan module, else the template default, else 0."""
    last = (session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == exercise)
            .order_by(SetLog.id.desc()).first())
    if last:
        return last.planned_weight, last.planned_reps
    from workouts.templates import TEMPLATES
    from workouts.plan import next_targets, _last_session_sets
    tmpl = next((e for exs in TEMPLATES.values() for e in exs if e.slug == exercise), None)
    if tmpl:
        w, r, _ = next_targets(session, ws.user_id, tmpl)
        return w, r
    # Their own exercise: the best set of the last time they did it (under this id or these same words), as is.
    done = [s for s in _last_session_sets(session, ws.user_id, exercise, label) if s.done and s.actual_reps]
    if done:
        best = max(done, key=lambda s: (float(s.actual_weight or 0), int(s.actual_reps or 0)))
        return float(best.actual_weight or 0), int(best.actual_reps)
    return None, None


@card_bp.route("/card/api/set", methods=["POST"])
def card_api_add_set():
    """Add one set to an exercise in this session ({exercise}), planned like its last set."""
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    d = request.get_json(silent=True) or {}
    ex = (d.get("exercise") or "").strip()
    session = get_session()
    try:
        ws = _load(session, ids)
        if not ws:
            return jsonify({"ok": False, "error": "not found"}), 404
        if ws.status in ("done", "abandoned", "deleted"):
            return jsonify({"ok": False, "error": "session closed"}), 409
        rows = session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == ex).order_by(SetLog.id).all()
        if not rows:
            return jsonify({"ok": False, "error": "unknown exercise in this session"}), 404
        from workouts import kinds
        working = warmups.work(rows)
        last = working[-1] if working else rows[-1]   # one more working set, never one more warm-up
        session.add(SetLog(session_id=ws.id, exercise=ex, exercise_label=last.exercise_label,
                           set_index=max([(r.set_index or 0) for r in working] or [-1]) + 1, planned_weight=last.planned_weight,
                           planned_reps=last.planned_reps, done=False, kind=last.kind, detail=last.detail,
                           planned_seconds=last.planned_seconds, planned_distance_m=last.planned_distance_m,
                           rest_seconds=kinds.rest_of(working or rows)))       # one more set of it: the same rest before it
        session.commit()
        logger.info("CARD_ADD_SET user=%s session=%s exercise=%s", ws.user_id, ws.id, ex)
        return jsonify({"ok": True, **build_state(session, ws)})
    finally:
        session.close()


def kinds_load(row: SetLog) -> bool:
    """A loaded lift's row (the only rows a warm-up mark is for: a hold or a bodyweight row has no weight to ramp)."""
    from workouts import kinds
    return kinds.stored(row) in (None, "load")


@card_bp.route("/card/api/exercise/<slug>/warmups", methods=["POST"])
def card_api_warmups(slug):
    """Put a ramp of warm-ups in front of an exercise's working sets ({sets: 0-4}, or none to let code size it from
    the weight; 0 takes off the ones not ticked yet). Only where warm-ups are on (workouts/warmups.py)."""
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    d = request.get_json(silent=True) or {}
    n = warmups.clean_count(d.get("sets")) if d.get("sets") is not None else None
    if d.get("sets") is not None and n is None:
        return jsonify({"ok": False, "error": f"sets is 0 to {warmups.MAX_SETS}"}), 400
    session = get_session()
    try:
        ws = _load(session, ids)
        if not ws or not warmups.enabled(ws.user_id):
            return jsonify({"ok": False, "error": "not found"}), 404
        if ws.status in ("done", "abandoned", "deleted"):
            return jsonify({"ok": False, "error": "session closed"}), 409
        rows = session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == slug).all()
        if not rows:
            return jsonify({"ok": False, "error": "unknown exercise in this session"}), 404
        added = warmups.add(session, ws, slug, n)
        session.commit()
        logger.info("CARD_WARMUPS user=%s session=%s exercise=%s n=%s added=%s", ws.user_id, ws.id, slug, n, added)
        return jsonify({"ok": True, "added": added, **build_state(session, ws)})
    finally:
        session.close()


@card_bp.route("/card/api/set/<int:set_id>", methods=["DELETE"])
def card_api_remove_set(set_id):
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    session = get_session()
    try:
        ws = _load(session, ids)
        row = session.get(SetLog, set_id)
        if not ws or not row or row.session_id != ws.id:
            return jsonify({"ok": False, "error": "not found"}), 404
        if ws.status in ("done", "abandoned", "deleted"):
            return jsonify({"ok": False, "error": "session closed"}), 409
        session.delete(row)
        session.commit()
        logger.info("CARD_REMOVE_SET user=%s session=%s set=%s", ws.user_id, ws.id, set_id)
        return jsonify({"ok": True, **build_state(session, ws)})
    finally:
        session.close()


def resolve_exercise_name(name: str, present: set, *, equipment: str | None = None,
                          links: dict | None = None) -> tuple[str, str]:
    """(id, label) for a name typed on the card or passed by the coach. The id is the library exercise the name IS
    (workouts/exercise_names.py: its exact name or a whole alias), else one made from their words; the label is
    always their words. `present` and `equipment` no longer change the answer: a name that is not exactly a library
    lift is its own exercise whatever else is on the card ("dumbbell bench" beside bench press, "leg press wide"
    beside leg press), and a machines-only person's "shoulder press" is their shoulder press, not a library lift
    picked for their equipment. Kept as parameters so callers need not change. `links`: the person's
    users.exercise_links; a name the coach fixed for them is what the coach made it (workouts/exercise_links.py)."""
    from workouts.templates import slug_for_name, their_label, exercise_id
    import re as _re
    name = _re.sub(r"\s+", " ", (name or "").strip().lower())[:60]
    slug = slug_for_name(name, links) or exercise_id(name) or ""
    return slug, their_label(name, slug, links)[:60]


def _typed_weight(session, ws: WorkoutSession, weight):
    """A weight typed into the card's own forms, as pounds: their card may read kilograms (workouts/units.py). The
    coach's tools call add_exercise and swap_exercise themselves and pass pounds, as they always have."""
    from workouts import units
    return units.store(weight, units.of_id(session, ws.user_id))


def _parse_exercise_input(d: dict):
    """(name, n_sets|None, weight|None, reps|None) or an error string."""
    name = (d.get("name") or "").strip()
    if not name:
        return "name required"
    try:
        n_sets = max(1, min(int(d["sets"]), 10)) if d.get("sets") not in (None, "") else None
        w_in = float(d["weight"]) if d.get("weight") not in (None, "") else None
        r_in = int(d["reps"]) if d.get("reps") not in (None, "") else None
    except (TypeError, ValueError):
        return "sets/weight/reps must be numbers"
    return name, n_sets, w_in, r_in


def parse_kind_input(d: dict):
    """The kind of row asked for, from the card's own form or a coach tool: {"kind", "seconds", "detail",
    "distance_m"} with None for what was not given, or a line saying what is allowed. Values are checked against the
    person's card in kind_plan, which knows which kinds they are offered."""
    from workouts import kinds
    kind = str(d.get("kind") or "").strip().lower() or None
    if kind is not None and kind not in kinds.KINDS:
        return "kind is one of " + ", ".join(kinds.KINDS)
    try:
        seconds = int(float(d["seconds"])) if d.get("seconds") not in (None, "") else None
        distance_m = float(d["distance_m"]) if d.get("distance_m") not in (None, "") else None
    except (TypeError, ValueError):
        return "seconds and distance_m must be numbers"
    detail = kinds.clean_detail(d.get("detail")) or None
    if detail and len(detail) > kinds.MAX_DETAIL:
        return f"detail is at most {kinds.MAX_DETAIL} characters"
    return {"kind": kind, "seconds": seconds, "detail": detail, "distance_m": distance_m}


def kind_plan(session, ws, owner, slug: str, label: str, w_in, r_in, spec: dict | None):
    """How a lift put on an open card is planned for someone row kinds are on for.

    None: plan it the way a lift always was (a loaded lift, or the build is off for them).
    A string: why what was asked cannot go on the card, saying what is allowed.
    Else {"kind", "detail", "weight", "reps", "seconds", "distance_m", "label"}.

    With no kind asked for, the row is what this lift was the last time they did it (a dead hang stays a hold on the
    same edge), else what the library says it is (a plank is a hold). Numbers that were passed are the plan; the
    rest repeat their last session of it."""
    from workouts import kinds
    from workouts.plan import next_plan, _last_session_sets
    from workouts.templates import ExerciseTemplate, template_for_slug, for_person, _SEC_SUFFIX
    if not (owner is not None and kinds.enabled(owner)):
        return None
    spec = spec or {}
    kind, seconds, detail, distance_m = spec.get("kind"), spec.get("seconds"), spec.get("detail"), spec.get("distance_m")
    lib = template_for_slug(slug)
    lib = for_person(lib, owner) if lib else None
    if kind is None:
        last = [x for x in _last_session_sets(session, ws.user_id, slug, label) if kinds.stored(x)]
        kind = kinds.stored(last[0]) if last else (lib.kind if lib else None)
        if kind is None and (seconds is not None or distance_m is not None):
            kind = "dist" if distance_m is not None else "hold"
    if kind in (None, "load"):
        return None
    allowed = kinds.offered(owner)
    timed = kinds.timed(kind)
    same = lib is not None and lib.kind == kind
    tmpl = ExerciseTemplate(slug, label, 1, 0 if timed else int(r_in or (lib.reps if same and lib.reps else 10)),
                            float(w_in or 0), 0.0, (lib.rep_step if same else 2) if kind == "reps" else 0, kind=kind,
                            seconds=int(seconds or (lib.seconds if same else 0) or 0), detail=detail or "",
                            distance_m=float(distance_m or 0))
    p = next_plan(session, ws.user_id, tmpl, user=owner)
    if w_in is not None:
        p["weight"] = float(w_in)
    if r_in is not None and not timed:
        p["reps"] = int(r_in)
    if seconds is not None:
        p["seconds"] = int(seconds)
    if distance_m is not None:
        p["distance_m"] = float(distance_m)
    if kind == "reps":
        p["weight"] = 0.0
    err = kinds.check(kind, weight=p["weight"], reps=p["reps"], seconds=p["seconds"], distance_m=p["distance_m"],
                      detail=p["detail"], allowed=allowed)
    if err:
        return err
    if timed and label.endswith(_SEC_SUFFIX):
        label = label[:-len(_SEC_SUFFIX)]
    return {**p, "label": label}


def _own_for_kind(name: str, slug: str, label: str, spec: dict | None, owner) -> tuple[str, str]:
    """The slug and label a named kind keeps: its own, when the library lift the name hinted at is another kind of
    row (workouts.templates.own_name_for_kind). Unchanged when no kind was named or the build is off for them."""
    from workouts import kinds
    from workouts.templates import own_name_for_kind
    kind = (spec or {}).get("kind")
    if not kind or owner is None or not kinds.enabled(owner):
        return slug, label
    return own_name_for_kind(name, slug, kind, owner) or (slug, label)


def _new_rows(session, ws, slug: str, label: str, n_sets: int, plan: dict, rest: int | None = None) -> None:
    for i in range(n_sets):
        session.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i,
                           planned_weight=plan.get("weight"), planned_reps=plan.get("reps"), done=False,
                           kind=plan.get("kind"), detail=plan.get("detail"), planned_seconds=plan.get("seconds"),
                           planned_distance_m=plan.get("distance_m"), rest_seconds=rest or None))


def add_exercise(session, ws, name: str, n_sets: int | None = None, w_in: float | None = None,
                 r_in: int | None = None, *, spec: dict | None = None, rest: int | None = None) -> dict:
    """Add an exercise to an open session: the card's own add, shared with the coach's add_card_exercise tool.
    {"ok": True, "slug", "label", "sets", "weight", "reps", "kind", "seconds", "distance_m", "detail"} or
    {"ok": False, "status", "error"}. `spec`: the kind of row asked for (parse_kind_input). `rest`: the seconds the
    coach planned between its sets, already checked (workouts.kinds.clean_rest). Only the coach's tool passes one:
    a lift the person adds on the card has no planned rest."""
    n_sets = n_sets or 3
    if ws.status in ("done", "abandoned", "deleted"):
        return {"ok": False, "status": 409, "error": "session closed"}
    present = {r[0] for r in session.query(SetLog.exercise).filter(SetLog.session_id == ws.id).distinct().all()}
    owner = session.get(User, ws.user_id)
    equipment = owner.equipment if owner else None
    from workouts.exercise_names import links_of
    slug, label = resolve_exercise_name(name, present, equipment=equipment, links=links_of(owner))
    slug, label = _own_for_kind(name, slug, label, spec, owner)
    if slug in present:
        return {"ok": False, "status": 409, "error": f"{label} is already in this session — add a set to it instead"}
    plan = kind_plan(session, ws, owner, slug, label, w_in, r_in, spec)
    if isinstance(plan, str):
        return {"ok": False, "status": 400, "error": plan}
    if plan is None:
        pw, pr_ = _next_plan_for(session, ws, slug, label)
        weight = w_in if w_in is not None else pw
        reps = r_in if r_in is not None else pr_
        if weight is None or reps is None:
            return {"ok": False, "status": 400, "error": "weight and reps needed for a new exercise"}
        plan = {"weight": weight, "reps": reps, "kind": "load" if (spec or {}).get("kind") == "load" else None}
    else:
        label = plan["label"]
    _new_rows(session, ws, slug, label, n_sets, plan, rest)
    session.commit()
    logger.info("CARD_ADD_EXERCISE user=%s session=%s exercise=%s sets=%s kind=%s", ws.user_id, ws.id, slug, n_sets,
                plan.get("kind"))
    return {"ok": True, "slug": slug, "label": label, "sets": n_sets, "weight": plan.get("weight"),
            "reps": plan.get("reps"), "kind": plan.get("kind"), "seconds": plan.get("seconds"),
            "distance_m": plan.get("distance_m"), "detail": plan.get("detail"), **({"rest": rest} if rest else {})}


@card_bp.route("/card/api/exercise", methods=["POST"])
def card_api_add_exercise():
    """Add an exercise to this session: {name, weight?, reps?, sets?}. Known names
    map to a template slug (history-planned); anything else is a free-text
    exercise planned at the given weight/reps."""
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    parsed = _parse_exercise_input(request.get_json(silent=True) or {})
    if isinstance(parsed, str):
        return jsonify({"ok": False, "error": parsed}), 400
    name, n_sets, w_in, r_in = parsed
    spec = parse_kind_input(request.get_json(silent=True) or {})
    if isinstance(spec, str):
        return jsonify({"ok": False, "error": spec}), 400
    session = get_session()
    try:
        ws = _load(session, ids)
        if not ws:
            return jsonify({"ok": False, "error": "not found"}), 404
        w_in = _typed_weight(session, ws, w_in)
        r = add_exercise(session, ws, name, n_sets, w_in, r_in, spec=spec)
        if not r["ok"]:
            return jsonify({"ok": False, "error": r["error"]}), r["status"]
        return jsonify({"ok": True, **build_state(session, ws)})
    finally:
        session.close()


@card_bp.route("/card/api/exercise/<slug>/swap", methods=["POST"])
def card_api_swap_exercise(slug):
    """Swap the REMAINING (undone) sets of `slug` for another lift: {name, weight?,
    reps?, sets?}. Done sets stay — they happened. The new lift gets as many sets
    as were removed (or `sets`), planned from history/template or the given numbers."""
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    parsed = _parse_exercise_input(request.get_json(silent=True) or {})
    if isinstance(parsed, str):
        return jsonify({"ok": False, "error": parsed}), 400
    name, n_in, w_in, r_in = parsed
    spec = parse_kind_input(request.get_json(silent=True) or {})
    if isinstance(spec, str):
        return jsonify({"ok": False, "error": spec}), 400
    session = get_session()
    try:
        ws = _load(session, ids)
        if not ws:
            return jsonify({"ok": False, "error": "not found"}), 404
        w_in = _typed_weight(session, ws, w_in)
        r = swap_exercise(session, ws, slug, name, n_in, w_in, r_in, spec=spec)
        if not r["ok"]:
            return jsonify({"ok": False, "error": r["error"]}), r["status"]
        return jsonify({"ok": True, "removed": r["removed"], "added": r["added"], **build_state(session, ws)})
    finally:
        session.close()


def swap_exercise(session, ws, slug: str, name: str, n_in=None, w_in=None, r_in=None, *, spec: dict | None = None,
                  rest: int | None = None) -> dict:
    """Swap the REMAINING (undone) sets of `slug` in `ws` for `name` — the card's swap button and
    the coach's swap_card_exercise tool both land here. Done sets stay. → {"ok": True, "removed",
    "added", "slug", "label", "weight", "reps"} or {"ok": False, "error", "status"}. Commits. `rest`: as in
    add_exercise, the coach's alone; the new lift does not take the old one's."""
    if ws.status in ("done", "abandoned", "deleted"):
        return {"ok": False, "error": "session closed", "status": 409}
    rows = session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == slug).order_by(SetLog.id).all()
    if not rows:
        return {"ok": False, "error": "not found", "status": 404}
    present = {r[0] for r in session.query(SetLog.exercise).filter(SetLog.session_id == ws.id).distinct().all()} - {slug}
    from workouts.exercise_names import links_of
    new_slug, label = resolve_exercise_name(name, present, links=links_of(session.get(User, ws.user_id)))
    new_slug, label = _own_for_kind(name, new_slug, label, spec, session.get(User, ws.user_id))
    if new_slug in present:
        return {"ok": False, "error": f"{label} is already in this session", "status": 409}
    undone = [r for r in rows if not r.done]
    # The new lift gets as many sets as the old one had WORKING sets left; the old one's warm-ups go with it.
    n_sets = max(1, min(n_in or len(warmups.work(undone)) or 3, 10))
    plan = kind_plan(session, ws, session.get(User, ws.user_id), new_slug, label, w_in, r_in, spec)
    if isinstance(plan, str):
        return {"ok": False, "error": plan, "status": 400}
    if plan is None:
        pw, pr_ = _next_plan_for(session, ws, new_slug, label)
        weight = w_in if w_in is not None else pw
        reps = r_in if r_in is not None else pr_
        if weight is None or reps is None:
            return {"ok": False, "error": "weight and reps needed for a new exercise", "status": 400}
        plan = {"weight": weight, "reps": reps, "kind": "load" if (spec or {}).get("kind") == "load" else None}
    else:
        label = plan["label"]
    for r in undone:
        session.delete(r)
    _new_rows(session, ws, new_slug, label, n_sets, plan, rest)
    session.commit()
    logger.info("CARD_SWAP_EXERCISE user=%s session=%s %s→%s sets=%s kept_done=%s kind=%s",
                ws.user_id, ws.id, slug, new_slug, n_sets, len(rows) - len(undone), plan.get("kind"))
    return {"ok": True, "removed": len(undone), "added": n_sets, "slug": new_slug, "label": label,
            "weight": plan.get("weight"), "reps": plan.get("reps"), "kind": plan.get("kind"),
            "seconds": plan.get("seconds"), "distance_m": plan.get("distance_m"), "detail": plan.get("detail"),
            **({"rest": rest} if rest else {})}


@card_bp.route("/card/api/exercise/<slug>", methods=["DELETE"])
def card_api_remove_exercise(slug):
    """Remove an exercise from this session entirely — ALL its sets, done ones too.
    (Swap keeps done sets; remove means the user wants the whole lift gone. The
    frontend's two-tap 'remove → sure?' confirm is the guard.)"""
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    session = get_session()
    try:
        ws = _load(session, ids)
        if not ws:
            return jsonify({"ok": False, "error": "not found"}), 404
        if ws.status in ("done", "abandoned", "deleted"):
            return jsonify({"ok": False, "error": "session closed"}), 409
        rows = session.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == slug).all()
        if not rows:
            return jsonify({"ok": False, "error": "not found"}), 404
        removed = len(rows)
        for r in rows:
            session.delete(r)
        session.commit()
        logger.info("CARD_REMOVE_EXERCISE user=%s session=%s exercise=%s removed=%s", ws.user_id, ws.id, slug, removed)
        return jsonify({"ok": True, "removed": removed, **build_state(session, ws)})
    finally:
        session.close()


@card_bp.route("/card/api/unit", methods=["POST"])
def card_api_unit():
    """Their card in pounds or kilograms: {"unit": "kg"} or {"unit": "lb"} (workouts/units.py). It is a choice about
    the person, not about this session, so a finished card takes it too. Answers like every other route: the state,
    now in that unit."""
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    from workouts import units
    d = request.get_json(silent=True) or {}
    unit = str(d.get("unit") or "").strip().lower()
    session = get_session()
    try:
        ws = _load(session, ids)
        owner = session.get(User, ws.user_id) if ws else None
        if not ws or owner is None or not units.enabled(owner):
            return jsonify({"ok": False, "error": "not found"}), 404
        if unit not in units.UNITS:
            return jsonify({"ok": False, "error": "unit is lb or kg"}), 400
        units.save(session, owner, unit)
        logger.info("CARD_UNIT user=%s session=%s unit=%s", ws.user_id, ws.id, unit)
        return jsonify({"ok": True, **build_state(session, ws)})
    finally:
        session.close()


@card_bp.route("/card/api/finish", methods=["POST"])
def card_api_finish():
    ids = _auth()
    if not ids:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    session = get_session()
    try:
        ws = _load(session, ids)
        if not ws:
            return jsonify({"ok": False, "error": "not found"}), 404
        already = ws.status == "done"
        user_id, session_id = ws.user_id, ws.id
    finally:
        session.close()
    # ONE close path for card and text: finish + bubble → done + summary text +
    # the legacy mirror (workouts row, split pointer, today confirmed). Live
    # 2026-09-14: the card's own finish skipped the mirror, so a card session
    # never moved the pointer.
    from workouts.session_ops import close_session
    from workouts.summary import summarize
    if not already:
        summary = close_session(session_id, via="card")
    else:
        session = get_session()
        try:
            summary = summarize(session, session.get(WorkoutSession, session_id))
        finally:
            session.close()
    session = get_session()
    try:
        ws = session.get(WorkoutSession, session_id)
        state = build_state(session, ws)
    finally:
        session.close()
    logger.info("CARD_FINISH user=%s session=%s volume=%s prs=%s", user_id, session_id, summary["volume_lb"], summary["pr_count"])
    return jsonify({"ok": True, "summary": summary, **state})
