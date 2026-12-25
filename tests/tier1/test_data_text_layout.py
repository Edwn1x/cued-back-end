"""A text that reports data is laid out; a text that talks is not. One rule, one renderer, every path (data_layout.py).

Founder, 2026-12-10 morning: "this should also be the default formatting for log texts and stuff like that."
Founder, 2026-12-10 night, on two follow-up patches (a setup exception, one more hand-drawn form): "going back
towards the 'fix one specific thing now because it showed up as an issue' and moving away from the 'make a adaptable
and flexible solution in general'".

  - the rule is part of the voice prompt every path reads, not a block one path adds
  - the renderer runs at the one door every text leaves through
  - it recognises a list with a heading over it however it was written; it knows no labels and no special forms
"""
from __future__ import annotations

import pytest

import config
import data_layout as dl
from workouts.summary_card import bold


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", True)


WANT = [bold("LOGGED"), "• 3 scrambled eggs, 250 cal, 19g protein", "• banana, 105 cal, 1g protein", "",
        bold("TODAY"), "• 805 cal", "• 41g protein", "",
        "Let me know if the butter was more."]


@pytest.mark.parametrize("written", [
    # the compact form the rule teaches
    "logged: 3 scrambled eggs, 250 cal, 19g protein · banana, 105 cal, 1g protein\ntoday: 805 cal · 41g protein\nLet me know if the butter was more.",
    # the ways the live model drew it by hand on 2026-12-10
    "LOGGED\n- 3 scrambled eggs, 250 cal, 19g protein\n- banana, 105 cal, 1g protein\n\nTODAY\n- 805 cal\n- 41g protein\n\nLet me know if the butter was more.",
    "**Logged**\n- 3 scrambled eggs, 250 cal, 19g protein\n- banana, 105 cal, 1g protein\n**Today**\n- 805 cal\n- 41g protein\nLet me know if the butter was more.",
    "I logged:\n- 3 scrambled eggs, 250 cal, 19g protein\n- banana, 105 cal, 1g protein\n\nToday:\n- 805 cal\n- 41g protein\n\nLet me know if the butter was more.",
    "Logged:\n• 3 scrambled eggs, 250 cal, 19g protein\n• banana, 105 cal, 1g protein\nTODAY:\n* 805 cal\n* 41g protein\n\nLet me know if the butter was more.",
    # a mix of both in one text
    "Logged: 3 scrambled eggs, 250 cal, 19g protein · banana, 105 cal, 1g protein\n## Today\n- 805 cal\n- 41g protein\nLet me know if the butter was more.",
])
def test_a_list_with_a_heading_is_drawn_the_same_however_it_was_written(written):
    out = dl.layout(written)
    assert out.split("\n") == WANT
    assert dl.layout(out) == out                                                # drawing it twice changes nothing


@pytest.mark.parametrize("talk", [
    "That happens. You've already had protein at breakfast 3 days this week.",
    "Here's the rule: aim for about 25-30g protein at each real meal.",                  # a sentence with a colon
    "Next time: try 2 slices of cheese with a few slices of deli turkey.",
    "tomorrow: eat lunch before 1",                                                      # one group, one item
    "Squat: 3x5 at 95\nLeg press: 3x10 at 170",                                          # exercises as lines, not groups
    "Here's your leg day.\n1. Back squat: 3x5 at 95\n2. Leg press: 3x10 at 170",          # a numbered plan
    "Today on your calendar:\n12:30–1:30pm: Data 104C discussion\n3:30–5pm: CS 70 lecture",   # times are not labels
    "Moving is still worth it for your legs and circulation on a flight this long:\n- Walk the aisle every hour.\n- Do calf raises.",
    "Here's what I'd do:\n- eat before 5",                                               # a lead-in over ONE item
    "week one: mon push · tue pull · wed legs · thu upper · fri lower at 2pm. First one's today, upper. That work?",   # a template: its last 'item' is sentences
    "Rdl demo: https://youtu.be/S6rqpxVGKZ4?t=1060",
    "https://app.cued.fit/c/gcal/MW9tHM2u2qJw",
    "ok: sounds good · see you then",
    "I logged the shake: 160 cal and 30g protein. You're at 1,330 cal and 113g.",
    "OK\nSee you at 6.",
    "", "No.",
])
def test_talk_and_code_templates_are_returned_exactly_as_written(talk):
    assert dl.layout(talk) == talk and not dl.is_data_text(talk)


