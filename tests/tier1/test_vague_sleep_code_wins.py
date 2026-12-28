"""A vague sleep answer is code's estimate, not the extractor's clock-time guess; and
"I already told you about the knees" when injuries is the open field fills it from memory.

Live 2026-10-11 19:07–19:08 (user 50, from zero): "I already told you the thing about the
knees?" + "And idk I sleep late and wake up late" → the extractor stored wake 12:00 / sleep
02:00 as FACT (sleep_estimated False; the summary would read "up at 12 down by 2") while
the reply said "ima guess…"; and injuries stayed unknown (the knee warm-up had gone to
memory as a training preference) → a third injuries ask was coming.
"""
from __future__ import annotations

import json
import logging

import pytest

import config
from tests.tier1.test_berkeley_friend_onboarding import _is_extract, _new_signup
from tests.tier1.test_onboarding_restructure_1 import _bodies, _row, _coach_said


def _all_but(db, *missing, **over):
    kw = dict(onboarding_step=2, height_ft=5, height_in=6, weight_lbs=142, occupation="student",
              activity_level="lightly active", avg_steps=10000, workout_days="3", workout_time="18:00",
              current_split="ppl", cooking_situation="mix", diet="omnivore", injuries="none",
              existing_tools="none")
    for m in missing:
        kw.pop(m, None)
    kw.update(over)
    return _new_signup(db, **kw)


def test_vague_sleep_answer_is_pinned_by_code_even_when_the_extractor_guessed_times(db, anthropic_stub, sms_capture, caplog):
    import onboarding_agent as oa
    user = _all_but(db)                                   # only wake_sleep missing
    _coach_said(user, "last thing — anything bugging u, and roughly when u up and when u crash")
    sms_capture.clear()
    caplog.set_level(logging.INFO)
    seen = {}

    def _handler(kw):
        if _is_extract(kw):
            return json.dumps({"wake_time": "12:00", "sleep_time": "02:00"})     # the model's guess, as fact
        seen["instruction"] = kw["messages"][0]["content"]
        return "gotcha, ima guess up around 11 and down by 2, fix it whenever"
    anthropic_stub.reply_with(_handler)

    assert oa.handle_onboarding_reply(user, "And idk I sleep late and wake up late") is True
    row = _row(db, user.id)
    assert (row.wake_time, row.sleep_time, row.sleep_estimated) == ("11:00", "02:00", True), \
        "code's estimate, flagged as a guess — not the extractor's 12:00 as fact"
    assert "ONBOARDING_SLEEP_MODEL_GUESS_DROPPED" in caplog.text and "ONBOARDING_SLEEP_ESTIMATED" in caplog.text
    assert "code's default is up around 11" in seen["instruction"]
    summary = [b for b in _bodies(sms_capture) if b.startswith("Ok so")][0]
    assert "up around 11am down around 2am (my guess, fix it anytime)" in summary


def test_a_clock_time_answer_keeps_the_extractors_values(db, anthropic_stub, sms_capture):
    import onboarding_agent as oa
    user = _all_but(db)
    _coach_said(user, "roughly when u up and when u crash")
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: json.dumps({"wake_time": "10:00", "sleep_time": "01:00"}) if _is_extract(kw) else "10 to 1, got it")
    assert oa.handle_onboarding_reply(user, "up at 10, down around 1am") is True
    row = _row(db, user.id)
    assert (row.wake_time, row.sleep_time, bool(row.sleep_estimated)) == ("10:00", "01:00", False)


def test_already_told_you_about_the_knees_fills_injuries_from_memory(db, anthropic_stub, sms_capture, caplog):
    import onboarding_agent as oa
    from models import get_session, User
    user = _all_but(db, "injuries", wake_time="12:00", sleep_time="02:00")   # only injuries missing
    s = get_session()
    try:
        u = s.get(User, user.id)
        u.user_profile_memory = {"training_preferences": [
            {"id": "x1", "text": "warms up with leg extensions and leg curls before squatting on leg day", "ts": "t", "uses": 0}]}
        s.commit()
    finally:
        s.close()
    _coach_said(user, "last thing — anything actually bugging u rn, knees shoulders back, anything u gotta work around?")
    sms_capture.clear()
    caplog.set_level(logging.INFO)
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "my bad, u did — the leg curl warmup thing.")

    assert oa.handle_onboarding_reply(user, "I already told you the thing about the knees?") is True, "injuries was the last field"
    row = _row(db, user.id)
    assert row.injuries == "warms up with leg extensions and leg curls before squatting on leg day"
    assert "ONBOARDING_INJURIES_FROM_MEMORY" in caplog.text


