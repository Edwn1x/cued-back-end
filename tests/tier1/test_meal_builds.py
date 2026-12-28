"""Better meal estimates (2026-12-26): amounts multiplied in code, a reference held here, portions, a kept photo.

Each build is off for everyone and on for the trial list (trial.py). The suite leaves them off
(trial.SUITE_PREDATES), so each test here switches on what it is about; the last section checks the two sides as
production has them: someone not on the list is offered and sent what they were, someone on it gets the builds.

The cases with numbers are the ones production got wrong in the 30 days to 2026-12-26 (meal_parts.py).
"""
from __future__ import annotations

import base64
import io
from datetime import datetime, timedelta, timezone

import pytest

import config
import trial
from tests.factories import make_user

BUILDS = ("MEAL_AMOUNTS_ENABLED", "FOOD_REFERENCE_ENABLED", "MEAL_PORTIONS_ENABLED", "MEAL_PHOTO_KEPT_ENABLED")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def on(monkeypatch):
    for name in BUILDS:
        monkeypatch.setattr(config, name, True)
    import food_reference
    monkeypatch.setattr(food_reference, "_known_cache", None)


def _meals(user_id):
    from models import get_session, Meal, active
    s = get_session()
    try:
        return active(s, Meal, user_id=user_id).order_by(Meal.id).all()
    finally:
        s.close()


def _item(description, amount, unit, per, per_unit, cal, pro=0, carbs=0, fat=0, basis="label", share=None, **more):
    """An item as the tool takes it: `ate` and `per` as a number and a unit, the four numbers for `per`. The
    coach's own estimate carries no basis."""
    item = {"description": description, "ate": f"{amount:g} {unit}", "per": f"{per:g} {per_unit}",
            "calories": cal, "protein_g": pro, "carbs_g": carbs, "fat_g": fat, **more}
    if share is not None:
        item["share"] = share
    if basis != "guess":
        item["basis"] = basis
    return item


# ─── the multiplication ──────────────────────────────────────────────────────

def test_units_of_one_kind_convert_and_counted_things_meet_whatever_their_plural():
    import meal_parts as mp
    assert mp.convert(1, "lb", "oz") == pytest.approx(16, rel=1e-3)
    assert mp.convert(340, "g", "oz") == pytest.approx(11.99, rel=1e-2)
    assert mp.convert(1, "cup", "tbsp") == 16 and mp.convert(3, "tsp", "tbsp") == 1
    assert mp.convert(2, "fl. oz", "ml") == pytest.approx(59.1, rel=1e-2)
    for a, b in (("eggs", "egg"), ("Cookies", "cookie"), ("glasses", "glass"), ("slices", "slice"),
                 ("berries", "berry"), ("sandwiches", "sandwich"), ("ounces", "oz"), ("lbs", "pound")):
        assert mp.convert(3, a, b) == pytest.approx(3), (a, b)
    assert mp.convert(1, "cup", "g") is None          # needs to know the food
    assert mp.convert(2, "slice", "oz") is None and mp.convert(1, "egg", "piece") is None


@pytest.mark.parametrize("item, calories, protein", [
    # raspberries, 12 oz (340 g): logged 64, should have been 177
    (_item("raspberries", 340, "g", 100, "g", 52, 1.2, 11.9, 0.7), 177, 4),
    # fried eggs, 4 (2 per sandwich): logged 160, should have been 320
    (_item("fried eggs", 4, "eggs", 1, "egg", 80, 6, 0, 6), 320, 24),
    # roast turkey breast, 30% of ~5 oz: logged the whole portion's 210
    (_item("roast turkey breast", 5, "oz", 4, "oz", 140, 30, 0, 2, share=0.3), 52, 11),
    # hotpot fatty meat slices, 3 (~20 g each): logged one slice's 65
    (_item("hotpot fatty beef slices", 3, "slices", 1, "slice", 65, 3, 0, 6, basis="guess"), 195, 9),
    # 3 tbsp of a spread whose label is per 2 tbsp
    (_item("cocoa almond spread", 3, "tbsp", 2, "tbsp", 190, 4, 12, 15), 285, 6),
    # a pound of raw 96/4 beef against a per-4-oz label
    (_item("ground beef 96/4, raw", 1, "lb", 4, "oz", 140, 24, 0, 4.5), 560, 96),
])
def test_code_multiplies_the_numbers_as_given(item, calories, protein):
    import meal_parts as mp
    done, err = mp.resolve_items([item])
    assert err is None
    assert done[0]["calories"] == calories and done[0]["protein_g"] == protein
    assert not {"ate", "per", "share", "basis"} & set(done[0])
    assert done[0]["_parts"]["ref"]["calories"] == item["calories"]
    assert done[0]["_parts"]["ref"]["basis"] == item.get("basis", "guess")


def test_the_description_is_the_food_then_the_amount():
    import meal_parts as mp
    done, _ = mp.resolve_items([_item("fried eggs", 4, "eggs", 1, "egg", 80, 6, 0, 6),
                                _item("roast turkey breast", 5, "oz", 4, "oz", 140, 30, 0, 2, share=0.3),
                                _item("white rice, cooked", 1.5, "cups", 1, "cup", 205, 4, 45, 0.4)])
    assert [d["description"] for d in done] == ["fried eggs, 4 eggs", "roast turkey breast, 30% of 5 oz",
                                                "white rice, cooked, 1.5 cups"]


