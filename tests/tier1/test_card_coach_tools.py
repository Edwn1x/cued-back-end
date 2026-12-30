"""The coach describes the card, code draws it (CARD_COACH_LAYOUT_ENABLED).

The coach's card tools take what a set of a row is, and one more tool says what sits on the card beside the rows. This
is what the model is sent, so it is off for everyone until it rides a daily batch; the trial list gets it first.

What "done" means here (the spec's list):
  - the coach can build a climber's card, add a hold to an open card and save a climber's day as their routine
  - a bad value is an `error:` line that says what is allowed, and nothing is sent or saved
  - asked to "put my hang times on the card", the coach changes the layout and is told what now shows
  - nobody the switch is off for is sent a different tool list, and a kind they were never offered is not read
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_card_kinds import HANG_DAY, CLIMBER_GOAL, _auth, _ex, _session, _state, _tap, climber, kinds_on  # noqa: F401

CARD_TOOLS = ("log_workout", "start_workout_session", "save_routine", "swap_card_exercise", "add_card_exercise",
              "edit_card_exercise")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def card_tools(monkeypatch):
    """The coach's card tools are offered, as production has them."""
    for name in ("START_WORKOUT_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED", "SWAP_CARD_EXERCISE_TOOL_ENABLED"):
        monkeypatch.setattr(config, name, True)


@pytest.fixture
def coach_on(monkeypatch, kinds_on, card_tools):  # noqa: F811
    monkeypatch.setattr(config, "CARD_COACH_LAYOUT_ENABLED", True)


@pytest.fixture
def quiet(monkeypatch):
    """No card or text leaves: the session is built and the tool answers as if the card went out."""
    from workouts import card
    import workouts.start as start_mod
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)
    monkeypatch.setattr(start_mod, "_resolve_channel", lambda uid: "sms")
    sent = []
    monkeypatch.setattr(start_mod, "send_sms", lambda phone, body, **kw: sent.append(body) or {"sid": f"m{len(sent)}"})
    return sent


def _rows(db, user_id):
    from models import SetLog, WorkoutSession
    db.expire_all()
    ws = (db.query(WorkoutSession).filter(WorkoutSession.user_id == user_id)
          .order_by(WorkoutSession.id.desc()).first())
    return ws, (db.query(SetLog).filter(SetLog.session_id == ws.id).order_by(SetLog.id).all() if ws else [])


def _tool(tools, name):
    return next(t for t in tools if t["name"] == name)


# ─── what the model is sent ──────────────────────────────────────────────────

def test_with_the_switch_off_every_tool_is_the_one_it_was_and_the_list_for_everyone_never_changes(db, monkeypatch, card_tools):
    import agent_tools
    import card_layout
    from agent_loop import reply_tools
    for on in (False, True):                                    # row kinds on by themselves change no tool either
        monkeypatch.setattr(config, "CARD_ROW_KINDS_ENABLED", on)
        monkeypatch.setattr(config, "CARD_COACH_LAYOUT_ENABLED", False)
        u = make_user(db, onboarding_step=3, preferred_channel="imessage")
        for tools in (reply_tools(u), reply_tools(None)):
            names = [t["name"] for t in tools]
            assert "set_card_layout" not in names
            assert _tool(tools, "start_workout_session") is agent_tools.START_WORKOUT_SESSION_TOOL
            assert _tool(tools, "save_routine") is agent_tools.SAVE_ROUTINE_TOOL
            assert _tool(tools, "log_workout") is agent_tools.LOG_WORKOUT_TOOL
            assert _tool(tools, "add_card_exercise") is agent_tools.ADD_CARD_EXERCISE_TOOL
            assert _tool(tools, "edit_card_exercise") is agent_tools.EDIT_CARD_EXERCISE_TOOL
            assert _tool(tools, "swap_card_exercise") is agent_tools.SWAP_CARD_EXERCISE_TOOL
            # a card's title and a planned rest (2026-12-28) are the coach's side too: not a word of either in a
            # tool that someone the switch is off for is sent
            for n in CARD_TOOLS:
                said = json.dumps(_tool(tools, n))
                assert not any(w in said for w in ('"title"', '"rest"', "`title`", "`rest`")), n
        assert card_layout.tools(u) == [] and card_layout.handle_set_card_layout(u.id, {"their_words": "x y"}) == "error: not available"
    # the coach switch without row kinds is nothing: there is no row for it to describe
    monkeypatch.setattr(config, "CARD_ROW_KINDS_ENABLED", False)
    monkeypatch.setattr(config, "CARD_COACH_LAYOUT_ENABLED", True)
    assert not card_layout.coach(u) and _tool(reply_tools(u), "start_workout_session") is agent_tools.START_WORKOUT_SESSION_TOOL