def test_already_told_you_without_a_joint_memory_changes_nothing(db, anthropic_stub, sms_capture):
    import onboarding_agent as oa
    user = _all_but(db, "injuries", wake_time="12:00", sleep_time="02:00")
    _coach_said(user, "anything bugging u?")
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "my bad — so anything bugging u or all good?")
    assert oa.handle_onboarding_reply(user, "I already told you") is False
    assert _row(db, user.id).injuries is None


def test_extractor_is_told_a_joint_workaround_is_the_injuries_answer(db, anthropic_stub, sms_capture):
    import onboarding_agent as oa
    user = _all_but(db, "injuries")
    _coach_said(user, "what split u run and anything that hurts or u gotta work around")
    seen = []
    anthropic_stub.reply_with(lambda kw: (seen.append(kw) or "{}") if _is_extract(kw) else "ok")
    oa.handle_onboarding_reply(user, "on leg day I warm up with leg extensions and leg curls first")
    blob = json.dumps([k.get("system") for k in seen] + [k["messages"] for k in seen], default=str)
    assert "A warm-up or work-around they do for a joint IS the injuries answer" in blob


def test_the_friend_reply_is_told_not_to_assert_campus_facts_from_memory(db, anthropic_stub, sms_capture):
    """Live 2026-10-11 and 2026-10-13 (two accounts): "u basically live in soda" — CS moved
    buildings; the founder corrected it both times. Search it or ask, never assert."""
    import onboarding_agent as oa
    user = _new_signup(db, onboarding_step=2, height_ft=5, height_in=6, weight_lbs=142)
    _coach_said(user, "im guessing ur a berkeley student? what's ur major")
    seen = []
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else (seen.append(kw["messages"][0]["content"]) or "cs, nice"))
    oa.handle_onboarding_reply(user, "Cs")
    assert any("Never assert a campus-location fact from memory" in s for s in seen), seen


def test_a_reply_with_no_question_gets_the_next_fields_ask_appended(db, anthropic_stub, sms_capture, caplog):
    """Live 2026-10-13 04:52 (user 51): "cs, so ur basically living in soda." — no question,
    setup stalled on the user. While fields are unknown every reply carries one."""
    import onboarding_agent as oa
    caplog.set_level(logging.INFO)
    user = _new_signup(db, onboarding_step=2, height_ft=5, height_in=6, weight_lbs=142, occupation="cs student")
    _coach_said(user, "im guessing ur a berkeley student? what's ur major")
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "cs, so ur basically living in soda.")
    oa.handle_onboarding_reply(user, "Cs")
    sent = _bodies(sms_capture)[-1]
    first = [f for f in oa._get_missing_fields(_row(db, user.id)) if f[0] != "wake_sleep"][0]
    assert sent == f"cs, so ur basically living in soda. Also, {oa._plain(first)}?", sent
    assert "ONBOARDING_QUESTION_APPENDED" in caplog.text


def test_the_appended_ask_runs_on_when_the_reply_did_not_end_its_sentence(db, anthropic_stub, sms_capture):
    """After a full stop the ask opens its own sentence ("… soda. Also, …"); after a reply left open it carries on
    in lowercase. Nothing re-capitalises a text on its way out (2026-12-27), so the line is written right here."""
    import onboarding_agent as oa
    user = _new_signup(db, onboarding_step=2, height_ft=5, height_in=6, weight_lbs=142, occupation="cs student")
    _coach_said(user, "im guessing ur a berkeley student? what's ur major")
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "Cs, nice 💪")
    oa.handle_onboarding_reply(user, "Cs")
    sent = _bodies(sms_capture)[-1]
    first = [f for f in oa._get_missing_fields(_row(db, user.id)) if f[0] != "wake_sleep"][0]
    assert sent == f"Cs, nice 💪 also, {oa._plain(first)}?", sent


