"""
What a set of a card row is (CARD_ROW_KINDS_ENABLED).

Founder, 2026-12-27: "the normal traditional workout logging cards are for people who weight train, however, he
climbs, and then theres people who mostly run ... we want to make this adaptable and flexible to different goals and
workouts". A climber's goal, in his words (user 135): "freely do weighted pull ups. Finger dead hangs, arm lock offs".
None of the three fit a row that is a weight and a rep count: a pull-up with 45 lb added read as a 45 lb lift and was
summed into pounds lifted, and a hold was reps with "(sec)" written into its name ("60 reps x2" for a plank).

Not a mode per sport. A row has a kind, from a short fixed list, and everything that draws, sums or judges a set asks
here first:

    kind    a set is                                   reads as            counts toward lb moved
    load    weight x reps (the row there always was)   185 × 5             yes
    reps    reps only                                  12                  no
    added   weight added to a bodyweight move x reps   +45 × 5             no
    hold    seconds, with optional added weight        10 s, +20 · 10 s    no
    dist    a distance and a time (CARD_INTERVALS)     400 m in 1:32       no

and an optional detail, up to 40 characters shown small under the name ("20 mm edge", "90°, each side"). The detail
is display only. Code never reads meaning from it; it only asks whether two holds carry the same one.

A row with no kind stored (every row written before this, and every row of someone the build is off for) is read
exactly as before: weight x reps, or reps alone when nothing on it was planned with a weight. stored() tells the two
apart, and the old code paths run untouched for those rows.

Body weight is never part of a row: an `added` row carries what was added, not the total.
"""
from __future__ import annotations

KINDS = ("load", "reps", "added", "hold", "dist")
MAX_DETAIL = 40
MAX_HOLD_S = 600
MAX_DIST_S = 4 * 3600
MIN_DIST_M, MAX_DIST_M = 10.0, 100_000.0
MAX_WEIGHT = 2000.0
# What each kind is called where a person or the coach picks one.
NAMES = {"load": "weight × reps", "reps": "reps only", "added": "added weight × reps", "hold": "a timed hold",
         "dist": "a distance and a time"}


def enabled(user=None) -> bool:
    """Rows can have a kind for this person. Takes a user or an id."""
    import trial
    return trial.on("CARD_ROW_KINDS_ENABLED", user)


def intervals(user=None) -> bool:
    """Distance-and-time rows and the hold timer are on for them."""
    import trial
    return enabled(user) and trial.on("CARD_INTERVALS_ENABLED", user)


def offered(user=None) -> tuple:
    """The kinds this person's card may be given, in the order they are offered. Empty: the build is off for them."""
    if not enabled(user):
        return ()
    return KINDS if intervals(user) else tuple(k for k in KINDS if k != "dist")


# ─── reading a row ───────────────────────────────────────────────────────────

def stored(row) -> str | None:
    """The kind written on a set row, or None for a row that predates kinds (read the old way)."""
    k = getattr(row, "kind", None)
    return k if k in KINDS else None


def of(rows) -> str:
    """The kind the card draws one exercise's rows as: what is stored, else `load`, the row there always was (a
    weight and a rep count, both editable, whatever was planned)."""
    for r in rows or []:
        if stored(r):
            return stored(r)
    return "load"


def detail_of(rows) -> str:
    return next((d for d in (clean_detail(getattr(r, "detail", None)) for r in rows or []) if d), "")


MIN_REST, MAX_REST = 5, 600


def clean_rest(value) -> int | None:
    """A rest between sets as the coach passed it: a whole number of seconds from MIN_REST to MAX_REST. Anything else
    is no planned rest (never an error: a card is not held back over its rest)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v or v != int(v) or not (MIN_REST <= v <= MAX_REST):
        return None
    return int(v)


def rest_of(rows) -> int | None:
    """The rest planned between sets of an exercise, from its rows; None when none was."""
    return next((r for r in (clean_rest(getattr(x, "rest_seconds", None)) for x in rows or []) if r), None)


def rest_text(seconds) -> str:
    """A planned rest as the coach is shown it: 'rest 180 s'."""
    return f"rest {int(seconds)} s"


def timed(kind: str | None) -> bool:
    """The set's number is a time, not a rep count."""
    return kind in ("hold", "dist")


def did(row) -> bool:
    """A done set that carries the number its kind is measured in."""
    if not getattr(row, "done", False):
        return False
    return bool(row.actual_seconds) if timed(stored(row)) else bool(row.actual_reps)


def lb(row) -> float:
    """Pounds this done set adds to lb moved. Only a loaded lift moves pounds; nothing multiplies seconds by weight,
    and weight added to a bodyweight move is not a lift of that weight."""
    if stored(row) not in (None, "load") or not getattr(row, "done", False):
        return 0.0
    return float(row.actual_weight or 0) * int(row.actual_reps or 0)