def test_the_trial_list_alone_is_sent_the_kinds(db, monkeypatch, card_tools):
    import agent_tools
    from agent_loop import reply_tools
    for name in ("CARD_ROW_KINDS_ENABLED", "CARD_COACH_LAYOUT_ENABLED", "CARD_INTERVALS_ENABLED"):
        monkeypatch.setattr(config, name, False)
    me = make_user(db, onboarding_step=3, preferred_channel="imessage")
    other = make_user(db, onboarding_step=3, preferred_channel="imessage")
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    mine, theirs, everyone = reply_tools(me), reply_tools(other), reply_tools(None)
    assert [t["name"] for t in theirs] == [t["name"] for t in everyone if t["name"] in {x["name"] for x in theirs}]
    assert "set_card_layout" in [t["name"] for t in mine] and "set_card_layout" not in [t["name"] for t in theirs]
    for n in CARD_TOOLS:
        assert _tool(theirs, n) is _tool(everyone, n)
        assert _tool(mine, n) != _tool(everyone, n) and _tool(mine, n)["description"].startswith(_tool(everyone, n)["description"])
    # the originals are not touched by the copy the list is sent
    assert "kind" not in agent_tools.ADD_CARD_EXERCISE_TOOL["input_schema"]["properties"]
    assert "kind" not in agent_tools.START_WORKOUT_SESSION_TOOL["input_schema"]["properties"]["exercises"]["items"]["properties"]


def test_each_card_tool_takes_the_kind_where_its_rows_are(db, coach_on, monkeypatch):
    from agent_loop import reply_tools
    u = make_user(db, onboarding_step=3, preferred_channel="imessage")
    tools = reply_tools(u)
    row = _tool(tools, "start_workout_session")["input_schema"]["properties"]["exercises"]["items"]["properties"]
    assert {"name", "sets", "reps", "weight", "kind", "seconds", "detail", "rest"} == set(row)
    assert row["kind"]["enum"] == ["load", "reps", "added", "hold"] and "never their body weight" in row["kind"]["description"]
    for n in ("add_card_exercise", "swap_card_exercise", "edit_card_exercise"):
        assert {"kind", "seconds", "detail"} <= set(_tool(tools, n)["input_schema"]["properties"])
    routine = _tool(tools, "save_routine")["input_schema"]["properties"]
    assert {"routine_text", "split_days", "day", "exercises"} == set(routine)
    assert {"kind", "seconds", "detail"} <= set(routine["exercises"]["items"]["properties"])
    assert "seconds" in _tool(tools, "log_workout")["input_schema"]["properties"]["exercises"]["items"]["properties"]
    layout = _tool(tools, "set_card_layout")
    assert set(layout["input_schema"]["properties"]) == {"their_words", "goal_line", "benchmarks"}
    assert layout["input_schema"]["required"] == ["their_words"]
    # the interval kind and the timer come with their own switch
    monkeypatch.setattr(config, "CARD_INTERVALS_ENABLED", True)
    tools = reply_tools(u)
    row = _tool(tools, "start_workout_session")["input_schema"]["properties"]["exercises"]["items"]["properties"]
    assert row["kind"]["enum"][-1] == "dist" and "distance_m" in row and "a distance and a time" in _tool(tools, "add_card_exercise")["description"]
    assert "timer" in _tool(tools, "set_card_layout")["input_schema"]["properties"]


def test_the_new_tool_has_a_place_in_the_capability_index():
    import capability_index
    info = capability_index.tool_info("set_card_layout")
    assert info and info["group"] == "training"


# ─── building a card ─────────────────────────────────────────────────────────