@pytest.mark.parametrize("text, reads", [
    ("340 g", (340.0, "g")), ("4 eggs", (4.0, "eggs")), ("1.5 cups", (1.5, "cups")), ("1/8 cup", (0.125, "cup")),
    ("1 1/2 cups", (1.5, "cups")), ("~6 oz", (6.0, "oz")), ("about 2 slices", (2.0, "slices")), (".5 cup", (0.5, "cup")),
    ("12 fl oz", (12.0, "fl oz")), ("100g", (100.0, "g")), ("a bowl", None), ("", None), (None, None), ("1/0 cup", None),
])
def test_an_amount_is_read_as_a_number_and_its_unit(text, reads):
    import meal_parts as mp
    assert mp.quantity(text) == reads


def test_an_amount_that_does_not_read_as_one_is_refused_and_the_older_pair_of_objects_still_logs():
    import meal_parts as mp
    done, err = mp.resolve_items([{"description": "rice", "ate": "a bowl", "per": "1 cup", "calories": 205,
                                   "protein_g": 4, "carbs_g": 45, "fat_g": 0}])
    assert done == [] and "`ate` is a number and a unit" in err and "Nothing was logged" in err
    done, err = mp.resolve_items([{"description": "rice", "per": "1 cup", "calories": 205, "protein_g": 4,
                                   "carbs_g": 45, "fat_g": 0}])
    assert done == [] and "needs `ate`" in err
    done, err = mp.resolve_items([{"description": "fried eggs", "eaten": {"amount": 4, "unit": "eggs"},
                                   "reference": {"amount": 1, "unit": "egg", "calories": 90, "protein_g": 6,
                                                 "carbs_g": 0, "fat_g": 7, "basis": "label", "source": "their words"}}])
    assert err is None and done[0]["calories"] == 360 and done[0]["_parts"]["ref"]["source"] == "their words"


def test_with_no_per_the_numbers_are_for_what_they_ate_and_a_correction_still_scales_them(db, on):
    """A portion sized by eye has no label to multiply from: the coach gives its estimate for the amount, as it
    always did, and the amount is its own field. "It was more like 6 oz" is still one edit."""
    from agent_tools import handle_log_meal, handle_manage_log
    user = make_user(db)
    out = handle_log_meal(user.id, {"items": [{"description": "grilled chicken breast", "ate": "4 oz", "calories": 185,
                                               "protein_g": 35, "carbs_g": 0, "fat_g": 4, "portion_guessed": True}]})
    assert out.startswith("ok"), out
    row = _meals(user.id)[0]
    assert (row.description, row.calories, row.protein_g, row.confidence) == ("grilled chicken breast, 4 oz", 185, 35, "low")
    assert row.parts["ref"] == {"amount": 4.0, "unit": "oz", "calories": 185.0, "protein_g": 35.0, "carbs_g": 0.0,
                                "fat_g": 4.0, "basis": "guess"}
    handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": row.id, "fields": {"amount": 6}})
    row = _meals(user.id)[0]
    assert (row.description, row.calories, row.protein_g, row.fat_g) == ("grilled chicken breast, 6 oz", 278, 52, 6)
    handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": row.id, "fields": {"amount": 170, "unit": "g"}})
    assert _meals(user.id)[0].calories == 277          # 170 g is 6 oz, give or take a gram


def test_a_logged_food_takes_about_as_many_words_as_it_did_before():
    """The tool's first form (an `eaten` object and a `reference` object) cost 65% more to write per food, which
    is two seconds on a photo turn. One short field each keeps it near what a finished-numbers item costs."""
    import json
    was = {"description": "firm tofu cubes ~4 oz", "calories": 170, "protein_g": 20, "carbs_g": 4, "fat_g": 10,
           "portion_guessed": True}
    now = {"description": "firm tofu cubes", "ate": "4 oz", "calories": 170, "protein_g": 20, "carbs_g": 4, "fat_g": 10,
           "portion_guessed": True}
    assert len(json.dumps(now)) <= len(json.dumps(was)) * 1.1
    off_a_label = _item("firm tofu", 115, "g", 100, "g", 144, 17, 3, 9, portion_guessed=True)
    assert len(json.dumps(off_a_label)) <= len(json.dumps(was)) * 1.4


def test_a_counted_unit_reads_as_a_plural_after_the_number_and_a_measure_is_left_alone():
    import meal_parts as mp
    said = {(a, u): mp.amount_words({"amount": a, "unit": u}) for a, u in (
        (2, "piece"), (4, "egg"), (1.5, "cup"), (1, "slice"), (2, "berry"), (2, "sandwich"), (340, "g"),
        (2, "tbsp"), (5, "oz"), (3, "slices"), (0.5, "avocado"), (0.125, "cup"), (0.75, "cups"), (0.5, "oz"),
        (0.33, "bag"), (0.4, "cup"))}
    assert list(said.values()) == ["2 pieces", "4 eggs", "1.5 cups", "1 slice", "2 berries", "2 sandwiches", "340 g",
                                   "2 tbsp", "5 oz", "3 slices", "1/2 avocado", "1/8 cup", "3/4 cups", "0.5 oz",
                                   "1/3 bag", "0.4 cup"]
    # and the plural still meets the singular when an edit names it either way
    assert mp.convert(2, "pieces", "piece") == 2 and mp.convert(2, "sandwiches", "sandwich") == 2


