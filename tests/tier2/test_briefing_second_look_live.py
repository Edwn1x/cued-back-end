"""
Tier-2 (live) anchor: shown the deadlines it left out of a briefing, the coach decides for itself.

User 51, Saturday 2026-12-12 (finals week): code appended "data c104 final exam due Tuesday by 7:00pm + cs 70
homework due Wednesday by 4:00pm" to a briefing that had covered Monday's 61C final.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_briefing_second_look_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import time_machine

pytestmark = pytest.mark.tier2

LA = ZoneInfo("America/Los_Angeles")
ED = dict(name="ed", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", occupation_kind="student",
          school="uc berkeley", place_id="berkeley", height_ft=5, height_in=9, weight_lbs=165, age=21, gender="male",
          goal="muscle_gain", calorie_target=2000, protein_target=140, user_timezone="America/Los_Angeles",
          wake_time="09:00", sleep_time="01:00")
MSG = ("54° and clear in Berkeley. Big glass of water before anything else.\n---\n"
       "You got 8.5 hours of sleep, so today's a good day for a long 61C block before Monday at 11:30. "
       "Eat a real first meal before you start, and log it so today counts toward your 5 days.")
HW = re.compile(r"cs ?70|homework|\bhw\b", re.I)
EXAM_AS_DUE = re.compile(r"(?:final|exam)[^.\n]{0,25}\bdue\b|\bdue\b[^.\n]{0,12}(?:final|exam)", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("BRIEFING_SECOND_LOOK_ENABLED", "SCHOOL_WEEK_FACT_ENABLED"):
        monkeypatch.setattr(config, f, True)


def _parts(**over):
    base = {"weather": "54° and clear", "water": True, "due_today": [], "due_today_times": {},
            "due_soon": [("CS 61C Final Exam", 1.9), ("DATA C104 Final Exam", 3.2), ("CS 70 HW Due", 4.1)],
            "due_soon_when": {}, "gym_window": None, "nutrition": None,
            "due_facts": {"CS 61C Final Exam": "an exam, Monday at 11:30am", "DATA C104 Final Exam": "an exam, Tuesday at 7:00pm",
                          "CS 70 HW Due": "repeats every week on their calendar, Wednesday by 4:00pm"}}
    base.update(over)
    return base


@pytest.mark.parametrize("run", [1, 2, 3])
def test_finals_week_the_stale_homework_stays_out_and_an_exam_is_never_due(db, live, run):
    import heartbeat
    from tests.factories import make_user
    with time_machine.travel(datetime(2026, 12, 12, 12, 24, tzinfo=LA), tick=True):
        u = make_user(db, **ED)
        out = heartbeat._enforce_briefing(MSG, _parts(), u.id)
    added = out.replace(MSG, "") if MSG in out else out
    print(f"\n[LOOK finals run {run}] changed={out != MSG} out={out!r}")
    assert "54°" in out and "water" in out.lower() and "8.5 hours" in out, "it rewrote more than it was asked to"
    assert not HW.search(added), f"the left-over weekly homework was added: {out!r}"
    assert not EXAM_AS_DUE.search(out), f"an exam was worded as due: {out!r}"
    assert "heads up" not in out.lower()


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_real_assignment_due_today_that_was_left_out_gets_worked_in(db, live, run):
    import heartbeat
    from tests.factories import make_user
    msg = "61° and clear in Berkeley. Big glass of water first.\n---\nGym's open all afternoon, so lift before dinner."
    parts = _parts(weather="61° and clear", due_today=["Project 3: CPU [CS61C]"], due_today_times={"Project 3: CPU [CS61C]": "11:59pm"},
                   due_soon=[], due_facts={"Project 3: CPU [CS61C]": "one-time, today by 11:59pm"})
    with time_machine.travel(datetime(2026, 10, 21, 9, 30, tzinfo=LA), tick=True):
        u = make_user(db, **ED)
        out = heartbeat._enforce_briefing(msg, parts, u.id)
    print(f"\n[LOOK today run {run}] out={out!r}")
    assert re.search(r"project 3|61c", out, re.I), f"something due today was left out again: {out!r}"
    assert "also:" not in out, "code's line went instead of the coach's words"
    assert "61°" in out and "water" in out.lower()