def test_the_coach_builds_a_climbers_card_and_is_told_what_it_shows(db, coach_on, quiet, climber):  # noqa: F811
    from agent_tools import dispatch_tool
    out = dispatch_tool("start_workout_session", {"template_key": "pull", "exercises": HANG_DAY}, climber.id)
    assert out.startswith("ok: pull session #"), out
    assert ("The card shows: weighted pull-up 4 × +35×5, dead hang (20 mm edge) 6 × 10 s, "
            "lock-off (90°, each side) 3 × 8 s, hanging knee raise 3×12.") in out
    ws, rows = _rows(db, climber.id)
    by = {}
    for r in rows:
        by.setdefault(r.exercise, []).append(r)
    assert [r.kind for r in by["dead_hang"]] == ["hold"] * 6 and by["dead_hang"][0].planned_seconds == 10
    assert by["dead_hang"][0].planned_reps is None and by["dead_hang"][0].detail == "20 mm edge"
    assert by["weighted_pull_up"][0].kind == "added" and by["weighted_pull_up"][0].planned_weight == 35


def test_a_first_card_of_hangs_asks_for_no_lift_numbers_and_calls_nothing_a_guess(db, coach_on, quiet, monkeypatch):
    """The climber's own account: never trained with weights ("none"), no split, bodyweight, his goal on file."""
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "FIRST_CARD_ALONE_ENABLED", True, raising=False)
    # the same person at a gym with weights: a first lifting card would ask what they lift; this one has no lift on it
    u = make_user(db, name="Rowan", onboarding_step=3, experience="intermediate", equipment="full_gym", current_split="none",
                  preferred_channel="imessage", goal_record={"destination": CLIMBER_GOAL, "status": "active"})
    out = dispatch_tool("start_workout_session", {"exercises": HANG_DAY[:3]}, u.id)
    assert out.startswith("ok: "), out
    assert "guess" not in out and "first card and nothing is known" not in out
    # a list with one loaded lift in it is a lifting card again: the ask comes first, as it always did
    v = make_user(db, onboarding_step=3, experience="intermediate", equipment="full_gym", current_split="none")
    out = dispatch_tool("start_workout_session", {"template_key": "pull", "exercises": HANG_DAY[:2] + [
        {"name": "barbell row", "sets": 3, "reps": 8}]}, v.id)
    assert out.startswith("error: first card"), out


def test_a_list_held_on_the_lift_question_goes_out_as_the_list_through_either_tool(db, coach_on, quiet, monkeypatch):
    """Production's order since the 2026-12-27 night ship: the coach asks, reads the answer itself, and sends the held
    card with set_lift_anchors (a number) or start_workout_session no_anchors=true (no number). Either way the card is
    the list it wrote, hangs and all, and the result says what the card shows."""
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "FIRST_CARD_ALONE_ENABLED", True, raising=False)
    mixed = HANG_DAY[:2] + [{"name": "barbell row", "sets": 3, "reps": 8}]
    the_list = [("weighted_pull_up", "added")] * 4 + [("dead_hang", "hold")] * 6 + [("barbell_row", None)] * 3

    def person():
        return make_user(db, onboarding_step=3, experience="intermediate", equipment="full_gym", current_split="none",
                         preferred_channel="imessage")

    # "no clue": the start tool again, with no list
    u = person()
    ask = dispatch_tool("start_workout_session", {"template_key": "pull", "exercises": mixed}, u.id)
    assert ask.startswith("error: first card") and "what weight they use for barbell row" in ask.lower(), ask
    assert "bench and squat" not in ask and "Your list is kept" in ask
    out = dispatch_tool("start_workout_session", {"no_anchors": True}, u.id)
    assert out.startswith("ok: pull session") and "from your one-off list" in out, out
    assert "The card shows: weighted pull-up 4 × +35×5, dead hang (20 mm edge) 6 × 10 s, barbell row 3×8 @" in out, out
    ws, rows = _rows(db, u.id)
    assert [(r.exercise, r.kind) for r in rows] == the_list

    # a number: the lift-numbers tool sends the same list, the row at what they said
    v = person()
    dispatch_tool("start_workout_session", {"template_key": "pull", "exercises": mixed}, v.id)
    out = dispatch_tool("set_lift_anchors", {"lifts": [{"exercise": "barbell row", "weight": 135, "reps": 8}]}, v.id)
    assert out.startswith("ok: saved") and "the list you wrote before asking, not their saved day" in out, out
    ws, rows = _rows(db, v.id)
    assert [(r.exercise, r.kind) for r in rows] == the_list and rows[-1].planned_weight == 135.0


