"""A reference number for the food being logged, held here and answered at once (FOOD_REFERENCE_ENABLED).

Why. What a food holds per gram is a fact with a published answer, and the coach was mostly writing it from
memory: of 158 turns that logged food in the two weeks to 2026-12-26, 8 asked USDA (5%) and 111 (70%) looked
nothing up. The USDA look-up is a call to their API of about a second, limited per hour, so the rule was to climb
to it only when needed. And every number the coach did find for a named brand (a web search on a quarter of meal
turns) was written into one row and thrown away: the next person to eat the same bar paid for the search again.

What this holds.

  the table      assets/food_reference.json.gz: 13,500 USDA foods (Foundation, SR Legacy, and the survey table of
                 foods as eaten, mixed dishes included), each with calories, protein, carbohydrate and fat per
                 100 g and its household measures in grams ("1 cup, cooked" = 163 g). Built by
                 scripts/build_food_reference.py; read into memory on first use. No network.
  known foods    a table of the numbers the coach has logged from a label or a maker's own page
                 (basis label / official on a log_meal item), shared by everyone: the name, the amount the
                 numbers are for, the four numbers, where they came from and how often they have been logged.
                 Only a food and its printed numbers; nothing about who ate it.

What it does with them.

  food_reference (a tool, in place of usda_food_lookup for the people this is on for): the known foods and the
                 table's entries for a food, with the measures that turn a cup or an egg into grams.
  after a log    an item logged on the coach's own estimate is compared with what the table says for that amount
                 of that food, and with a known food of the same name. Where they are far apart the result says
                 so, as a fact; the coach decides what to do with it. Only where the name is unmistakable (every
                 word of it is in the table's entry, and the entry is about that food) and the entries agree
                 with each other; otherwise it says nothing.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone

import config
import trial
import meal_parts

logger = logging.getLogger(__name__)

SWITCH = "FOOD_REFERENCE_ENABLED"
_ASSET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "food_reference.json.gz")
KINDS = {"F": "USDA Foundation", "L": "USDA SR Legacy", "S": "USDA survey"}

MAX_RESULTS = 5
MAX_KNOWN = 3
MAX_MEASURES_SHOWN = 4
# After a log: how far the logged number may sit from the table's range before it is said.
FAR_SHARE = 0.25            # outside the range by more than a quarter, for an amount given as a weight
FAR_SHARE_MEASURED = 0.4    # by more than four tenths for a cup or a counted thing (an egg, a piece: sizes differ)
FAR_MIN_CAL = 40            # and by at least this many calories
VAGUE_SPREAD = 2.5          # the entries themselves differ by more than this: the name is too loose to compare
KNOWN_CACHE_S = 60

_STOP = frozenset("a an the of with and or in on to as at by for from ns nfs not specified further all type types "
                  "made added no kind any style".split())
_WORD = re.compile(r"[a-z]+")
_lock = threading.Lock()
_foods: list | None = None
_index: dict[str, list[int]] | None = None


def on(user) -> bool:
    return trial.on(SWITCH, user)


# ─── words ───────────────────────────────────────────────────────────────────

def _word(w: str) -> str:
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("oes"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def words(text: str) -> frozenset[str]:
    """The words of a food's name that say what it is, each in one form (eggs and egg, berries and berry)."""
    return frozenset(_word(w) for w in _WORD.findall((text or "").lower()) if w not in _STOP and len(w) > 1)


# ─── the table ───────────────────────────────────────────────────────────────

class Food:
    __slots__ = ("id", "name", "kind", "calories", "protein_g", "carbs_g", "fat_g", "measures", "words", "head")

    def __init__(self, row):
        self.id, self.name, self.kind = row[0], row[1], row[2]
        self.calories, self.protein_g, self.carbs_g, self.fat_g = row[3], row[4], row[5], row[6]
        self.measures = [(m[0], float(m[1])) for m in row[7]]
        self.words = words(self.name)
        self.head = words(self.name.split(",")[0])

    def per_100g(self) -> str:
        return (f"{self.calories} cal, {self.protein_g:g} g protein, {self.carbs_g:g} g carbs, "
                f"{self.fat_g:g} g fat per 100 g")