def test_the_coach_chooses_its_own_labels_there_is_no_list():
    out = dl.layout("set: essay reminder Sat 10:30am · Sat 1:30pm · Sat 7pm\nmoved: lunch reminder to 1pm today")
    assert bold("SET") in out and bold("MOVED") in out and "• Sat 1:30pm" in out and "• lunch reminder to 1pm today" in out
    out = dl.layout("left today: 530 cal · 35g protein\nDinner covers it.")
    assert out.split("\n")[0] == bold("LEFT TODAY") and out.endswith("\n\nDinner covers it.")


def test_a_recap_comes_out_as_the_recap_layout_does():
    import day_recap
    raw = "food: shake at lunch · steak bowl at dinner\ntraining: lower 38 min · incline walk 60 min\nalso: weighed 117.5 lb\ntomorrow: eat lunch before 1"
    assert dl.layout(raw) == day_recap.layout(raw)


def test_each_text_of_a_message_is_drawn_on_its_own():
    out = dl.layout("logged: banana, 105 cal · grapes, 1 cup, 105 cal\ntoday: 1,540 cal · 115g protein\n---\nThat's a good place to end the day.")
    first, second = out.split("\n---\n")
    assert first.startswith(bold("LOGGED")) and second == "That's a good place to end the day."
    from sms import split_bubbles
    assert len(split_bubbles(out)) == 2


# ── one rule: in the voice every path reads ──────────────────────────────────

def test_the_rule_is_in_the_voice_prompt_and_the_old_line_is_narrowed_to_talk(monkeypatch):
    from agent_loop import _voice_prompt
    on = _voice_prompt()
    assert "## LAYING OUT A TEXT THAT REPORTS DATA" in on and "on every path" in on and "When not to: talking" in on
    assert "No markdown, no headers, no bold, no bullet symbols. Numbers for exercise lists," not in on
    assert "What you SAY is plain sentences" in on
    assert _voice_prompt() == on                                                 # byte-identical call to call (the shared cache)
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False)
    off = _voice_prompt()
    assert "LAYING OUT A TEXT THAT REPORTS DATA" not in off and "no bullet symbols. Numbers for exercise lists," in off


def test_every_loop_context_ends_on_the_same_pointer_and_none_carries_the_rule_itself(db, monkeypatch):
    """The rule lives once, in the voice prompt. What each context ends on is a short pointer to it: with the rule
    only in the far prefix, three of nine mid-setup logs were laid out (live 2026-12-11); with the pointer, nine of nine."""
    from agent_loop import build_loop_context
    from models import get_session, User
    from tests.factories import make_user
    done = make_user(db, onboarding_step=3, name="Ed")
    s = get_session()
    try:
        ctx = build_loop_context(s.get(User, done.id), s)
        assert ctx.rstrip().endswith(dl.closing_line(done)) and dl.CLOSING in ctx and "whatever path this is" in dl.CLOSING
        assert dl.RULE not in ctx and "my guesses: 1 cup rice" not in ctx         # the long rule is not repeated per turn
        monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False)
        monkeypatch.setattr(config, "COPYABLE_OWN_TEXT_ENABLED", False)          # it stands under the heading on its own
        assert "THE SHAPE OF WHAT YOU SEND" not in build_loop_context(s.get(User, done.id), s)
    finally:
        s.close()


def test_setup_limits_what_is_said_and_defers_to_the_one_rule_for_data(monkeypatch):
    import intake
    assert "what you SAY is 1-3 short sentences" in intake._say_line() and "one paragraph" not in intake._say_line()
    assert "the voice guide" in intake._say_line() and "the voice guide lays data out" in intake._meal_report()
    for text in (intake._say_line(), intake._meal_report()):
        assert "bold" not in text and "bullet" not in text and "label" not in text      # no layout rule of its own
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False)
    assert intake._say_line() == intake._SHAPE_OLD and intake._meal_report() == "say what it was with ~cal and protein"


# ── one renderer: at the door every text leaves through ──────────────────────