def test_a_bad_row_is_refused_in_words_that_say_what_is_allowed_and_nothing_is_sent(db, coach_on, quiet, climber):  # noqa: F811
    from agent_tools import dispatch_tool
    from models import WorkoutSession
    bad = [
        ({"name": "dead hang", "kind": "hang", "seconds": 10}, "kind is one of load (weight × reps), reps"),
        ({"name": "dead hang", "kind": "hold", "seconds": 0}, "seconds is 1 to 600"),
        ({"name": "dead hang", "kind": "hold", "seconds": 900}, "seconds is 1 to 600"),
        ({"name": "dead hang", "kind": "hold"}, "a hold needs seconds"),
        ({"name": "weighted pull-up", "kind": "added", "weight": -10, "reps": 5}, "never negative"),
        ({"name": "dead hang", "kind": "hold", "seconds": 10, "detail": "x" * 41}, "at most 40 characters"),
        ({"name": "dead hang", "seconds": 10}, "seconds needs `kind`"),
        ({"name": "400", "kind": "dist", "distance_m": 400, "seconds": 90}, "kind is one of"),     # intervals are off
        ({"name": "pull-up", "kind": "added", "weight": 10, "reps": 5, "seconds": 8}, "seconds goes with kind hold"),
    ]
    for row, said in bad:
        out = dispatch_tool("start_workout_session", {"exercises": [HANG_DAY[0], row]}, climber.id)
        assert out.startswith(f"error: {row['name']}: ") and said in out and "Nothing was sent or saved" in out, out
    # two rows under one name that differ would be drawn as one row: said, with what to do
    twice = [{"name": "Lock-off hold", "kind": "hold", "seconds": 10, "sets": 3, "detail": "90°, both arms"},
             {"name": "lock-off hold", "kind": "hold", "seconds": 5, "sets": 3, "detail": "90°, each side, assisted"}]
    out = dispatch_tool("start_workout_session", {"exercises": twice}, climber.id)
    assert out.startswith("error: two rows are named 'Lock-off hold' and 'lock-off hold'") and "its own name" in out, out
    assert db.query(WorkoutSession).filter(WorkoutSession.user_id == climber.id).count() == 0
    assert quiet == []
    # the same name twice with the same kind and detail is more sets of one row, as it always was
    out = dispatch_tool("start_workout_session", {"template_key": "pull", "exercises": [
        dict(twice[0]), dict(twice[0], seconds=12, sets=2)]}, climber.id)
    assert out.startswith("ok: pull session"), out


# ─── changing an open card ───────────────────────────────────────────────────

def test_the_coach_adds_a_hold_to_the_open_card_and_changes_it(db, coach_on, quiet, climber, client):  # noqa: F811
    from agent_tools import dispatch_tool
    ws, tok = _session(climber, HANG_DAY[:1])
    out = dispatch_tool("add_card_exercise", {"name": "dead hang", "kind": "hold", "seconds": 10, "sets": 3,
                                              "detail": "20 mm edge"}, climber.id)
    assert out.startswith("ok: added dead hang to their open card (3 sets of 10 s (20 mm edge))"), out
    st = _state(client, tok)
    assert [s["text"] for s in _ex(st, "dead_hang")["sets"]] == ["10 s"] * 3 and _ex(st, "dead_hang")["detail"] == "20 mm edge"
    # no seconds and nothing done before: said, not guessed
    out = dispatch_tool("add_card_exercise", {"name": "lock-off", "kind": "hold"}, climber.id)
    assert out.startswith("error: a hold needs seconds"), out
    # one done, then the coach makes the rest longer on a smaller edge
    _tap(client, tok, _ex(st, "dead_hang")["sets"][0]["id"], done=True)
    out = dispatch_tool("edit_card_exercise", {"exercise": "dead hang", "seconds": 12, "detail": "15 mm edge"}, climber.id)
    assert out.startswith("ok: dead hang on their card is now 12 s a set, '15 mm edge' under the name"), out
    hang = _ex(_state(client, tok), "dead_hang")
    assert [(s["done"], s["text"]) for s in hang["sets"]] == [(True, "10 s"), (False, "12 s"), (False, "12 s")]
    assert hang["detail"] == "15 mm edge"
    # added weight on a hold, and a fourth set; named the way the coach is shown the row, with its detail
    assert "isn't on the card" in dispatch_tool("edit_card_exercise", {"exercise": "dead hang (jug)", "sets": 4}, climber.id)
    out = dispatch_tool("edit_card_exercise", {"exercise": "Dead hang (15 mm edge)", "weight": 10, "sets": 4}, climber.id)
    assert "4 sets, +10 · 12 s a set" in out, out
    assert [s["text"] for s in _ex(_state(client, tok), "dead_hang")["sets"]][1:] == ["+10 · 12 s"] * 3
    # reps on a hold, a kind change after a done set, and a bad length are each said
    assert "give seconds, not reps" in dispatch_tool("edit_card_exercise", {"exercise": "dead hang", "reps": 8}, climber.id)
    assert "changes only before its first set is done" in dispatch_tool(
        "edit_card_exercise", {"exercise": "dead hang", "kind": "reps"}, climber.id)
    assert "seconds is 1 to 600" in dispatch_tool("edit_card_exercise", {"exercise": "dead hang", "seconds": 0}, climber.id)
    # the pull-ups: the same tool, the numbers it always took
    out = dispatch_tool("edit_card_exercise", {"exercise": "weighted pull up", "weight": 40, "reps": 4}, climber.id)
    assert "+40 × 4 a set" in out, out
    assert [s["text"] for s in _ex(_state(client, tok), "weighted_pull_up")["sets"]] == ["+40 × 4"] * 4