def _load() -> tuple[list, dict]:
    global _foods, _index
    if _foods is None:
        with _lock:
            if _foods is None:
                t0 = time.time()
                with gzip.open(_ASSET, "rb") as f:
                    foods = [Food(r) for r in json.loads(f.read())]
                index: dict[str, list[int]] = {}
                for i, food in enumerate(foods):
                    for w in food.words:
                        index.setdefault(w, []).append(i)
                _index, _foods = index, foods
                logger.info("FOOD_REFERENCE_LOADED foods=%d ms=%d", len(foods), int((time.time() - t0) * 1000))
    return _foods, _index


_KIND_ORDER = {"F": 0, "S": 1, "L": 2}


def _scored(query: str) -> list[tuple]:
    """Every entry sharing a word with the query: (share of the query's words it has, it is about that food,
    words it has beyond the query, entry)."""
    q = words(query)
    if not q:
        return []
    foods, index = _load()
    seen: set[int] = set()
    for w in q:
        seen.update(index.get(w, ()))
    out = []
    for i in seen:
        food = foods[i]
        have = len(q & food.words)
        out.append((have / len(q), food.head <= q, len(food.words - q), food))
    return out


def search(query: str, limit: int = MAX_RESULTS) -> list[Food]:
    """The table's entries for a food, best first: the most of the query's words, then entries about that food
    (their leading name is in the query), then the plainest entry."""
    rows = [r for r in _scored(query) if r[0] >= 0.5]
    rows.sort(key=lambda r: (-r[0], not r[1], r[2], _KIND_ORDER.get(r[3].kind, 9), len(r[3].name)))
    return [r[3] for r in rows[:limit]]


def unmistakable(query: str) -> list[Food]:
    """The entries that are plainly this food: every word of the name is in the entry and the entry's leading
    name is in the query. The plainest ones only (an entry with more words is a more particular food). None for
    a name with a number in it ("ground beef 96/4", "2% milk"): the number makes it a particular food, and the
    words alone cannot tell which."""
    if re.search(r"\d", query or ""):
        return []
    rows = [r for r in _scored(query) if r[0] == 1 and r[1]]
    if not rows:
        return []
    least = min(r[2] for r in rows)
    rows = [r for r in rows if r[2] == least]
    rows.sort(key=lambda r: (r[2], _KIND_ORDER.get(r[3].kind, 9)))
    return [r[3] for r in rows[:8]]


_MEASURE = re.compile(r"^\s*(\d+(?:\.\d+)?(?:\s*/\s*\d+)?)\s+(.*)$")


def _measure_parts(label: str) -> tuple[float, str] | None:
    m = _MEASURE.match(label)
    if not m:
        return None
    num = m.group(1)
    try:
        n = (float(num.split("/")[0]) / float(num.split("/")[1])) if "/" in num else float(num)
    except (ValueError, ZeroDivisionError):
        return None
    return (n, m.group(2).strip().lower()) if n > 0 else None


def grams_of(food: Food, amount: float, unit: str) -> float | None:
    """`amount` of `unit` of this food in grams: a weight as it is, a millilitre-kind or a counted thing by the
    entry's own measures ("1 cup, cooked" = 163 g, "1 egg" = 50 g). None when the entry has no such measure."""
    g = meal_parts.grams(amount, unit)
    if g is not None:
        return g
    key = meal_parts.unit_key(unit)
    for label, grams in food.measures:
        parts = _measure_parts(label)
        if not parts:
            continue
        n, rest = parts
        first = re.split(r"[,(]", rest)[0].strip()
        named = first if first.startswith("fl oz") else (first.split() or [""])[0]
        if meal_parts.unit_key(named) == key:
            return grams / n * amount
    # a cup against an entry that only gives tablespoons, and the like
    ml = meal_parts.millilitres(amount, unit)
    if ml is not None:
        for label, grams in food.measures:
            parts = _measure_parts(label)
            if parts:
                per = meal_parts.millilitres(parts[0], re.split(r"[,(]", parts[1])[0].strip())
                if per:
                    return grams / per * ml
    return None


