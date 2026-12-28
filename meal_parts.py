"""A logged food is an amount eaten and the numbers for a known amount; code multiplies (MEAL_AMOUNTS_ENABLED).

Why. The coach used to hand log_meal one finished number per macro, having done the multiplication in its head.
In the 30 days to 2026-12-26, 119 calorie numbers were changed after they were logged, and 28 of those changes (24%)
were a clean half, double or triple: the number written was for one unit when several were eaten, or for the whole
when part was eaten. From production:

    raspberries, 12 oz (340 g)                       logged  64 cal   → 177   (a cup's number on a 340 g tub)
    fried eggs, 4 (2 per sandwich)                   logged 160 cal   → 320   (two eggs' number)
    roast turkey breast, 30% of ~5 oz eaten          logged 210 cal   →  63   (the whole portion's number)
    Hotpot fatty meat slices, 3 (~20 g each)         logged  65 cal   → 195   (one slice's number)

What this does. For the people it is on for, log_meal takes, per item:

    ate        how much they ate             '4 eggs' · '340 g' · '5 oz' (with share 0.3 when part was eaten)
    per        the amount the numbers are for '1 egg' · '100 g' · '4 oz' · '2 tbsp'; left out when the numbers
                                             are already for the amount in `ate` (a portion sized by eye)
    calories, protein_g, carbs_g, fat_g      for the `per` amount, as the coach has them
    basis      where they came from          left out for the coach's own estimate

(one short field each, and `per` only where there is one, so a logged food takes about as many words to write as
it did before. The first form of this, an `eaten` object and a `reference` object on every item, cost 65% more
words per food and two seconds on a photo turn, for no gain in accuracy: a plate sized by eye has no label to
multiply from. Code still reads that form.)

and code works out the four totals (reference × eaten ÷ reference amount), converting between grams, ounces and
pounds, and between cups, tablespoons, teaspoons, millilitres and fluid ounces. The amount and the reference are
kept on the row (meals.parts), so "it was 2, not 4" is one field (manage_log edit, `amount`) and all four numbers
follow, and the row says where its numbers came from (label, the maker's page, a reference table, their own
history, the dining menu, or the coach's own guess).

Two refusals, both physics and not wording: more than 9.5 calories in a gram (pure fat holds 9), and more grams of
protein, carbohydrate and fat than the food weighs. Either means the numbers are for a different amount than the
one named, which is the same mistake in another form.

Everyone else is offered the tool they had, and their rows carry no `parts`.

Measured, 2026-12-26 (scripts/meal_truth.py, the live coach over meals with known numbers). With every number
written in the text, the coach on Opus 5.5 multiplied correctly with this off (49 of 50 text meals; the one miss
was a case worded so that the food read as bought, not eaten) and with it on (50 of 50), six- and seven-item meals
included; gpt-6.2-sol got all ten it was given with this on. So the multiplication was not what went wrong
in a clean text, and the clean multiples in production are more likely an amount read wrong (one sandwich seen
where there were two) than a product worked out wrong. This does not make a logged number more accurate by itself.
What it was seen to change: all ten follow-up corrections were made as one field (`amount`, `share` or
`reference`) with the four totals following, where before each was four numbers and a description rewritten by
hand; a row says what its numbers are per and where they came from; and numbers that cannot be right are refused.
"""
from __future__ import annotations

import logging
import re

import trial

logger = logging.getLogger(__name__)

SWITCH = "MEAL_AMOUNTS_ENABLED"
MACROS = ("calories", "protein_g", "carbs_g", "fat_g")
BASES = ("label", "official", "menu", "reference", "history", "guess")
# Where a number came from, as the coach reads it back in its context.
BASIS_WORDS = {"label": "from the label", "official": "the maker's posted number", "menu": "from the menu",
               "reference": "a reference table", "history": "their own earlier log", "guess": "your own estimate"}

_GRAMS = {"g": 1.0, "gram": 1.0, "kg": 1000.0, "kilogram": 1000.0, "oz": 28.3495, "ounce": 28.3495,
          "lb": 453.592, "pound": 453.592}