def test_a_row_can_be_given_its_kind_before_its_first_set(db, coach_on, quiet, climber, client):  # noqa: F811
    """A hold that went on the card as reps (an older card, or typed in) becomes the hold it is."""
    from agent_tools import dispatch_tool
    ws, tok = _session(climber, [{"name": "ring support", "reps": 30, "sets": 2}])
    assert _ex(_state(client, tok), "ring_support")["kind"] == "load"     # a name the library does not know: the row it always was
    out = dispatch_tool("edit_card_exercise", {"exercise": "ring support", "kind": "hold", "seconds": 30,
                                               "detail": "each side"}, climber.id)
    assert out.startswith("ok: ring support on their card is now 30 s a set"), out
    ex = _ex(_state(client, tok), "ring_support")
    assert ex["kind"] == "hold" and [s["text"] for s in ex["sets"]] == ["30 s", "30 s"] and ex["detail"] == "each side"
    saved = _tap(client, tok, ex["sets"][0]["id"], done=True, actual_seconds=34)
    assert next(s for e in saved["exercises"] for s in e["sets"] if s["id"] == ex["sets"][0]["id"])["actual_seconds"] == 34


def test_the_coach_swaps_a_row_for_another_kind(db, coach_on, quiet, climber, client):  # noqa: F811
    from agent_tools import dispatch_tool
    ws, tok = _session(climber, HANG_DAY[:2])
    out = dispatch_tool("swap_card_exercise", {"exercise": "dead hang (20 mm edge)", "to": "one arm hang", "kind": "hold",
                                               "seconds": 5, "detail": "jug, each arm"}, climber.id)
    assert out.startswith("ok: swapped dead hang → one arm hang on their open card (6 sets of 5 s (jug, each arm))"), out
    st = _state(client, tok)
    assert [e["slug"] for e in st["exercises"]] == ["weighted_pull_up", "one_arm_hang"]
    assert _ex(st, "one_arm_hang")["kind"] == "hold"


def test_someone_the_coach_switch_is_off_for_gets_the_tools_as_they_were(db, quiet, monkeypatch, kinds_on, card_tools):  # noqa: F811
    """Row kinds on (their card can draw them), the coach's side off: a kind the model was never offered is not read."""
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "CARD_COACH_LAYOUT_ENABLED", False)
    u = make_user(db, onboarding_step=3, experience="none", equipment="bodyweight", preferred_channel="imessage")
    ws, tok = _session(u, [{"name": "push up", "reps": 12, "sets": 3}])
    out = dispatch_tool("add_card_exercise", {"name": "dead hang", "kind": "hold", "seconds": 10}, u.id)
    assert out == "error: dead hang is new to them — give weight and reps"
    out = dispatch_tool("edit_card_exercise", {"exercise": "push up", "seconds": 10}, u.id)
    assert out == "error: nothing to change: give weight, reps, sets, or remove: true"
    out = dispatch_tool("save_routine", {"day": "pull", "exercises": HANG_DAY}, u.id)
    assert out == "error: pass routine_text (the whole routine as they gave it) or split_days (their days in order)"


