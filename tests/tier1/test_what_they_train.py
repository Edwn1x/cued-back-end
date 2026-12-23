"""What someone trains and where, in their words (what_they_train.py).

Production 2026-12-22 (user 135): a climber with a weighted pull-up at +60 lb. The form had no place to say so; he
picked goal "strength", experience "none", equipment "bodyweight". On every turn the coach was told "they're a
BEGINNER following you ... NEVER ask what they run", "no known split day yet" and offered to "track where you are in
your split", and its first reply told him weighted pull-ups come after strict bodyweight ones.

  - one fact, set by the coach with one tool: what, where, their words, whether a lifting program is what they
    came for, and their own account of their level
  - with the fact on file and lifting not what they came for, the lines code writes for a lifter are not written
  - nobody without a fact sees any difference: their context is the same with the switch on or off
  - the close does not write a default split or build a lifting week for them; setup does not ask for a split
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user

CLIMBER = dict(onboarding_step=3, name="Tristan", age=20, gender="male", height_ft=5, height_in=8, weight_lbs=140,
               goal="strength", experience="none", equipment="bodyweight", occupation="student at UC berkeley",
               workout_days="4-5", workout_time="14:00", preferred_channel="imessage",
               user_timezone="America/Los_Angeles")
WORDS = "I climb around 4-5 times a week usually 2 hour sessions"
BEGINNER_LINE = "they're a BEGINNER following you"
GENERIC_LINE = "their workout cards fall back to GENERIC default"
SPLIT_GAP = "no known split day yet"
SPLIT_HINT = "track where you are in your split"


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name, value in (("WHAT_THEY_TRAIN_ENABLED", True), ("ROUTINE_CAPTURE_OFFER_ENABLED", True),
                        ("START_WORKOUT_TOOL_ENABLED", True), ("LOG_WORKOUT_TOOL_ENABLED", True)):
        monkeypatch.setattr(config, name, value)


def _row(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


def _context(db, uid) -> str:
    from agent_loop import build_loop_context
    from models import User, get_session
    s = get_session()
    try:
        return build_loop_context(s.get(User, uid), s)
    finally:
        s.close()


def _climbs(uid, **over):
    import what_they_train as wtt
    kw = dict(their_words=WORDS, what="rock climbing, 4-5 sessions a week, about 2 hours each", lifting_program=False)
    kw.update(over)
    return wtt.save(uid, **kw)


# ── the fact ──────────────────────────────────────────────────────────────────

def test_saved_in_their_words_and_merged_field_by_field(db):
    import what_they_train as wtt
    u = make_user(db, **CLIMBER)
    assert wtt.get(_row(db, u.id)) is None and wtt.lifting(_row(db, u.id)) is True
    r = _climbs(u.id)
    assert r["ok"] and r["changed"] == ["lifting_program", "what"]
    f = wtt.get(_row(db, u.id))
    assert f["what"].startswith("rock climbing") and f["words"] == WORDS and f["lifting_program"] is False
    assert "where" not in f and wtt.experienced(_row(db, u.id)) is None
    r = wtt.save(u.id, their_words="I'm able to do around 20 pull ups and a weighted pull up of +60", experienced=True)
    assert r["ok"] and r["changed"] == ["experienced"]
    r = wtt.save(u.id, their_words="mostly Berkeley Ironworks", where="Berkeley Ironworks")
    f = wtt.get(_row(db, u.id))
    assert f["where"] == "Berkeley Ironworks" and f["what"].startswith("rock climbing"), "a field left out is kept"
    assert f["lifting_program"] is False and f["experienced"] is True
    assert wtt.lifting(_row(db, u.id)) is False and wtt.experienced(_row(db, u.id)) is True


def test_it_needs_their_words_and_something_to_save(db):
    import what_they_train as wtt
    u = make_user(db, **CLIMBER)
    assert not wtt.save(u.id, their_words="", what="climbing")["ok"]
    assert not wtt.save(u.id, their_words="i climb")["ok"]
    assert not wtt.save(u.id, their_words="not a lifter", lifting_program=False)["ok"], "what or where comes first"
    r = wtt.save(u.id, their_words="i climb", what="climbing")
    assert not r["ok"] and "lifting_program" in r["error"], "what they train comes with whether lifting is part of it"
    assert wtt.get(_row(db, u.id)) is None


def test_a_place_alone_is_enough_and_assumes_nothing_about_lifting(db):
    import what_they_train as wtt
    u = make_user(db, **dict(CLIMBER, experience="intermediate", equipment="full_gym"))
    assert wtt.save(u.id, their_words="i lift at the ymca downtown", where="YMCA downtown")["ok"]
    row = _row(db, u.id)
    assert wtt.get(row)["where"] == "YMCA downtown" and wtt.lifting(row) is True


def test_switched_off_nothing_is_read(db, monkeypatch):
    import what_they_train as wtt
    u = make_user(db, **CLIMBER)
    _climbs(u.id)
    monkeypatch.setattr(config, "WHAT_THEY_TRAIN_ENABLED", False)
    row = _row(db, u.id)
    assert wtt.get(row) is None and wtt.lifting(row) is True and wtt.context_block(row) is None and wtt.tools() == []
    assert wtt.handle_set_what_they_train(u.id, {"their_words": "x y", "what": "z"}).startswith("error")


# ── the tool ──────────────────────────────────────────────────────────────────

def test_the_tool_says_what_was_saved_and_what_is_not_known(db):
    import what_they_train as wtt
    u = make_user(db, **CLIMBER)
    out = wtt.handle_set_what_they_train(u.id, {"their_words": WORDS, "what": "rock climbing 4-5x a week",
                                               "lifting_program": False})
    assert out.startswith("ok: saved (lifting_program, what)")
    assert "No lifting split, program or workout card is assumed" in out
    assert "What they can already do at it is not on file" in out and "\"none\") was one tap on a general question" in out
    out = wtt.handle_set_what_they_train(u.id, {"their_words": "usually mosaic", "where": "Mosaic Boulders"})
    assert "Nothing is on file about Mosaic Boulders" in out and "known only by looking it up" in out
    assert wtt.handle_set_what_they_train(u.id, {"their_words": "hm"}).startswith("error: nothing to save")


def test_the_reply_loop_and_setup_both_offer_it(db):
    import intake
    import what_they_train as wtt
    assert wtt.SET_WHAT_THEY_TRAIN_TOOL["name"] not in intake.EXCLUDED_TOOLS
    assert wtt.tools()[0]["name"] == "set_what_they_train"
    assert wtt.tools()[0]["input_schema"]["required"] == ["their_words"]


def test_dispatch_reaches_the_handler(db):
    from agent_tools import dispatch_tool
    import what_they_train as wtt
    u = make_user(db, **CLIMBER)
    out = dispatch_tool("set_what_they_train", {"their_words": WORDS, "what": "climbing", "lifting_program": False}, u.id)
    assert out.startswith("ok: saved") and wtt.lifting(_row(db, u.id)) is False


# ── what the coach is told ────────────────────────────────────────────────────

def test_nobody_without_the_fact_sees_any_difference(db, monkeypatch):
    """Same person, same moment: the context with the switch on is the context with it off, but for the one line
    that shows the form's experience answer as what the form asked (off: the bare code, as before the merge)."""
    from models import experience_line
    u = make_user(db, **CLIMBER)
    v = make_user(db, **dict(CLIMBER, name="Jordan", experience="intermediate", equipment="full_gym",
                             phone="+15550009911"))
    for person in (u, v):
        monkeypatch.setattr(config, "WHAT_THEY_TRAIN_ENABLED", True)
        on = _context(db, person.id)
        monkeypatch.setattr(config, "WHAT_THEY_TRAIN_ENABLED", False)
        off = _context(db, person.id)
        said, bare = experience_line(person.experience), f"Experience: {person.experience}"
        assert said in on and bare not in on and bare in off and "Sign-up form" not in off
        assert on.replace(said, bare) == off
        assert "## WHAT THEY TRAIN" not in on
    monkeypatch.setattr(config, "WHAT_THEY_TRAIN_ENABLED", True)
    assert BEGINNER_LINE in _context(db, u.id) and SPLIT_GAP in _context(db, u.id)
    assert GENERIC_LINE in _context(db, v.id)