_ML = {"ml": 1.0, "milliliter": 1.0, "millilitre": 1.0, "l": 1000.0, "liter": 1000.0, "litre": 1000.0,
       "cup": 240.0, "tbsp": 15.0, "tablespoon": 15.0, "tsp": 5.0, "teaspoon": 5.0, "fl oz": 29.5735,
       "floz": 29.5735, "fluid ounce": 29.5735}
_PLURALS = {"lbs": "lb", "ozs": "oz", "gs": "g", "mls": "ml", "tbsps": "tbsp", "tsps": "tsp"}
MAX_KCAL_PER_GRAM = 9.5


def on(user) -> bool:
    return trial.on(SWITCH, user)


# ─── units ───────────────────────────────────────────────────────────────────

def unit_key(unit) -> str:
    """A unit as written, in the form two units are compared in: 'Eggs' and 'egg', 'fl. oz' and 'fl oz'."""
    u = " ".join(re.sub(r"[.]", "", str(unit or "").lower()).split())
    u = _PLURALS.get(u, u)
    if u in _GRAMS or u in _ML:
        return u
    if len(u) > 2 and u.endswith("s") and not u.endswith("ss"):
        u = u[:-1]                                   # eggs, slices, ounces, cookies, glasses
    if u.endswith("ie"):
        u = u[:-2] + "y"                             # cookie(s) and berries meet at cooky, berry
    elif u.endswith(("sse", "che", "she", "xe", "oe")):
        u = u[:-1]                                   # glasse(s), sandwiche(s), boxe(s), potatoe(s)
    return u


def grams(amount: float, unit) -> float | None:
    """The weight in grams, when the unit is a weight."""
    k = unit_key(unit)
    return amount * _GRAMS[k] if k in _GRAMS else None


def millilitres(amount: float, unit) -> float | None:
    k = unit_key(unit)
    return amount * _ML[k] if k in _ML else None


def convert(amount: float, unit, to_unit) -> float | None:
    """`amount` of `unit`, in `to_unit`. None when the two cannot be compared (a cup against grams, a slice
    against an ounce): that needs to know the food, which the coach does and this does not."""
    a, b = unit_key(unit), unit_key(to_unit)
    if a == b:
        return amount
    for table in (_GRAMS, _ML):
        if a in table and b in table:
            return amount * table[a] / table[b]
    return None


# ─── one item ────────────────────────────────────────────────────────────────

def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


_NUMBER = re.compile(r"^\s*(?:~|≈|about|around|approx\.?|roughly)?\s*"
                     r"(?:(\d+)\s+(\d+)\s*/\s*(\d+)|(\d+)\s*/\s*(\d+)|(\d*\.?\d+))\s*(.*?)\s*$", re.I)


