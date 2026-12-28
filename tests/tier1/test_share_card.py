"""The share card: a finished workout as a picture for an Instagram story (workouts/share_card.py).

Founder 2026-12-27: "always lead with the most impressive number as the headline", "something like hevy where it
also says 'thats the equivalent of lifting a helicopter'", "what if theyre all cue balls but the pr set is a gold
cue ball". These check what the card says and that every style draws; nothing here touches the database.
"""
from __future__ import annotations

import io

import pytest
from PIL import Image

from workouts import share_card as sc

PR_DAY = {"template_key": "push", "weekday": "wed", "minutes": 48, "volume_lb": 8040, "pr_count": 1, "sets_done": 13,
          "pr_details": [{"slug": "bench_press", "prev_weight": 185.0, "prev_reps": 3}],
          "exercises": [{"label": "Bench press", "slug": "bench_press", "pr": True,
                         "sets": [(185.0, 5), (185.0, 5), (190.0, 4), (185.0, 5)]},
                        {"label": "Incline DB press", "slug": "incline_db_press", "pr": False,
                         "sets": [(65.0, 10), (65.0, 9), (65.0, 8)]},
                        {"label": "Cable fly", "slug": "cable_fly", "pr": False, "sets": [(30.0, 12), (30.0, 12), (30.0, 11)]},
                        {"label": "Tricep pushdown", "slug": "tricep_pushdown", "pr": False,
                         "sets": [(50.0, 12), (50.0, 12), (50.0, 10)]}]}
PLAIN_DAY = {**PR_DAY, "volume_lb": 8205, "pr_count": 0, "pr_details": [],
             "exercises": [{**PR_DAY["exercises"][0], "pr": False, "sets": [(185.0, 5)] * 4}, *PR_DAY["exercises"][1:]]}
BODYWEIGHT = {"template_key": "core", "weekday": "sun", "minutes": 20, "volume_lb": 0, "pr_count": 0, "sets_done": 6,
              "exercises": [{"label": "Plank", "pr": False, "sets": [(0.0, 60)] * 3},
                            {"label": "Push-up", "pr": False, "sets": [(0.0, 20)] * 3}]}