def test_a_reply_that_already_asks_is_left_alone(db, anthropic_stub, sms_capture):
    import onboarding_agent as oa
    user = _new_signup(db, onboarding_step=2, height_ft=5, height_in=6, weight_lbs=142, occupation="cs student")
    _coach_said(user, "im guessing ur a berkeley student? what's ur major")
    sms_capture.clear()
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "cs is brutal. u on ur feet much during the day or mostly sitting coding?")
    oa.handle_onboarding_reply(user, "Cs")
    assert _bodies(sms_capture)[-1] == "cs is brutal. u on ur feet much during the day or mostly sitting coding?"


def test_the_prompt_says_every_reply_carries_a_question(db):
    import onboarding_agent as oa
    user = _new_signup(db, onboarding_step=2)
    sp = oa._build_system_prompt(user)
    assert "EVERY reply ends with ONE question" in sp and "No natural reason this turn" not in sp


def test_split_ask_assumes_a_routine_for_six_months_plus(db):
    """Founder, 2026-10-13: experience "6 months - 2 years" on the signup, and the coach asked
    "u already got a workout routine going or want me to build one?" — it should assume."""
    import onboarding_agent as oa
    inter = _new_signup(db, onboarding_step=2, experience="intermediate", height_ft=5, height_in=6, weight_lbs=142)
    hint = dict(oa._get_missing_fields(inter))["current_split"]
    assert "ASSUME they run something" in hint and "never whether" in hint and "want me to build one" not in hint
    newer = _new_signup(db, phone="+15550100071", onboarding_step=2, experience="beginner", height_ft=5, height_in=6, weight_lbs=142)
    hint2 = dict(oa._get_missing_fields(newer))["current_split"]
    assert "u already got a routine or want me to build one" in hint2


def test_a_bare_major_answering_the_major_question_is_their_occupation(db, anthropic_stub, sms_capture, caplog):
    """Live 2026-10-13 04:52 (user 51): "Cs" after "what's ur major" stored nothing; occupation
    stayed unknown and "what u do" was coming again."""
    import onboarding_agent as oa
    caplog.set_level(logging.INFO)
    user = _new_signup(db, onboarding_step=2, height_ft=5, height_in=6, weight_lbs=142)
    _coach_said(user, "im guessing ur a berkeley student? what's ur major")
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else "cs is brutal. u on ur feet much or mostly sitting?")
    oa.handle_onboarding_reply(user, "Cs")
    assert _row(db, user.id).occupation == "cs student" and "ONBOARDING_MAJOR_AS_OCCUPATION" in caplog.text
    # not a major answer: a question, a number, or "already told u" leaves it alone
    other = _new_signup(db, phone="+15550100072", onboarding_step=2, height_ft=5, height_in=6, weight_lbs=142)
    _coach_said(other, "what's ur major")
    oa.handle_onboarding_reply(other, "why does that matter?")
    assert _row(db, other.id).occupation is None


def test_fucked_is_a_late_schedule():
    import onboarding_agent as oa
    assert oa.classify_sleep_answer("My sleep schedule is so fucked honestly", "roughly when r u up and when do u crash?") == "late"


def test_the_coachs_stated_guess_is_parsed_and_adopted():
    """Founder, 2026-10-13: "why are we using the code numbers if the coach has reasoned better
    numbers" — code pinned 09:00/01:00, the reply said "peg u at up around 11, down around 2ish":
    the reply's pair is the estimate."""
    import onboarding_agent as oa
    assert oa.parse_stated_sleep_guess("lol it's cs. ima just peg u at up around 11, down around 2ish and u can fix it whenever") == ("11:00", "02:00")
    assert oa.parse_stated_sleep_guess("ima guess up around 9 and down by 1, fix it anytime") == ("09:00", "01:00")
    assert oa.parse_stated_sleep_guess("ima guess up at 7am and down by 11, fix it anytime") == ("07:00", "23:00")
    assert oa.parse_stated_sleep_guess("lol it's cs, everyone's is.") is None
    # no pair stated → code's clause is appended so the guess is said once
    out = oa.enforce_sleep_clause("lol it's cs, everyone's is.", "11:00", "02:00")
    assert out.endswith("I'm going to guess up around 11am and down by 2am, fix it anytime")