# ─── logging by text ─────────────────────────────────────────────────────────

def test_a_texted_hang_is_logged_in_seconds_on_the_open_card(db, coach_on, quiet, climber, client):  # noqa: F811
    from agent_tools import dispatch_tool
    ws, tok = _session(climber, HANG_DAY[:2])
    out = dispatch_tool("log_workout", {"exercises": [{"name": "dead hang", "sets": 2, "seconds": 12}]}, climber.id)
    assert out.startswith("ok: logged 2 sets into today's open session"), out
    hang = _ex(_state(client, tok), "dead_hang")
    assert [(s["done"], s["text"]) for s in hang["sets"]][:3] == [(True, "12 s"), (True, "12 s"), (False, "10 s")]
    assert all(s.get("actual_reps") in (None, 0) for s in hang["sets"])


# ─── a climber's day as their routine ────────────────────────────────────────

def test_a_climbers_day_is_saved_as_rows_and_their_next_card_is_built_from_it(db, coach_on, quiet, climber, client):  # noqa: F811
    from agent_tools import dispatch_tool
    from models import User
    db.get(User, climber.id).custom_templates = {"legs": [{"slug": "air_squat", "label": "air squat", "sets": 3, "reps": 15,
                                                           "default_weight": 0, "plate_step": 0, "rep_step": 1}]}
    db.commit()
    out = dispatch_tool("save_routine", {"day": "pull", "exercises": HANG_DAY}, climber.id)
    assert out.startswith("ok: their pull day is saved to their cards: weighted pull-up 4 sets of +35×5; "
                          "dead hang 6 sets of 10 s (20 mm edge); lock-off 3 sets of 8 s (90°, each side); "
                          "hanging knee raise 3 sets of 12."), out
    db.expire_all()
    saved = db.get(User, climber.id).custom_templates
    assert set(saved) == {"legs", "pull"}                                        # the other day is kept
    assert [r.get("kind") for r in saved["pull"]] == ["added", "hold", "hold", "reps"]
    assert saved["pull"][1]["seconds"] == 10 and saved["pull"][1]["detail"] == "20 mm edge"
    # the day goes out from the routine, row for row
    out = dispatch_tool("start_workout_session", {"template_key": "pull"}, climber.id)
    assert out.startswith("ok: pull session #"), out
    ws, rows = _rows(db, climber.id)
    from card_page import card_token
    st = _state(client, card_token(climber.id, ws.id))
    assert [(e["slug"], e["kind"], e["sets"][0]["text"], len(e["sets"])) for e in st["exercises"]] == [
        ("weighted_pull_up", "added", "+35 × 5", 4), ("dead_hang", "hold", "10 s", 6), ("lock_off", "hold", "8 s", 3),
        ("hanging_knee_raise", "reps", "12", 3)]
    assert _ex(st, "dead_hang")["detail"] == "20 mm edge"


def test_a_day_that_cannot_be_saved_is_said_and_the_routine_is_untouched(db, coach_on, quiet, climber):  # noqa: F811
    from agent_tools import dispatch_tool
    from models import User
    out = dispatch_tool("save_routine", {"day": "hangboard", "exercises": HANG_DAY}, climber.id)
    assert out.startswith("error: 'hangboard' is not a day name: use push, pull, legs"), out
    out = dispatch_tool("save_routine", {"day": "pull", "exercises": [{"name": "dead hang", "kind": "hold"}]}, climber.id)
    assert out.startswith("error: dead hang: a hold needs seconds"), out
    out = dispatch_tool("save_routine", {"day": "pull"}, climber.id)
    assert out.startswith("error: a day saved as rows needs both"), out
    db.expire_all()
    assert not db.get(User, climber.id).custom_templates
    # the two forms it always had still read
    out = dispatch_tool("save_routine", {"split_days": ["push", "pull", "legs"]}, climber.id)
    assert out.startswith("ok: split saved"), out


# ─── the layout ──────────────────────────────────────────────────────────────

