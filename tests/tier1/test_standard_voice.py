"""The slang register is retired: standard English for everyone.

Founder, 2026-12-04: "i think its time to retire the whole 'slang' talk. i mean sometimes it can
be useful [to] abbreviate some stuff like 'idk' 'wbu' 'hyb' or stuff, but this whole thing of
'hit u later' is really embarrassing and not really working".

The plain-English mode built for older users (plain_voice.py, 2026-11-09) becomes the voice for
everyone behind STANDARD_VOICE_ENABLED: the model is told. A few everyday abbreviations stay.

Until 2026-12-27 every text that reached a phone was also re-spelled in code on its way out, so the
hundreds of code-written lines changed without being rewritten. That step is gone: it also rewrote
texts that were already right (a middle initial "W" became "With", "a.m." became "A.m."), and each such
miss was being answered with another patch on top of it. The code's lines are written in standard
English where they are written, and a text, a poll and an edit go out exactly as written. The
re-spelling itself (plain_voice.plainify) is still used on the examples inside the prompts.
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "PLAIN_VOICE_ENABLED", True)
    monkeypatch.setattr(config, "STANDARD_VOICE_ENABLED", True)


class _U:
    def __init__(self, age=20, plain_voice=None):
        self.age, self.plain_voice, self.id = age, plain_voice, 1


def test_everyone_gets_it_whatever_their_age():
    import plain_voice as pv
    assert pv.plain_voice(_U(19)) and pv.plain_voice(_U(67)) and pv.plain_voice(_U(None))


def test_switched_off_it_is_the_age_rule_again(monkeypatch):
    import plain_voice as pv
    monkeypatch.setattr(config, "STANDARD_VOICE_ENABLED", False)
    assert not pv.plain_voice(_U(19)) and pv.plain_voice(_U(67))


def test_a_hand_set_choice_still_wins():
    import plain_voice as pv
    assert not pv.plain_voice(_U(19, plain_voice=False))


def test_what_the_model_is_told():
    import plain_voice as pv
    block = pv.prompt_block(_U(20))
    assert block.startswith("## VOICE")
    assert "capital letter" in block and "standard spelling" in block
    for kept in ("idk", "wbu", "hbu"):
        assert kept in block
    assert "hit u later" in block and "never" in block.lower()
    assert "college kid" not in block and "They are 20" not in block      # this is not the older-adult note


def test_older_adults_keep_the_fully_spelled_out_version():
    import plain_voice as pv
    assert "They are 67" in pv.prompt_block(_U(67))


@pytest.mark.parametrize("slang,standard", [
    ("hey Jordan, it's cued. ur in.", "Hey Jordan, it's cued. You're in."),
    ("bet, every ~3h while ur up. say 'stop the water reminders' anytime", "Got it, every ~3h while you're up. Say 'stop the water reminders' anytime"),
    ("alr monday it is. upper at 8am", "Alright Monday it is. Upper at 8am"),
    ("ngl that's low. u tryna cut or bulk", "Honestly that's low. You trying to cut or bulk"),
    ("got 2 min now or want me to hit u later", "Got 2 min now or want me to check back later"),
    ("lmk if the layout's confusing", "Let me know if the layout's confusing"),
    ("fs. gimme a sec rq", "For sure. Give me a sec real quick"),
    ("idk, wbu", "Idk, wbu"),                                     # the everyday ones stay
    ("btw i never asked what ur going for", "Btw I never asked what you're going for"),
    ("ok ima guess up around 9", "Ok I'm going to guess up around 9"),
    ("mb, i heard u lol", "My bad, I heard you lol"),
    ("this is ur nightly recap btw: ur week at a glance", "This is your nightly recap btw: your week at a glance"),
])
def test_the_respelling_of_prompt_examples(slang, standard):
    import plain_voice as pv
    assert pv.plainify(slang, keep=pv.KEPT_ABBREVIATIONS) == standard


def test_links_numbers_and_emphasis_are_left_alone():
    import plain_voice as pv
    t = "ur link: https://app.cued.fit/c/gcal/uR9x_rn — 2400 cal, RSF opens at 7. u in?"
    out = pv.plainify(t, keep=pv.KEPT_ABBREVIATIONS)
    assert "https://app.cued.fit/c/gcal/uR9x_rn" in out and "RSF" in out and out.startswith("Your link:") and out.endswith("You in?")


# Texts that were right as written and were changed on the way out (production, 2026-12-23 to 12-27).
AS_WRITTEN = "Dinner with W Benjamin Holt at 7. I'll check in around 6 a.m. tomorrow, ok?"


@pytest.mark.parametrize("age", [20, 67])
def test_a_text_reaches_the_phone_as_it_was_written(db, sms_capture, age):
    from sms import send_sms
    u = make_user(db, onboarding_step=3, age=age)
    send_sms(u.phone, AS_WRITTEN, user_id=u.id, message_type="freeform")
    assert sms_capture[-1][1] == AS_WRITTEN


def test_a_poll_reaches_the_phone_as_it_was_written(db, sms_capture, monkeypatch):
    """A poll's title and options are the coach's own words too: "W Holt" stays a name, "a.m." stays lowercase."""
    import polls
    monkeypatch.setattr(config, "SEND_POLL_TOOL_ENABLED", True)
    u = make_user(db, onboarding_step=3, age=20, preferred_channel="sms")
    out = polls.send_poll_to_user(u.id, "Dinner with W Holt, which night?", ["tonight", "tomorrow, 6 a.m. run first", "neither"],
                                  topic="dinner night")
    assert out.startswith("ok"), out
    sent = sms_capture[-1][1]
    assert "Dinner with W Holt, which night?" in sent
    assert "1. tonight" in sent and "2. tomorrow, 6 a.m. run first" in sent and "3. neither" in sent


@pytest.mark.parametrize("bubble", [
    "https://web-production-90171c.up.railway.app/c/gcal/Lgs45PTS5jKD",
    "cued.fit/c/abc",
    "www.cued.fit/x",
])
def test_a_bubble_that_is_a_link_keeps_its_first_letter(bubble):
    """Simulated 2026-12-05: the calendar link went out as its own bubble reading "Https://web-production…"."""
    import plain_voice
    assert plain_voice.plainify(bubble) == bubble
    assert plain_voice.plainify(f"here u go\n{bubble}") == f"Here you go\n{bubble}"
    assert plain_voice.plainify(f"tap this. {bubble} then tell me") == f"Tap this. {bubble} then tell me"


@pytest.mark.parametrize("slang,plain", [
    ("if ur familiar with imessage games, u know gamepigeon", "If you're familiar with iMessage games, you know gamepigeon"),
    ("ur busy till 5 so eat before", "You're busy till 5 so eat before"),
    ("ur almost there", "You're almost there"),
    ("ur usually up by 9", "You're usually up by 9"),
    ("ur calendar says lab at 12", "Your calendar says lab at 12"),      # a thing stays "your"
    ("ur back is tight, skip rows", "Your back is tight, skip rows"),
])
def test_ur_before_a_state_is_youre(slang, plain):
    """Simulated 2026-12-05: the card-setup text read "If your familiar with iMessage games"."""
    import plain_voice
    assert plain_voice.plainify(slang) == plain


def test_a_capital_w_alone_is_left_as_it_is():
    """Production 2026-12-26 (user 51): a gym "on W Benjamin Holt" was sent as "on With Benjamin Holt"."""
    from plain_voice import plainify
    assert plainify("Valley Fitness on W Benjamin Holt has weights") == "Valley Fitness on W Benjamin Holt has weights"
    assert plainify("That's a W for the week") == "That's a W for the week"
    # the slang itself, written small, is still spelled out
    assert plainify("Eggs w toast") == "Eggs with toast"
    assert plainify("Eggs w/ toast and w/o butter") == "Eggs with toast and without butter"


def test_the_full_stop_of_am_and_pm_does_not_start_a_sentence():
    """Production 2026-12-26 (user 51): "from 10 a.m. to 4:30 p.m." was sent as "from 10 a.m. To 4:30 p.m."."""
    from plain_voice import plainify
    hours = "It's open Tuesday from 10 a.m. to 4:30 p.m., with last entry at 4 p.m."
    assert plainify(hours) == hours
    assert plainify("Hours are 10 a.m.\u20134 p.m. on scheduled days.") == "Hours are 10 a.m.\u20134 p.m. on scheduled days."
    assert plainify("Pick one, e.g. eggs, vs. skipping it.") == "Pick one, e.g. eggs, vs. skipping it."
    # a real sentence start is still capitalised, after a time or anywhere else
    assert plainify("it closes at 4 p.m. Then we eat. after that, sleep.") == "It closes at 4 p.m. Then we eat. After that, sleep."
    assert plainify("ham. then eggs") == "Ham. Then eggs"

