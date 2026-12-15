"""Training days are what they said, not what a side process guessed from a passing mention.

Live 2026-12-13/14 (user 108): she agreed to a weekly check-in ("I'm thinking every Sunday if that works for you?"
→ Yes → "Ok, Sundays it is"). The per-turn decisions extractor wrote confirmed_training_days='sun' (her form said
4 days a week, no days named). Monday's briefing then told her "It's a rest day". The founder: "wheres it getting
this wrong info from?" Same writer as 2026-10-19 (user 40, "I can't go to the gym till Wednesday" → 'wed').
"""
from __future__ import annotations

import inspect

from tests.tier1.test_briefing_completeness import _fresh, _patch_weather, _utc, brief_on  # noqa: F401
from tests.factories import make_user


def test_the_decisions_extractor_no_longer_asks_for_or_writes_training_days():
    import app
    src = inspect.getsource(app.extract_and_store_decisions)
    assert '"training_days"' not in src
    assert "user.confirmed_training_days =" not in src


def test_a_stray_one_day_mention_is_not_their_week():
    import heartbeat
    from types import SimpleNamespace
    h = SimpleNamespace(id=108, confirmed_training_days="sun", workout_days="4")
    assert heartbeat._training_days(h) == set()
    assert heartbeat._committed_per_week(h) == 4
    named = SimpleNamespace(id=1, confirmed_training_days="mon,wed,fri", workout_days="3")
    assert heartbeat._training_days(named) == {"mon", "wed", "fri"}
    assert heartbeat._committed_per_week(named) == 3


def test_briefing_never_calls_a_day_rest_or_workout_without_named_days(db, brief_on, monkeypatch):
    import heartbeat
    _patch_weather(monkeypatch)
    user = make_user(db, wake_time="09:00", sleep_time="01:00", workout_days="4", confirmed_training_days="sun")
    s, u = _fresh(db, user)
    try:
        sig = heartbeat._morning_open_signal(u, s, now=_utc(10, 0))
    finally:
        s.close()
    assert sig
    assert "Today: a rest day" not in sig and "(they train sun)" not in sig
    assert "no training days named (they said 4 a week)" in sig
    assert "that is theirs to say" in sig


def test_named_days_still_give_the_day(db, brief_on, monkeypatch):
    import heartbeat
    _patch_weather(monkeypatch)
    # DAY is Friday 2026-10-02
    user = make_user(db, wake_time="09:00", sleep_time="01:00", workout_days="mon,wed,fri", confirmed_training_days=None)
    s, u = _fresh(db, user)
    try:
        sig = heartbeat._morning_open_signal(u, s, now=_utc(10, 0))
    finally:
        s.close()
    assert "a workout day (they train mon/wed/fri)" in sig
