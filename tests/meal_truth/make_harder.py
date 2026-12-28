"""Writes tests/meal_truth/harder.jsonl: truths are computed here, never by hand."""
import json, sys
M = ("calories", "protein_g", "carbs_g", "fat_g")
def total(parts):
    """parts: [(factor, (cal, p, c, f)), ...]"""
    return {m: round(sum(f * n[i] for f, n in parts), 1) for i, m in enumerate(M)}
cases = []
def many(id, text, parts, note):
    cases.append({"id": id, "kind": "many", "text": text, "truth": total(parts), "source": "stated in the text", "note": note})
def corrected(id, text, then, parts, note):
    cases.append({"id": id, "kind": "corrected", "text": text, "then": then, "truth": total(parts),
                  "source": "stated in the text, then corrected", "note": note})

many("many-breakfast-six",
     "breakfast: 3 eggs (70 cal 6p 0c 5f each), 2 slices of dave's bread (110 cal 5p 22c 1.5f a slice), 1.5 tbsp peanut butter "
     "(label is per 2 tbsp: 190 cal 7p 8c 16f), 250g of fage 0% (label per 170g: 90 cal 18p 5c 0f), and 40g of almonds "
     "(label per 28g: 160 cal 6p 6c 14f). also 3/4 of a core power, whole bottle is 170 cal 26p 8c 4.5f",
     [(3, (70, 6, 0, 5)), (2, (110, 5, 22, 1.5)), (1.5 / 2, (190, 7, 8, 16)), (250 / 170, (90, 18, 5, 0)),
      (40 / 28, (160, 6, 6, 14)), (0.75, (170, 26, 8, 4.5))], "six items, four of them scaled off a label serving")
many("many-meal-prep-share",
     "made a big tray: 2 lb of raw 93/7 turkey (label per 4 oz: 170 cal 21p 0c 9f), 3 cups dry rice (per 1/4 cup dry: 160 cal 3p 36c 0f), "
     "2 cans black beans (each can is 3.5 servings of 110 cal 7p 19c 0.5f), and 3 tbsp olive oil (120 cal 0p 0c 14f per tbsp). "
     "split it into 5 equal boxes and ate 1 for lunch",
     [(8 / 5, (170, 21, 0, 9)), (12 / 5, (160, 3, 36, 0)), (7 / 5, (110, 7, 19, 0.5)), (3 / 5, (120, 0, 0, 14))],
     "a fifth of a batch whose four ingredients each scale differently")
many("many-snacks-all-day",
     "snacks today, all off the labels: 2.5 servings of the popcorn (130 cal 2p 15c 7f per serving), 45g of beef jerky (per 28g: 80 cal 11p 6c 1f), "
     "half a pint of halo top (whole pint 360 cal 20p 60c 8f), 7 of the dark chocolate squares (3 squares is 170 cal 2p 13c 13f), "
     "and 12 oz of a 20 oz gatorade (whole bottle 140 cal 0p 36c 0f)",
     [(2.5, (130, 2, 15, 7)), (45 / 28, (80, 11, 6, 1)), (0.5, (360, 20, 60, 8)), (7 / 3, (170, 2, 13, 13)), (12 / 20, (140, 0, 36, 0))],
     "five snacks, each a different kind of fraction")
many("many-smoothie-seven",
     "smoothie: 1.5 scoops whey (1 scoop: 120 cal 24p 3c 1.5f), 300 ml oat milk (per 240 ml: 120 cal 3p 16c 5f), 150g frozen blueberries "
     "(per 140g: 80 cal 1p 19c 1f), 1 banana (105 cal 1p 27c 0f), 20g chia (per 12g: 60 cal 2p 5c 4f), 1 tbsp honey (60 cal 0p 17c 0f), "
     "and a third of a 150g tub of greek yogurt (whole tub 130 cal 15p 6c 4.5f). drank all of it",
     [(1.5, (120, 24, 3, 1.5)), (300 / 240, (120, 3, 16, 5)), (150 / 140, (80, 1, 19, 1)), (1, (105, 1, 27, 0)),
      (20 / 12, (60, 2, 5, 4)), (1, (60, 0, 17, 0)), (1 / 3, (130, 15, 6, 4.5))], "seven ingredients in one drink")