def test_for_someone_whose_training_is_something_else_the_lifter_lines_are_gone(db):
    u = make_user(db, **CLIMBER)
    before = _context(db, u.id)
    assert BEGINNER_LINE in before and SPLIT_GAP in before and SPLIT_HINT in before
    _climbs(u.id, experienced=True, where="Berkeley Ironworks")
    after = _context(db, u.id)
    for gone in (BEGINNER_LINE, GENERIC_LINE, SPLIT_GAP, SPLIT_HINT, "## THEIR ROUTINE"):
        assert gone not in after, gone
    assert "## WHAT THEY TRAIN" in after
    assert "- what: rock climbing, 4-5 sessions a week" in after and f"\"{WORDS}\"" in after
    assert "- where: Berkeley Ironworks. Nothing is on file about that place" in after
    assert "a lifting program is not what they came for" in after
    assert "were single taps on general questions" in after and "experienced at it, by their own account" in after
    assert "i keep a log of your training, whatever it is" in after


def test_a_lifter_who_names_what_they_run_keeps_every_line(db):
    import what_they_train as wtt
    u = make_user(db, **dict(CLIMBER, experience="intermediate", equipment="full_gym"))
    wtt.save(u.id, their_words="i lift 5 days, ppl, at the rsf", what="lifting 5 days a week, push pull legs",
             where="the RSF", lifting_program=True)
    ctx = _context(db, u.id)
    assert GENERIC_LINE in ctx and SPLIT_GAP in ctx and SPLIT_HINT in ctx
    assert "they want a lifting program and workout cards from you" in ctx


def test_the_check_in_is_told_too(db):
    import heartbeat
    from models import User, get_session
    u = make_user(db, **CLIMBER)
    _climbs(u.id)
    s = get_session()
    try:
        ctx = heartbeat._proactive_context(s.get(User, u.id), s)
    finally:
        s.close()
    assert "## WHAT THEY TRAIN" in ctx and "a lifting program is not what they came for" in ctx