# ─── known foods: numbers already read off a label or a maker's page ─────────

_known_cache: tuple[float, list] | None = None


def _key(name: str) -> str:
    return " ".join(sorted(words(name)))[:300]


def remember_known(parts: dict) -> bool:
    """Keep a logged item's reference when it came off a label or the maker's own page. One row per food and
    unit; the same numbers again count as one more logging, different numbers replace them (the newer reading
    is the one in front of the coach). Never raises."""
    try:
        ref = parts.get("ref") or {}
        name = (parts.get("label") or "").strip()
        if ref.get("basis") not in ("label", "official") or not name:
            return False
        # only what the label or page itself gave is kept: a number the coach filled in beside it is left blank
        filled = set(ref.get("filled_in") or ())
        nums = {m: (None if m in filled or ref.get(m) is None else float(ref[m])) for m in meal_parts.MACROS}
        if nums["calories"] is None:
            return False
        key, unit = _key(name), meal_parts.unit_key(ref["unit"])[:40]
        if not key:
            return False
        from models import KnownFood, get_session
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        session = get_session()
        try:
            row = session.query(KnownFood).filter(KnownFood.key == key, KnownFood.unit_key == unit).first()
            scale = 1.0
            if row is not None and row.amount:
                scale = row.amount / float(ref["amount"])
            same = row is not None and all(
                getattr(row, m) is None or nums[m] is None
                or abs(getattr(row, m) - nums[m] * scale) <= max(1.0, 0.05 * abs(getattr(row, m)))
                for m in meal_parts.MACROS)
            if same:
                row.times = (row.times or 1) + 1
                row.last_at = now
                for m in meal_parts.MACROS:              # a later reading that has a number this row lacked
                    if getattr(row, m) is None and nums[m] is not None:
                        setattr(row, m, nums[m] * scale)
            else:
                if row is None:
                    row = KnownFood(key=key, unit_key=unit, first_at=now)
                    session.add(row)
                else:
                    logger.info("KNOWN_FOOD_CHANGED key=%r was=%s/%s now=%s/%s", key, row.calories, row.amount,
                                ref["calories"], ref["amount"])
                row.name, row.amount, row.unit = name[:200], float(ref["amount"]), str(ref["unit"])[:40]
                row.calories, row.protein_g, row.carbs_g, row.fat_g = (nums[m] for m in meal_parts.MACROS)
                row.basis, row.source = ref["basis"], (ref.get("source") or None)
                row.times, row.last_at = 1, now
            session.commit()
        finally:
            session.close()
        global _known_cache
        _known_cache = None
        return True
    except Exception as e:  # noqa: BLE001 — the meal is already logged
        logger.warning("KNOWN_FOOD_SAVE_FAILED err=%s", e)
        return False


def _known_rows() -> list:
    global _known_cache
    now = time.time()
    if _known_cache is not None and now - _known_cache[0] < KNOWN_CACHE_S:
        return _known_cache[1]
    from models import KnownFood, get_session
    session = get_session()
    try:
        rows = [{"name": r.name, "words": frozenset((r.key or "").split()), "amount": r.amount, "unit": r.unit,
                 "calories": r.calories, "protein_g": r.protein_g, "carbs_g": r.carbs_g, "fat_g": r.fat_g,
                 "basis": r.basis, "source": r.source, "times": r.times or 1, "last_at": r.last_at}
                for r in session.query(KnownFood).order_by(KnownFood.last_at.desc()).limit(5000).all()]
    finally:
        session.close()
    _known_cache = (now, rows)
    return rows


