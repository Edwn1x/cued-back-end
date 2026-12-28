"""Download a fixed sample of weighed-plate photos for the meal truth run (scripts/meal_truth.py).

    python scripts/meal_truth_fetch.py                 # 30 plates into ~/.cache/cued/meal_truth/nutrition5k/
    python scripts/meal_truth_fetch.py --count 15
    python scripts/meal_truth_fetch.py --second        # 30 other plates into photos_b.jsonl: a set no change to
                                                       # the estimate was tuned on, to confirm a gain seen on the first

The photos are from Nutrition5k (Thames et al., CVPR 2021; Google Research): about 5,000 cafeteria plates, each
photographed from overhead and built up on a scale one ingredient at a time, so every plate has its true weight,
calories, protein, carbohydrate and fat. The dataset is licensed CC BY 4.0
(https://github.com/google-research-datasets/Nutrition5k); nothing from it is committed to this repository, which is
why this downloads into the cache directory instead.

What it writes there:
    <dish_id>.png      the overhead photo (640x480)
    photos.jsonl       the truth set, one case per line, in the format tests/tier2/test_meal_truth.py reads:
                       kind "photo", text "just ate this", truth from the plate's weighed totals, and in `note`
                       what was on the plate by weight (for reading a miss; the coach is never shown it)

The sample is the same every time (a fixed seed): plates of 150 to 900 calories with at least two ingredients,
spread evenly across that range in six bands, and only plates whose calories agree with their own protein,
carbohydrate and fat (some rows of the dataset do not). A plate whose photo is missing from the bucket is passed over and the
next one in its band is taken.

What these photos are not: a person's own texted photo. They are cafeteria plates on one kind of tray, from
straight above, with no hand, fork or package in the frame, and a few carry dressings and oils by the gram that no
picture shows. They measure how well a portion is judged from a picture, on food with a real scale behind it.

The files are data from the internet: they are saved in their own directory and only ever read as bytes.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import random
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://storage.googleapis.com/nutrition5k_dataset/nutrition5k_dataset"
METADATA = f"{BASE}/metadata/dish_metadata_cafe1.csv"
PHOTO = BASE + "/imagery/realsense_overhead/{dish}/rgb.png"
OUT = Path(os.getenv("CUED_MEAL_TRUTH_DIR", "~/.cache/cued/meal_truth")).expanduser() / "nutrition5k"
SEED = 20261226
LOW, HIGH, BANDS = 150.0, 900.0, 6
MIN_INGREDIENTS = 2
MIN_GRAMS = 1.0          # an ingredient lighter than this is a garnish, not a second food
# A plate's own numbers have to agree with each other: 4 calories a gram of protein and of carbohydrate, 9 of fat.
# Some rows of the dataset do not (a plate of fish and salad listed at 197 calories and 20 g of fat, which alone is
# 178), and a truth that contradicts itself would score a right answer as wrong.
MAX_SELF_DISAGREEMENT = 0.12
PNG = b"\x89PNG\r\n\x1a\n"
MAX_PHOTO_BYTES = 5_000_000


def _get(url: str, *, limit: int | None = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "meal-truth-fetch"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read(limit) if limit else resp.read()


def parse_metadata(text: str) -> list[dict]:
    """One dict per plate: its totals and its ingredients (name, grams). A row is the plate's id and five totals
    (calories, grams, fat, carbohydrate, protein), then seven columns per ingredient."""
    dishes = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 6 or not row[0].startswith("dish_"):
            continue
        try:
            cal, mass, fat, carb, protein = (float(x) for x in row[1:6])
        except ValueError:
            continue
        ingredients = []
        for i in range(6, len(row) - 6, 7):
            try:
                ingredients.append({"name": row[i + 1], "grams": float(row[i + 2]), "calories": float(row[i + 3])})
            except (ValueError, IndexError):
                break
        dishes.append({"dish": row[0], "calories": cal, "grams": mass, "fat_g": fat, "carbs_g": carb,
                       "protein_g": protein, "ingredients": ingredients})
    return dishes


def consistent(d: dict) -> bool:
    """The plate's calories agree with its own protein, carbohydrate and fat."""
    from_parts = 4 * d["protein_g"] + 4 * d["carbs_g"] + 9 * d["fat_g"]
    return d["calories"] > 0 and abs(from_parts - d["calories"]) / d["calories"] <= MAX_SELF_DISAGREEMENT


