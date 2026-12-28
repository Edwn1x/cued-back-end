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
    timer        a start button on hold rows that counts the hold down (CARD_INTERVALS_ENABLED).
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
    return kinds.intervals(user) and get(user).get("timer") is True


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


def _resolve(name: str, logged: list[tuple[str, str]]) -> dict:
    """An exercise name → the row it is on their card: one they have logged under that name, else the slug a card
    would give the name (it gets a best once they log it)."""
    from workouts.templates import slug_for_name
    # as the coach reads the row on the card it may carry its detail: "dead hang (20 mm edge)" is their dead hang
    bare = re.sub(r"\s*\([^()]*\)\s*$", "", str(name or ""))
    for want in dict.fromkeys((_norm(name), _norm(bare))):
        for slug, label in logged:
            if want and want in (_norm(label), _norm(slug)):
                return {"slug": slug, "label": label}
    clean = re.sub(r"\s+", " ", str(name).strip().lower())[:60]
    slug = slug_for_name(clean) or re.sub(r"[^a-z0-9]+", "_", clean).strip("_")[:40].strip("_")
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
        if names is not None:
            picked, seen = [], set()
            for n in names:
                item = _resolve(n, logged)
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