@pytest.mark.parametrize("item, says", [
    (_item("toast", 2, "slices", 100, "g", 265, 9, 49, 3), "cannot be compared"),
    (_item("raspberries", 340, "g", 1, "g", 52, 1.2, 11.9, 0.7), "more than pure fat holds"),      # per-100 g numbers, called per gram
    (_item("whey", 31, "g", 10, "g", 40, 25, 3, 2), "cannot fit"),                                   # a scoop's protein in 10 g
    (_item("rice", 0, "cup", 1, "cup", 205, 4, 45, 0), "amount above 0"),
    (_item("rice", 1, "cup", 0, "cup", 205, 4, 45, 0), "amount its numbers are for"),
    (_item("avocado", 1, "avocado", 1, "avocado", 240, 3, 12, 22, share=1.5), "between 0 and 1"),
    ({"description": "eggs", "eaten": {"amount": 2, "unit": "egg"},
      "reference": {"amount": 1, "unit": "egg", "calories": 80, "protein_g": 6}}, "missing carbs_g, fat_g"),
    ({"description": "eggs", "eaten": {"amount": 2, "unit": "egg"}}, "needs both"),
])
def test_an_item_that_cannot_be_worked_out_is_refused_and_says_why(item, says):
    import meal_parts as mp
    done, err = mp.resolve_items([_item("banana", 1, "banana", 1, "banana", 105, 1, 27, 0), item])
    assert done == [] and err.startswith("error:") and says in err and "Nothing was logged" in err


def test_log_meal_writes_the_totals_keeps_the_parts_and_sums_the_day(db, on):
    from agent_tools import handle_log_meal
    from models import User
    user = make_user(db, protein_target=140)
    out = handle_log_meal(user.id, {"items": [
        _item("fried eggs", 4, "eggs", 1, "egg", 80, 6, 0, 6),
        _item("raspberries", 340, "g", 100, "g", 52, 1.2, 11.9, 0.7),
        _item("white rice, cooked", 1.5, "cups", 1, "cup", 205, 4, 45, 0.4, basis="guess", portion_guessed=True),
    ]})
    assert out.startswith("ok: logged 3 items"), out
    rows = _meals(user.id)
    assert [(r.description, r.calories, r.protein_g) for r in rows] == [
        ("fried eggs, 4 eggs", 320, 24), ("raspberries, 340 g", 177, 4), ("white rice, cooked, 1.5 cups", 308, 6)]
    assert rows[0].parts["eaten"] == {"amount": 4.0, "unit": "eggs"} and rows[0].parts["ref"]["basis"] == "label"
    assert [r.confidence for r in rows] == [None, None, "low"]
    assert len({r.meal_group_id for r in rows}) == 1
    db.expire_all()
    assert db.get(User, user.id).calories_today == 805
    assert "DAY TOTAL NOW: 805 cal" in out


def test_one_bad_item_and_nothing_is_logged(db, on):
    from agent_tools import handle_log_meal
    user = make_user(db)
    out = handle_log_meal(user.id, {"items": [
        _item("fried eggs", 4, "eggs", 1, "egg", 80, 6, 0, 6),
        _item("toast", 2, "slices", 100, "g", 265, 9, 49, 3)]})
    assert out.startswith("error:") and "cannot be compared" in out
    assert _meals(user.id) == []


def test_an_item_sent_as_finished_numbers_still_logs_with_the_build_on(db, on):
    from agent_tools import handle_log_meal
    user = make_user(db)
    out = handle_log_meal(user.id, {"description": "chicken bowl", "calories": 600, "protein_g": 45, "carbs_g": 50, "fat_g": 20})
    assert out.startswith("ok"), out
    row = _meals(user.id)[0]
    assert (row.description, row.calories, row.parts) == ("chicken bowl", 600, None)


def test_a_diary_screenshot_keeps_a_number_it_does_not_print_blank(db, on):
    from agent_tools import handle_log_meal
    user = make_user(db)
    out = handle_log_meal(user.id, {"from_app": "myfitnesspal", "slot": "lunch", "items": [
        {"description": "turkey sandwich", "eaten": {"amount": 1, "unit": "entry"},
         "reference": {"amount": 1, "unit": "entry", "calories": 420, "protein_g": 28}}]})
    assert out.startswith("ok"), out
    row = _meals(user.id)[0]
    assert (row.calories, row.protein_g, row.carbs_g, row.fat_g, row.source) == (420, 28, None, None, "app")


def test_numbers_that_say_what_amount_they_are_for_are_never_logged_as_the_total(db):
    """The build off (nobody is offered this form then): an item that still arrives with `ate` and `per` is
    multiplied, not written down with one egg's numbers as the meal's."""
    from agent_tools import handle_log_meal
    user = make_user(db)
    out = handle_log_meal(user.id, {"items": [_item("fried eggs", 4, "eggs", 1, "egg", 80, 6, 0, 6)]})
    assert out.startswith("ok"), out
    row = _meals(user.id)[0]
    assert (row.description, row.calories, row.protein_g) == ("fried eggs, 4 eggs", 320, 24)
    # and an item of finished numbers is what it always was
    handle_log_meal(user.id, {"description": "banana", "calories": 105, "protein_g": 1, "carbs_g": 27, "fat_g": 0})
    assert _meals(user.id)[1].parts is None


# ─── a correction is one field ───────────────────────────────────────────────

def _log_eggs(user):
    from agent_tools import handle_log_meal
    handle_log_meal(user.id, {"items": [_item("fried eggs", 4, "eggs", 1, "egg", 80, 6, 1, 6)]})
    return _meals(user.id)[0].id


