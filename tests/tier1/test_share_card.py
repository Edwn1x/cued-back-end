"""The share card: a finished workout as a picture for an Instagram story (workouts/share_card.py).

Founder 2026-12-27: "always lead with the most impressive number as the headline", "something like hevy where it
also says 'thats the equivalent of lifting a helicopter'", "what if theyre all cue balls but the pr set is a gold
cue ball". These check what the card says and that every style draws; nothing here touches the database.
"""
from __future__ import annotations

import io

import pytest
from PIL import Image, ImageChops, ImageDraw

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
    for total in (310, 1_480, 2_700, 5_000, 8_040, 8_205, 12_600, 26_000, 91_000, 570_000):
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
    assert sc.comparison(360) == ("gorilla", "that's more than a gorilla.")             # 1.2 gorillas
    assert sc.comparison(200_000)[1] == "that's more than two passenger jets."         # 2.2 jets, 0.7 whales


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
    for style in ("photo", "sticker"):
        im = _open(sc.render(style, PR_DAY, photo=buf.getvalue())[0]).convert("RGB")
        assert im.size == (1080, 1920)
        assert im.getpixel((540, 60))[0] > 180                     # the top of their picture still shows
        assert im.getpixel((540, 1900))[0] < 40                    # the bottom is dark enough for white type


def test_the_album_frames_their_picture_as_a_cover_on_a_blurred_copy_of_itself():
    """Founder 2026-12-27, on the sticker over a picture: "can you zoom out on the background picture on this
    one". The album shows the picture smaller, as a square cover, with a dimmed and blurred copy behind."""
    tall = Image.new("RGB", (600, 1600), (250, 250, 250))
    ImageDraw.Draw(tall).rectangle((0, 0, 600, 60), fill=(250, 30, 30))      # a red band along the very top edge
    buf = io.BytesIO()
    tall.save(buf, "JPEG", quality=95)
    data, mime = sc.render("album", PLAIN_DAY, photo=buf.getvalue(), label="push day")
    im = _open(data).convert("RGB")
    top = int(round(sc._album_top(sc.fields(PLAIN_DAY, label="push day"))))
    assert mime == "image/jpeg" and im.size == (1080, 1920)
    assert min(im.getpixel((540, top + 120))) > 220                # the cover is their picture, not dimmed
    assert max(im.getpixel((60, top + 120))) < 160                 # beside the cover: the dimmed copy
    assert im.getpixel((sc.ALBUM_L + 6, top + 300))[0] > 220 and im.getpixel((sc.ALBUM_L - 12, top + 300))[0] < 160
    assert im.getpixel((540, 1900))[0] < 60                        # the bottom is dark enough for white type
    assert sc.SAFE_TOP <= top and top + sc.ALBUM_W < sc.FLOOR      # the cover is clear of Instagram's bars
    # a wide picture and a square one are cropped to the square too, from the middle
    for size in ((1600, 500), (900, 900)):
        b = io.BytesIO()
        Image.new("RGB", size, (250, 250, 250)).save(b, "JPEG")
        assert min(_open(sc.render("album", PLAIN_DAY, photo=b.getvalue())[0]).convert("RGB").getpixel((540, top + 120))) > 220


def test_the_album_without_a_picture_has_cueds_own_cover_and_no_clear_version():
    im = _open(sc.render("album", PR_DAY, label="push day")[0]).convert("RGB")
    top = int(round(sc._album_top(sc.fields(PR_DAY, label="push day"))))
    r, g, b = im.getpixel((sc.ALBUM_L + 60, top + 60))
    assert b > 200 and r < 60                                      # the blue of the mark, not a photo
    # Founder 2026-12-28: "can we make the cue ball logo slighlty smaller on the album, its kinda too big and
    # competing with the large numbers". The mark sits in the top right corner and leaves the rest of the cover blue.
    radius = sc.ALBUM_W * sc.ALBUM_MARK_R
    cx, cy = sc.ALBUM_R - sc.ALBUM_MARK_MARGIN - radius, top + sc.ALBUM_MARK_MARGIN + radius
    assert min(im.getpixel((int(cx), int(cy)))) > 230              # the ball, white
    for x, y in ((cx - radius - 40, cy), (cx, cy + radius + 40), (sc.ALBUM_L + sc.ALBUM_W * 0.42, cy)):
        r, g, b = im.getpixel((int(x), int(y)))
        assert b > 200 and r < 60, "blue just past the ball: it is no wider than a fifth of the cover each way"
    assert 2 * radius < sc.ALBUM_W * 0.4
    assert sc.CLEAR == ("photo", "sticker") and set(sc.CLEAR) < set(sc.ON_A_PHOTO)
    data, mime = sc.render("album", PR_DAY, transparent=True)      # asked for anyway: the album as it is
    assert mime == "image/jpeg" and _open(data).mode == "RGB"
    assert _open(sc.render("album", PR_DAY, photo=b"not a picture")[0]).size == (1080, 1920)


