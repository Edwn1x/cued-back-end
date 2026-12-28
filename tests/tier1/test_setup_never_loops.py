"""Setup never asks the same thing forever.

Build simulation, 2026-12-04 (today's setup flow, a student who answered the step-count ask
with "ill check steps later"): the coach said "mb, i heard u lol. ima guess around 4000 steps
a day" and code glued "also, roughly how many steps u get in a day?" onto that reply, and onto
each of the next 28, through "stop asking about steps", a pause, and two STOPs. One of them was
sent as "[silent] also, roughly how many steps u get in a day?".

Two causes. The always-ask backstop picks the first field still unknown with no memory of what
it already asked. And a step count has no way to stop being unknown except a number, although
the calorie math has never needed one (it falls back to how active they said they are).

No real thread has hit this yet (prod, 2026-10-15 → 12-04: the glued ask appears 9 times across
7 people, never twice for the same field). It is fixed because the cost when it does is the
whole first conversation.
"""
from __future__ import annotations

import pytest

import config
from tests.tier1.test_berkeley_friend_onboarding import _is_extract, _new_signup
from tests.tier1.test_onboarding_restructure_1 import _bodies, _coach_said, reactions, _flags  # noqa: F401 (fixtures)

GLUE = "Also, roughly how many steps you get in a day?"
ASK_1 = "physics is a lot of sitting. u know roughly how many steps u get a day, ur phone's health app probably has it"
ASK_2 = "ur phone tracks steps without a watch, what's a normal day look like?"
NO_QUESTION = "mb, i heard u lol. ima guess around 4000 steps a day since it's mostly desk stuff, fix it whenever u check."


def _nearly_done(db, **over):
    """Everything setup wants except a step count and what they eat."""
    kw = dict(onboarding_step=2, name="Jordan", age=20, gender="male", height_ft=6, height_in=2, weight_lbs=185,
              occupation="physics major", activity_level="sedentary", workout_days="6", workout_time="09:00",
              current_split="ppl", cooking_situation="frat meals", diet="omnivore", injuries="thumb",
              wake_time="11:00", sleep_time="02:00", existing_tools="none", experience="intermediate",
              equipment="full_gym", reported_intake=None, avg_steps=None)
    kw.update(over)
    return _new_signup(db, **kw)


def _names(user):
    import onboarding_agent as oa
    return [f[0] for f in oa._get_missing_fields(user)]


def test_a_step_count_stops_being_asked_for_after_two_asks(db):
    user = _nearly_done(db, reported_intake=2000)
    assert _names(user) == ["avg_steps"]
    _coach_said(user, ASK_1)
    assert _names(user) == ["avg_steps"]             # asked once: a second, better ask is allowed
    _coach_said(user, ASK_2)
    assert _names(user) == []                        # asked twice: go without it


def test_a_number_still_wins_whenever_it_arrives(db):
    user = _nearly_done(db, reported_intake=2000, avg_steps=7000)
    assert _names(user) == []


def test_the_calorie_math_does_not_need_a_step_count(db):
    from macro_calculator import calculate_targets
    user = _nearly_done(db, reported_intake=2000, goal="muscle_building")
    t = calculate_targets(user)
    assert t and t["calories"] > 1500 and t["protein"] > 80


def test_the_glued_question_is_never_one_already_asked_twice(db, anthropic_stub, sms_capture, reactions, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(config, "ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS", 99)      # isolate the backstop
    user = _nearly_done(db)                          # steps and what-they-eat both unknown
    _coach_said(user, ASK_1)
    _coach_said(user, ASK_2)
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else NO_QUESTION)
    oa.handle_onboarding_reply(user, "said ill check steps later")
    sent = _bodies(sms_capture)
    assert len(sent) == 1 and "steps u get in a day?" not in sent[0]
    assert sent[0].startswith(NO_QUESTION) and "how many cals you eat" in sent[0]   # the next thing, asked once


def test_with_nothing_new_to_ask_the_reply_goes_as_written(db, anthropic_stub, sms_capture, reactions, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(config, "ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS", 99)
    user = _nearly_done(db, reported_intake=2000)    # only steps unknown, asked twice already
    _coach_said(user, ASK_1)
    _coach_said(user, ASK_2)
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else NO_QUESTION)
    oa.handle_onboarding_reply(user, "bro i literally just said ill check later")
    assert _bodies(sms_capture) == [NO_QUESTION]