def known(query: str, limit: int = MAX_KNOWN, *, same_food: bool = False) -> list[dict]:
    """Known foods for a name. `same_food`: only one whose name is this name (the same words, give or take
    one), for the comparison after a log; otherwise any that holds most of the query's words."""
    q = words(query)
    if not q:
        return []
    try:
        rows = _known_rows()
    except Exception as e:  # noqa: BLE001
        logger.warning("KNOWN_FOOD_READ_FAILED err=%s", e)
        return []
    out = []
    for r in rows:
        w = r["words"]
        if not w:
            continue
        both = len(q & w)
        if same_food:
            ok = both / len(q | w) >= 0.75 and both >= min(2, len(q))
        else:
            ok = both / len(q) >= 0.6 or both / len(w) == 1
        if ok:
            out.append((both / len(q | w), r))
    out.sort(key=lambda p: (-p[0], -p[1]["times"]))
    return [r for _s, r in out[:limit]]


def _known_line(r: dict) -> str:
    g = meal_parts._g
    where = "label" if r["basis"] == "label" else "the maker's own page"
    when = f", last {r['last_at']:%b %-d}" if r.get("last_at") else ""
    times = f", logged {r['times']} times" if r["times"] > 1 else ""
    numbers = [f"{g(r['calories'])} cal"] + [f"{g(r[m])} g {word}" for m, word in (
        ("protein_g", "protein"), ("carbs_g", "carbs"), ("fat_g", "fat")) if r.get(m) is not None]
    return (f"{r['name']}: {', '.join(numbers)} per {g(r['amount'])} {r['unit']} "
            f"(read off {where}{when}{times})")


# ─── the tool ────────────────────────────────────────────────────────────────

FOOD_REFERENCE_TOOL = {
    "name": "food_reference",
    "description": (
        "What a food holds, from two places held here, answered at once. First, numbers already read off a label "
        "or a maker's own page when someone logged that brand or packaged product before (ask here before you "
        "search the web for a named product: the answer may already be on file). Second, USDA's reference tables "
        "for generic foods and common dishes (plain chicken breast, cooked white rice, a fried egg, pho, a pork "
        "tamale), per 100 g, with household measures in grams (what a cup, an egg or a slice of that food weighs), "
        "which is how 'about a cup' becomes a weight. Use what it returns as the four numbers and the `per` of a "
        "log_meal item (basis reference, or label / official for a known food). It returns candidates; pick the one that is the "
        "food they ate, and say it is your basis only when you used it. Nothing found means estimate as usual. "
        "Where your instructions name usda_food_lookup, this is that tool: it answers from the same tables, and "
        "asks USDA's own search when nothing here matches."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"query": {"type": "string",
                                 "description": "the food, plainly: 'white rice cooked', 'fried egg', 'Chomps "
                                                "original beef stick'"}},
        "required": ["query"],
    },
}


def lookup_text(query: str) -> str | None:
    """The tool's answer from what is held here, or None when nothing is."""
    lines = []
    found = known(query)
    if found:
        lines.append("already read off a label or a maker's page:")
        lines += [f"- {_known_line(r)}" for r in found]
    foods = search(query)
    if foods:
        lines.append("USDA reference entries (per 100 g):")
        for f in foods:
            measures = "; ".join(f"{label} = {grams:g} g" for label, grams in f.measures[:MAX_MEASURES_SHOWN])
            lines.append(f"- {f.name} ({KINDS.get(f.kind, 'USDA')}): {f.per_100g()}" + (f" · {measures}" if measures else ""))
    return "\n".join(lines) if lines else None


