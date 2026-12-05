"""A note to itself in one paragraph is still not a text.

Live check of the Sunday sit-down, 2026-12-04 (the ordinary reply path, after #356):
to "not this week, got finals coming up" the coach's whole reply was

    he only said "finals coming up," and putting them on my radar with a made-up date would be
    worse than leaving them off. better to ask him for the date, in a bubble like: when's ur
    first final

#356 catches a note in the FIRST paragraph when a real line follows it. This is one paragraph:
it opens about the user in the third person, reports what they did, and says what the model
plans to do about it. When the planned line is quoted at the end ("in a bubble like: …"), that
line is the text; otherwise the loop nudges once and drops a repeat, as it does for any plan.
"""
from __future__ import annotations

import pytest

LEAK = ("he only said \"finals coming up,\" and putting them on my radar with a made-up date would be worse than "
        "leaving them off. better to ask him for the date, in a bubble like: when's ur first final")


def test_the_single_paragraph_note_is_narration():
    from agent_tools import looks_like_narration
    assert looks_like_narration(LEAK) is True


def test_the_line_it_planned_to_send_is_what_goes():
    from agent_tools import salvage_direct_reply
    assert salvage_direct_reply(LEAK) == "when's ur first final"


@pytest.mark.parametrize("text", [
    "she didn't say what she ate, so it's better to ask her what it was before logging anything",
    "they asked for the card but didn't say which day. should ask them which day first",
    "he mentioned a thumb injury earlier; safer to ask him if it still hurts before programming pulls",
])
def test_other_notes_of_the_same_shape(text):
    from agent_tools import looks_like_narration, salvage_direct_reply
    assert looks_like_narration(text) is True and salvage_direct_reply(text) is None      # nothing quoted to send: nudge


@pytest.mark.parametrize("text", [
    "he said he'd come lift with u? bring him, 6pm works",                 # about their friend
    "she wants u resting it? then listen to her, no pressing this week",   # about their PT
    "they said the gym closes at 10 tonight, so go before 9",              # about the gym staff
    "ask him what he benches and i'll build u both a day",                  # talking TO the user about a friend
    "when's ur first final",
])
def test_talking_about_someone_else_is_still_a_reply(text):
    from agent_tools import looks_like_narration
    assert looks_like_narration(text) is False, text
