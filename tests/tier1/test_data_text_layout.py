"""A text that reports data is laid out; a text that talks is not (data_layout.py).

Founder, 2026-12-10, after the labelled recap: "keep in mind this should also be the default formatting for log
texts and stuff like that." The coach writes labelled lines when the text is data; code only renders them.
"""
from __future__ import annotations

import pytest

import config
import data_layout as dl
from workouts.summary_card import bold

LOG = ("logged: steak 0.65 lb, 620 cal, 62g protein · yogurt, 130 cal, 12g protein\n"
       "my guesses: 1 cup rice · 1 oz feta · 1/2 cup mango pico\n"
       "today: 1,170 cal · 83g protein\n"
       "Anything off?")


def test_a_meal_log_is_laid_out_label_bullets_blank_lines_and_the_question_apart():
    out = dl.layout(LOG)
    assert out.split("\n") == [
        bold("LOGGED"), "• steak 0.65 lb, 620 cal, 62g protein", "• yogurt, 130 cal, 12g protein", "",
        bold("MY GUESSES"), "• 1 cup rice", "• 1 oz feta", "• 1/2 cup mango pico", "",
        bold("TODAY"), "• 1,170 cal", "• 83g protein", "",
        "Anything off?"]
    assert dl.layout(out) == out                                               # laying it out twice changes nothing


@pytest.mark.parametrize("talk", [
    "That happens. You've already had protein at breakfast 3 days this week.",
    "Here's the rule: aim for about 25-30g protein at each real meal.",                  # a sentence with a colon
    "Next time: try 2 slices of cheese with a few slices of deli turkey.",
    "tomorrow: eat lunch before 1",                                                      # one label, one item
    "Today on your calendar:\n12:30–1:30pm: Data 104C discussion\n3:30–5pm: CS 70 lecture",   # times are not labels
    "Rdl demo: https://youtu.be/S6rqpxVGKZ4?t=1060",
    "https://app.cued.fit/c/gcal/MW9tHM2u2qJw",
    "ok: sounds good · see you then",                                                    # not a label word
    "I logged the shake: 160 cal and 30g protein. You're at 1,330 cal and 113g.",
    "", "No.",
])
def test_talk_is_returned_exactly_as_written(talk):
    assert dl.layout(talk) == talk
    assert not dl.is_data_text(talk)


def test_the_coach_chooses_its_own_labels_there_is_no_list():
    out = dl.layout("set: essay reminder Sat 10:30am · Sat 1:30pm · Sat 7pm\nmoved: lunch reminder to 1pm today")
    assert bold("SET") in out and bold("MOVED") in out and "• Sat 1:30pm" in out and "• lunch reminder to 1pm today" in out
    out = dl.layout("left today: 530 cal · 35g protein\nDinner covers it.")
    assert out.split("\n")[0] == bold("LEFT TODAY") and out.endswith("\n\nDinner covers it.")


def test_each_text_of_a_reply_is_laid_out_on_its_own():
    reply = "logged: banana, 105 cal · grapes, 1 cup, 105 cal\ntoday: 1,540 cal · 115g protein\n---\nThat's a good place to end the day."
    out = dl.layout(reply)
    first, second = out.split("\n---\n")
    assert first.startswith(bold("LOGGED")) and "• 115g protein" in first
    assert second == "That's a good place to end the day."
    from sms import split_bubbles
    assert len(split_bubbles(out)) == 2


def test_the_recap_labels_come_out_the_same_as_the_recap_layout():
    import day_recap
    raw = "food: shake at lunch · steak bowl at dinner\ntraining: lower 38 min · incline walk 60 min\ntomorrow: eat lunch before 1"
    assert dl.layout(raw) == day_recap.layout(raw)


def test_the_instructions_exist_only_with_the_switch_and_say_when_not_to(monkeypatch):
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False)
    assert dl.prompt_block() is None
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", True)
    block = dl.prompt_block()
    assert "labelled lines" in block and "When not to: talking" in block and "One item with its total is a sentence" in block