def values(row, *, planned: bool = False) -> dict:
    """The numbers of a set as one dict: what they did, or (planned, or nothing done yet) what the card asks for."""
    def pick(a, p):
        v = getattr(row, p if planned else a, None)
        return v if (planned or v is not None) else getattr(row, p, None)
    return {"weight": pick("actual_weight", "planned_weight"), "reps": pick("actual_reps", "planned_reps"),
            "seconds": pick("actual_seconds", "planned_seconds"),
            "distance_m": pick("actual_distance_m", "planned_distance_m"), "detail": clean_detail(row.detail)}


# ─── how a set reads ─────────────────────────────────────────────────────────

def _g(v, unit: str = "lb") -> str:
    if unit != "lb":                     # a weight on file is pounds; their card may read kilograms (workouts/units.py)
        from workouts import units
        v = units.show(v or 0, unit)
    return f"{float(v or 0):g}"


def clock(seconds) -> str:
    """92 → '1:32', 3725 → '1:02:05'."""
    s = max(0, int(seconds or 0))
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def distance(metres, unit: str = "lb") -> str:
    """400 → '400 m', 1000 → '1 km', 1609.3 → '1 mi'. Miles for a whole number of quarter miles, and for a distance
    typed in miles on the card ('1.3 mi': stored as 2092.1472, never a whole number of metres). On a kilogram card
    (`unit`), whole hundreds of metres from a kilometre up read in kilometres ('2.3 km'). The card page's distance()
    follows the same rules."""
    m = float(metres or 0)
    quarters = round(m / 402.336)
    if quarters >= 2 and abs(m - quarters * 402.336) <= 1.0:
        return f"{quarters / 4:g} mi"
    if m >= 1000 and m % 500 == 0:
        return f"{m / 1000:g} km"
    miles = round(m / 16.09344) / 100
    if not m.is_integer() and m >= 160 and abs(m - miles * 1609.344) < 0.05:
        return f"{miles:g} mi"
    if unit == "kg" and m >= 1000 and m % 100 == 0:
        return f"{m / 1000:g} km"
    return f"{m:g} m"


def text(kind: str | None, weight=None, reps=None, seconds=None, distance_m=None, *, spaced: bool = False,
         detail=None, unit: str = "lb") -> str:
    """One set as the card, the summary and the PR line write it. `spaced`: '185 × 5' (the card) or '185×5'.
    `weight` is pounds; `unit` is what the reader's card is in (workouts/units.py), pounds unless told."""
    x = " × " if spaced else "×"
    if kind == "hold":
        s = f"{int(seconds or 0)} s"
        return f"+{_g(weight, unit)} · {s}" if (weight or 0) else s
    if kind == "dist":
        return (f"{distance(distance_m, unit)} in {clock(seconds)}" if (seconds or 0)
                else distance(distance_m, unit))
    if kind == "added":
        return f"+{_g(weight, unit)}{x}{int(reps or 0)}" if (weight or 0) else f"{int(reps or 0)}"
    if kind == "reps" or (kind is None and not (weight or 0)):
        return f"{int(reps or 0)}"          # a row that predates kinds reads as reps alone when it carried no weight
    return f"{_g(weight, unit)}{x}{int(reps or 0)}"


def set_text(row, *, planned: bool = False, spaced: bool = False, unit: str = "lb") -> str:
    v = values(row, planned=planned)
    return text(stored(row), v["weight"], v["reps"], v["seconds"], v["distance_m"], spaced=spaced, unit=unit)


def folded(texts: list[str]) -> str:
    """['10 s'] * 6 → '10 s ×6'; mixed sets are listed."""
    if not texts:
        return ""
    if len(texts) > 1 and len(set(texts)) == 1:
        return f"{texts[0]} ×{len(texts)}"
    return " · ".join(texts)


def last_text(rows, unit: str = "lb") -> str:
    """A whole earlier session of one exercise in one line, for the card's "last" under its name. Only the sets they
    did. A lift done at one weight names the weight once ('185 × 5, 5, 4'); other sets that are all the same fold
    ('10 s ×6'); anything else is listed set by set ('185 × 5, 195 × 3')."""
    rows = [r for r in rows or [] if did(r)]
    if not rows:
        return ""
    kind = stored(rows[0])
    vals = [values(r) for r in rows]
    texts = [text(kind, v["weight"], v["reps"], v["seconds"], v["distance_m"], spaced=True, unit=unit) for v in vals]
    weights = {float(v["weight"] or 0) for v in vals}
    if kind in (None, "load", "added") and len(texts) > 1 and len(weights) == 1 and weights != {0.0}:
        return ", ".join([texts[0]] + [str(int(v["reps"] or 0)) for v in vals[1:]])
    if len(set(texts)) == 1:
        return folded(texts)
    return ", ".join(texts)