def _open(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.load()
    return im


# ── the headline is the most impressive number ────────────────────────────────────────────────────────────────────

def test_a_pr_leads_and_says_what_last_time_was():
    h = sc.headline(PR_DAY, "push day")
    assert (h["kind"], h["value"], h["label"]) == ("pr", "190 × 4", "new bench press pr.")
    assert h["sub"] == "last time was 185 × 3."


def test_without_the_previous_best_the_pr_still_leads_and_the_second_line_is_empty():
    assert sc.headline({**PR_DAY, "pr_details": []})["sub"] == ""


def test_with_no_pr_the_total_leads():
    h = sc.headline(PLAIN_DAY, "push day")
    assert (h["kind"], h["value"], h["label"]) == ("volume", "8,205 lb", "push day.")


def test_a_session_with_no_load_leads_with_its_sets():
    assert sc.headline(BODYWEIGHT, "core")["value"] == "6 sets"
    assert sc.fields(BODYWEIGHT)["comparison"] == ""


def test_of_two_prs_the_heavier_one_leads():
    two = {**PR_DAY, "pr_count": 2, "exercises": [*PR_DAY["exercises"][:3],
                                                    {"label": "Squat", "slug": "squat", "pr": True, "sets": [(225.0, 3), (205.0, 5)]}]}
    assert sc.headline(two)["value"] == "225 × 3"


def test_a_long_lift_name_keeps_the_line_above_the_number_short():
    long = {**PR_DAY, "exercises": [{**PR_DAY["exercises"][0], "label": "Single-arm landmine press"}]}
    assert sc.headline(long)["label"] == "new pr."


# ── the comparison ────────────────────────────────────────────────────────────────────────────────────────────────

def test_about_is_only_said_within_ten_percent_of_a_whole_count():
    weights = {key: (lb, one, many) for key, lb, one, many in sc.COMPARISONS}
    words = {"a": 1, "an": 1, "the": 1, **{w: n for n, w in sc._WORDS.items()}}
    for total in (360, 1_480, 2_700, 5_000, 8_040, 8_205, 12_600, 26_000, 91_000, 440_000):
        key, line = sc.comparison(total)
        assert line.startswith("that's about "), (total, line)
        count = words[line.removeprefix("that's about ").split()[0]]
        assert abs(total / weights[key][0] - count) / count <= sc.ABOUT, (total, line)


def test_8040_lb_is_two_cars_three_giraffes_eight_pianos_or_five_cows():
    seen = {sc.comparison(8040, seed=i)[1] for i in range(40)}
    assert seen <= {"that's about two cars.", "that's about three giraffes.", "that's about five cows.",
                    "that's about five small helicopters."}
    assert "that's about eight grand pianos." not in seen          # small counts are preferred while there is one


def test_the_same_total_says_the_same_thing_twice():
    assert sc.comparison(8040) == sc.comparison(8040)


def test_what_they_got_on_their_last_cards_is_not_used_again():
    for _ in range(4):
        avoid, said = [], []
        for _ in range(3):
            key, line = sc.comparison(8040, avoid=avoid)
            assert key not in avoid
            avoid.append(key)
            said.append(line)
        assert len(set(said)) == 3


def test_with_nothing_close_it_says_more_than():
    assert sc.comparison(1_200) == ("grand_piano", "that's more than a grand piano.")   # 1.2 pianos, 3.4 gorillas
    assert sc.comparison(43_100)[1] == "that's more than two t. rexes."


def test_a_total_under_the_lightest_thing_gets_no_line():
    assert sc.comparison(200) is None and sc.comparison(0) is None


# ── rows and cue balls ────────────────────────────────────────────────────────────────────────────────────────────

def test_the_pr_set_is_the_marked_piece_and_the_gold_ball():
    f = sc.fields(PR_DAY, label="Push day")
    assert f["session"] == "push day"
    assert f["rows"][0]["segments"] == [("185×5", False), ("185×5", False), ("190×4", True), ("185×5", False)]
    assert [b["gold"] for b in f["balls"]] == [2, None, None, None]
    assert [b["count"] for b in f["balls"]] == [4, 3, 3, 3]


def test_no_pr_no_gold():
    f = sc.fields(PLAIN_DAY)
    assert all(b["gold"] is None for b in f["balls"])
    assert f["rows"][0]["segments"] == [("185×5 ×4", False)]


def test_seven_lifts_show_four_and_a_count_of_the_rest():
    seven = {**PLAIN_DAY, "exercises": PLAIN_DAY["exercises"] + [
        {"label": f"Lift {i}", "pr": False, "sets": [(20.0, 10)]} for i in range(3)]}
    f = sc.fields(seven)
    assert len(f["rows"]) == 4 and f["more"] == 3 and f["lifts"] == 7


def test_nothing_from_outside_the_workout_is_on_the_card():
    f = sc.fields({**PR_DAY, "user_name": "Kate", "bodyweight_lb": 140, "calories": 2100})
    assert not any(str(v) in repr(f) for v in ("Kate", 140, 2100))


# ── which style, and that each one draws ──────────────────────────────────────────────────────────────────────────

def test_the_style_before_they_have_picked():
    assert sc.default_style(has_photo=True, has_pr=False) == "sticker"
    assert sc.default_style(has_photo=False, has_pr=True) == "number"
    assert sc.default_style(has_photo=False, has_pr=False) == "receipt"


@pytest.mark.parametrize("style", sc.STYLES)
@pytest.mark.parametrize("day", [PR_DAY, PLAIN_DAY, BODYWEIGHT], ids=["pr", "no-pr", "bodyweight"])
def test_every_style_draws_a_story_sized_picture(style, day):
    data, mime = sc.render(style, day, label="push day", when="wed · dec 23", session_no=27, week=(3, 4))
    im = _open(data)
    assert im.size == (1080, 1920)
    assert mime == ("image/jpeg" if style in sc.ON_A_PHOTO else "image/png")
    assert len(data) < 1_500_000


def test_their_own_picture_goes_behind_the_photo_styles_whatever_its_shape():
    wide = Image.new("RGB", (1140, 380), (250, 250, 250))          # a bright, very wide picture
    buf = io.BytesIO()
    wide.save(buf, "JPEG")
    for style in sc.ON_A_PHOTO:
        im = _open(sc.render(style, PR_DAY, photo=buf.getvalue())[0]).convert("RGB")
        assert im.size == (1080, 1920)
        assert im.getpixel((540, 60))[0] > 180                     # the top of their picture still shows
        assert im.getpixel((540, 1900))[0] < 40                    # the bottom is dark enough for white type


def test_a_picture_that_cannot_be_read_still_gives_a_card():
    assert _open(sc.render("sticker", PR_DAY, photo=b"not a picture")[0]).size == (1080, 1920)


def test_the_sticker_with_a_clear_background():
    data, mime = sc.render("sticker", PR_DAY, transparent=True)
    im = _open(data)
    assert mime == "image/png" and im.mode == "RGBA"
    assert im.getpixel((540, 100))[3] == 0                         # clear above the type
    assert im.getbbox() is not None                                # and something is drawn


def test_a_very_large_total_and_a_long_day_name_still_fit():
    huge = {**PLAIN_DAY, "volume_lb": 1_234_567}
    for style in sc.STYLES:
        assert _open(sc.render(style, huge, label="chest + triceps and shoulders")[0]).size == (1080, 1920)


def test_an_unknown_style_is_refused():
    with pytest.raises(ValueError):
        sc.render("poster", PR_DAY)