def quantity(text) -> tuple[float, str] | None:
    """A number and its unit as the coach writes them: '340 g' → (340.0, 'g'), '4 eggs' → (4.0, 'eggs'),
    '1 1/2 cups' → (1.5, 'cups'), '1/8 cup' → (0.125, 'cup'). None when it does not read as one."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text), ""
    m = _NUMBER.match(str(text or ""))
    if not m:
        return None
    whole, num, den, f_num, f_den, plain, unit = m.groups()
    try:
        if whole is not None:
            n = int(whole) + int(num) / int(den)
        elif f_num is not None:
            n = int(f_num) / int(f_den)
        else:
            n = float(plain)
    except (ValueError, ZeroDivisionError):
        return None
    return n, unit.strip(" .,")


FLAT_KEYS = ("ate", "per", "share", "basis", "filled_in")


def has_parts(item: dict) -> bool:
    return ("ate" in item or "per" in item
            or isinstance(item.get("eaten"), dict) or isinstance(item.get("reference"), dict))


def _nested(item: dict) -> tuple[dict | None, str | None]:
    """An item as the tool takes it (`ate`, `per`, the four numbers beside them) as the eaten / reference pair
    the rest of this module works on. An item already given as that pair passes through."""
    if isinstance(item.get("eaten"), dict) or isinstance(item.get("reference"), dict):
        return item, None
    name = (item.get("description") or "").strip()
    if item.get("ate") in (None, ""):
        return None, (f"error: '{name}' needs `ate` (how much they ate: '4 eggs', '340 g') beside `per` (the "
                      "amount the four numbers are for: '1 egg', '100 g'). Nothing was logged.")
    ate = quantity(item.get("ate"))
    # No `per`: the numbers are for exactly the amount in `ate` (the coach's own estimate of a plate, sized whole).
    per = ate if item.get("per") in (None, "") else quantity(item.get("per"))
    if ate is None:
        return None, (f"error: '{name}': `ate` is a number and a unit ('4 eggs', '340 g', '1.5 cups'); "
                      f"{item.get('ate')!r} does not read as one. Nothing was logged.")
    if per is None:
        return None, (f"error: '{name}': `per` is a number and a unit ('1 egg', '100 g', '2 tbsp'); "
                      f"{item.get('per')!r} does not read as one. Nothing was logged.")
    eaten = {"amount": ate[0], "unit": ate[1]}
    if item.get("share") is not None:
        eaten["share"] = item["share"]
    ref = {"amount": per[0], "unit": per[1] or ate[1], **{m: item.get(m) for m in MACROS},
           "basis": item.get("basis"), "filled_in": item.get("filled_in"), "source": item.get("source")}
    return {**item, "eaten": eaten, "reference": ref}, None


def _g(n: float) -> str:
    return f"{n:g}" if abs(n - round(n)) > 1e-9 else str(int(round(n)))


_FRACTIONS = ((1 / 8, "1/8"), (1 / 4, "1/4"), (1 / 3, "1/3"), (1 / 2, "1/2"), (2 / 3, "2/3"), (3 / 4, "3/4"))


def _amount(n: float, unit: str) -> str:
    """The number as it is said: a part of a cup, spoon or counted thing as a fraction ('1/8 cup', '1/2
    avocado'); a weight or volume stays a decimal ('0.5 oz')."""
    if 0 < n < 1 and grams(1, unit) is None and unit_key(unit) not in ("ml", "l", "liter", "litre", "milliliter", "millilitre"):
        for value, words in _FRACTIONS:
            if abs(n - value) < 0.006:
                return words
    return _g(n)


def _unit_words(amount: float, unit: str) -> str:
    """The unit as it reads after the number: more than one of a counted thing or a cup takes its plural
    ('2 pieces', '1.5 cups'); a weight or a spoon measure is left as written ('340 g', '2 tbsp')."""
    unit = str(unit).strip()
    low = unit.lower()
    if amount <= 1 or not low.isalpha() or low.endswith("s"):
        return unit
    if low != "cup" and (unit_key(low) in _GRAMS or unit_key(low) in _ML):
        return unit
    if low.endswith("y") and len(low) > 1 and low[-2] not in "aeiou":
        return unit[:-1] + "ies"
    if low.endswith(("x", "ch", "sh")):
        return unit + "es"
    return unit + "s"


def amount_words(eaten: dict) -> str:
    """'4 eggs', '340 g', '30% of 5 oz'."""
    words = f"{_amount(eaten['amount'], eaten['unit'])} {_unit_words(eaten['amount'], eaten['unit'])}".strip()
    share = eaten.get("share")
    if share is not None and share != 1:
        pct = share * 100
        return f"{_g(round(pct))}% of {words}" if abs(pct - round(pct)) < 0.5 else f"{pct:.0f}% of {words}"
    return words


def compute(eaten: dict, ref: dict) -> dict:
    """The four totals for `eaten` of a food whose numbers are `ref`. Blank numbers stay blank."""
    ate = eaten["amount"] * (eaten.get("share") or 1)
    factor = convert(ate, eaten["unit"], ref["unit"]) / ref["amount"]
    return {m: (None if ref.get(m) is None else int(round(ref[m] * factor))) for m in MACROS}


def check(item: dict, *, printed_only: bool = False) -> tuple[dict | None, str | None]:
    """(parts, error) for one item as the coach sent it. `parts` is what is kept on the row:
    {"label", "eaten": {amount, unit, share?}, "ref": {amount, unit, the four numbers, basis, source?}}.
    `printed_only`: a food-app diary screenshot, where a number that is not printed stays blank."""
    name = (item.get("description") or "").strip()
    item, err = _nested(item)
    if err:
        return None, err
    eaten, ref = item.get("eaten"), item.get("reference")
    if not isinstance(eaten, dict) or not isinstance(ref, dict):
        return None, (f"error: '{name}' needs both `ate` (how much they ate) and `per` (the amount the numbers "
                      "you have are for). Nothing was logged.")
    amount, r_amount = _num(eaten.get("amount")), _num(ref.get("amount"))
    unit, r_unit = str(eaten.get("unit") or "").strip(), str(ref.get("unit") or "").strip()
    if amount is None or amount <= 0 or not unit:
        return None, (f"error: '{name}': `ate` needs an amount above 0 and a unit ('4 eggs', '340 g'). "
                      "Nothing was logged.")
    if r_amount is None or r_amount <= 0 or not r_unit:
        return None, (f"error: '{name}': `per` needs the amount its numbers are for ('1 egg', '100 g', '2 tbsp') "
                      "and that unit. Nothing was logged.")
    share = eaten.get("share")
    if share is not None:
        share = _num(share)
        if share is None or not 0 < share <= 1:
            return None, (f"error: '{name}': share is the part of the amount they ate, between 0 and 1 "
                          "(0.5 for half). Nothing was logged.")
    if convert(amount, unit, r_unit) is None:
        return None, (f"error: '{name}': they ate {_g(amount)} {unit} and the numbers are for {_g(r_amount)} {r_unit}; "
                      "those two units cannot be compared here. Give both in the same unit (if a slice is about "
                      "30 g, either say what they ate in grams or give the numbers for 1 slice). Nothing was logged.")
    numbers = {}
    for m in MACROS:
        v = _num(ref.get(m))
        if v is not None and v < 0:
            return None, f"error: '{name}': {m} cannot be below 0. Nothing was logged."
        numbers[m] = v
    missing = [m for m in MACROS if numbers[m] is None]
    if missing and not printed_only:
        return None, (f"error: '{name}' needs calories, protein_g, carbs_g and fat_g for that amount (0 is fine); missing "
                      f"{', '.join(missing)}. A blank drops out of the day's totals. Nothing was logged.")
    basis = str(ref.get("basis") or "").strip().lower()
    if basis not in BASES:
        basis = "label" if printed_only else "guess"
    weight = grams(r_amount, r_unit)
    if weight:
        if numbers["calories"] is not None and numbers["calories"] / weight > MAX_KCAL_PER_GRAM:
            return None, (f"error: '{name}': {_g(numbers['calories'])} calories in {_g(r_amount)} {r_unit} is more than "
                          "pure fat holds (9 per gram), so those numbers are for a larger amount than that. Say the "
                          "amount they are really for (per 100 g? per serving of how many grams?). Nothing was logged.")
        solids = sum(numbers[m] or 0 for m in ("protein_g", "carbs_g", "fat_g"))
        if solids > weight * 1.05:
            return None, (f"error: '{name}': {_g(solids)} g of protein, carbohydrate and fat cannot fit in "
                          f"{_g(r_amount)} {r_unit}, so those numbers are for a larger amount than that. Say the amount "
                          "they are really for. Nothing was logged.")
    kept_eaten = {"amount": amount, "unit": unit}
    if share is not None and share != 1:
        kept_eaten["share"] = share
    kept_ref = {"amount": r_amount, "unit": r_unit, **numbers, "basis": basis}
    filled = ref.get("filled_in")
    if isinstance(filled, (list, tuple)):
        filled = [m for m in MACROS if m in filled]
        if filled:
            kept_ref["filled_in"] = filled
    source = " ".join(str(ref.get("source") or "").split())[:200]
    if source:
        kept_ref["source"] = source
    return {"label": name, "eaten": kept_eaten, "ref": kept_ref}, None


def resolve_items(items: list[dict], *, printed_only: bool = False) -> tuple[list[dict], str | None]:
    """The items of one log_meal call, each with its totals worked out. An item sent the old way (finished
    numbers, no `eaten`/`reference`) passes through untouched. (items, None) or ([], error): one bad item and
    nothing is logged, as with a missing macro."""
    out = []
    for it in items:
        if not has_parts(it):
            out.append(it)
            continue
        parts, err = check(it, printed_only=printed_only)
        if err:
            logger.info("MEAL_PARTS_REFUSED desc=%r why=%s", (it.get("description") or "")[:40], err[:120])
            return [], err
        done = {k: v for k, v in it.items() if k not in ("eaten", "reference", "source", *FLAT_KEYS, *MACROS)}
        done.update(compute(parts["eaten"], parts["ref"]))
        done["description"] = described(parts)
        done["_parts"] = parts
        out.append(done)
    return out, None


def described(parts: dict) -> str:
    """The row's description: the food, then the amount eaten ('fried eggs, 4 eggs')."""
    return f"{parts['label']}, {amount_words(parts['eaten'])}"


def per_words(ref: dict) -> str:
    """'90 cal per 1 egg', '52 cal per 100 g'."""
    cal = "?" if ref.get("calories") is None else _g(ref["calories"])
    return f"{cal} cal per {_g(ref['amount'])} {ref['unit']}"


def context_note(meal) -> str:
    """What a row with parts shows the coach beside its totals: what the numbers are built from."""
    parts = getattr(meal, "parts", None)
    if not isinstance(parts, dict) or not parts.get("ref"):
        return ""
    ref = parts["ref"]
    return f" [{per_words(ref)}, {BASIS_WORDS.get(ref.get('basis'), 'your own estimate')}]"


# ─── edits (manage_log) ──────────────────────────────────────────────────────

EDIT_KEYS = ("amount", "unit", "share", "reference")


def wants_edit(fields: dict) -> bool:
    return any(k in fields for k in EDIT_KEYS)


def apply_edit(row, fields: dict, audit: list, now_iso: str) -> tuple[dict, str | None]:
    """Change the amount eaten, the share, or the reference of a row that has parts, and set its four totals
    and its description from them. (applied, None) or ({}, error). Each number that moved is audited the way a
    direct edit is, so the row's history reads the same."""
    parts = getattr(row, "parts", None)
    if not isinstance(parts, dict) or not parts.get("eaten") or not parts.get("ref"):
        return {}, ("error: this row has no amount on file (it was logged as finished numbers), so `amount`, "
                    "`share`, `unit` and `reference` cannot be edited on it. Edit calories, protein_g, carbs_g "
                    "and fat_g instead. Nothing changed.")
    item = {"description": parts.get("label") or row.description,
            "eaten": dict(parts["eaten"]), "reference": dict(parts["ref"])}
    for k in ("amount", "unit", "share"):
        if k in fields:
            item["eaten"][k] = fields[k]
    if "amount" in fields and "share" not in fields:
        item["eaten"].pop("share", None)          # a new amount is the amount eaten, unless a share is given with it
    if isinstance(fields.get("reference"), dict):
        given = {k: v for k, v in fields["reference"].items() if v is not None}
        if "filled_in" not in given and item["reference"].get("filled_in"):
            # a number given again is a number they now have; the rest stay marked as filled in
            item["reference"]["filled_in"] = [m for m in item["reference"]["filled_in"] if m not in given]
        item["reference"].update(given)
    elif "reference" in fields:
        return {}, "error: `reference` is an object: {amount, unit, calories, protein_g, carbs_g, fat_g, basis}. Nothing changed."
    printed_only = getattr(row, "source", None) == "app"
    new, err = check(item, printed_only=printed_only)
    if err:
        return {}, err.replace("Nothing was logged.", "Nothing changed.")
    # A description given with the edit is the food's new name; the amount is still added by code.
    renamed = " ".join(str(fields.get("description") or "").split())
    new["label"] = renamed or parts.get("label")
    totals = compute(new["eaten"], new["ref"])
    applied = {}
    before = amount_words(parts["eaten"])
    after = amount_words(new["eaten"])
    if before != after:
        audit.append({"at": now_iso, "field": "amount", "old": before, "new": after})
        applied["amount"] = after
    if new["ref"] != parts["ref"]:
        audit.append({"at": now_iso, "field": "reference", "old": per_words(parts["ref"]), "new": per_words(new["ref"])})
        applied["reference"] = per_words(new["ref"])
    for m in MACROS:
        old = getattr(row, m)
        if totals[m] != old:
            audit.append({"at": now_iso, "field": m, "old": old, "new": totals[m]})
            setattr(row, m, totals[m])
            applied[m] = totals[m]
    if new.get("label"):
        desc = described(new)
        if desc != row.description:
            audit.append({"at": now_iso, "field": "description", "old": row.description, "new": desc})
            row.description = desc
    row.parts = new
    return applied, None


def after_direct_edit(row, fields: dict, audit: list, now_iso: str) -> None:
    """A finished number or the description was edited directly on a row with parts. The totals no longer follow
    from the amount, so the amount is dropped (audited); a new description stops being rebuilt from the label."""
    parts = getattr(row, "parts", None)
    if not isinstance(parts, dict):
        return
    if any(m in fields for m in MACROS):
        audit.append({"at": now_iso, "field": "parts", "old": f"{amount_words(parts['eaten'])} at {per_words(parts['ref'])}",
                      "new": None})
        row.parts = None
    elif "description" in fields:
        row.parts = {**parts, "label": None}


# ─── the tool, for the people this is on for ─────────────────────────────────

_ITEM = {
    "type": "object",
    "properties": {
        "description": {"type": "string",
                        "description": "the food and how it was made, WITHOUT the amount: 'fried eggs', 'white rice, "
                                       "cooked', 'Chomps original beef stick'. Code adds the amount."},
        "ate": {"type": "string",
                "description": "how much of it they ate, a number and a unit: '4 eggs', '340 g', '1.5 cups', '5 oz', "
                               "'1 bowl'. Units: g, oz, lb, cup, tbsp, tsp, ml, fl oz, or the thing counted."},
        "per": {"type": "string",
                "description": "the amount the four numbers below are for, whenever that is not the amount in `ate`: "
                               "a label's serving, a table's 100 g, one of a counted thing ('1 egg', '100 g', "
                               "'2 tbsp', '4 oz'). Same kind of unit as `ate` (a weight with a weight, a count with "
                               "the same thing counted). Leave out when the numbers are already for exactly the "
                               "amount in `ate` (your own estimate of a portion, a whole item with one posted number)."},
        "calories": {"type": "number", "description": "for the `per` amount as you have it, never scaled by you; "
                                                      "with no `per`, for the amount in `ate`"},
        "protein_g": {"type": "number"}, "carbs_g": {"type": "number"}, "fat_g": {"type": "number"},
        "share": {"type": "number",
                  "description": "only when they ate PART of `ate`: the part, 0 to 1 (0.5 for half, 0.3 for 'about "
                                 "30%'). Leave out when they ate all of it."},
        "basis": {"type": "string", "enum": list(BASES),
                  "description": "where the four numbers come from, when it is not your own estimate: label (printed "
                                 "on the package, menu board or receipt, in a photo or quoted by them) | official "
                                 "(the maker's or restaurant's own posted number, found by search) | menu (the "
                                 "dining hall menu) | reference (a food reference table) | history (their own "
                                 "earlier log). Leave out for your own estimate of what the food holds."},
        "filled_in": {"type": "array", "items": {"type": "string", "enum": list(MACROS)},
                      "description": "when the label, page or their words gave only some of the four numbers and "
                                     "you filled in the rest: the ones you filled in (['carbs_g', 'fat_g'])"},
        "portion_guessed": {"type": "boolean",
                            "description": "true when you sized `ate` by eye (a photo, 'a bowl of'), not from an "
                                           "amount they stated or a printed one"},
        "saw_similar": {"type": "array", "items": {"type": "integer"},
                        "description": "ids of similar already-logged meals you saw and judged to be a distinct serving"},
        "eaten_at_hint": {"type": "string", "description": "this item's own time cue when it differs from the call's"},
    },
    "required": ["description", "ate", "calories", "protein_g", "carbs_g", "fat_g"],
}

LOG_MEAL_TOOL = {
    "name": "log_meal",
    "description": (
        "Log food the user reports eating, one entry in `items` per food. For each you say what it was, how much "
        "of it they ate (`ate`), and the four numbers you have. When those numbers are for some other amount (a "
        "label's serving, 100 g, one egg), say which in `per` and code multiplies: pass them as you have them and "
        "never scale them yourself. Four fried eggs at 90 calories an egg: ate '4 eggs', per '1 egg', calories 90. "
        "340 g of raspberries off a tub that says 52 calories per 100 g: ate '340 g', per '100 g', calories 52. "
        "About a third of a 5 oz portion, the package giving 140 calories per 4 oz: ate '5 oz', share 0.33, per "
        "'4 oz', calories 140. When the numbers are already for what they ate (your estimate of the chicken on a "
        "plate: ate '5 oz', calories 230; a restaurant bowl with one posted number: ate '1 bowl'), leave `per` "
        "out. `ate` and `per` have to be the same kind of unit; if the numbers you have are per 100 g and all you "
        "know is 'a cup', give `ate` as the grams you take a cup of that food to be and set portion_guessed. All "
        "four numbers go in every item (0 is fine); "
        "an item missing one is refused, because a blank drops out of the day's totals. `basis` says where the "
        "four numbers came from when that is not your own estimate, and portion_guessed says the amount was sized "
        "by eye; the result tells you which amounts were guessed and how much of the meal rests on each. "
        "READ-BEFORE-WRITE: first check 'TODAY'S LOGGED MEALS' in your context. If this is the "
        "SAME serving already logged, do NOT log it again — reference the existing entry instead. If it's a "
        "genuine SECOND serving of something similar, log it and set saw_similar to the id(s) of the similar "
        "entries you saw. If you're unsure whether it's a repeat, ask one short question before logging. A "
        "screenshot of THEIR food-app diary: pass from_app (the app id), and for each line ate '1 entry', the "
        "printed numbers and basis label; a number the screenshot doesn't show is left out, "
        "never filled with a guess; code refuses to add a second row for a meal slot you already estimated and "
        "tells you which row to manage_log-edit instead. A meal from an EARLIER day ('last night's dinner', "
        "'yesterday I had…'): pass `date` ('yesterday' or YYYY-MM-DD) so it lands on that day. A TIME cue for today "
        "('before my run', 'this morning', 'at 1', 'an hour ago'): pass it VERBATIM as `eaten_at_hint`; code turns "
        "it into the clock time, so never work the time out yourself or put it in the description. To correct an "
        "amount later ('it was 2, not 4', 'only ate half'), manage_log edit that id with `amount` or `share`; code "
        "sets all four numbers again."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "items": {"type": "array", "description": "the foods eaten together, one entry each", "items": _ITEM},
            "date": {"type": "string", "description": "'yesterday' or 'YYYY-MM-DD' when the meal was NOT today (default today)"},
            "eaten_at_hint": {"type": "string",
                              "description": "WHEN they ate it, in their own words or a local 'HH:MM' — "
                                             "'before my run', 'after the gym', 'this morning', 'at lunch', "
                                             "'2:30pm', 'an hour ago', 'last night'. Code resolves it; omit "
                                             "when they ate it just now. Applies to every item unless an "
                                             "item carries its own."},
            "from_app": {"type": "string",
                         "description": "the numbers are printed in a screenshot of THEIR food-app diary: "
                                        "myfitnesspal | mynetdiary | cronometer | loseit | macrofactor | other"},
            "slot": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"],
                     "description": "with from_app: the meal slot the screenshot labels (default: from the clock)"},
        },
        "required": ["items"],
    },
}

# What manage_log's `fields` adds for a meal that has an amount on file.
MANAGE_LOG_FIELDS_NOTE = (
    " A meal logged with an amount (its line in your context shows what its numbers are per): to correct how much "
    "they ate, edit `amount` (and `unit` if that changed) or `share` (the part eaten, 0 to 1); to correct what the "
    "food holds, edit `reference` ({amount, unit, calories, protein_g, carbs_g, fat_g, basis}, only what changed). "
    "Code works the four totals out again, so do not edit calories or protein on such a row yourself. A "
    "`description` sent with it is the food's name, without the amount."
)


def tool(user, classic: dict) -> dict:
    """log_meal as this person is offered it."""
    return LOG_MEAL_TOOL if on(user) else classic


def manage_log_tool(user, classic: dict) -> dict:
    """manage_log as this person is offered it: the same tool, its `fields` saying how an amount is corrected."""
    if not on(user):
        return classic
    import copy
    t = copy.deepcopy(classic)
    t["input_schema"]["properties"]["fields"]["description"] += MANAGE_LOG_FIELDS_NOTE
    return t
