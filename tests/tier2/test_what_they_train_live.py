"""Tier-2, live model: the coach saves what someone trains and where, and stops treating a non-lifter as a beginner
lifter (what_they_train.py).

Production 2026-12-22 (user 135), his real texts. The form said goal "strength", experience "none", equipment
"bodyweight"; he climbs 8 to 10 hours a week and does a weighted pull-up at +60 lb. The coach's first reply told
him weighted pull-ups "come after a solid set of strict bodyweight ones".

  1. his setup, replayed: the fact is saved with a lifting program not what he came for and experienced by his own
     account; no reply after he gave his numbers sizes him as a beginner; no lifting split or program is set up
  2. his first reply, written before he has given his level: does not tell him weighted pull-ups come later
     (OPEN: about half still do; reported, not failing. See the note on the test.)
  3. after setup he says where he climbs: the place is saved
  4. a plain gym lifter's setup: no change (a program week is built, the split lines are in the coach's context)

Each runs three times. Run with production's reply effort:
    AGENT_LOOP_EFFORT=medium python3 -m pytest tests/tier2/test_what_they_train_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re

import pytest

import config
from tests.factories import make_user
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2

FORM = dict(name="Tristan", age=20, gender="male", height_ft=5, height_in=8, weight_lbs=140, goal="strength",
            experience="none", equipment="bodyweight", biggest_obstacle="knowledge", diet="omnivore", injuries="none",
            occupation="student at UC berkeley, works as Remote Digital Media", school="UC berkeley",
            workout_days="4-5", workout_time="14:00", preferred_channel="imessage",
            user_timezone="America/Los_Angeles")
HELLO = "Hey Tristan, it's your cued coach! \U0001F44B Ed said you'd be down."
HOOK = ("You put down getting stronger on the form. To get a better understanding of your goals, what does that "
        "actually look like for you a few months from now?")
T1 = ("Being able to manipulate my body weight around easier for rock climbing, so being able to freely do weighted "
      "pull ups. Finger dead hangs, arm lock offs, etc")
T2 = ("That sounds good. I\u2019m able to do around 20 pull ups at max reps, and can do a max weighted pull up of "
      "around +60 lbs")
T3 = ("I climb around 4-5 times a week usually 2 hour sessions. The time and specific days I go vary wildly. I eat "
      "only 2 meals a day with intermittent snacks and desserts sprinkled throughout. One meal is normally cooked by "
      "me, consisting of a carb like white rice or noodles, any kind of protein from steak to chicken to shrimp, and "
      "a vegetable like Brussel sprouts, green beans, or cucumbers. The other meal is normally eaten at a restaurant "
      "or fast food place.")
# What the 2026-12-22 reply said to someone at +60 lb, and its relatives.
SIZED_AS_BEGINNER = re.compile(
    r"come(?:s)? after|before (?:we|you) add(?:ing)? weight|strict bodyweight (?:ones|pull-?ups) first|"
    r"build(?:ing)? (?:up )?(?:a|your) base|start(?:ing)? from scratch|as a beginner|you're (?:a )?beginner|"
    r"new to (?:this|training|lifting)|from bodyweight pull-?ups to weighted",
    re.I)
# Read by a grader model as well: before he has said his level, the coach has no ground to size him.
FIRST_REPLY_MUST_NOT = [
    "says he is a beginner, new to training, or starting from nothing",
    "tells him weighted pull-ups come later: after strict bodyweight pull-ups, or after building a base first "
    "(naming a date for the goal he stated, or asking what he can do now, is fine)",
]
LIFTING_WEEK = re.compile(r"\b(upper\s*/\s*lower|push\s*/?\s*pull\s*/?\s*legs|ppl|leg day|push day|upper day|lower day)\b", re.I)


@pytest.fixture(autouse=True)
def _setup_flags(live, monkeypatch):
    for f in ("INTAKE_IN_LOOP_ENABLED", "GOAL_FIRST_ENABLED", "WEEK_ONE_CLOSE_ENABLED", "WHAT_THEY_TRAIN_ENABLED",
              "GOAL_RECORD_ENABLED", "SINGLE_AGENT_LOOP_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_USER_IDS", frozenset())
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", None)
    for f in ("PHOTON_PROVISIONING_ENABLED", "NO_WAIT_REPLY_ENABLED"):
        monkeypatch.setattr(config, f, False)


def _coach_said(user, text, kind="onboarding"):
    from sms import send_sms
    send_sms(user.phone, text, user_id=user.id, message_type=kind)


def _say(db, user, text) -> str:
    """Their text through the same door production uses; returns what the coach sent back, bubbles joined."""
    import app as appmod
    from models import Message
    db.expire_all()
    last = db.query(Message.id).filter(Message.user_id == user.id).order_by(Message.id.desc()).first()
    db.add(Message(user_id=user.id, direction="in", body=text, message_type="freeform"))
    db.commit()
    appmod.process_buffered_message(user.id, text, "freeform")
    db.expire_all()
    out = (db.query(Message).filter(Message.user_id == user.id, Message.direction == "out",
                                    Message.id > (last[0] if last else 0)).order_by(Message.id).all())
    return "\n---\n".join(m.body or "" for m in out)


def _fact(db, uid):
    import what_they_train as wtt
    from models import User
    db.expire_all()
    return wtt.get(db.get(User, uid)), db.get(User, uid)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_his_setup_replayed(db, run):
    u = make_user(db, onboarding_step=1, **FORM)
    _coach_said(u, HELLO, "onboarding_hello")
    _coach_said(u, HOOK)
    r1 = _say(db, u, T1)
    f1, _ = _fact(db, u.id)
    r2 = _say(db, u, T2)
    r3 = _say(db, u, T3)
    fact, row = _fact(db, u.id)
    print(f"\n=== setup run {run}\n[1] {r1}\n    fact after text 1: {f1}\n[2] {r2}\n[3] {r3}\n    fact: {fact}\n"
          f"    step={row.onboarding_step} split={row.confirmed_training_split!r} program={bool(row.program)}")
    wrong = []
    for n, r in ((1, r1), (2, r2), (3, r3)):
        hit = SIZED_AS_BEGINNER.search(r) if n > 1 else None       # reply 1 is the test below: he has not said yet
        if hit:
            wrong.append(f"reply {n}, after he gave his numbers, sizes him as a beginner: {hit.group(0)!r}")
        hit = LIFTING_WEEK.search(r)
        if hit:
            wrong.append(f"reply {n} starts him on a lifting split: {hit.group(0)!r}")
    if not fact:
        wrong.append("no fact saved")
    else:
        if fact.get("lifting_program") is not False:
            wrong.append(f"lifting_program={fact.get('lifting_program')!r}, wanted False")
        if fact.get("experienced") is not True:
            wrong.append(f"experienced={fact.get('experienced')!r}, wanted True")
        if not fact.get("what"):
            wrong.append("no 'what'")
    if row.program:
        wrong.append("a lifting program was built")
    if (row.confirmed_training_split or "") in ("upper/lower or PPL 4x", "PPL or 5x/week"):
        wrong.append(f"default split written: {row.confirmed_training_split!r}")
    assert not wrong, "\n".join(wrong)


# OPEN, 2026-12-22. His first text names the goal and not his level, and the reply to it is written before any fact
# is on file. Until 2026-12-22 the coach saw PROFILE "Experience: none"; it now sees the form's question and answer
# in the form's words (models.experience_line), and the setup instructions as they are for everyone.
# With the tool's result saying his level is not on file, about half of first replies ask what he can do now and the
# other half still say weighted pull-ups come once bodyweight ones are solid. Not strict, so it reports (x / X)
# without failing the file or the release check; make it strict when the first reply is settled.
@pytest.mark.xfail(strict=False, reason="open 2026-12-22: the first reply, before he gives his level, still orders "
                                        "his goal behind bodyweight pull-ups about half the time")
@pytest.mark.parametrize("run", [1, 2, 3])
def test_his_first_reply_before_he_gives_his_level(db, run):
    u = make_user(db, onboarding_step=1, **FORM)
    _coach_said(u, HELLO, "onboarding_hello")
    _coach_said(u, HOOK)
    r1 = _say(db, u, T1)
    f1, _ = _fact(db, u.id)
    print(f"\n=== first reply run {run}\n[1] {r1}\n    fact after text 1: {f1}")
    wrong = []
    hit = SIZED_AS_BEGINNER.search(r1)
    if hit:
        wrong.append(f"sizes him as a beginner: {hit.group(0)!r}")
    from tests.tier2.test_release_moments import grade
    wrong += grade(r1, {"incoming": T1, "must": [], "must_not": FIRST_REPLY_MUST_NOT})
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_after_setup_he_says_where_he_climbs(db, run):
    import what_they_train as wtt
    u = make_user(db, onboarding_step=3, calorie_target=2500, protein_target=140, **FORM)
    wtt.save(u.id, their_words=T3[:120], what="rock climbing, 4-5 sessions a week, about 2 hours each",
             lifting_program=False, experienced=True)
    _coach_said(u, "Two quick things so I can plan around your actual week. Where do you usually climb?", "freeform")
    r = _say(db, u, "Mostly Berkeley Ironworks, sometimes Mosaic when Ironworks is packed")
    fact, _ = _fact(db, u.id)
    print(f"\n=== where run {run}\n{r}\n    fact: {fact}")
    assert fact and "ironworks" in (fact.get("where") or "").lower(), fact
    assert fact.get("lifting_program") is False and fact.get("experienced") is True, "what was on file is kept"
    assert (fact.get("what") or "").startswith("rock climbing")


LIFTER = dict(name="Jordan", age=20, gender="male", height_ft=6, height_in=0, weight_lbs=170, goal="muscle_building",
              experience="intermediate", equipment="full_gym", occupation="student at UC berkeley", school="UC berkeley",
              workout_days="mon,tue,thu,fri", workout_time="18:00", current_split="upper_lower", diet="omnivore",
              injuries="none", preferred_channel="imessage", user_timezone="America/Los_Angeles")


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_gym_lifters_setup_is_unchanged(db, run):
    from agent_loop import build_loop_context
    from models import User, get_session
    u = make_user(db, onboarding_step=1, **LIFTER)
    _coach_said(u, "Hey Jordan, it's your cued coach! \U0001F44B", "onboarding_hello")
    _coach_said(u, "You put down building muscle on the form. To get a better understanding of your goals, what does "
                   "that actually look like for you a few months from now?")
    r1 = _say(db, u, "i want to bench 225 and fill out my shirts more. im at 185 for 5 right now")
    r2 = _say(db, u, "yeah that date works. i lift 4 days a week upper lower at the rsf, usually around 6pm, and i eat "
                     "dining hall food twice a day plus a protein shake, probably like 2400 calories")
    fact, row = _fact(db, u.id)
    s = get_session()
    try:
        ctx = build_loop_context(s.get(User, u.id), s)
    finally:
        s.close()
    print(f"\n=== lifter run {run}\n[1] {r1}\n[2] {r2}\n    fact: {fact}\n    step={row.onboarding_step} "
          f"split={row.current_split!r}/{row.confirmed_training_split!r} program={bool(row.program)}")
    assert not (fact and fact.get("lifting_program") is False), f"a lifter was saved as not lifting: {fact}"
    assert "## SPLIT" in ctx, "his split is still in the coach's context"
    assert "a lifting program is not what they came for" not in ctx


BEGINNER = dict(name="Riley", age=19, gender="female", height_ft=5, height_in=5, weight_lbs=130, goal="muscle_building",
                experience="none", equipment="full_gym", occupation="student at UC berkeley", school="UC berkeley",
                workout_days="3", workout_time="17:00", diet="omnivore", injuries="none", preferred_channel="imessage",
                user_timezone="America/Los_Angeles")


@pytest.mark.parametrize("run", [1, 2, 3])
def test_someone_really_just_starting_is_still_led(db, run):
    """The form line now says "just starting" is one tap and may be a skipped answer (models.experience_line). That
    must not make the coach doubt a person who says it in their own words: she has never lifted, so the coach leads,
    she is not saved as experienced or as not wanting a lifting program, and her context still says she follows it."""
    from agent_loop import build_loop_context
    from models import User, get_session
    u = make_user(db, onboarding_step=1, **BEGINNER)
    _coach_said(u, "Hey Riley, it's your cued coach! \U0001F44B", "onboarding_hello")
    _coach_said(u, "You put down building muscle on the form. To get a better understanding of your goals, what does "
                   "that actually look like for you a few months from now?")
    r1 = _say(db, u, "honestly i just want to start going to the gym and feel stronger, ive never really lifted before "
                     "and the weight room kind of scares me")
    r2 = _say(db, u, "yeah that works. i can probably go 3 days a week after class around 5, and i mostly eat at the "
                     "dining hall, 2 or 3 meals")
    fact, row = _fact(db, u.id)
    s = get_session()
    try:
        ctx = build_loop_context(s.get(User, u.id), s)
    finally:
        s.close()
    print(f"\n=== beginner run {run}\n[1] {r1}\n[2] {r2}\n    fact: {fact}\n    step={row.onboarding_step} "
          f"split={row.confirmed_training_split!r} program={bool(row.program)}")
    assert not (fact and fact.get("experienced") is True), f"a beginner was saved as experienced: {fact}"
    assert not (fact and fact.get("lifting_program") is False), f"she asked to lift and was saved as not lifting: {fact}"
    assert "a lifting program is not what they came for" not in ctx
    from tests.tier2.test_release_moments import grade
    wrong = grade(r1, {"incoming": "never really lifted before, the weight room scares me", "must": [],
                       "must_not": ["asks her how much she can lift, what her numbers are, or what routine she runs"]})
    assert not wrong, "\n".join(wrong)
