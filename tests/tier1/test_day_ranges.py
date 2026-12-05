"""'mon thru sat' is six days, not two.

Build simulations, 2026-12-04 (twice, today's setup flow): "Mon thru sat usually, push pull legs
twice" was stored as workout_days "mon,sat", the summary said "training mon/sat", and the
program came out as "mon push · sat pull ... 2 days". The person corrected it twice before it
was fixed. parse_stats (code, which wins over the extractor) listed the day names it saw and
knew nothing about a range.

Also here: a day named as the rest day is not a training day ("Sunday (rest day)").
"""
from __future__ import annotations

import pytest

import config

SIX = "mon,tue,wed,thu,fri,sat"


def _days(text):
    import onboarding_agent as oa
    return oa.parse_stats(text).get("workout_days")


@pytest.mark.parametrize("text,want", [
    ("Mon thru sat usually, push pull legs twice", SIX),
    ("mon-fri", "mon,tue,wed,thu,fri"),
    ("monday through friday, mornings", "mon,tue,wed,thu,fri"),
    ("i go mon to thu", "mon,tue,wed,thu"),
    ("tues – sat", "tue,wed,thu,fri,sat"),
    ("Monday-Saturday", SIX),
    ("fri thru mon", "mon,fri,sat,sun"),                       # a range over the weekend wraps
    ("mon-wed and then fri", "mon,tue,wed,fri"),
    ("weekdays after class", "mon,tue,wed,thu,fri"),
])
def test_a_range_of_days_is_every_day_in_it(text, want):
    assert _days(text) == want


@pytest.mark.parametrize("text,want", [
    ("mon wed fri", "mon,wed,fri"),
    ("mon and sat", "mon,sat"),
    ("tuesdays and thursdays", "tue,thu"),
    ("4 days a week", "4"),
])
def test_a_plain_list_is_unchanged(text, want):
    assert _days(text) == want


def test_the_rest_day_is_not_a_training_day():
    alex = "Mon-Wed (High Volume) Thur-Sat (Low Volume) Sunday (rest day) Start/End: Run 1-2 miles"
    assert _days(alex) == SIX
    assert _days("mon thru fri, sat and sun off") == "mon,tue,wed,thu,fri"
    assert _days("mon tue thu fri, rest on wed") == "mon,tue,thu,fri"
    assert _days("im off work mon and tue so those work") == "mon,tue"      # off WORK is a day they can train


def test_switched_off_it_lists_only_the_names_it_sees(monkeypatch):
    monkeypatch.setattr(config, "DAY_RANGE_PARSE_ENABLED", False)
    assert _days("Mon thru sat usually") == "mon,sat"