def _sent(db, user):
    from models import Message
    db.expire_all()
    return [m.body for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out").order_by(Message.id)]


@pytest.mark.parametrize("message_type", ["freeform", "reminder", "onboarding", "heartbeat", "follow_up", "nightly_recap"])
def test_any_text_that_carries_a_list_is_drawn_at_the_door_whoever_wrote_it(db, monkeypatch, message_type):
    import sms
    from tests.factories import make_user
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    u = make_user(db, onboarding_step=3, preferred_channel="sms")
    sms.send_sms(u.phone, "set: gym Mon 2pm · gym Thu 2pm\nmoved: lunch to 1pm\nThat work?", user_id=u.id, message_type=message_type)
    (body,) = _sent(db, u)
    lines = body.replace("•", "-").split("\n")                                   # SMS sends a bullet as a hyphen
    assert lines[0] == bold("SET") and "- gym Mon 2pm" in lines and bold("MOVED") in lines and lines[-1] == "That work?"


def test_the_door_leaves_talk_alone_and_does_nothing_with_the_switch_off(db, monkeypatch):
    import sms
    from tests.factories import make_user
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    u = make_user(db, onboarding_step=3, preferred_channel="sms")
    sms.send_sms(u.phone, "Good. Eat a real dinner before 5.", user_id=u.id, message_type="heartbeat")
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False)
    sms.send_sms(u.phone, "set: gym Mon 2pm · gym Thu 2pm", user_id=u.id, message_type="freeform")
    first, second = _sent(db, u)
    assert first == "Good. Eat a real dinner before 5." and bold("SET") not in second and "gym Mon 2pm" in second


def test_plain_voice_leaves_a_drawn_text_alone():
    import plain_voice
    out = dl.layout("logged: banana, 105 cal · grapes, 105 cal\ntoday: 1,540 cal · 115g protein\nanything off?")
    plained = plain_voice.plainify(out)
    assert plained.split("\n")[:-1] == out.split("\n")[:-1] and plained.endswith("nything off?")


# ── code that reshapes a reply keeps its lines ───────────────────────────────

def test_dropping_a_repeated_question_keeps_the_lines_of_a_reply():
    from onboarding_agent import strip_questions
    raw = "logged: eggs, 250 cal · toast, 180 cal\nmy guesses: 2 eggs · 2 slices\nSoy milk alone for dinner is light. What do you usually eat at night?"
    kept = strip_questions(raw)
    assert kept.split("\n") == ["logged: eggs, 250 cal · toast, 180 cal", "my guesses: 2 eggs · 2 slices", "Soy milk alone for dinner is light."]
    assert dl.layout(kept).startswith(bold("LOGGED"))                           # still a list when it reaches the door
    assert strip_questions("logged: a, 1 cal · b, 2 cal\nWhat time do you train?") == "logged: a, 1 cal · b, 2 cal"
    assert strip_questions("Nice. What time do you train?") == "Nice."           # one line: exactly as before
    assert strip_questions("What time do you train?") == ""


def test_a_list_of_groups_is_drawn_as_the_groups_one_level_deep():
    """Live 2026-12-11 (user 103): two meals written as items under "Logged", each with its own items."""
    raw = ("Logged\n- lunch: wings 4-5, 450 cal, 41g protein · rice bowl, 300 cal · boiled lettuce, 40 cal\n"
           "- dinner: same as lunch · tomato and egg small plate, 200 cal, 12g protein\n"
           "- today: 1,780 cal · 110g protein\n\n"
           "My guesses: 4-5 wings per meal, and a plate of tomato and egg with about 2 eggs. Tell me if either is off.")
    assert dl.layout(raw).split("\n") == [
        bold("LUNCH"), "• wings 4-5, 450 cal, 41g protein", "• rice bowl, 300 cal", "• boiled lettuce, 40 cal", "",
        bold("DINNER"), "• same as lunch", "• tomato and egg small plate, 200 cal, 12g protein", "",
        bold("TODAY"), "• 1,780 cal", "• 110g protein", "",
        "My guesses: 4-5 wings per meal, and a plate of tomato and egg with about 2 eggs. Tell me if either is off."]
    # a list where only some items have a colon in them stays one group
    mixed = "Logged\n- eggs: 2, scrambled\n- banana, 105 cal\n- toast, 180 cal"
    assert dl.layout(mixed).split("\n") == [bold("LOGGED"), "• eggs: 2, scrambled", "• banana, 105 cal", "• toast, 180 cal"]
    # and items that carry a detail after a colon, none of them a list, stay items
    detail = "LOGGED\n- 3 scrambled eggs: 250 cal\n- Banana: 105 cal"
    assert dl.layout(detail).split("\n") == [bold("LOGGED"), "• 3 scrambled eggs: 250 cal", "• Banana: 105 cal"]