def test_the_live_reply_keeps_its_numbers_and_the_db_follows(db, anthropic_stub, sms_capture, caplog):
    """The live 05:04 turn, replayed: "so fucked" → code's bucket; the reply states 11/2 →
    stored 11:00/02:00 (still a guess), the text untouched, no second guess anywhere."""
    import onboarding_agent as oa
    caplog.set_level(logging.INFO)
    user = _all_but(db, "occupation")
    user = _row(db, user.id)
    _coach_said(user, "roughly when r u up and when do u crash?")
    sms_capture.clear()
    reply = "lol it's cs, everyone's is. ima just peg u at up around 12, down around 3ish and u can fix it whenever. u working any part time job?"
    anthropic_stub.reply_with(lambda kw: "{}" if _is_extract(kw) else reply)
    oa.handle_onboarding_reply(user, "My sleep schedule is so fucked honestly")
    row = _row(db, user.id)
    assert (row.wake_time, row.sleep_time, row.sleep_estimated) == ("12:00", "03:00", True), "the coach's pair, still a guess"
    # the coach's own sentence is kept; its bare hours get am/pm (founder 2026-12-05) and "3ish" reads as 3am
    sent = "lol it's cs, everyone's is. ima just peg u at up around 12pm, down around 3am and u can fix it whenever. u working any part time job?"
    assert _bodies(sms_capture)[-1] == sent and "ONBOARDING_SLEEP_GUESS_ADOPTED" in caplog.text



def test_real_times_replace_the_pinned_estimate(db):
    """Live 2026-10-13 05:05 (user 51): "12-1pm / 2-5am" after a code-pinned guess → times updated
    but sleep_estimated stayed True → the summary said "(my guess, fix it anytime)" for real numbers."""
    import onboarding_agent as oa
    user = _new_signup(db, onboarding_step=2, wake_time="09:00", sleep_time="01:00", sleep_estimated=True)
    oa._store_extracted_data(user.id, {"wake_time": "12:30", "sleep_time": "03:00"})
    row = _row(db, user.id)
    assert (row.wake_time, row.sleep_time, bool(row.sleep_estimated)) == ("12:30", "03:00", False)


@pytest.mark.parametrize("msg, want", [
    ("My sleep schedule is so fucked honestly", "late"),
    ("my sleep is trash", "late"),
    ("it's pretty bad ngl", "late"),
    ("kinda messed up", "late"),
    ("honestly all over the place", "random"),
    ("it varies a lot", "random"),
    ("early, i'm up before class", "early"),
])
def test_a_bad_schedule_with_no_direction_is_late_not_random(msg, want):
    """Founder, 2026-10-13: the 9/1 'random' pin for 'so fucked honestly' was worse than the
    coach's own 11/2 guess. A bad schedule with no direction is a late one."""
    import onboarding_agent as oa
    assert oa.classify_sleep_answer(msg, "roughly when r u up and when do u crash?") == want


@pytest.mark.parametrize("msg", [
    "Wake up at 7 or 3pm depending on how late I stayed up",        # simulated 2026-12-04 and 12-05
    "Usually up till 1 or 2",
    "up at 7 most days but its bad on weekends",
    "bed around 12, its not great",
    "i crash at like 3 lol its terrible",
    "late, like 3pm sometimes",
])
def test_an_answer_with_a_time_in_it_is_not_a_vague_one(msg):
    """Simulated twice: "Wake up at 7 or 3pm depending on how late I stayed up" was read as a vague "late" answer
    ("3pm" was not seen as a clock time), a guess was pinned, and the coach said "I'll guess you're up around 10".
    They answered "Also its 7 not 10". A time they gave is theirs: the extractor reads it, nothing is guessed."""
    import onboarding_agent as oa
    assert oa.classify_sleep_answer(msg, "roughly when r u up and when do u crash?") is None


# ── production 2026-12-05 1:28 pm, user 107: "…down by 2, fix it anytime. Fix it anytime. You already have…" ──

