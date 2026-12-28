"""Build assets/food_reference.json.gz from USDA FoodData Central's bulk downloads (food_reference.py reads it).

    python scripts/build_food_reference.py ~/.cache/cued/usda_fdc

The folder holds the three JSON zips from https://fdc.nal.usda.gov/download-datasets (public domain, CC0):

    FoodData_Central_foundation_food_json_<date>.zip     about 370 foods, lab-analysed
    FoodData_Central_sr_legacy_food_json_2018-04.zip     about 7,800 foods, the classic reference table
    FoodData_Central_survey_food_json_<date>.zip         about 5,400 foods as eaten, mixed dishes included (FNDDS)

Branded foods are left out on purpose: a named brand's number comes from its own label or page (the look-ups the
coach saves, food_reference.known), not from a table that goes stale.

What is kept per food: its name, calories, protein, carbohydrate and fat per 100 g, and its household measures in
grams ("1 cup" = 158 g), which is what turns "about a cup of rice" into a weight. One row per food:

    [fdc id, name, "F" | "L" | "S", kcal, protein g, carbohydrate g, fat g, [[measure, grams], ...]]

The files are read as data only (json), never run.
"""
from __future__ import annotations

import gzip
import json
import sys
import zipfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "assets" / "food_reference.json.gz"
KINDS = (("foundation_food", "F"), ("sr_legacy_food", "L"), ("survey_food", "S"))
ENERGY_IDS = (1008, 2048, 2047)        # kcal; Foundation foods often carry only the Atwater figures
MACRO_IDS = {1003: "protein", 1005: "carbs", 1004: "fat"}
MAX_MEASURES = 8
SKIP_MEASURES = ("quantity not specified", "racc")


def _measure(p: dict) -> tuple[str, float] | None:
    grams = p.get("gramWeight")
    if not grams or grams <= 0:
        return None
    label = (p.get("portionDescription") or "").strip()
    if not label:
        unit = p.get("measureUnit")
        unit = (unit.get("name") if isinstance(unit, dict) else unit) or ""
        unit = "" if unit == "undetermined" else unit
        amount = p.get("amount") if p.get("amount") is not None else p.get("value")
        bits = [f"{amount:g}" if isinstance(amount, (int, float)) else "", unit, (p.get("modifier") or "").strip()]
        label = " ".join(b for b in bits if b)
    label = " ".join(label.split())
    if not label or any(s in label.lower() for s in SKIP_MEASURES):
        return None
    return label[:60], round(float(grams), 1)


def _row(food: dict, kind: str) -> list | None:
    name = " ".join((food.get("description") or "").split())
    energy: dict[int, float] = {}
    macros: dict[str, float] = {}
    for n in food.get("foodNutrients") or []:
        nut = n.get("nutrient") or {}
        nid, amount = nut.get("id"), n.get("amount")
        if amount is None:
            continue
        if nid in ENERGY_IDS and (nut.get("unitName") or "").lower() == "kcal":
            energy[nid] = float(amount)
        elif nid in MACRO_IDS:
            macros[MACRO_IDS[nid]] = float(amount)
    kcal = next((energy[i] for i in ENERGY_IDS if i in energy), None)
    if not name or kcal is None or len(macros) < 3:
        return None
    measures, seen = [], set()
    for p in food.get("foodPortions") or []:
        m = _measure(p)
        if m and m[0].lower() not in seen:
            seen.add(m[0].lower())
            measures.append(list(m))
    return [food.get("fdcId"), name, kind, round(kcal), round(macros["protein"], 1), round(macros["carbs"], 1),
            round(macros["fat"], 1), measures[:MAX_MEASURES]]


def build(folder: Path) -> list:
    rows = []
    for marker, kind in KINDS:
        zips = sorted(folder.glob(f"FoodData_Central_{marker}_json_*.zip"))
        if not zips:
            raise SystemExit(f"missing FoodData_Central_{marker}_json_*.zip in {folder}")
        with zipfile.ZipFile(zips[-1]) as z:
            data = json.loads(z.read(z.namelist()[0]))
        foods = next(v for v in data.values() if isinstance(v, list))
        kept = [r for r in (_row(f, kind) for f in foods) if r]
        print(f"{zips[-1].name}: {len(foods)} foods, {len(kept)} kept")
        rows.extend(kept)
    return rows


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    rows = build(Path(sys.argv[1]).expanduser())
    OUT.parent.mkdir(exist_ok=True)
    with gzip.GzipFile(OUT, "wb", mtime=0) as f:          # mtime 0: the same input gives the same file
        f.write(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    print(f"{OUT}: {len(rows)} foods, {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