def test_editing_the_amount_sets_all_four_numbers_and_the_description(db, on):
    from agent_tools import handle_manage_log
    user = make_user(db)
    mid = _log_eggs(user)
    out = handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {"amount": 2}})
    assert out.startswith("ok: edited meal"), out
    assert "160 cal, 12 g protein, 2 g carbs, 12 g fat" in out and "DAY TOTAL NOW: 160 cal" in out
    row = _meals(user.id)[0]
    assert (row.description, row.calories, row.protein_g, row.carbs_g, row.fat_g) == ("fried eggs, 2 eggs", 160, 12, 2, 12)
    assert row.parts["eaten"]["amount"] == 2
    fields = [e["field"] for e in row.edits]
    assert fields[0] == "amount" and {"calories", "protein_g", "carbs_g", "fat_g", "description"} <= set(fields)
    assert [e for e in row.edits if e["field"] == "calories"][0]["old"] == 320


def test_only_ate_half_is_a_share_and_a_new_amount_clears_it(db, on):
    from agent_tools import handle_manage_log
    user = make_user(db)
    mid = _log_eggs(user)
    handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {"share": 0.5}})
    row = _meals(user.id)[0]
    assert (row.calories, row.description) == (160, "fried eggs, 50% of 4 eggs")
    handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {"amount": 3}})
    row = _meals(user.id)[0]
    assert (row.calories, row.description) == (240, "fried eggs, 3 eggs") and "share" not in row.parts["eaten"]


def test_a_description_sent_with_an_amount_edit_renames_the_food_and_code_still_adds_the_amount(db, on):
    from agent_tools import handle_manage_log
    user = make_user(db)
    mid = _log_eggs(user)
    handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid,
                                "fields": {"amount": 0.5, "unit": "egg", "description": "fried egg,  shared"}})
    row = _meals(user.id)[0]
    assert (row.description, row.calories, row.parts["label"]) == ("fried egg, shared, 1/2 egg", 40, "fried egg, shared")


def test_editing_the_reference_reprices_the_same_amount(db, on):
    from agent_tools import handle_manage_log
    user = make_user(db)
    mid = _log_eggs(user)
    out = handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {
        "reference": {"calories": 90, "protein_g": 6.3, "basis": "reference"}}})
    assert out.startswith("ok"), out
    row = _meals(user.id)[0]
    assert (row.calories, row.protein_g, row.fat_g) == (360, 25, 24)
    assert row.parts["ref"]["basis"] == "reference" and row.parts["ref"]["unit"] == "egg"


def test_an_edit_that_cannot_be_worked_out_changes_nothing(db, on):
    from agent_tools import handle_manage_log
    user = make_user(db)
    mid = _log_eggs(user)
    out = handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {"amount": 100, "unit": "g"}})
    assert out.startswith("error:") and "cannot be compared" in out and "Nothing changed" in out
    row = _meals(user.id)[0]
    assert row.calories == 320 and not row.edits
    same = handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {"amount": 4}})
    assert same.startswith("ok:") and "nothing changed" in same


def test_a_finished_number_edited_directly_drops_the_amount_and_says_so_in_the_audit(db, on):
    from agent_tools import handle_manage_log
    user = make_user(db)
    mid = _log_eggs(user)
    out = handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {"calories": 300}})
    assert out.startswith("ok"), out
    row = _meals(user.id)[0]
    assert row.calories == 300 and row.parts is None
    assert [e["field"] for e in row.edits] == ["parts", "calories"]
    again = handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {"amount": 2}})
    assert again.startswith("error:") and "no amount on file" in again


def test_the_coach_sees_what_a_rows_numbers_are_built_from(db, on):
    from agent_loop import build_loop_context
    user = make_user(db)
    _log_eggs(user)
    db.expire_all()
    ctx = build_loop_context(user, db)
    line = next(l for l in ctx.splitlines() if "fried eggs, 4 eggs" in l)
    assert "320cal/24g protein" in line and "[80 cal per 1 egg, from the label]" in line


# ─── the reference held here ─────────────────────────────────────────────────

def test_the_table_answers_a_generic_food_with_its_measures():
    import food_reference as fr
    foods = fr.search("white rice cooked")
    assert foods and all(f.name.startswith("Rice, white, cooked") for f in foods)
    plain = next(f for f in foods if "no added fat" in f.name)
    assert 120 <= plain.calories <= 135 and fr.grams_of(plain, 1.5, "cups") == pytest.approx(237, abs=1)
    assert fr.grams_of(plain, 6, "oz") == pytest.approx(170.1, abs=0.1)
    egg = next(f for f in fr.search("egg whole fried") if f.name.startswith("Egg, whole, fried"))
    assert fr.grams_of(egg, 4, "eggs") in (200, 220)
    assert fr.grams_of(egg, 2, "slice") is None
    text = fr.lookup_text("white rice cooked")
    assert "per 100 g" in text and "1 cup, cooked = " in text
    assert fr.lookup_text("zzqx nothing like it") is None


def test_only_an_unmistakable_name_is_compared():
    import food_reference as fr
    assert [f.name for f in fr.unmistakable("raspberries")][:1] == ["Raspberries, raw"]
    assert fr.unmistakable("garlic noodles") == []           # no entry holds both words
    assert fr.unmistakable("ground beef 96/4, raw") == []    # the number makes it a particular food
    assert fr.unmistakable("french fries") == [] or all("french" in f.name.lower() for f in fr.unmistakable("french fries"))


