"""The goals someone ticked read the way a person would say them (closed PR #399, review of 2026-12-22).

Four sign-ups ticked all five goals; the first question read "You put down fat loss and muscle building and strength
and general fitness and endurance on the form."
"""
from __future__ import annotations

import pytest


@pytest.mark.parametrize("goal,said", [
    ("muscle_building", "building muscle"),
    ("fat_loss,muscle_building", "recomp"),
    ("muscle_building,strength", "building muscle and getting stronger"),
    ("fat_loss,muscle_building,strength", "losing fat, building muscle and getting stronger"),
    ("fat_loss,muscle_building,strength,general_fitness,endurance", "losing fat, building muscle and more"),
    ("strength, strength", "getting stronger"),
    ("", "your goal"),
    ("climbing", "climbing"),
])
def test_the_goal_list_reads_like_a_person_said_it(goal, said):
    from onboarding_agent import _goal_label
    assert _goal_label(goal) == said


def test_the_first_question_uses_it_as_is():
    import goal_first
    from onboarding_agent import _goal_label

    class U:
        name, goal = "Jake", "fat_loss,muscle_building,strength"
    _hello, ask = goal_first.hook_texts(U(), _goal_label(U.goal))
    assert ask.startswith("You put down losing fat, building muscle and getting stronger on the form.")
