"""The scoring of a meal truth run (meal_truth_score.py): plain arithmetic, no model and no database."""
from __future__ import annotations

import pytest

import meal_truth_score as mts


def _case(id_, kind, truth, total=None, logged=True):
    return {"id": id_, "kind": kind, "truth": truth, "logged": logged,
            "total": total or {"calories": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0}}


def test_an_error_is_a_share_of_the_truth_and_keeps_its_direction():
    assert mts.error(250, 200) == pytest.approx(0.25)
    assert mts.error(150, 200) == pytest.approx(-0.25)
    assert mts.error(200, 200) == 0
    assert mts.error(None, 200) is None and mts.error(200, None) is None


def test_a_truth_too_small_to_divide_by_is_left_out_not_counted_as_right():
    # a tablespoon of olive oil: 119 calories and no protein
    c = mts.score_case(_case("oil", "generic", {"calories": 119, "protein_g": 0, "fat_g": 13.5},
                             {"calories": 120, "protein_g": 1, "carbs_g": 0, "fat_g": 14}))
    assert set(c["errors"]) == {"calories", "fat_g"}
    assert c["errors"]["calories"] == pytest.approx(1 / 119)


def test_a_truth_without_carbs_or_fat_scores_only_what_it_has():
    c = mts.score_case(_case("paratha", "stated", {"calories": 480, "protein_g": 10},
                             {"calories": 440, "protein_g": 10, "carbs_g": 60, "fat_g": 18}))
    assert set(c["errors"]) == {"calories", "protein_g"}
    assert c["errors"]["protein_g"] == 0


@pytest.mark.parametrize("logged, truth, name", [
    (160, 320, "half"),            # four fried eggs logged as two
    (440, 220, "double"),
    (63, 21, "triple"),
    (65, 195, "a third"),          # three slices logged as one
    (300, 200, "one and a half"),
    (280, 420, "two thirds"),      # six tenders of nine logged as four
    (163, 320, "half"),            # inside the 3% allowed either side
    (176, 320, None),              # 55% of the truth: wrong, and not a clean multiple
    (320, 320, None),              # right is not a multiple
    (0, 320, None),
])
def test_clean_multiples_of_the_truth_are_named(logged, truth, name):
    assert mts.clean_multiple(logged, truth) == name


def test_a_case_with_nothing_logged_is_counted_and_left_out_of_the_errors():
    scores = mts.score([
        _case("a", "stated", {"calories": 200, "protein_g": 10}, {"calories": 220, "protein_g": 10}),
        _case("b", "stated", {"calories": 300, "protein_g": 20}, logged=False),
    ])
    s = scores["all"]
    assert (s["cases"], s["logged"]) == (2, 1)
    assert s["calories"]["n"] == 1 and s["calories"]["median_abs"] == pytest.approx(0.10)
    nothing = next(c for c in scores["cases"] if c["id"] == "b")
    assert nothing["errors"] == {} and nothing["total"] == {} and nothing["multiple"] is None
    assert "Nothing logged: b" in mts.report(scores)


def test_the_set_figures_and_the_split_by_kind():
    results = [
        _case("s1", "stated", {"calories": 200, "protein_g": 10}, {"calories": 200, "protein_g": 10}),   # exact
        _case("s2", "stated", {"calories": 400, "protein_g": 40}, {"calories": 200, "protein_g": 20}),   # half
        _case("s3", "stated", {"calories": 100, "protein_g": 10}, {"calories": 115, "protein_g": 11}),   # +15%
        _case("p1", "photo", {"calories": 500, "protein_g": 30}, {"calories": 650, "protein_g": 27}),    # +30%
        _case("p2", "photo", {"calories": 300, "protein_g": 20}, logged=False),
    ]
    scores = mts.score(results)
    assert sorted(scores["by_kind"]) == ["photo", "stated"]
    st = scores["by_kind"]["stated"]
    assert (st["cases"], st["logged"], st["clean_multiples"]) == (3, 3, 1)
    assert st["multiples"] == ["s2 (half)"]
    cal = st["calories"]
    assert cal["median_abs"] == pytest.approx(0.15)
    assert cal["mean_abs"] == pytest.approx((0 + 0.5 + 0.15) / 3)
    assert cal["within_10"] == pytest.approx(1 / 3) and cal["within_20"] == pytest.approx(2 / 3)
    assert cal["median_signed"] == pytest.approx(0.0)
    ph = scores["by_kind"]["photo"]
    assert (ph["cases"], ph["logged"]) == (2, 1)
    assert ph["calories"]["median_signed"] == pytest.approx(0.30)
    assert ph["protein_g"]["median_signed"] == pytest.approx(-0.10)
    allm = scores["all"]
    assert (allm["cases"], allm["logged"], allm["clean_multiples"]) == (5, 4, 1)
    assert [c["id"] for c in mts.worst(scores["cases"], 2)] == ["s2", "p1"]


def test_the_report_reads_in_plain_words():
    scores = mts.score([
        _case("s2", "stated", {"calories": 400, "protein_g": 40}, {"calories": 200, "protein_g": 20}),
        _case("s3", "stated", {"calories": 100, "protein_g": 10}, {"calories": 130, "protein_g": 13}),
    ])
    text = mts.report(scores, title="baseline")
    assert text.splitlines()[0] == "baseline"
    assert "All meals: 2 meals, 2 logged" in text
    assert "calories: typically off by 40%" in text
    assert "s2 (half)" in text and "a clean half" in text
    assert "s2: logged 200 cal / 20 g protein, truth 400 cal / 40 g (-50%)" in text


def test_two_runs_side_by_side_name_the_meals_that_moved():
    before = mts.score([
        _case("s2", "stated", {"calories": 400, "protein_g": 40}, {"calories": 200, "protein_g": 20}),
        _case("s3", "stated", {"calories": 100, "protein_g": 10}, {"calories": 104, "protein_g": 10}),
        _case("s4", "stated", {"calories": 100, "protein_g": 10}, logged=False),
    ])
    after = mts.score([
        _case("s2", "stated", {"calories": 400, "protein_g": 40}, {"calories": 400, "protein_g": 40}),
        _case("s3", "stated", {"calories": 100, "protein_g": 10}, {"calories": 102, "protein_g": 10}),
        _case("s4", "stated", {"calories": 100, "protein_g": 10}, {"calories": 100, "protein_g": 10}),
    ])
    text = mts.compare(before, after, name_a="off", name_b="on")
    assert "s2: -50% to +0% (closer)" in text
    assert "s3" not in text.split("moved by ten points or more")[-1]
    assert "s4: logged (was not logged)" in text
    assert "clean multiples" in text