def _parts(label, amount, unit, basis="guess", share=None):
    eaten = {"amount": amount, "unit": unit}
    if share:
        eaten["share"] = share
    return {"label": label, "eaten": eaten, "ref": {"amount": 1, "unit": unit, "basis": basis}}


def test_after_a_log_a_far_estimate_is_said_as_a_fact_and_a_close_one_is_not(db):
    import food_reference as fr
    said = fr.after_log(_parts("raspberries", 340, "g"), {"calories": 64, "protein_g": 1})
    assert said and "logged at 64 cal" in said and "173 to 194 cal" in said and "340 g" in said
    assert fr.after_log(_parts("raspberries", 340, "g"), {"calories": 177, "protein_g": 4}) is None
    assert fr.after_log(_parts("raspberries", 340, "g", basis="label"), {"calories": 64, "protein_g": 1}) is None
    assert fr.after_log(_parts("garlic noodles", 1.5, "cup"), {"calories": 500, "protein_g": 12}) is None
    # a cup or a counted thing is given more room than a weight: sizes differ
    assert fr.after_log(_parts("white rice, cooked", 1.5, "cup"), {"calories": 300, "protein_g": 6}) is None
    assert "USDA" in fr.after_log(_parts("Greek yogurt, plain, low-fat", 0.125, "cup"), {"calories": 80, "protein_g": 8})


def test_a_number_read_off_a_label_is_kept_for_the_next_person(db, on):
    import food_reference as fr
    from agent_tools import handle_log_meal
    from models import KnownFood
    first, second = make_user(db, name="A"), make_user(db, name="B")
    stick = _item("Chomps original beef stick", 1, "stick", 1, "stick", 100, 10, 0, 7, basis="label")
    handle_log_meal(first.id, {"items": [stick]})
    handle_log_meal(first.id, {"items": [dict(stick, saw_similar=[1])]})
    rows = db.query(KnownFood).all()
    assert len(rows) == 1 and (rows[0].name, rows[0].calories, rows[0].times, rows[0].basis) == (
        "Chomps original beef stick", 100, 2, "label")
    # nothing about who ate it
    assert not hasattr(rows[0], "user_id")

    text = fr.lookup_text("chomps beef stick")
    assert text.startswith("already read off a label") and "100 cal, 10 g protein" in text and "logged 2 times" in text

    # the next person's coach guesses it from memory: the result gives the number on file, and asks for no search
    out = handle_log_meal(second.id, {"items": [
        _item("Chomps original beef stick", 2, "sticks", 1, "stick", 160, 9, 1, 12, basis="guess")]})
    assert "On file from an earlier reading" in out and "comes to 200 cal for this amount" in out
    assert "names a brand" not in out
    # a guess is never kept as a known food
    assert db.query(KnownFood).count() == 1


def test_a_number_the_coach_filled_in_beside_a_label_is_not_kept_as_the_labels(db, on):
    """They quote calories and protein off the label; the coach fills in carbs and fat to make the row whole.
    The row has all four; what is kept for the next person is only what the label said."""
    import food_reference as fr
    from agent_tools import handle_log_meal
    from models import KnownFood
    user = make_user(db)
    paratha = _item("Raya spring onion paratha", 2, "piece", 1, "piece", 240, 5, 28, 12, basis="label")
    paratha["filled_in"] = ["carbs_g", "fat_g", "not a number"]
    out = handle_log_meal(user.id, {"items": [paratha]})
    assert out.startswith("ok"), out
    row = _meals(user.id)[0]
    assert (row.description, row.calories, row.carbs_g, row.fat_g) == ("Raya spring onion paratha, 2 pieces", 480, 56, 24)
    assert row.parts["ref"]["filled_in"] == ["carbs_g", "fat_g"]
    kept = db.query(KnownFood).one()
    assert (kept.calories, kept.protein_g, kept.carbs_g, kept.fat_g) == (240, 5, None, None)
    line = fr.lookup_text("raya spring onion paratha")
    assert "240 cal, 5 g protein per 1 piece" in line and "carbs" not in line.split("USDA")[0]

    # a later reading of the whole label fills in what was blank, and counts as the same food again
    handle_log_meal(user.id, {"items": [dict(_item("Raya spring onion paratha", 1, "piece", 1, "piece", 240, 5, 30, 11,
                                                   basis="label"), saw_similar=[row.id])]})
    db.expire_all()
    kept = db.query(KnownFood).one()
    assert (kept.carbs_g, kept.fat_g, kept.times) == (30, 11, 2)
    # a calorie number that was itself filled in is not a reading at all
    guess = _item("Mystery bar", 1, "bar", 1, "bar", 200, 10, 20, 8, basis="label")
    guess["filled_in"] = ["calories"]
    handle_log_meal(user.id, {"items": [guess]})
    assert db.query(KnownFood).count() == 1


def test_a_reference_edit_that_gives_a_number_stops_marking_it_filled_in(db, on):
    from agent_tools import handle_log_meal, handle_manage_log
    user = make_user(db)
    paratha = _item("Raya spring onion paratha", 2, "piece", 1, "piece", 240, 5, 28, 12, basis="label")
    paratha["filled_in"] = ["carbs_g", "fat_g"]
    handle_log_meal(user.id, {"items": [paratha]})
    mid = _meals(user.id)[0].id
    handle_manage_log(user.id, {"action": "edit", "entity": "meal", "id": mid, "fields": {"reference": {"fat_g": 10}}})
    row = _meals(user.id)[0]
    assert row.fat_g == 20 and row.parts["ref"]["filled_in"] == ["carbs_g"]


