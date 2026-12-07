"""The week at a glance, as a card (build plan step 4.1). Modelled on the food card's tests.

Nothing sends this card yet. These cover what it shows and that it always draws.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

MON = date(2026, 12, 7)


def _prog(sess, food, unknown, today_i, sessions_t=3, food_t=4, focus=("training",)):
    return {"from": "2026-12-07", "to": "2026-12-13", "days_left": 6 - today_i, "focus": list(focus) if focus else None,
            "sessions": {"done": len(sess), "target": sessions_t, "days": sess, "said": 0},
            "food": {"days_logged": len(food), "target": food_t, "days": food, "unknown_days": unknown}}


def _goal(text="3 sessions, log dinner 4 days"):
    return {"week": {"text": text, "by": "2026-12-13"}}


def _state(p, g=None, today_i=3):
    import progress_card as pc
    return pc.state(p, _goal() if g is None else g, today=MON + timedelta(days=today_i))


def test_one_cell_a_day_says_what_is_known():
    s = _state(_prog(["mon", "wed"], ["mon", "tue", "wed"], ["thu"], 3))
    assert [c["state"] for c in s["cells"]] == ["both", "food", "both", "unknown", "future", "future", "future"]
    assert [c["dow"] for c in s["cells"]] == ["M", "T", "W", "T", "F", "S", "S"]
    assert [c["today"] for c in s["cells"]].index(True) == 3
    assert s["headline"] == "3 sessions, log dinner 4 days" and s["foot"] == "3 days left"
    assert [(x["value"], x["label"]) for x in s["stats"]] == [("2 of 3", "sessions"), ("3 of 4", "days of food logged")]


def test_a_day_with_nothing_logged_is_unknown_never_a_miss():
    s = _state(_prog([], ["mon"], ["tue", "wed", "thu"], 3))
    assert [c["state"] for c in s["cells"]][1:4] == ["unknown", "unknown", "unknown"]
    assert "miss" not in str(s).lower() and "0 cal" not in str(s)


def test_someone_not_starting_with_training_sees_no_session_count():
    s = _state(_prog([], ["mon", "wed"], ["tue", "thu"], 3, sessions_t=None, food_t=None, focus=("food",)),
               _goal("swap the gatorade and sprite for zero versions or water"))
    assert [x["label"] for x in s["stats"]] == ["days of food logged"] and s["stats"][0]["value"] == "2"
    lifted = _state(_prog(["wed"], ["mon", "wed"], ["tue", "thu"], 3, sessions_t=None, food_t=None, focus=("food",)), _goal("swap"))
    assert [(x["value"], x["label"]) for x in lifted["stats"]][0] == ("1", "session")


def test_the_last_day_and_a_week_with_no_target():
    import progress_card as pc
    last = _state(_prog(["mon"], ["mon"], [], 6), today_i=6)
    assert last["foot"] == "last day"
    plain = pc.state(_prog([], [], ["mon"], 0, sessions_t=None, food_t=None, focus=None), None, today=MON)
    assert plain["headline"] == "no target set for this week"
    stale = pc.state(_prog([], [], ["mon"], 0, sessions_t=None, food_t=None), {"week": {"text": "old", "by": "2026-11-29"}}, today=MON)
    assert stale["headline"] == "no target set for this week"          # last week's target is not this week's


@pytest.mark.parametrize("text", ["2 sessions", "swap the gatorade and sprite for zero versions or water every single day this week",
                                  "x" * 300, ""])
def test_it_always_draws_and_long_text_never_overflows(text):
    import stat_card_image as img
    s = _state(_prog(["mon"], ["mon", "tue"], ["wed", "thu"], 3), _goal(text) if text else {"week": {"by": "2026-12-13"}})
    png = img.render_png(s)
    assert png[:4] == bytes([0x89]) + b"PNG" and len(png) > 5000
    head = s["headline"]
    pt = next((x for x in (13, 12, 11) if img._width(head, "SemiBold", x) <= img.W_PT - 2 * img.PAD), 11)
    assert img._width(img._fit(head, "SemiBold", pt, img.W_PT - 2 * img.PAD), "SemiBold", pt) <= img.W_PT - 2 * img.PAD


def test_the_card_for_a_real_user_reads_their_rows(db, monkeypatch):
    import config
    import progress_card as pc
    from tests.factories import make_user
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    s = pc.state_for(u.id)
    assert s["kind"] == "progress" and len(s["cells"]) == 7 and s["headline"] == "no target set for this week"


def test_a_target_that_runs_past_this_week_is_shown_as_theirs():
    """Production 2026-12-06 (users 103 and 108): signed up on Saturday with a first week that ends the NEXT Sunday.
    Sunday night's card said "no target set for this week" and "last day". User 108 had logged toward that target
    both nights: it is the one they are working on, not next week's."""
    import progress_card as pc
    prog = _prog(["sun"], ["sat", "sun"], [], 6, sessions_t=None, food_t=None)
    ahead = {"week": {"text": "Log the night meal every day this week", "by": "2026-12-20"}}
    card = pc.state(prog, ahead, today=MON + timedelta(days=6))
    assert card["headline"] == "Log the night meal every day this week"
    assert card["foot"] == "7 days left"                                    # to the target's own end, not "last day"
    assert "no target set" not in card["subcaption"] and "next week" not in card["subcaption"]
    assert [x["value"] for x in card["stats"]] == ["1", "2"]                # plain counts until the week lines up