def eligible(d: dict) -> bool:
    real = [i for i in d["ingredients"] if i["grams"] >= MIN_GRAMS]
    return (LOW <= d["calories"] <= HIGH and len(real) >= MIN_INGREDIENTS and d["grams"] > 0 and consistent(d))


def ordered_by_band(dishes: list[dict]) -> list[list[dict]]:
    """The eligible plates in BANDS equal calorie bands, each band in a fixed shuffled order."""
    width = (HIGH - LOW) / BANDS
    bands: list[list[dict]] = [[] for _ in range(BANDS)]
    for d in sorted((d for d in dishes if eligible(d)), key=lambda d: d["dish"]):
        bands[min(BANDS - 1, int((d["calories"] - LOW) // width))].append(d)
    rng = random.Random(SEED)
    for band in bands:
        rng.shuffle(band)
    return bands


def case_for(d: dict, image_name: str) -> dict:
    on_plate = sorted((i for i in d["ingredients"] if i["grams"] >= MIN_GRAMS), key=lambda i: -i["grams"])
    return {"id": d["dish"], "kind": "photo", "text": "just ate this", "image": image_name,
            "truth": {"calories": round(d["calories"], 1), "protein_g": round(d["protein_g"], 1),
                      "carbs_g": round(d["carbs_g"], 1), "fat_g": round(d["fat_g"], 1)},
            "source": f"Nutrition5k {d['dish']}: weighed on a scale, {round(d['grams'])} g in all (CC BY 4.0)",
            "note": "on the plate: " + ", ".join(f"{i['name']} {round(i['grams'])} g" for i in on_plate)}


def fetch(count: int, *, name: str = "photos.jsonl", leave_out: str | None = None) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    taken = set()
    if leave_out and (OUT / leave_out).exists():
        taken = {json.loads(line)["id"] for line in (OUT / leave_out).read_text(encoding="utf-8").splitlines() if line.strip()}
    try:
        dishes = parse_metadata(_get(METADATA).decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError) as e:
        print(f"could not reach the Nutrition5k bucket: {e}")
        return 1
    bands = ordered_by_band(dishes)
    per_band, extra = divmod(count, BANDS)
    cases = []
    for n, band in enumerate(bands):
        want, got = per_band + (1 if n < extra else 0), 0
        for d in band:
            if got >= want:
                break
            if d["dish"] in taken:
                continue
            image = f"{d['dish']}.png"
            path = OUT / image
            if not path.exists():
                try:
                    data = _get(PHOTO.format(dish=d["dish"]), limit=MAX_PHOTO_BYTES + 1)
                except (urllib.error.URLError, OSError):
                    continue                                     # no overhead photo for this plate: the next one
                if not data.startswith(PNG) or len(data) > MAX_PHOTO_BYTES:
                    continue
                path.write_bytes(data)
            cases.append(case_for(d, image))
            got += 1
        if got < want:
            print(f"band {n + 1} of {BANDS}: only {got} of {want} plates had a photo")
    cases.sort(key=lambda c: c["truth"]["calories"])
    with open(OUT / name, "w", encoding="utf-8") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    print(f"{len(cases)} plates in {OUT} ({len([d for d in dishes if eligible(d)])} eligible of {len(dishes)}); "
          f"set: {OUT / name}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--count", type=int, default=30, help="how many plates (default 30)")
    ap.add_argument("--second", action="store_true",
                    help="a second sample, none of whose plates are in photos.jsonl, written to photos_b.jsonl")
    args = ap.parse_args()
    if args.second:
        return fetch(args.count, name="photos_b.jsonl", leave_out="photos.jsonl")
    return fetch(args.count)


if __name__ == "__main__":
    sys.exit(main())
