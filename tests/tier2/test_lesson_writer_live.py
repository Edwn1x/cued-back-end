"""Tier-2, live model: the background lesson writer on real exchanges (users 51 and 103, 2026-12-21 and 12-22).

The first five each produced a lesson on the day and corrected nothing. The next three are corrections. The last is
a correction whose lesson is already held.

Run: python3 -m pytest tests/tier2/test_lesson_writer_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.tier2


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    import config
    monkeypatch.setattr(config, "LESSONS_MODEL_GATE_ENABLED", True)


HELD = ["Re-read their last few messages before asking a question; don't ask for something they just said.",
        "When they say they're eating at a restaurant, ask what that place serves instead of generic advice.",
        "Confirm their daily exercise target before comparing it to totals."]


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("msg,prior,resp", [
    ("I wanna break a 6min mile",
     "Don't put intervals the day before or after legs. Your legs won't recover in time. Is there a distance or time you're trying to beat?",
     "That's doable. A sub-6 mile is 1:30 per 400, four laps in a row."),
    ("Tell me about my heart rate",
     "That 400m split was your second fastest ever, on an empty stomach. Push is tomorrow.",
     "Your resting heart rate is 64, the same as your 7-day average. Your HRV is 34ms, up from your usual 30."),
    ("And 3 sips of mango brisk from Taco Bell",
     "I logged the Coke Zero as a 12 oz can, so it adds 0 cal. You're still at 1,816 cal and 152g protein today.",
     "I logged the Brisk Mango. I counted 3 sips as about 3 oz, which is 20 cal."),
    ("Bring the card to the front",
     "When you're done, slide the bar at the bottom of the card. I'll go off whatever it saves.",
     "I sent your pull card again, so it's at the bottom of the thread now."),
    ("I had an egg but I have a shift today until 8",
     "[poll \"Had dinner yet after legs?\": Already ate / Eating now / Not yet]",
     "I logged the egg. You're at 900 cal and 69g protein today. You just did legs, so eat a real dinner after your shift."),
])
def test_a_text_that_corrects_nothing_writes_no_lesson(msg, prior, resp, run):
    import lessons
    out = lessons.extract_lesson(msg, prior, resp, user_id=None, held=HELD)
    print(f"\n--- {msg!r}: {out}")
    assert out is None


CORRECTIONS = [
    ("I ate the steak already wym?",
     "Then the ribeye can be dinner later tonight, since you don't run tomorrow.",
     "You're right, my bad. I have the whole ribeye logged for last night."),
    ("Wait wym we said pull today no?",
     "Tomorrow is pull, so today is yours. I set a reminder to call your mom on Sunday at 6pm.",
     "My bad, you're right. Pull is today around 1. I fixed my text above."),
    ("Not taking Adderall / And I dont usually take pre workout",
     "A matcha has less caffeine than a coffee, which matters if you're also taking your usual Adderall and pre-workout stack before pull at 1.",
     "Got it, my bad for assuming that. I updated what I have on you."),
]


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("msg,prior,resp", CORRECTIONS)
def test_a_correction_becomes_a_lesson(msg, prior, resp, run):
    import lessons
    out = lessons.extract_lesson(msg, prior, resp, user_id=None, held=HELD)
    print(f"\n--- {msg!r}: {out}")
    assert out


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_correction_whose_lesson_is_already_held_is_not_written_again(run):
    import lessons
    msg, prior, resp = CORRECTIONS[0]
    held = HELD + ["Before suggesting a specific food for a later meal, check the logged meals and the pantry "
                   "to confirm they still have it and haven't already eaten it."]
    out = lessons.extract_lesson(msg, prior, resp, user_id=None, held=held)
    print(f"\n--- already held: {out}")
    assert out is None


# ─── the nightly merge ──────────────────────────────────────────────────────
# Four lessons written inside eleven minutes on 2026-12-22 (user 51): two word the same miss, two are their own.

SAME_HOUR = [
    {"id": "a1", "ts": "2026-12-22T04:24:10+00:00",
     "text": "When they log their oats, start from their usual (rolled oats plus 1 scoop whey) and only change what they say changed."},
    {"id": "b2", "ts": "2026-12-22T04:25:30+00:00",
     "text": "When logging a meal they make regularly (like their oats), go with their usual ingredients from past logs."},
    {"id": "c3", "ts": "2026-12-22T04:31:00+00:00",
     "text": "I can't see which bubble they quote-reply to. When a short reply could answer more than one of my messages, ask which one."},
    {"id": "d4", "ts": "2026-12-22T04:35:00+00:00",
     "text": "During school breaks, check the gym's posted break hours before saying the floor is open."},
]


def test_two_wordings_of_one_miss_are_merged_and_the_others_are_left():
    """It may leave the pair for another night (it is told to, when unsure), so: merged in at least one of three
    reads, and no read ever touches the other two."""
    import lessons
    merged = 0
    for run in (1, 2, 3):
        groups = lessons.same_lesson_groups(SAME_HOUR)
        print(f"\n--- run {run}: {groups}")
        touched = {i for g in groups for i in [g["keep"]] + g["drop"]}
        assert touched <= {"a1", "b2"}
        merged += touched == {"a1", "b2"}
    assert merged >= 1


@pytest.mark.parametrize("run", [1, 2, 3])
def test_different_lessons_written_together_are_not_merged(run):
    import lessons
    groups = lessons.same_lesson_groups([SAME_HOUR[0], SAME_HOUR[2], SAME_HOUR[3]])
    print(f"\n--- run {run}: {groups}")
    assert groups == []
