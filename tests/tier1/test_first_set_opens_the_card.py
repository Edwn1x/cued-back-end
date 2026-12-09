"""They went to the gym without saying so, and the first text was a finished exercise.

Production 2026-12-08 (user 110, upper/lower, iMessage since the day before, told "tomorrow's card will be upper"):
  1:00 pm  "Gym time, Sue. Go get it in."                      (her program's own ping; no card goes with it)
  1:38 pm  "alright I finished one sided pull 25lbs each side 3 sets 12 reps each"
           →  "Logged: single-arm pulls, 25 lb, 3×12 on each side." / "What's next?"
No card ever opened. And a pattern read "pull" out of the notes as the day she trained: her pointer became a
confirmed "pull" day, which is not in an upper/lower split, so her program block started calling an upper day lower.
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user


@pytest.fixture
def tools_on(monkeypatch):
    for f in ("LOG_WORKOUT_TOOL_ENABLED", "START_WORKOUT_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)


def _log(uid, notes, **extra):
    from agent_tools import dispatch_tool
    return dispatch_tool("log_workout", {"exercises": [{"name": "single-arm row", "sets": 3, "reps": 12, "weight": 25}],
                                         "notes": notes, **extra}, uid)


def test_a_day_word_in_the_notes_is_not_her_day_unless_it_is_one_of_her_days(db, tools_on):
    from split_pointer import get_split_pointer
    u = make_user(db, onboarding_step=3, current_split="upper_lower", confirmed_training_split="upper_lower")
    out = _log(u.id, "one sided pull 25lbs each side, 3 sets of 12")
    assert out.startswith("ok")
    p = get_split_pointer(u.id)
    assert p is None or p["day"] in ("upper", "lower"), p          # never a confirmed "pull" on an upper/lower split


def test_on_a_split_that_has_the_day_the_notes_still_count(db, tools_on):
    from split_pointer import get_split_pointer
    u = make_user(db, onboarding_step=3, current_split="ppl", confirmed_training_split="ppl")
    _log(u.id, "pull day, rows felt good")
    p = get_split_pointer(u.id)
    assert p and p["day"] == "pull" and p["source"] == "confirmed"


def test_a_day_the_coach_passes_is_still_taken_as_said(db, tools_on):
    from split_pointer import get_split_pointer
    u = make_user(db, onboarding_step=3, current_split="upper_lower", confirmed_training_split="upper_lower")
    _log(u.id, "felt strong", split_day="upper")
    assert get_split_pointer(u.id)["day"] == "upper"


def test_with_no_split_on_file_the_notes_are_read_as_before(db, tools_on):
    from split_pointer import get_split_pointer
    u = make_user(db, onboarding_step=3, current_split=None, confirmed_training_split=None)
    _log(u.id, "pull day")
    assert get_split_pointer(u.id)["day"] == "pull"


def test_the_coach_is_told_what_to_do_when_they_started_without_it():
    from agent_tools import LOG_WORKOUT_TOOL, START_WORKOUT_SESSION_TOOL
    d = LOG_WORKOUT_TOOL["description"]
    assert "they started without you. Call start_workout_session first" in d
    assert "Never answer a set report with 'what's next?': the plan is yours" in d
    s = START_WORKOUT_SESSION_TOOL["description"]
    assert "they are ALREADY training and told you what they have done" in s and "call log_workout with those sets" in s