def test_the_album_has_three_facts_under_the_lifts_and_no_comparison_line():
    """Founder 2026-12-28, pointing at the recap's minutes, sets and lifts and then at the album's bubble: "i feel
    like we can add this right here as well and take off the giraffes comment, not all of the cards need to have
    a little comment like that"."""
    f = sc.fields(PLAIN_DAY, label="push day")
    assert sc._facts(f) == [("48", "minutes"), ("13", "sets"), ("4", "lifts")]
    assert sc._facts(sc.fields(PR_DAY)) == [("48", "minutes"), ("8,040 lb", "moved"), ("13", "sets")]
    assert sc._facts(sc.fields(PR_DAY), unit_in_label=True)[1] == ("8,040", "lb moved")     # the album's column is narrow
    assert sc._facts(sc.fields(BODYWEIGHT)) == [("20", "minutes"), ("2", "lifts")]          # "6 sets" is the number
    # No comparison: with another comparison line the album is the same picture, and the receipt is not.
    other = sc.fields(PLAIN_DAY, label="push day", avoid=(f["comparison_key"],))["comparison"]
    assert f["comparison"] and other and other != f["comparison"]
    draw = lambda style, **kw: sc.render(style, PLAIN_DAY, label="push day", **kw)[0]
    assert draw("album") == draw("album", avoid=(f["comparison_key"],))
    assert draw("receipt") != draw("receipt", avoid=(f["comparison_key"],))
    # The facts sit between the lifts and the brand row, and the minutes are said there and nowhere else.
    longer = sc.render("album", {**PLAIN_DAY, "minutes": 51}, label="push day")[0]
    moved = ImageChops.difference(_open(draw("album")).convert("L"), _open(longer).convert("L"))
    x0, y0, x1, y1 = moved.point(lambda v: 255 if v > 60 else 0).getbbox()
    lifts_end = sc._album_top(f) + sc.ALBUM_W + 30 + sc.ALBUM_ROW * len(f["rows"])
    assert lifts_end + sc.ALBUM_FACTS_GAP - 8 <= y0 and y1 <= sc.FLOOR - 90 - 30
    assert sc.ALBUM_L - 4 <= x0 and x1 <= sc.ALBUM_L + sc.ALBUM_W / 3
    # With the most rows a card has, the facts still end above the brand row's line.
    many = sc.fields({**PR_DAY, "exercises": PR_DAY["exercises"] * 2})
    assert len(many["rows"]) + 1 == sc.MAX_ROWS and many["more"] == 4
    end = sc._album_top(many) + sc.ALBUM_W + 30 + sc.ALBUM_ROW * sc.MAX_ROWS + sc.ALBUM_FACTS_GAP + sc._album_facts_h()
    assert sc._album_top(many) >= sc.SAFE_TOP and end <= sc.FLOOR - 90 - 40


def test_the_lifts_are_ranked_by_their_best_set_for_the_recap():
    day = {**PR_DAY, "exercises": [*PR_DAY["exercises"],
                                   {"label": "Pull ups", "slug": "pull_ups", "pr": False, "sets": [(0.0, 10), (0.0, 12)]},
                                   {"label": "Squat", "slug": "squat", "pr": False, "sets": [(225.0, 3), (205.0, 5)]}]}
    f = sc.fields(day)
    assert [(r["label"], r["top"], r["pr"]) for r in f["ranked"]] == [
        ("squat", "225×3", False), ("bench press", "190×4", True), ("incline db press", "65×10", False),
        ("tricep pushdown", "50×12", False), ("cable fly", "30×12", False)], "heaviest first; the sixth is left off"
    assert [r["top"] for r in f["rows"]][:2] == ["190×4", "65×10"] and f["rows"][0]["pr"] is True
    body = {"minutes": 20, "sets_done": 2, "exercises": [{"label": "Pull ups", "slug": "pull_ups", "pr": True,
                                                           "sets": [(0.0, 10), (0.0, 12)]}]}
    assert sc.fields(body)["ranked"] == [{"label": "pull ups", "top": "12 reps", "pr": False}]


def test_the_recap_is_black_with_the_mark_drawn_huge():
    im = _open(sc.render("recap", PR_DAY, label="push day", when="wed · dec 23")[0]).convert("RGB")
    assert im.size == (1080, 1920)
    assert im.getpixel((30, 1000)) == sc.INK and im.getpixel((872, 300)) == sc.BLUE
    for day in (PR_DAY, PLAIN_DAY, {"minutes": 0, "sets_done": 3, "exercises": [
            {"label": "Pull ups", "slug": "pull_ups", "pr": False, "sets": [(0.0, 10)] * 3}]}):
        assert sc.render("recap", day)[1] == "image/png"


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


def test_under_a_pr_the_comparison_names_the_total_where_the_card_does_not_show_it():
    """Founder's card, 12-27: "that's about five cows." under "190 x 4" read as that set's weight. Where the total is not
    printed beside it (the receipt, the sticker, the blue card under a set count) the line names it; where it is,
    the line stays short."""
    pr = sc.fields(PR_DAY)
    assert pr["headline"]["kind"] != "volume"
    assert pr["comparison_named"] == "8,040 lb moved. " + pr["comparison"]
    assert pr["comparison"].startswith("that's ")
    assert sc._facts(pr)[1] == ("8,040 lb", "moved")                  # the cards with facts print the total
    plain = sc.fields(PLAIN_DAY)
    if plain["headline"]["kind"] == "volume":
        assert plain["comparison_named"] == plain["comparison"]       # under the total itself it stays short