def handle_food_reference(user_id: int, tool_input: dict, *, message_id=None) -> str:
    query = (tool_input.get("query") or "").strip()
    if not query:
        return "error: query required"
    try:
        text = lookup_text(query)
    except Exception as e:  # noqa: BLE001 — a look-up adds information or gets out of the way
        logger.warning("FOOD_REFERENCE_FAILED user=%s q=%r err=%s", user_id, query, e)
        text = None
    logger.info("FOOD_REFERENCE user=%s q=%r found=%s", user_id, query[:60], bool(text))
    from agent_tools import _logged_rows_overlapping, handle_usda_food_lookup
    if text is None:
        # Nothing held here: USDA's own search, as before (it knows spellings this table's words do not).
        if getattr(config, "USDA_LOOKUP_TOOL_ENABLED", False) and getattr(config, "USDA_API_KEY", ""):
            return handle_usda_food_lookup(user_id, {"query": query}, message_id=message_id)
        return f"nothing on file for '{query}' — estimate as usual"
    return "ok:\n" + text + _logged_rows_overlapping(user_id, query)


def tools_for(user, tools: list) -> list:
    """Their tool list with food_reference in the place of usda_food_lookup (or at the end when that is off)."""
    if not on(user):
        return tools
    out, placed = [], False
    for t in tools:
        if isinstance(t, dict) and t.get("name") == "usda_food_lookup":
            out.append(FOOD_REFERENCE_TOOL)
            placed = True
        else:
            out.append(t)
    if not placed:
        out.append(FOOD_REFERENCE_TOOL)
    return out


# ─── after a log ─────────────────────────────────────────────────────────────

def _range(values: list[float]) -> str:
    lo, hi = round(min(values)), round(max(values))
    return f"{lo}" if lo == hi else f"{lo} to {hi}"


def after_log(parts: dict, totals: dict) -> str | None:
    """One sentence for the log_meal result when an item logged on the coach's own estimate sits far from what
    is held here for that amount of that food. None when it is close, or when there is nothing sure to compare
    it with. Never raises."""
    try:
        ref, eaten = parts.get("ref") or {}, parts.get("eaten") or {}
        if ref.get("basis") not in ("guess", "reference") or totals.get("calories") is None:
            return None
        name = parts.get("label") or ""
        logged = totals["calories"]
        ate = eaten["amount"] * (eaten.get("share") or 1)

        for k in known(name, 1, same_food=True):
            same_unit = meal_parts.convert(ate, eaten["unit"], k["unit"])
            if same_unit is None:
                continue
            want = k["calories"] * same_unit / k["amount"]
            if abs(logged - want) > max(FAR_MIN_CAL, FAR_SHARE * want):       # the same product: a quarter, whatever the unit
                return (f"'{name}' is logged at {logged} cal on your own estimate. On file from an earlier "
                        f"reading: {_known_line(k)}, which comes to {round(want)} cal for this amount.")
            return None

        if ref.get("basis") != "guess":
            return None
        cal, pro, used = [], [], []
        for food in unmistakable(name):
            g = grams_of(food, ate, eaten["unit"])
            if g is None:
                continue
            cal.append(food.calories * g / 100)
            pro.append(food.protein_g * g / 100)
            used.append(food.name)
        if not cal or min(cal) <= 0 or max(cal) / min(cal) > VAGUE_SPREAD:
            return None
        lo, hi = min(cal), max(cal)
        gap = (lo - logged) if logged < lo else (logged - hi) if logged > hi else 0
        edge = lo if logged < lo else hi
        far = FAR_SHARE if meal_parts.grams(1, eaten["unit"]) is not None else FAR_SHARE_MEASURED
        if gap <= max(FAR_MIN_CAL, far * edge):
            return None
        names = "; ".join(used[:2]) + (f"; and {len(used) - 2} more" if len(used) > 2 else "")
        return (f"'{name}' is logged at {logged} cal and {totals.get('protein_g') or 0} g protein on your own "
                f"estimate. USDA's entries for that food ({names}) come to {_range(cal)} cal and {_range(pro)} g "
                f"protein for {meal_parts.amount_words(eaten)}.")
    except Exception as e:  # noqa: BLE001
        logger.warning("FOOD_REFERENCE_AFTER_LOG_FAILED err=%s", e)
        return None