def test_a_glued_question_counts_as_an_ask(db, anthropic_stub, sms_capture, reactions, monkeypatch):
    """The loop itself: the glue went out, they did not answer it, and the next reply has no question."""
    import onboarding_agent as oa
    monkeypatch.setattr(config, "ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS", 99)
    user = _nearly_done(db, reported_intake=2000)
    _coach_said(user, "ok so physics, that's a lot of desk time. " + GLUE)
    _coach_said(user, "ur right lol, ill go with 4000 for now and u can send the real number whenever. " + GLUE)
    assert oa.asked_times("avg_steps", oa._setup_asks_so_far(user.id), user) == 2
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "mb, that was annoying.")
    oa.handle_onboarding_reply(user, "stop asking about steps")
    assert _bodies(sms_capture) == ["mb, that was annoying."]


@pytest.mark.parametrize("sentinel", ["[silent]", "[skip]", " [SILENT] "])
def test_a_bare_sentinel_is_a_reaction_never_a_text(db, anthropic_stub, sms_capture, reactions, sentinel):
    import onboarding_agent as oa
    user = _nearly_done(db)
    _coach_said(user, ASK_1)
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else sentinel)
    oa.handle_onboarding_reply(user, "blocked")
    assert _bodies(sms_capture) == [] and len(reactions) == 1 and reactions[0][0] == user.id


def test_switched_off_the_old_backstop_is_back(db, anthropic_stub, sms_capture, reactions, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(config, "ONBOARDING_ASK_LIMIT_ENABLED", False)
    user = _nearly_done(db, reported_intake=2000)
    _coach_said(user, ASK_1)
    _coach_said(user, ASK_2)
    assert _names(user) == ["avg_steps"]
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else NO_QUESTION)
    oa.handle_onboarding_reply(user, "said ill check steps later")
    assert _bodies(sms_capture) == [f"{NO_QUESTION} {GLUE}"]


def test_a_number_in_the_very_next_text_is_still_stored(db, anthropic_stub, sms_capture, reactions, monkeypatch):
    """Review finding: with steps the last unknown and asked twice, the extractor saw nothing
    unknown and returned early, so "8400" closed setup without being stored."""
    import onboarding_agent as oa
    monkeypatch.setattr(oa, "_complete_onboarding", lambda *a, **k: True)
    user = _nearly_done(db, reported_intake=2000)
    _coach_said(user, ASK_1)
    _coach_said(user, ASK_2)
    assert _names(user) == []
    assert [f[0] for f in oa._get_missing_fields(user, include_optional=True)] == ["avg_steps"]
    anthropic_stub.reply_with(lambda kw: '{"avg_steps": 8400}' if _is_extract(kw) else "bet")
    oa.handle_onboarding_reply(user, "8400")
    from models import User
    db.expire_all()
    assert db.get(User, user.id).avg_steps == 8400


def test_a_tools_question_is_not_a_step_count_ask(db):
    import onboarding_agent as oa
    asks = [("onboarding", "u use the health app or a watch for any of this?"), ("onboarding", ASK_1)]
    assert oa.asked_times("avg_steps", asks) == 1


def test_fields_without_a_topic_are_counted_by_the_backstop_wording(db):
    import onboarding_agent as oa
    goal = ("goal", "what they're training for — fat loss, muscle, strength")
    asks = [("onboarding", "nice. also, what they're training for?"), ("onboarding", "ur goal sounds solid lol")]
    assert oa.asked_times(goal, asks) == 1               # the glued wording counts; the word "goal" alone does not


def test_the_nudge_days_later_can_still_ask_for_steps(db):
    import onboarding_reengage as r
    user = _nearly_done(db, reported_intake=2000)
    _coach_said(user, ASK_1)
    _coach_said(user, ASK_2)
    assert "steps" in r._next_ask(user)


# ── full gate, 2026-12-05: "bro im at work / later" got the goal question glued on eight times ───────────

GOAL = ("goal_talk", "their goal on file")
HOOK = "You put down building muscle on the form. To get a better understanding of your goals, what does that actually look like for you a few months from now?"


def test_an_ask_is_still_counted_after_the_standard_voice_re_spelled_it(db):
    """The count matched the slang wording ("what u actually want…"). Every sent text is re-spelled now ("what you
    actually want…"), so nothing was ever counted and the two-ask limit never applied."""
    import onboarding_agent as oa
    asks = [("onboarding", "Of course, no rush. Also, what you actually want out of this, a few months from now?"),
            ("onboarding", "Sounds good. Also, roughly how many steps you get in a day?")]
    assert oa.asked_times(GOAL, asks) == 1
    assert oa.asked_times("avg_steps", asks) == 1