# ── what code decides ─────────────────────────────────────────────────────────

def test_experienced_by_their_own_account_is_not_a_novice(db):
    from workouts.start import is_novice
    u = make_user(db, **CLIMBER)
    assert is_novice(_row(db, u.id)) is True
    _climbs(u.id)
    assert is_novice(_row(db, u.id)) is True, "the form still says none and they have not said otherwise"
    _climbs(u.id, experienced=True)
    assert is_novice(_row(db, u.id)) is False


def test_the_close_writes_no_default_split_for_them(db):
    import onboarding_agent as oa
    u = make_user(db, **CLIMBER)
    row = _row(db, u.id)
    oa._finalize_onboarding_profile(row)
    assert row.confirmed_training_split == "upper/lower or PPL 4x", "what user 135 was given on 2026-12-22"
    db.rollback()
    _climbs(u.id)
    row = _row(db, u.id)
    oa._finalize_onboarding_profile(row)
    assert not row.confirmed_training_split
    assert row.confirmed_workout_time == "14:00", "the rest of the close is as before"
    db.rollback()


def test_setup_does_not_ask_them_for_a_split_or_gym_kit(db, monkeypatch):
    import goal_first
    import goals
    u = make_user(db, **CLIMBER)
    monkeypatch.setattr(goals, "get", lambda user: {"destination": "x"})
    monkeypatch.setattr(goals, "focus", lambda user: ["training"])
    need = goal_first.needed_fields(_row(db, u.id))
    assert {"equipment", "split_days"} <= need
    _climbs(u.id)
    need = goal_first.needed_fields(_row(db, u.id))
    assert not ({"equipment", "split_days"} & need) and {"injuries", "workout_days", "height_weight"} <= need


def test_the_close_builds_no_lifting_week_for_them(db, sms_capture, monkeypatch):
    import week_one
    import workouts.program as program
    for name, value in (("WEEK_ONE_CLOSE_ENABLED", True), ("INTAKE_IN_LOOP_ENABLED", True),
                        ("INTAKE_IN_LOOP_USER_IDS", frozenset()), ("INTAKE_IN_LOOP_SINCE", None)):
        monkeypatch.setattr(config, name, value)
    built = []
    real = program.apply_program
    monkeypatch.setattr(program, "apply_program", lambda uid, **kw: built.append(uid) or real(uid, **kw))
    lifter = make_user(db, **dict(CLIMBER, name="Jordan", experience="intermediate", equipment="full_gym",
                                  workout_days="mon,wed,fri", current_split="ppl", phone="+15550009912",
                                  preferred_channel="sms"))
    week_one.send_close(lifter.id, {"calories": 2500, "protein": 140}, clamp_note=None, reaction=None, early=False)
    assert built == [lifter.id]
    climber = make_user(db, **dict(CLIMBER, preferred_channel="sms", phone="+15550009913"))
    _climbs(climber.id)
    out = week_one.send_close(climber.id, {"calories": 2500, "protein": 140}, clamp_note=None, reaction=None, early=False)
    assert built == [lifter.id], "no program was built for the climber"
    assert out in ("food", "quiet", "numbers")
    assert not (_row(db, climber.id).program or {})


def test_the_one_gym_whose_hours_are_on_file_is_not_called_unknown(db):
    import what_they_train as wtt
    u = make_user(db, **dict(CLIMBER, experience="intermediate", equipment="full_gym", which_gym="rsf"))
    out = wtt.handle_set_what_they_train(u.id, {"their_words": "i lift at the rsf", "where": "the RSF"})
    assert out.startswith("ok: saved (where)") and "Nothing is on file" not in out
    assert "- where: the RSF." in wtt.context_block(_row(db, u.id))
    assert "Nothing is on file" not in wtt.context_block(_row(db, u.id))
    v = make_user(db, **dict(CLIMBER, phone="+15550009914"))
    out = wtt.handle_set_what_they_train(v.id, {"their_words": "the rsf wall sometimes", "where": "the RSF"})
    assert "Nothing is on file about the RSF" in out, "no gym on file for them, so nothing is known"


def test_the_form_experience_answer_is_shown_as_what_the_form_asked():
    """The stored code was shown bare ("Experience: none"). The coach now reads the form's question and the answer
    in the form's words; a "just starting" answer also says a skipped question is stored the same way."""
    from models import experience_line
    none = experience_line("none")
    assert none.startswith('Sign-up form, "how long have you been training?": just starting')
    assert "skipped question is stored as this too" in none and "does not say what they train" in none
    assert experience_line("advanced") == 'Sign-up form, "how long have you been training?": 2+ years.'
    assert experience_line("intermediate").endswith("6 months to 2 years.")
    assert experience_line("") is None and experience_line(None) is None


def test_the_profile_carries_that_line_and_no_bare_code(db):
    from tests.factories import make_user
    u = make_user(db, experience="none")
    prof = u.profile_summary
    assert "Experience: none" not in prof and "how long have you been training?" in prof