def test_markdown_emphasis_never_reaches_a_phone():
    """Live 2026-12-12 (user 56): '• **Walk:** 10 min' and '**Today so far:** 1540 cal, 63g protein' went out as typed."""
    raw = ("Logged both\n- **Walk:** 10 min\n- **Boba Ninja popcorn chicken, no spice:** 600 cal, 35g protein\n\n"
           "Boba Ninja doesn't post nutrition info, so the chicken is my estimate.\n\n**Today so far:** 1540 cal, 63g protein")
    out = dl.at_the_door(raw, 56, "freeform")
    assert "*" not in out
    assert out.split("\n")[:3] == [bold("LOGGED BOTH"), "• Walk: 10 min", "• Boba Ninja popcorn chicken, no spice: 600 cal, 35g protein"]
    assert out.endswith("Today so far: 1540 cal, 63g protein")
    # talk with emphasis loses the markers and nothing else; a lone asterisk is not emphasis
    assert dl.at_the_door("That's **really** good. Keep it __exactly__ like that.", 1, "freeform") == "That's really good. Keep it exactly like that."
    for same in ("3 sets * 12 reps is plenty.", "Bench 5*5 at 135, then rows 3*8.", "* means a PR"):
        assert dl.at_the_door(same, 1, "freeform") == same


# ── something they will copy or tap goes alone in its own text (COPYABLE_OWN_TEXT_ENABLED) ───────────────────

def test_the_copyable_check_is_the_last_thing_every_loop_context_ends_on(db, monkeypatch):
    """One rule for every path that writes a text (a reply, a check-in, a follow-up, a background task, the
    computer's result), where the shape pointer already is: under it, not in a block one path adds."""
    from agent_loop import build_loop_context
    from tests.factories import make_user
    u = make_user(db, onboarding_step=3, name="Ed")
    ctx = build_loop_context(u, db)
    assert ctx.rstrip().endswith(dl.COPYABLE) and ctx.count(dl.COPYABLE) == 1
    assert ctx.index(dl.CLOSING) < ctx.index(dl.COPYABLE) and ctx.count("## THE SHAPE OF WHAT YOU SEND") == 1
    for said in ("a link, a code", "alone in its own text", "after `---`", "never a reason to send one",
                 "do not paste it as well"):
        assert said in dl.COPYABLE, said
    monkeypatch.setattr(config, "COPYABLE_OWN_TEXT_ENABLED", False)
    off = build_loop_context(u, db)
    assert dl.COPYABLE not in off and off.rstrip().endswith(dl.CLOSING)
    assert dl.closing_line() == dl.CLOSING == dl.closing_line(u)


def test_the_copyable_check_does_not_need_the_data_layout(db, monkeypatch):
    from agent_loop import build_loop_context
    from tests.factories import make_user
    u = make_user(db, onboarding_step=3, name="Ed")
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False)
    ctx = build_loop_context(u, db)
    assert ctx.rstrip().endswith(dl.COPYABLE_HEAD + "\n" + dl.COPYABLE) and dl.CLOSING not in ctx
    assert dl.CLOSING.startswith(dl.COPYABLE_HEAD + "\n"), "one heading, whichever of the two is under it"


def test_a_text_written_that_way_goes_out_as_separate_texts_with_the_link_alone():
    from sms import split_bubbles
    out = dl.at_the_door("4 rooms in main stacks are open tomorrow between 12 and 6. Here is where you book one.\n---\n"
                         "https://berkeley.libcal.com/reserve/mainstacks")
    assert split_bubbles(out) == ["4 rooms in main stacks are open tomorrow between 12 and 6. Here is where you book one.",
                                  "https://berkeley.libcal.com/reserve/mainstacks"]