@pytest.mark.parametrize("reply, want", [
    # the coach wrote its guess as two sentences; the first is replaced by code's clause, which already ends that way
    ("I'd guess you rise at 10 and hit the pillow at 1. Fix it anytime. You already have the gym in your day, so we'll make it count.",
     "I'm going to guess up around 11am and down by 2am, fix it anytime. You already have the gym in your day, so we'll make it count."),
    ("I'd guess you rise at 10 and hit the pillow at 1. You can change it whenever.",
     "I'm going to guess up around 11am and down by 2am, fix it anytime."),
    # a sentence in the middle is replaced without eating the space before it
    ("You already have the gym in your day. I'd guess you rise at 10 and hit the pillow at 1. What do you eat?",
     "You already have the gym in your day. I'm going to guess up around 11am and down by 2am, fix it anytime. What do you eat?"),
    # the coach's own "fix it anytime" with no guess next to it: the appended clause says it, once
    ("Fix it anytime. Makes sense for a student.", "Makes sense for a student. I'm going to guess up around 11am and down by 2am, fix it anytime"),
    ("lol it's cs, everyone's is.", "lol it's cs, everyone's is. I'm going to guess up around 11am and down by 2am, fix it anytime"),
])
def test_the_guess_is_said_once(reply, want):
    import onboarding_agent as oa
    out = oa.enforce_sleep_clause(reply, "11:00", "02:00")
    assert out == want
    assert out.lower().count("fix it anytime") == 1 and "change it whenever" not in out


@pytest.mark.parametrize("reply, pair", [
    ("I'm going to guess you wake around 10 and sleep around 1. Fix it anytime.", ("10:00", "01:00")),
    ("I'm going to guess you wake up at 9 and you're out by 12. Fix it anytime.", ("09:00", "00:00")),
    ("I'm going to guess up around 11, down around 2. Fix it anytime.", ("11:00", "02:00")),
    ("Up at 9 and you sleep 7 hours, right?", None),                       # "sleep 7 hours" is not a bedtime
])
def test_more_ways_of_stating_the_pair_are_the_coachs_guess(reply, pair):
    """Founder, 2026-10-13: the coach's reasoned numbers win over the code bucket. "wake around 10 and sleep around
    1" was not read as a stated pair, so code's 11 and 2 replaced it."""
    import onboarding_agent as oa
    assert oa.parse_stated_sleep_guess(reply) == pair


ASKED_DAY = "Can you walk me through a normal day, from waking up to sleeping: what you eat, when you move, and when you crash?"


@pytest.mark.parametrize("msg, want", [
    ("Wake up class eat study then gym or gym then study. I get sleepy in late evening", "early"),   # production, user 107
    ("im tired by the evening honestly", "early"),
    ("i get sleepy at night", "early"),
    ("tired all day, up late at night", "late"),             # a late schedule is still a late schedule
    ("i stay up late", "late"),
    ("its all over the place", "random"),
])
def test_sleepy_in_the_evening_is_not_a_late_schedule(msg, want):
    """Production 2026-12-05 (user 107): "I get sleepy in late evening" was read as a late schedule because of the
    word "late": up 11, down 2. Texts were allowed until 2am and held until 11am for someone with morning class."""
    import onboarding_agent as oa
    assert oa.classify_sleep_answer(msg, ASKED_DAY) == want


@pytest.mark.parametrize("reply, pair, sent", [
    ("I'm going to guess up around 11, down around 2. Fix it anytime.", ("11:00", "02:00"),
     "I'm going to guess up around 11am, down around 2am. Fix it anytime."),
    ("ima guess up at 7am and down by 11, fix it anytime", ("07:00", "23:00"), "ima guess up at 7am and down by 11pm, fix it anytime"),
    ("I'd say up around 9:30 and asleep by 12:15.", ("09:30", "00:15"), "I'd say up around 9:30am and asleep by 12:15am."),
    ("Up around 8am, down around 11pm. Fix it anytime.", ("08:00", "23:00"), "Up around 8am, down around 11pm. Fix it anytime."),
])
def test_a_guessed_time_is_said_with_am_or_pm(reply, pair, sent):
    """Founder, 2026-12-05, on "up around 11 and down by 2": "can we specify am/pm's for the user as well"."""
    import onboarding_agent as oa
    assert oa.parse_stated_sleep_guess(reply) == pair
    assert oa._stated_pair_with_ampm(reply, pair) == sent
    assert oa.enforce_sleep_clause("Ok.", "11:00", "02:00").endswith("I'm going to guess up around 11am and down by 2am, fix it anytime")
    assert oa._clock_ampm("00:00") == "12am" and oa._clock_ampm("12:00") == "12pm" and oa._clock_ampm("23:30") == "11:30pm"