def test_put_my_hang_times_on_the_card_changes_the_layout_and_says_what_shows(db, coach_on, quiet, climber, client):  # noqa: F811
    from agent_tools import dispatch_tool
    ws, tok = _session(climber, when=_now() - timedelta(hours=1))
    st = _state(client, tok)
    _tap(client, tok, _ex(st, "dead_hang")["sets"][0]["id"], done=True, actual_seconds=12)
    out = dispatch_tool("set_card_layout", {"their_words": "put my hang times on the card",
                                            "benchmarks": ["dead hang", "lock-offs"]}, climber.id)
    assert out.startswith("ok: the card shows their best at dead hang 12 s (computed from their logged sets); "
                          "lock-offs: nothing logged under that name yet"), out
    assert out.endswith("Tell them what changed in one line.")
    st = _state(client, tok)
    assert st["benchmarks"] == [{"slug": "dead_hang", "label": "dead hang", "best": "12 s"}]
    assert st["goal"] == "Move my body weight around easier for rock climbing"
    # "i don't need the goal up there"
    out = dispatch_tool("set_card_layout", {"their_words": "i don't need the goal up there", "goal_line": False}, climber.id)
    assert out.startswith("ok: their goal is off the top of the card."), out
    st = _state(client, tok)
    assert "goal" not in st and st["benchmarks"] == [{"slug": "dead_hang", "label": "dead hang", "best": "12 s"}]     # what was not named stays
    out = dispatch_tool("set_card_layout", {"their_words": "ok put it back", "goal_line": True}, climber.id)
    assert 'their goal is on top of the card: "Move my body weight around easier for rock climbing"' in out
    out = dispatch_tool("set_card_layout", {"their_words": "take the bests off", "benchmarks": []}, climber.id)
    assert out.startswith("ok: no bests are shown on the card now."), out
    assert "benchmarks" not in _state(client, tok)
    # named as the row reads on the card, with its detail in brackets: it is still their dead hang
    out = dispatch_tool("set_card_layout", {"their_words": "put my hang times on the card",
                                            "benchmarks": ["Dead Hang (20 mm edge)"]}, climber.id)
    assert out.startswith("ok: the card shows their best at dead hang 12 s"), out
    assert _state(client, tok)["benchmarks"] == [{"slug": "dead_hang", "label": "dead hang", "best": "12 s"}]


def test_the_layout_tool_never_takes_a_number_and_says_what_it_cannot_do(db, coach_on, quiet, climber):  # noqa: F811
    from agent_tools import dispatch_tool
    import card_layout
    assert "best" not in str(card_layout.SET_CARD_LAYOUT_TOOL["input_schema"]["properties"]["benchmarks"]["items"])
    assert dispatch_tool("set_card_layout", {"their_words": "hang times", "benchmarks": ["a", "b", "c", "d"]},
                         climber.id).startswith("error: benchmarks holds at most 3")
    assert dispatch_tool("set_card_layout", {"their_words": "x y"}, climber.id).startswith("error: nothing to change")
    assert dispatch_tool("set_card_layout", {"goal_line": False}, climber.id).startswith("error: their_words")
    assert dispatch_tool("set_card_layout", {"their_words": "start button", "timer": True},
                         climber.id) == "error: the timer is not available for them yet"
    # no goal on file: the line is on and there is nothing to show, and the coach is told so
    u = make_user(db, onboarding_step=3, preferred_channel="imessage")
    out = dispatch_tool("set_card_layout", {"their_words": "show my goal", "goal_line": True}, u.id)
    assert "there is no goal on file yet" in out


# ─── the reply after a card ──────────────────────────────────────────────────

def test_a_line_that_says_the_cards_own_seconds_and_edge_is_not_dropped(db, coach_on, quiet, climber):  # noqa: F811
    """The number check after a card drops a sentence that names a row with a figure the card does not show. A hold
    row shows seconds and the words under its name, so those figures are the card's."""
    from agent_loop import _card_number_guard
    from agent_tools import dispatch_tool, set_turn_note
    out = dispatch_tool("start_workout_session", {"template_key": "pull", "exercises": HANG_DAY}, climber.id)
    assert out.startswith("ok: ")
    set_turn_note(climber.id, "card_sent", True)
    line = "Dead hang is 10 s on the 20 mm edge, six of them. Lock off at 90° for 8 s each side."
    assert _card_number_guard(climber, line) == line
    wrong = "Dead hang is 45 s today."
    assert _card_number_guard(climber, wrong) == ""