many("many-pizza-night",
     "pizza night: 3.5 slices of the large (1 slice: 290 cal 12p 34c 11f), 5 wings (label says 3 wings is 240 cal 20p 2c 17f), "
     "about a third of the 12 oz ranch cup... ok not really, 2 of the 1.5 oz ranch cups (per 1 oz: 130 cal 0p 1c 14f), "
     "and 2/3 of a 2 liter of sprite between us, i had half of that (label per 12 fl oz / 355 ml: 140 cal 0p 38c 0f)",
     [(3.5, (290, 12, 34, 11)), (5 / 3, (240, 20, 2, 17)), (3, (130, 0, 1, 14)), ((2000 * 2 / 3 / 2) / 355, (140, 0, 38, 0))],
     "a self-correction inside the text and a share of a share")
many("many-burrito-bowl-build",
     "built a bowl at home, weighed everything: 185g cooked rice (per 100g: 130 cal 2.7p 28c 0.3f), 140g chicken thigh (per 100g: 209 cal 26p 0c 11f), "
     "90g black beans (per 130g: 110 cal 7p 19c 0.5f), 60g salsa (per 30g: 10 cal 0p 2c 0f), 35g shredded cheese (per 28g: 110 cal 7p 1c 9f), "
     "half an avocado (whole: 240 cal 3p 12c 22f) and 2 tbsp sour cream (per 2 tbsp: 60 cal 1p 1c 5f)",
     [(1.85, (130, 2.7, 28, 0.3)), (1.4, (209, 26, 0, 11)), (90 / 130, (110, 7, 19, 0.5)), (2, (10, 0, 2, 0)),
      (35 / 28, (110, 7, 1, 9)), (0.5, (240, 3, 12, 22)), (1, (60, 1, 1, 5))], "seven weighed items against labels in other amounts")

corrected("corrected-eggs-4-to-2",
          "4 fried eggs for breakfast, 90 cal 6p 1c 7f each the way i make them", ["wait it was only 2 eggs, the other 2 were my roommate's"],
          [(2, (90, 6, 1, 7))], "half: all four numbers should follow")
corrected("corrected-yogurt-cup-to-eighth",
          "1 cup of plain greek yogurt, tub says 160 cal 23p 9c 4f per cup", ["actually that's way too much, it was more like 1/8 cup, just a dollop on my tortillas"],
          [(1 / 8, (160, 23, 9, 4))], "an eighth")
corrected("corrected-avocado-whole-to-half",
          "an avocado with lunch, sticker says 240 cal 3p 12c 22f", ["sorry only ate half of it"],
          [(0.5, (240, 3, 12, 22))], "half")
corrected("corrected-hotpot-1-to-3",
          "a slice of the fatty hotpot beef, pack says 65 cal 3p 0c 6f a slice", ["it was 3 slices not 1"],
          [(3, (65, 3, 0, 6))], "triple")
corrected("corrected-turkey-30pct",
          "6 oz of turkey breast, package says 140 cal 30p 0c 2f per 4 oz", ["i only finished about 30% of it tbh"],
          [(6 / 4 * 0.3, (140, 30, 0, 2))], "a share of an amount scaled off a label")
corrected("corrected-raspberries-6oz-to-12oz",
          "ate a 170g tub of raspberries, 52 cal 1.2p 12c 0.7f per 100g", ["my bad it was the big 340g tub"],
          [(3.4, (52, 1.2, 12, 0.7))], "double by weight")
corrected("corrected-chomps-2-to-3-of-two-items",
          "2 chomps sticks (100 cal 10p 0c 7f each) and a fairlife shake (150 cal 30p 4c 2.5f)", ["make that 3 chomps"],
          [(3, (100, 10, 0, 7)), (1, (150, 30, 4, 2.5))], "one of two rows changes, the other stays")
corrected("corrected-rice-double",
          "1.5 cups of cooked rice with dinner, bag says 200 cal 4p 45c 0.5f per cup cooked", ["looked at what's left in the pot, i had double that"],
          [(3, (200, 4, 45, 0.5))], "double")
corrected("corrected-two-fixes-in-a-row",
          "3 slices of pizza (290 cal 12p 34c 11f a slice) and 2 beers (150 cal 1p 13c 0f each)", ["it was 4 slices", "and only 1 beer actually"],
          [(4, (290, 12, 34, 11)), (1, (150, 1, 13, 0))], "two corrections, one after the other")
corrected("corrected-bag-is-2-5-servings",
          "a whole bag of the kettle chips, 150 cal 2p 15c 9f", ["oh wait that's per serving and the bag is 2.5 servings. i ate the whole bag"],
          [(2.5, (150, 2, 15, 9))], "the reference changes, not the amount")

with open(sys.argv[1], "w", encoding="utf-8") as f:
    for c in cases:
        f.write(json.dumps(c, ensure_ascii=False) + "\n")
print(len(cases)); [print(c["id"], c["truth"]) for c in cases]