def test_a_brand_logged_from_its_label_is_not_asked_to_be_searched_and_a_guessed_one_is(db, on):
    from agent_tools import handle_log_meal
    user = make_user(db)
    sourced = handle_log_meal(user.id, {"items": [_item("Chipotle chicken bowl", 1, "bowl", 1, "bowl", 780, 52, 80, 26, basis="official")]})
    assert "names a brand" not in sourced
    guessed = handle_log_meal(user.id, {"items": [_item("Taco Bell crunchwrap supreme", 1, "wrap", 1, "wrap", 500, 16, 60, 20, basis="guess")]})
    assert "names a brand" in guessed and "`reference`" in guessed and "basis official" in guessed


def test_the_tool_answers_from_what_is_held_and_falls_back_to_usdas_search_when_nothing_is(db, on, monkeypatch):
    import food_reference as fr
    user = make_user(db)
    out = fr.handle_food_reference(user.id, {"query": "fried egg"})
    assert out.startswith("ok:") and "USDA reference entries (per 100 g)" in out and "1 egg = " in out
    monkeypatch.setattr(config, "USDA_LOOKUP_TOOL_ENABLED", True)
    monkeypatch.setattr(config, "USDA_API_KEY", "")
    assert "nothing on file" in fr.handle_food_reference(user.id, {"query": "zzqx nothing like it"})
    monkeypatch.setattr(config, "USDA_API_KEY", "k")
    import usda
    monkeypatch.setattr(usda, "search_usda", lambda q: [{"description": "Zzqx, raw", "data_type": "SR Legacy",
                                                           "calories": 50, "protein_g": 1.0, "carbs_g": 10.0, "fat_g": 0.5}])
    assert "Zzqx, raw" in fr.handle_food_reference(user.id, {"query": "zzqx nothing like it"})
    assert fr.handle_food_reference(user.id, {"query": " "}).startswith("error:")


def test_a_far_estimate_reaches_the_log_result_with_the_rows_id(db, on):
    from agent_tools import handle_log_meal
    user = make_user(db)
    out = handle_log_meal(user.id, {"items": [_item("raspberries", 340, "g", 340, "g", 64, 1, 15, 1, basis="guess")]})
    mid = _meals(user.id)[0].id
    assert f"[id {mid}] 'raspberries' is logged at 64 cal" in out and "USDA's entries" in out


# ─── portions ────────────────────────────────────────────────────────────────

def test_guessed_amounts_are_listed_by_the_calories_resting_on_them(db, on):
    from agent_tools import handle_log_meal
    user = make_user(db)
    out = handle_log_meal(user.id, {"items": [
        _item("arugula", 2, "cups", 1, "cup", 5, 0.5, 0.7, 0.1, basis="reference", portion_guessed=True),
        _item("white rice, cooked", 1.5, "cups", 1, "cup", 205, 4, 45, 0.4, basis="reference", portion_guessed=True),
        _item("Chomps original beef stick", 1, "stick", 1, "stick", 100, 10, 0, 7, basis="label"),
    ]})
    rice, greens = out.index("'white rice, cooked, 1.5 cups' 308 cal"), out.index("'arugula, 2 cups' 10 cal")
    assert rice < greens and "largest first" in out
    assert "That is 318 of this log's 418 cal." in out
    assert "moves the day by about 103 cal" in out and "by about 3." in out
    assert "portions guessed" not in out and "ONE line" not in out


def test_the_photo_block_has_one_paragraph_swapped_and_nothing_added(db, monkeypatch):
    import meal_portions
    from agent_loop import _meal_estimation_prompt
    base = _meal_estimation_prompt()
    assert meal_portions.OLD_START in base and meal_portions.OLD_END in base    # the paragraph the swap finds
    user = make_user(db)
    assert meal_portions.estimation_prompt(user, base) is base

    monkeypatch.setattr(config, "MEAL_AMOUNTS_ENABLED", True)
    amounts = meal_portions.estimation_prompt(user, base)
    assert meal_portions.OLD_START not in amounts and "portion in the description" not in amounts
    assert meal_portions.AMOUNTS in amounts and "**Read the whole frame on the first pass" in amounts
    # the swap is about the same length as what it replaces: a photo turn is sent no more than it was
    assert abs(len(amounts) - len(base)) < 500

    # The other builds add nothing to a photo turn. Paragraphs about which guesses to say back, cooking fat and
    # the kept photo were tried: each cost about a second of thinking a photo and none moved accuracy.
    monkeypatch.setattr(config, "MEAL_PORTIONS_ENABLED", True)
    monkeypatch.setattr(config, "MEAL_PHOTO_KEPT_ENABLED", True)
    monkeypatch.setattr(config, "FOOD_REFERENCE_ENABLED", True)
    assert meal_portions.estimation_prompt(user, base) == amounts
    assert meal_portions.note(user).startswith("## WHAT THEY EAT FROM")


# ─── a kept photo ────────────────────────────────────────────────────────────

