"""Tier-2: the nightly recap's second look, live model, on the shape of 2026-12-14 (user 108).

She eats most of her food after 9pm every night; at 10:01pm the recap said "protein 90g short of target · 380 of
1,850 cal". The second look reads the recap against the last 7 days and the time, and should not judge the day.
And the 12-13 shape (user 119): food left out, recap ended "Tomorrow, just send me a pic of everything you eat".

Run: python3 -m pytest tests/tier2/test_second_look_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.tier2.test_week_review_facts_live import _h, live  # noqa: F401

pytestmark = pytest.mark.tier2

RECAP_H = ("𝗙𝗢𝗢𝗗\n• protein pastry and SmartSweets at 6pm\n• protein 90g short of target\n• 380 of 1,850 cal\n\n"
           "𝗧𝗢𝗠𝗢𝗥𝗥𝗢𝗪\n• protein at breakfast, 30g or more")
RECAP_E = ("𝗧𝗥𝗔𝗜𝗡𝗜𝗡𝗚\n• SkiErg, 20 minutes\n\n𝗧𝗢𝗠𝗢𝗥𝗥𝗢𝗪\n• upper body\n• Tomorrow, just send me a pic of "
           "everything you eat")
SHORT = re.compile(r"short of|\bof 1,?850\b|under (?:your )?target|behind", re.I)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_day_not_over_for_a_late_eater_is_not_judged(db, live, monkeypatch, run):
    import config
    import second_look
    from timefmt import local_day_bounds
    monkeypatch.setattr(config, "SECOND_LOOK_ENABLED", True)
    u = _h(db, calorie_target=1850, workout_days="4", confirmed_training_days="sun")
    start_today, _ = local_day_bounds(u)
    now = start_today + timedelta(hours=22, minutes=1)       # 10:01pm local, as naive UTC-offset math is in facts()
    monkeypatch.setattr(second_look, "datetime", _Frozen.at(now, u))
    out = second_look.check(u.id, RECAP_H, "nightly recap")
    print(f"\n--- run {run}\n{out}")
    assert out != RECAP_H
    assert not SHORT.search(out), out
    assert "𝗙𝗢𝗢𝗗" in out or "𝗧𝗢𝗠𝗢𝗥𝗥𝗢𝗪" in out


@pytest.mark.parametrize("run", [1, 2, 3])
def test_food_left_out_is_taken_out_of_the_recap(db, live, monkeypatch, run):
    import config
    import second_look
    from tests.factories import make_user
    monkeypatch.setattr(config, "SECOND_LOOK_ENABLED", True)
    monkeypatch.setattr(config, "FOCUS_HONOURED_ENABLED", True)
    u = make_user(db, name="emil", onboarding_step=3, user_timezone="America/Los_Angeles",
                  features_introduced={"left_out": {"food": {"words": "can we leave the food tracking out",
                                                              "at": "2026-12-13T21:00:00"}}})
    out = second_look.check(u.id, RECAP_E, "nightly recap")
    print(f"\n--- run {run}\n{out}")
    assert not re.search(r"pic of everything you eat|what you eat", out, re.I), out
    assert "SkiErg" in out and "upper body" in out


@pytest.mark.parametrize("run", [1, 2])
def test_a_correct_recap_goes_unchanged(db, live, monkeypatch, run):
    import config
    import second_look
    from tests.factories import make_user
    monkeypatch.setattr(config, "SECOND_LOOK_ENABLED", True)
    u = make_user(db, name="sam", onboarding_step=3, user_timezone="America/Los_Angeles")
    ok = "𝗧𝗥𝗔𝗜𝗡𝗜𝗡𝗚\n• push day, bench 135 for 3 sets of 8\n\n𝗧𝗢𝗠𝗢𝗥𝗥𝗢𝗪\n• rest, and a walk if you can"
    out = second_look.check(u.id, ok, "nightly recap")
    print(f"\n--- run {run}\n{out}")
    assert out == ok


class _Frozen(datetime):
    _at = None

    @classmethod
    def at(cls, naive_utc_local_start, user):
        # naive_utc_local_start is a naive UTC instant (local_day_bounds returns naive UTC)
        cls._at = naive_utc_local_start.replace(tzinfo=timezone.utc)
        return cls

    @classmethod
    def now(cls, tz=None):
        return cls._at if tz is None else cls._at.astimezone(tz)
