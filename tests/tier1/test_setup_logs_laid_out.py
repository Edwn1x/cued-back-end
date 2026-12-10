"""A meal logged mid-setup is laid out like any other log (data_layout.py).

Live 2026-12-10 (user 115): the first reply a new person got to their food was a paragraph ("I logged breakfast and
lunch at 1,250 cal and 76g protein. My guesses were 2 eggs with a chicken breast and 2 toasts, plus a regular plate
of injera and stew...") because the setup instructions say "one paragraph" and outranked the layout. And the code
that shapes a setup reply joined lines with spaces.
"""
from __future__ import annotations

import config
from workouts.summary_card import bold

LAID = (f"{bold('LOGGED')}\n• 2 eggs, chicken breast, 2 toasts, 520 cal, 52g protein\n• injera with stew, 730 cal, 24g protein\n\n"
        f"{bold('MY GUESSES')}\n• one chicken breast\n• a regular plate of injera\n\n"
        "Soy milk alone for dinner is light. What do you usually eat at night?")


def test_the_setup_shape_line_makes_room_for_the_layout_only_with_the_switch(monkeypatch):
    import intake
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False)
    assert intake._shape_line() == intake._SHAPE
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", True)
    line = intake._shape_line()
    assert line.startswith(intake._SHAPE) and "labelled lines" in line and "ONE question as the plain line under them" in line
    assert "no totals against targets" in line                                  # they have no targets yet


def test_dropping_a_repeated_question_keeps_a_laid_out_text_laid_out():
    from onboarding_agent import strip_questions
    kept = strip_questions(LAID)
    assert kept.split("\n")[:3] == LAID.split("\n")[:3] and f"\n\n{bold('MY GUESSES')}\n" in kept
    assert kept.endswith("Soy milk alone for dinner is light.") and "What do you usually eat" not in kept
    # a text that is only the layout and a question keeps the layout
    only = f"{bold('LOGGED')}\n• a\n• b\n\nWhat time do you train?"
    assert strip_questions(only) == f"{bold('LOGGED')}\n• a\n• b"
    # ordinary prose is handled exactly as before
    assert strip_questions("Nice. What time do you train?") == "Nice."
    assert strip_questions("What time do you train?") == ""


def test_an_appended_ask_goes_on_its_own_line_under_a_layout():
    import inspect
    import onboarding_agent as oa
    src = inspect.getsource(oa.shape_reply)
    assert 'f"{text.rstrip()}\\n\\n{appended}" if "\\n• " in f"\\n{text}" else f"{text.rstrip()} {appended}"' in src