def _photo(side=64, color=(200, 80, 40)):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (side, side // 2 or 1), color).save(out, format="PNG")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.b64encode(out.getvalue()).decode()}}


def test_a_photo_is_kept_listed_and_handed_back(db, on):
    import photo_keep
    user = make_user(db)
    assert photo_keep.keep(user, [_photo()], "lunch,   the usual  bowl") == 1
    block = photo_keep.context_block(user, db)
    assert block.startswith("## PHOTOS YOU CAN STILL LOOK AT") and 'photo 1, sent just now: "lunch, the usual bowl"' in block
    out = photo_keep.handle_look_at_photo(user.id, {})
    assert [b["type"] for b in out] == ["text", "image"]
    assert "nothing in it is new food" in out[0]["text"]
    assert base64.b64decode(out[1]["source"]["data"]) == base64.b64decode(_photo()["source"]["data"])
    assert photo_keep.handle_look_at_photo(user.id, {"which": 3}).startswith("error: there is 1 kept")
    # the tool result is what the loop hands the model, through the same door as every tool
    from agent_tools import dispatch_tool, begin_turn, peek_turn_state
    begin_turn(user.id)
    assert isinstance(dispatch_tool("look_at_photo", {"which": 1}, user.id), list)
    assert not peek_turn_state(user.id).get("wrote")


def test_a_large_photo_is_stored_at_the_size_the_model_reads(db, on):
    import photo_keep
    from models import KeptPhoto
    from PIL import Image
    user = make_user(db)
    photo_keep.keep(user, [_photo(side=3000)], "")
    row = db.query(KeptPhoto).one()
    edge = max(Image.open(io.BytesIO(bytes(row.data))).size)
    assert config.MEAL_PHOTO_KEEP_MAX_EDGE - 2 <= edge <= config.MEAL_PHOTO_KEEP_MAX_EDGE
    assert row.media_type == "image/jpeg" and row.size == len(bytes(row.data))


def test_kept_photos_age_out_and_only_the_newest_few_stay(db, on, monkeypatch):
    import photo_keep
    from models import KeptPhoto
    user, other = make_user(db, name="A"), make_user(db, name="B")
    old = _now() - timedelta(hours=config.MEAL_PHOTO_KEEP_HOURS + 1)
    photo_keep.keep(user, [_photo()], "old", now=old)
    photo_keep.keep(other, [_photo()], "theirs, old", now=old)
    assert photo_keep.context_block(user, db) == ""
    assert photo_keep.handle_look_at_photo(user.id, {}).startswith("error: no photo of theirs is kept")
    # the next write by anyone deletes what has aged out, whoever it belonged to
    photo_keep.keep(user, [_photo()], "new")
    assert [r.caption for r in db.query(KeptPhoto).all()] == ["new"]
    monkeypatch.setattr(config, "MEAL_PHOTO_KEEP_MAX", 2)
    photo_keep.keep(user, [_photo(), _photo()], "two more")
    assert db.query(KeptPhoto).filter(KeptPhoto.user_id == user.id).count() == 2


def test_a_photo_turn_keeps_the_photo_and_the_next_turn_lists_it(db, on, monkeypatch, anthropic_stub):
    from agent_loop import run_agent_loop
    from models import KeptPhoto
    for name in ("READ_IMAGE_ENABLED", "MEAL_ESTIMATION_PROMPT_ENABLED", "LOG_MEAL_TOOL_ENABLED"):
        monkeypatch.setattr(config, name, True)
    seen = {}

    def handler(kw):
        seen["system"] = kw["system"]
        return "logged it"

    anthropic_stub.reply_with(handler)
    user = make_user(db)
    run_agent_loop(user, "lunch", "freeform", image_data=_photo())
    last = seen["system"][-1]["text"]
    assert "Give each food its amount" in last
    assert db.query(KeptPhoto).filter(KeptPhoto.user_id == user.id).count() == 1
    run_agent_loop(user, "the rice was more like 2 cups", "freeform")
    joined = "\n".join(b["text"] for b in seen["system"])
    assert "## PHOTOS YOU CAN STILL LOOK AT" in joined and "## WHAT THEY EAT FROM" in joined


# ─── off for everyone, on for the list ───────────────────────────────────────

@pytest.fixture
def pair(db, monkeypatch):
    """(on the list, not on it), with every switch as production has it: off."""
    for name in trial.SWITCHES:
        monkeypatch.setattr(config, name, False)
    for name in ("LOG_MEAL_TOOL_ENABLED", "MANAGE_LOG_TOOL_ENABLED", "USDA_LOOKUP_TOOL_ENABLED", "READ_IMAGE_ENABLED",
                 "MEAL_ESTIMATION_PROMPT_ENABLED"):
        monkeypatch.setattr(config, name, True)
    me, other = make_user(db, name="ed"), make_user(db, name="sam")
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    return me, other


def test_the_four_builds_are_founder_first_switches_the_suite_leaves_off():
    assert set(BUILDS) <= set(trial.SWITCHES) and set(BUILDS) <= set(trial.SUITE_PREDATES)   # (the story card is there too)
    assert not set(BUILDS) & set(trial.ON_FOR_EVERYONE)


def test_everyone_else_is_offered_the_tools_they_had(pair):
    import meal_parts
    import food_reference
    from agent_loop import reply_tools
    from agent_tools import LOG_MEAL_TOOL, MANAGE_LOG_TOOL, USDA_FOOD_LOOKUP_TOOL
    me, other = pair

    def by_name(user):
        return {t.get("name"): t for t in reply_tools(user)}

    theirs, everyones = by_name(other), by_name(None)
    assert [t.get("name") for t in reply_tools(other) if t.get("name") in everyones] == [
        t.get("name") for t in reply_tools(None) if t.get("name") in theirs]
    for name, tool in (("log_meal", LOG_MEAL_TOOL), ("manage_log", MANAGE_LOG_TOOL), ("usda_food_lookup", USDA_FOOD_LOOKUP_TOOL)):
        assert theirs[name] is tool and everyones[name] is tool
    assert "food_reference" not in theirs and "look_at_photo" not in theirs
    assert "food_reference" not in everyones and "look_at_photo" not in everyones

    mine = by_name(me)
    assert mine["log_meal"] is meal_parts.LOG_MEAL_TOOL and "calories" not in mine["log_meal"]["input_schema"]["properties"]
    item = mine["log_meal"]["input_schema"]["properties"]["items"]["items"]
    assert {"ate", "per"} <= set(item["properties"]) and "ate" in item["required"] and "per" not in item["required"]
    assert mine["manage_log"] is not MANAGE_LOG_TOOL
    assert meal_parts.MANAGE_LOG_FIELDS_NOTE in mine["manage_log"]["input_schema"]["properties"]["fields"]["description"]
    assert meal_parts.MANAGE_LOG_FIELDS_NOTE not in MANAGE_LOG_TOOL["input_schema"]["properties"]["fields"]["description"]
    assert mine["food_reference"] is food_reference.FOOD_REFERENCE_TOOL and "usda_food_lookup" not in mine
    assert "look_at_photo" in mine
    # the reference tool sits where the USDA one sat
    names = [t.get("name") for t in reply_tools(me)]
    assert names.index("food_reference") == [t.get("name") for t in reply_tools(other)].index("usda_food_lookup")


def test_on_the_shared_list_the_swap_rides_after_their_text_for_the_list_only(pair, monkeypatch):
    import shared_tools
    from agent_loop import reply_tools
    me, other = pair
    shared = reply_tools(None)

    def changed(user):
        blocks = shared_tools.blocks(shared, reply_tools(user))
        removed = {b["tool"]["name"] for b in blocks if b["type"] == "tool_removal"}
        added = {b["tool"]["definition"]["name"] for b in blocks if b["type"] == "tool_addition"}
        return removed, added

    removed, added = changed(me)
    assert "usda_food_lookup" in removed and {"log_meal", "manage_log", "food_reference", "look_at_photo"} <= added
    removed, added = changed(other)
    assert "usda_food_lookup" not in removed and not {"log_meal", "manage_log", "food_reference", "look_at_photo"} & added


def test_everyone_else_is_sent_the_photo_block_and_results_they_were(pair, db, anthropic_stub):
    import meal_portions
    import photo_keep
    from agent_loop import run_agent_loop, _meal_estimation_prompt, build_loop_context
    from agent_tools import handle_log_meal
    from models import KeptPhoto, KnownFood
    me, other = pair
    seen = {}

    def handler(kw):
        seen["system"] = kw["system"]
        return "logged it"

    anthropic_stub.reply_with(handler)
    run_agent_loop(other, "lunch", "freeform", image_data=_photo())
    texts = [b["text"] for b in seen["system"]]
    assert texts[-1].startswith(_meal_estimation_prompt())
    assert not any("WHAT THEY EAT FROM" in t or "PHOTOS YOU CAN STILL LOOK AT" in t for t in texts)
    assert db.query(KeptPhoto).count() == 0 and photo_keep.tools(other) == [] and meal_portions.note(other) == ""

    out = handle_log_meal(other.id, {"items": [
        {"description": "Chomps beef stick", "calories": 100, "protein_g": 10, "carbs_g": 0, "fat_g": 7, "portion_guessed": True}]})
    assert "portions guessed" in out and "ONE line" in out and "largest first" not in out
    assert db.query(KnownFood).count() == 0
    db.expire_all()
    line = next(l for l in build_loop_context(other, db).splitlines() if "Chomps beef stick" in l)
    assert line.endswith("(portion guessed)")

    run_agent_loop(me, "lunch", "freeform", image_data=_photo())
    assert "Give each food its amount" in seen["system"][-1]["text"]
    assert db.query(KeptPhoto).filter(KeptPhoto.user_id == me.id).count() == 1


def test_a_build_on_for_everyone_is_on_the_list_everyone_is_sent(pair, monkeypatch):
    """Given to everyone (its default on), a build's tools are the shared list's own: stored once with the
    standing instructions, not sent again after each person's text."""
    import shared_tools
    import meal_parts
    from agent_loop import reply_tools
    me, other = pair
    for name in BUILDS:
        monkeypatch.setattr(config, name, True)
    shared = {t.get("name"): t for t in reply_tools(None)}
    assert shared["log_meal"] is meal_parts.LOG_MEAL_TOOL and "food_reference" in shared and "look_at_photo" in shared
    assert "usda_food_lookup" not in shared
    assert meal_parts.MANAGE_LOG_FIELDS_NOTE in shared["manage_log"]["input_schema"]["properties"]["fields"]["description"]
    for user in (me, other):
        blocks = shared_tools.blocks(reply_tools(None), reply_tools(user))
        moved = {b.get("tool", {}).get("name") or b.get("tool", {}).get("definition", {}).get("name") for b in blocks}
        assert not moved & {"log_meal", "manage_log", "food_reference", "look_at_photo", "usda_food_lookup"}