def test_the_block_reaches_the_coach_and_a_reply_is_laid_out_only_with_the_switch(db, monkeypatch):
    from agent_loop import build_loop_context
    from models import get_session, User
    from tests.factories import make_user
    u = make_user(db, onboarding_step=3, name="Ed")
    s = get_session()
    try:
        monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False)
        assert "LAYING OUT A TEXT THAT REPORTS DATA" not in build_loop_context(s.get(User, u.id), s)
        monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", True)
        assert "LAYING OUT A TEXT THAT REPORTS DATA" in build_loop_context(s.get(User, u.id), s)
    finally:
        s.close()


def test_plain_voice_leaves_the_layout_alone():
    import plain_voice
    out = dl.layout(LOG)
    assert plain_voice.plainify(out) == out


@pytest.mark.parametrize("drawn", [
    "LOGGED\n- 3 scrambled eggs: 250 cal, 19g protein\n- Banana: 105 cal, 1g protein\n\nTODAY\n- 805 cal\n- 41g protein\n\nLet me know if the butter was more.",
    "**LOGGED**\n- 3 scrambled eggs: 250 cal, 19g protein\n- Banana: 105 cal, 1g protein\n**TODAY**\n- 805 cal\n- 41g protein\nLet me know if the butter was more.",
    "LOGGED:\n• 3 scrambled eggs: 250 cal, 19g protein\n• Banana: 105 cal, 1g protein\nTODAY:\n• 805 cal\n• 41g protein\n\nLet me know if the butter was more.",
])
def test_a_layout_the_coach_drew_by_hand_comes_out_the_same(drawn):
    """Live 2026-12-10: about one reply in three came back as capitals headings over dashes, or with asterisks."""
    assert dl.layout(drawn).split("\n") == [
        bold("LOGGED"), "• 3 scrambled eggs: 250 cal, 19g protein", "• Banana: 105 cal, 1g protein", "",
        bold("TODAY"), "• 805 cal", "• 41g protein", "",
        "Let me know if the butter was more."]


def test_a_heading_with_a_comma_and_a_plain_dash_list_without_a_heading():
    assert dl.layout("**SET, SATURDAY**\n- 10:30am\n- 1:30pm\n- 7pm\nWhen is the essay due?").split("\n") == [
        bold("SET, SATURDAY"), "• 10:30am", "• 1:30pm", "• 7pm", "", "When is the essay due?"]
    plain = "Here's your leg day.\n1. Back squat: 3x5 at 95\n2. Leg press: 3x10 at 170\n- keep your back flat"
    assert dl.layout(plain) == plain                                           # a list in a sentence reply is not a layout
    assert dl.layout("OK\nSee you at 6.") == "OK\nSee you at 6."               # capitals with no bullets under them


def test_a_short_lead_in_over_dashes_is_drawn_as_its_heading():
    """Live 2026-12-10 (user 108): 'I logged:' over two dash items went out as typed."""
    raw = "I logged:\n- Grüns, 1 pack: 35 cal, 1g protein\n- SmartSweets, a regular 50g bag: 130 cal, 0g protein\n\nThat puts today at 945 cal and 41g protein."
    assert dl.layout(raw).split("\n") == [
        bold("LOGGED"), "• Grüns, 1 pack: 35 cal, 1g protein", "• SmartSweets, a regular 50g bag: 130 cal, 0g protein", "",
        "That puts today at 945 cal and 41g protein."]
    # a lead-in over ONE dash, a long sentence ending in a colon, and a numbered plan are not layouts
    for talk in ("Here's what I'd do:\n- eat before 5",
                 "Moving is still worth it for your legs and circulation on a flight this long:\n- Walk the aisle every hour.\n- Do calf raises.",
                 "Here's your leg day:\n1. Back squat: 3x5 at 95\n2. Leg press: 3x10 at 170"):
        assert dl.layout(talk) == talk