def plan_text(kind: str | None, n_sets: int, weight=None, reps=None, seconds=None, distance_m=None) -> str:
    """A whole exercise's plan in a few characters, for a tool result: '4 sets of +35×5', '6 sets of 10 s'."""
    one = text(kind, weight, reps, seconds, distance_m)
    return f"{n_sets} set{'s' if n_sets != 1 else ''} of {one}"


# ─── what the coach and the card may ask for ─────────────────────────────────

def clean_detail(value) -> str:
    return " ".join(str(value or "").split())


def check(kind, *, weight=None, reps=None, seconds=None, distance_m=None, detail=None, allowed=KINDS) -> str | None:
    """Why these numbers cannot go on a row of this kind, in words that say what is allowed; None when they can."""
    if kind not in allowed:
        return "kind is one of " + ", ".join(f"{k} ({NAMES[k]})" for k in allowed)
    if weight is not None and not (0 <= float(weight) <= MAX_WEIGHT):
        return f"weight is 0 to {MAX_WEIGHT:g} lb, never negative"
    if detail is not None and len(clean_detail(detail)) > MAX_DETAIL:
        return f"detail is at most {MAX_DETAIL} characters (a few words under the name, like '20 mm edge')"
    if kind == "hold":
        if seconds is None:
            return "a hold needs seconds (1 to 600): how long each one is held"
        if not (1 <= int(seconds) <= MAX_HOLD_S):
            return f"seconds is 1 to {MAX_HOLD_S} for a hold"
    elif kind == "dist":
        if distance_m is None or not (MIN_DIST_M <= float(distance_m) <= MAX_DIST_M):
            return f"an interval needs distance_m, in metres ({MIN_DIST_M:g} to {MAX_DIST_M:g}; a mile is 1609)"
        if seconds is not None and not (1 <= int(seconds) <= MAX_DIST_S):
            return f"seconds, the target time for the distance, is 1 to {MAX_DIST_S}"
    else:
        if seconds is not None:
            return f"seconds goes with kind hold or dist; a {kind} row is counted in reps"
        if reps is not None and not (1 <= int(reps) <= 500):
            return "reps is 1 to 500"
    return None


# ─── which of two sets is better, and what counts as a PR ────────────────────

def rank(kind: str | None, v: dict) -> tuple:
    """Sort key: the set someone would call their best comes out highest."""
    w, r, s = float(v.get("weight") or 0), int(v.get("reps") or 0), int(v.get("seconds") or 0)
    if kind == "hold":
        return (w, s)
    if kind == "dist":
        return (-s,)
    if kind == "reps":
        return (r,)
    return (w, r)


def comparable(kind: str | None, a: dict, b: dict) -> bool:
    """Two sets that can be held against each other: holds with the same detail, intervals of the same distance."""
    if kind == "hold":
        return clean_detail(a.get("detail")).lower() == clean_detail(b.get("detail")).lower()
    if kind == "dist":
        return abs(float(a.get("distance_m") or 0) - float(b.get("distance_m") or 0)) < 0.5
    return True


def _at_least(kind, a: dict, b: dict) -> bool:
    """a is as good as b on every axis the kind is measured on."""
    ra, rb = rank(kind, a), rank(kind, b)
    return all(x >= y for x, y in zip(ra, rb))


def beaten(kind: str | None, new: dict, prior: list[dict], earlier_today: list[dict] = ()) -> dict | None:
    """The earlier set this one beats, or None when it is not a PR.

    A PR is a set that is at least as good as an earlier one on every measure and better on one, and that nothing
    earlier already matched:
      added  more added weight for at least as many reps, or more reps at the same added weight
      hold   a longer hold at the same detail with at least the same added weight
      dist   a faster time at the same distance
    The first time something is logged is a baseline, not a PR. `earlier_today`: this session's sets done before it,
    so three equal sets medal once."""
    if kind not in ("added", "hold", "dist"):
        return None
    if not rank(kind, new)[-1] and kind != "dist":
        return None
    if kind == "dist" and not int(new.get("seconds") or 0):
        return None
    before = [p for p in prior if comparable(kind, new, p)]
    today = [p for p in earlier_today if comparable(kind, new, p)]
    if any(_at_least(kind, p, new) for p in before + today):
        return None
    won = [p for p in before if _at_least(kind, new, p)]
    return max(won, key=lambda p: rank(kind, p)) if won else None


def pr_message(kind: str | None, new: dict, prev: dict, unit: str = "lb") -> str:
    """The card's line, in the shape it always had: '12 s is a PR 🎉 last time was 9 s.'"""
    me = text(kind, new.get("weight"), new.get("reps"), new.get("seconds"), new.get("distance_m"), spaced=True,
              unit=unit)
    was = (clock(prev.get("seconds")) if kind == "dist"
           else text(kind, prev.get("weight"), prev.get("reps"), prev.get("seconds"), prev.get("distance_m"),
                     spaced=True, unit=unit))
    return f"{me} is a PR 🎉 last time was {was}."