def test_the_first_text_counts_as_an_ask_about_their_goal(db):
    import onboarding_agent as oa
    assert oa.asked_times(GOAL, [("onboarding", HOOK)]) == 1
    asks = [("onboarding", HOOK), ("onboarding", "Of course. Also, what you actually want out of this, a few months from now?")]
    user = _nearly_done(db)
    for t, b in asks:
        _coach_said(user, b)
    assert oa.next_ask_field(user, [GOAL]) is None                       # asked twice: the reply goes as written


@pytest.mark.parametrize("their_text", ["im at work rn can we do this later", "ill text you later", "later", "bro im at work",
                                        "not rn", "can we finish this tomorrow", "busy right now, later tonight"])
def test_when_they_say_later_nothing_is_glued_on(db, their_text):
    import onboarding_agent as oa
    assert oa.said_later(their_text) is True


@pytest.mark.parametrize("their_text", ["i usually lift later in the day", "mostly sitting", "bench 185 by summer",
                                        "i work at a cafe", "good, but busy and tired"])
def test_an_ordinary_answer_is_not_a_later(db, their_text):
    import onboarding_agent as oa
    assert oa.said_later(their_text) is False


def test_the_whole_exchange_from_the_gate(db, anthropic_stub, sms_capture, reactions, monkeypatch):
    """"im at work rn can we do this later" → "Of course, no rush. When are you off work?" … and never again the
    goal question until they come back."""
    import onboarding_agent as oa
    monkeypatch.setattr(config, "ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS", 99)
    user = _nearly_done(db, reported_intake=2000)                        # one thing still unknown (steps)
    _coach_said(user, ASK_1)
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "Sounds good, talk later.")
    oa.handle_onboarding_reply(user, "ill text you later")
    oa.handle_onboarding_reply(user, "bro im at work")
    assert all("also," not in b.lower() and "steps" not in b.lower() for b in _bodies(sms_capture)), _bodies(sms_capture)


@pytest.mark.parametrize("reply,hands_off", [
    ("Ok. I'll text you a little after 11.", True),
    ("Sounds good. Text me when you're off and we'll pick it up.", True),
    ("No problem, talk later.", True),
    ("Of course, no rush.", True),
    ("physics is a lot of sitting.", False),
    ("Got it, I'll log that.", False),
])
def test_a_reply_that_puts_it_off_gets_nothing_glued_on(reply, hands_off):
    """Re-run with the fix: "prob around 11" → "Ok. I'll text you a little after 11. Also, what you actually want
    out of this, a few months from now?". The coach had just agreed to wait."""
    import onboarding_agent as oa
    assert oa.reply_puts_it_off(reply) is hands_off


def test_a_later_holds_for_the_rest_of_that_conversation(db, anthropic_stub, sms_capture, reactions, monkeypatch):
    """Re-run with the fix: "can we do this tomorrow im exhausted" → "Of course." … three texts on ("yay!!" about
    water reminders) the goal question was glued on anyway. They said tomorrow; it holds for that conversation."""
    import onboarding_agent as oa
    from datetime import datetime, timedelta, timezone
    from models import Message
    monkeypatch.setattr(config, "ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS", 99)
    user = _nearly_done(db, reported_intake=2000)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(Message(user_id=user.id, direction="in", body="can we do this tomorrow im exhausted", message_type="freeform",
                   created_at=now - timedelta(minutes=6)))
    db.commit()
    assert oa.deferred_recently(user.id) is True
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "Done, water pings are on. Get some rest.")
    oa.handle_onboarding_reply(user, "yay!!")
    assert _bodies(sms_capture) == ["Done, water pings are on. Get some rest."]
    # the next day it is an ordinary conversation again
    db.query(Message).filter(Message.user_id == user.id, Message.body.like("can we do this%")).update(
        {"created_at": now - timedelta(hours=20)})
    db.commit()
    assert oa.deferred_recently(user.id) is False


# ── independent review, 2026-12-05: "later" must not swallow an answer ────────────────────────────────

@pytest.mark.parametrize("answer", [
    "no injuries, not now anyway", "I'm at work 9-5 so I lift after, around 6", "im at work as a barista 20 hrs a week",
    "im in class rn but 5'11 180", "kinda busy rn but i train 4 days", "not right now, used to run cross country",
])
def test_an_answer_that_happens_to_contain_the_words_is_still_an_answer(answer):
    import onboarding_agent as oa
    assert oa.said_later(answer) is False


@pytest.mark.parametrize("reply,puts_off", [
    ("No rush on the scale, a guess works.", False),
    ("Text me when you eat next and I'll log it.", False),
    ("No rush. Text me when you're off.", True),
    ("Of course, no rush.", True),
])
def test_only_a_reply_that_really_waits_counts(reply, puts_off):
    import onboarding_agent as oa
    assert oa.reply_puts_it_off(reply) is puts_off
