"""
Live 2026-12-04 14:31 ET (user 106, Grace, NYU): two replies in a row went out with the
model's note to itself as the first paragraph. Neither had a _NARRATION_RE phrase or two
planning markers, so looks_like_narration() let them through verbatim:

  msg 12880  "she said she ate but didn't say what, so i'll ask what she had.\n\nwhat'd u have"
  msg 12883  "numbers match; no edit needed.\n\ni logged it: mac and cheese, garlic bread, tofu,
              brown rice and a gatorade. that's 1030 cal and 35g protein."

The head-note shape: first paragraph opens in the third person about the user or says what
the model is about to do; the rest is the text. Flag it, salvage the tail.
"""
from __future__ import annotations

import pytest

MSG_12880 = "she said she ate but didn't say what, so i'll ask what she had.\n\nwhat'd u have"
MSG_12883 = ("numbers match; no edit needed.\n\ni logged it: mac and cheese, garlic bread, tofu, "
             "brown rice and a gatorade. that's 1030 cal and 35g protein.")


@pytest.mark.parametrize("text, tail", [
    (MSG_12880, "what'd u have"),
    (MSG_12883, "i logged it: mac and cheese, garlic bread, tofu, brown rice and a gatorade. that's 1030 cal and 35g protein."),
    ("he wants the card moved, so i'll just confirm.\n\nmoved it to 7. ur set", "moved it to 7. ur set"),
    ("They didn't answer the steps question yet.\n\nroughly how many steps u get a day", "roughly how many steps u get a day"),
])
def test_the_live_head_notes_are_caught_and_the_text_is_salvaged(text, tail):
    from agent_tools import looks_like_narration, salvage_direct_reply
    assert looks_like_narration(text)
    assert salvage_direct_reply(text) == tail


@pytest.mark.parametrize("text", [
    # two direct paragraphs — the coach talking to them, no note to self
    "i logged it: latte and a chocolate muffin.\n\ni guessed a 16oz latte with whole milk. tell me if that's off",
    "ur at 1670 so far.\n\na pic of the plate works too btw",
    # one paragraph, even with the phrase — nothing to salvage, not this shape
    "numbers match, ur good",
    "no edit needed, the log already says 2 eggs",
    # the user's own third person about someone else, in the tail not the head
    "bet.\n\nshe can come too, the card works for two",
])
def test_ordinary_replies_are_not_head_notes(text):
    from agent_tools import looks_like_narration, _head_note
    assert _head_note(text) is None
    assert not looks_like_narration(text)


def test_a_third_person_opener_that_reports_nothing_is_not_a_head_note():
    """"they're upset fr / i'll back off" is a marker cluster, not a head note: the existing
    rule (test_salvage_declines_when_there_is_no_clean_trailing_line) keeps it unsalvaged."""
    from agent_tools import _head_note, salvage_direct_reply
    text = "they're upset fr\n\ni'll back off"
    assert _head_note(text) is None
    assert salvage_direct_reply(text) is None


def test_a_long_tail_is_not_salvaged_as_a_head_note():
    from agent_tools import _head_note
    text = "she said she ate.\n\n" + ("real words " * 40)
    assert _head_note(text) is None
