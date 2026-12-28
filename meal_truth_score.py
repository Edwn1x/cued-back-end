"""How far the coach's logged numbers are from the true ones, over a set of meals with known truth.

Why this exists. On 2026-12-26 a read of production showed that nothing measured the accuracy of a meal estimate:
no food-app comparison had ever been recorded, and the only signal was what got corrected afterwards (about one row
in nine, by a median of 38%, up as often as down, and a quarter of those by a clean half, double or triple). A
change to how meals are estimated could not be shown to help. This scores one run of the coach over a truth set
(tests/tier2/test_meal_truth.py makes the run, scripts/meal_truth.py drives it), so two runs can be compared.

A case's result is what the live run wrote down:

    {"id", "kind", "truth": {"calories", "protein_g", "carbs_g"?, "fat_g"?},
     "logged": bool, "total": {"calories", "protein_g", "carbs_g", "fat_g"}, ...}

Errors are a share of the truth: +0.25 means the coach logged a quarter more than was eaten. A number whose truth
is too small to divide by (olive oil has no protein) is left out of that number's figures, not counted as right.
A case where nothing was logged is counted, and left out of the error figures.

No model, no database, no network: plain arithmetic, tested in tests/tier1/test_meal_truth_score.py.
"""
from __future__ import annotations

import statistics

FIELDS = ("calories", "protein_g", "carbs_g", "fat_g")
# Below this much truth a percent is noise (1 g of protein logged as 2 is not "100% off" in any way that matters).
MIN_TRUTH = {"calories": 20.0, "protein_g": 3.0, "carbs_g": 3.0, "fat_g": 3.0}

# The arithmetic failure the stated cases exist to catch: the number is right per piece and wrong in total. Logged
# half, double, triple, a third, one and a half times, or two thirds of the truth (the last is "6 of 9" logged as 4).
MULTIPLES = (("half", 0.5), ("double", 2.0), ("triple", 3.0), ("a third", 1 / 3), ("one and a half", 1.5),
             ("two thirds", 2 / 3))
MULTIPLE_TOLERANCE = 0.03


def error(logged, truth, field: str = "calories"):
    """(logged - truth) / truth, or None when there is nothing to compare."""
    if logged is None or truth is None:
        return None
    try:
        logged, truth = float(logged), float(truth)
    except (TypeError, ValueError):
        return None
    if truth < MIN_TRUTH.get(field, 1.0):
        return None
    return (logged - truth) / truth


def clean_multiple(logged, truth):
    """The name of the clean multiple of the truth that was logged ("half", "double", ...), or None."""
    try:
        logged, truth = float(logged), float(truth)
    except (TypeError, ValueError):
        return None
    if truth < MIN_TRUTH["calories"] or logged <= 0:
        return None
    ratio = logged / truth
    for name, m in MULTIPLES:
        if abs(ratio - m) <= MULTIPLE_TOLERANCE * m:
            return name
    return None


def score_case(result: dict) -> dict:
    """One case: the errors per number, and the clean multiple if the calories are one."""
    truth = result.get("truth") or {}
    total = result.get("total") or {}
    logged = bool(result.get("logged"))
    out = {"id": result.get("id"), "kind": result.get("kind") or "other", "logged": logged,
           "truth": {f: truth.get(f) for f in FIELDS if truth.get(f) is not None},
           "total": {f: total.get(f) for f in FIELDS} if logged else {},
           "errors": {}, "multiple": None}
    if not logged:
        return out
    for f in FIELDS:
        e = error(total.get(f), truth.get(f), f)
        if e is not None:
            out["errors"][f] = e
    out["multiple"] = clean_multiple(total.get("calories"), truth.get("calories"))
    return out


def _figures(errors: list[float]) -> dict | None:
    if not errors:
        return None
    sizes = [abs(e) for e in errors]
    n = len(errors)
    return {"n": n,
            "median_abs": statistics.median(sizes),
            "mean_abs": sum(sizes) / n,
            "within_10": sum(1 for s in sizes if s <= 0.10) / n,
            "within_20": sum(1 for s in sizes if s <= 0.20) / n,
            "median_signed": statistics.median(errors)}


def summarize(scored: list[dict]) -> dict:
    """The figures for a list of scored cases."""
    logged = [c for c in scored if c["logged"]]
    out = {"cases": len(scored), "logged": len(logged),
           "clean_multiples": sum(1 for c in logged if c["multiple"]),
           "multiples": sorted(f"{c['id']} ({c['multiple']})" for c in logged if c["multiple"])}
    for f in FIELDS:
        out[f] = _figures([c["errors"][f] for c in logged if f in c["errors"]])
    return out


def score(results: list[dict]) -> dict:
    """A whole run: every case scored, the figures for the set, and the same for each kind of case."""
    scored = [score_case(r) for r in results]
    kinds = sorted({c["kind"] for c in scored})
    return {"cases": scored, "all": summarize(scored),
            "by_kind": {k: summarize([c for c in scored if c["kind"] == k]) for k in kinds}}


# ── the report ────────────────────────────────────────────────────────────────────────────────────────────────────

def _pct(x) -> str:
    return "n/a" if x is None else f"{round(x * 100)}%"


def _signed(x) -> str:
    return "n/a" if x is None else f"{round(x * 100):+d}%"


def _line(name: str, s: dict) -> list[str]:
    out = [f"{name}: {s['cases']} meal{'s' if s['cases'] != 1 else ''}, {s['logged']} logged"
           + (f", {s['cases'] - s['logged']} with nothing logged" if s["cases"] != s["logged"] else "")]
    for f, label in (("calories", "calories"), ("protein_g", "protein")):
        g = s.get(f)
        if not g:
            out.append(f"  {label}: nothing to compare")
            continue
        lean = g["median_signed"]
        leans = "no lean" if abs(lean) < 0.03 else f"leans {'high' if lean > 0 else 'low'} by {_pct(abs(lean))}"
        out.append(f"  {label}: typically off by {_pct(g['median_abs'])} (average {_pct(g['mean_abs'])}); "
                   f"{_pct(g['within_10'])} within 10% of the truth, {_pct(g['within_20'])} within 20%; {leans}")
    if s["clean_multiples"]:
        out.append(f"  logged as a clean multiple of the truth: {s['clean_multiples']} ({', '.join(s['multiples'])})")
    else:
        out.append("  logged as a clean multiple of the truth: 0")
    return out


def worst(scored: list[dict], n: int = 5) -> list[dict]:
    """The logged cases furthest from the truth on calories."""
    have = [c for c in scored if c["logged"] and "calories" in c["errors"]]
    return sorted(have, key=lambda c: -abs(c["errors"]["calories"]))[:n]


def report(scores: dict, *, title: str = "") -> str:
    lines = [title] if title else []
    lines += _line("All meals", scores["all"])
    for kind, s in scores["by_kind"].items():
        lines += _line(f"Kind '{kind}'", s)
    bad = worst(scores["cases"])
    if bad:
        lines.append("Furthest from the truth:")
        for c in bad:
            t, g = c["truth"], c["total"]
            lines.append(f"  {c['id']}: logged {g.get('calories')} cal / {g.get('protein_g')} g protein, "
                         f"truth {t.get('calories')} cal / {t.get('protein_g')} g ({_signed(c['errors']['calories'])})"
                         + (f", a clean {c['multiple']}" if c["multiple"] else ""))
    missing = [c["id"] for c in scores["cases"] if not c["logged"]]
    if missing:
        lines.append("Nothing logged: " + ", ".join(str(m) for m in missing))
    return "\n".join(lines)


def compare(a: dict, b: dict, *, name_a: str = "first", name_b: str = "second") -> str:
    """Two scored runs side by side: the figures per kind, then the cases that moved by ten points or more."""
    lines = [f"{'':28}{name_a:>16}{name_b:>16}"]

    def row(label, x, y):
        lines.append(f"{label:28}{x:>16}{y:>16}")

    for name, sa, sb in ([("All meals", a["all"], b["all"])]
                         + [(f"Kind '{k}'", a["by_kind"].get(k), b["by_kind"].get(k))
                            for k in sorted(set(a["by_kind"]) | set(b["by_kind"]))]):
        lines.append(name)
        if not sa or not sb:
            lines.append("  only in one of the two runs")
            continue
        row("  meals logged", f"{sa['logged']} of {sa['cases']}", f"{sb['logged']} of {sb['cases']}")
        for f, label in (("calories", "calories"), ("protein_g", "protein")):
            ga, gb = sa.get(f) or {}, sb.get(f) or {}
            row(f"  {label}: typically off by", _pct(ga.get("median_abs")), _pct(gb.get("median_abs")))
            row(f"  {label}: within 10%", _pct(ga.get("within_10")), _pct(gb.get("within_10")))
            row(f"  {label}: within 20%", _pct(ga.get("within_20")), _pct(gb.get("within_20")))
            row(f"  {label}: lean", _signed(ga.get("median_signed")), _signed(gb.get("median_signed")))
        row("  clean multiples", str(sa["clean_multiples"]), str(sb["clean_multiples"]))
    by_a = {c["id"]: c for c in a["cases"]}
    moved = []
    for c in b["cases"]:
        was = by_a.get(c["id"])
        if not was:
            continue
        ea, eb = was["errors"].get("calories"), c["errors"].get("calories")
        if ea is None or eb is None:
            if was["logged"] != c["logged"]:
                moved.append((c["id"], "logged" if c["logged"] else "nothing logged",
                              "was logged" if was["logged"] else "was not logged"))
            continue
        if abs(abs(eb) - abs(ea)) >= 0.10:
            moved.append((c["id"], f"{_signed(ea)} to {_signed(eb)}", "closer" if abs(eb) < abs(ea) else "further"))
    if moved:
        lines.append(f"Meals whose calories moved by ten points or more ({name_a} to {name_b}):")
        lines += [f"  {i}: {what} ({how})" for i, what, how in moved]
    else:
        lines.append("No meal's calories moved by ten points or more.")
    return "\n".join(lines)
