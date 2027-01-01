"""A card the coach names, and a rest it plans between sets (CARD_COACH_LAYOUT_ENABLED).

Two things the card could not say before. A run built on a "legs" day and a hangboard session built on a "pull" day
were called legs and pull everywhere a person read them: the bubble, the summary, the picture they share. And a rest
between sets lived only in the coach's text, so the card could not count it down, or run hang after hang by itself.

What "done" means here:
  - the coach passes `title` when it starts a card, and every place that names the session uses it
  - the coach passes `rest` on a row, each set of that exercise carries it, and the page is told
  - a set added with "+ set" keeps its exercise's rest; a lift added or swapped on the card's own forms has none
  - both survive a card that waits (on the lift question, or parked until they head out)
  - no title and no rest: every caption, summary and state is what it was, key for key
  - the tool text for both exists only for people the coach switch is on for
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_card_coach_tools import _rows, _tool, card_tools, coach_on, quiet  # noqa: F401
from tests.tier1.test_card_kinds import HANG_DAY, _auth, _ex, _finish_all, _now, _state, _tap, climber, kinds_on  # noqa: F401

PULL_UP, HANG, LOCK_OFF, KNEES = HANG_DAY
# The climber's session as the coach would write it now: named, with a rest on the pull-ups and on each hold.
HANGBOARD = [dict(PULL_UP, rest=120), dict(HANG, rest=180), dict(LOCK_OFF, rest="45"), dict(KNEES)]


def _start(user, rows=HANGBOARD, **more):
    from agent_tools import dispatch_tool
    return dispatch_tool("start_workout_session", {"template_key": "pull", "exercises": rows, **more}, user.id)


def _token(db, user):
    from card_page import card_token
    ws, _ = _rows(db, user.id)
    return ws, card_token(user.id, ws.id)


def _plain(text):
    """The plain-layout summary sets its heading in bold letters of their own; read as ordinary ones."""
    import unicodedata
    return unicodedata.normalize("NFKC", text)


def _rests(db, user):
    """{exercise: the rest on each of its sets, in order}"""
    out: dict = {}
    for r in _rows(db, user.id)[1]:
        out.setdefault(r.exercise, []).append(r.rest_seconds)
    return out


# ─── the two values, as code takes them ──────────────────────────────────────

def test_a_title_is_one_short_line_or_it_is_not_a_title():
    from workouts.templates import MAX_TITLE, clean_title
    assert MAX_TITLE == 24
    assert clean_title("  hangboard ") == "hangboard"
    assert clean_title("track\n  intervals") == "track intervals"           # one line
    assert clean_title("x" * 24) == "x" * 24 and clean_title("x" * 25) is None   # too long is ignored, never cut
    for nothing in ("", "   ", "\n", None, 5, ["hangboard"], {"title": "x"}):
        assert clean_title(nothing) is None


def test_a_rest_is_a_whole_number_of_seconds_from_5_to_600_or_it_is_ignored():
    from workouts import kinds
    assert [kinds.clean_rest(v) for v in (5, 30, 600, "45", 90.0, " 120 ")] == [5, 30, 600, 45, 90, 120]
    for ignored in (4, 0, -30, 601, 3600, 12.5, "12.5", "soon", "", None, True, [60], float("nan")):
        assert kinds.clean_rest(ignored) is None, ignored


# ─── the coach names the card and plans a rest ───────────────────────────────

def test_the_coach_names_the_card_plans_rests_and_the_page_is_told(db, coach_on, quiet, climber, client):  # noqa: F811
    out = _start(climber, title="  Hangboard ")
    assert out.startswith("ok: pull session #") and 'The card is named "Hangboard"' in out, out
    # what the coach is told the card shows carries each rest it planned
    assert ("The card shows: weighted pull-up 4 × +35×5 (rest 120 s), dead hang (20 mm edge) 6 × 10 s (rest 180 s), "
            "lock-off (90°, each side) 3 × 8 s (rest 45 s), hanging knee raise 3×12.") in out, out
    ws, tok = _token(db, climber)
    assert ws.title == "Hangboard" and ws.template_key == "pull"             # still filed under the day it counts as
    assert _rests(db, climber) == {"weighted_pull_up": [120] * 4, "dead_hang": [180] * 6, "lock_off": [45] * 3,
                                   "hanging_knee_raise": [None] * 3}
    st = _state(client, tok)
    assert st["session"]["title"] == "Hangboard" and st["session"]["template_key"] == "pull"
    assert [e.get("rest_seconds") for e in st["exercises"]] == [120, 180, 45, None]
    assert "rest_seconds" not in _ex(st, "hanging_knee_raise")                # no rest planned: no key
    assert all("rest_seconds" not in s for e in st["exercises"] for s in e["sets"])   # it is the exercise's, not a set's


def test_a_title_or_rest_code_cannot_take_is_ignored_and_the_card_still_goes_out(db, coach_on, quiet, climber, client):  # noqa: F811
    rows = [dict(PULL_UP, rest=3), dict(HANG, rest=900), dict(LOCK_OFF, rest=12.5), dict(KNEES, rest="a minute")]
    out = _start(climber, rows, title="Hangboard repeaters on the 20 mm edge")       # 37 characters
    assert out.startswith("ok: pull session #") and "is named" not in out and "rest" not in out, out
    ws, tok = _token(db, climber)
    assert ws.title is None and {v for rests in _rests(db, climber).values() for v in rests} == {None}
    st = _state(client, tok)
    assert "title" not in st["session"] and all("rest_seconds" not in e for e in st["exercises"])


def test_with_no_title_and_no_rest_nothing_a_person_or_the_page_is_sent_changes(db, coach_on, quiet, climber, client):  # noqa: F811
    from workouts.card import card_layout as bubble
    from workouts.summary import format_summary
    from workouts.summary_card import sms_text
    out = _start(climber, HANG_DAY)
    assert "is named" not in out and "rest" not in out
    ws, tok = _token(db, climber)
    st = _state(client, tok)
    assert set(st["session"]) == {"id", "template_key", "status", "weekday", "started_at", "finished_at"}
    assert all("rest_seconds" not in e for e in st["exercises"])
    day = st["session"]["weekday"]
    assert bubble(st)["caption"] == f"pull · {day}" and bubble(st)["summary"] == "pull day"
    _finish_all(client, tok, st)
    s = client.post("/card/api/finish", headers=_auth(tok), json={}).get_json()["summary"]
    assert "title" not in s
    assert format_summary(s).splitlines()[0].startswith(f"Pull · {day}") and _plain(sms_text(s)).startswith(f"PULL · {day.upper()}")


# ─── everything that names the session uses the title ────────────────────────

def test_everything_a_person_reads_names_the_session_by_its_title(db, coach_on, quiet, climber, client):  # noqa: F811
    from workouts import share_send, summary_card
    from workouts.card import card_layout as bubble
    from workouts.summary import format_summary
    from workouts.templates import session_name
    _start(climber, title="hangboard")
    ws, tok = _token(db, climber)
    st = _state(client, tok)
    day = st["session"]["weekday"]
    assert session_name(ws) == session_name(st["session"]) == "hangboard"
    # the bubble in the thread, and the link a phone without the card gets (it reads the caption)
    assert bubble(st) == {**bubble(st), "caption": f"hangboard · {day}", "summary": "hangboard"}
    _finish_all(client, tok, st)
    s = client.post("/card/api/finish", headers=_auth(tok), json={}).get_json()["summary"]
    assert s["title"] == "hangboard" and s["template_key"] == "pull"
    # the summary as a text, as the picture's heading, and as the plain layout
    assert format_summary(s).splitlines()[0].startswith(f"Hangboard · {day}")
    assert summary_card._title(s) == f"hangboard · {day}"
    assert _plain(summary_card.sms_text(s)).startswith(f"HANGBOARD · {day.upper()}")
    assert summary_card.render_png(s)[:4] == b"\x89PNG"
    # the picture they share says what the session was, not the day it was filed under
    assert share_send.session_words(s) == "hangboard"
    assert share_send.session_words({"template_key": "pull"}) == "pull day" == share_send.day_words("pull")


def test_the_coach_is_handed_the_session_by_the_same_name(db, coach_on, quiet, climber, client):  # noqa: F811
    from models import User
    from workouts.review import facts_text, session_facts
    from workouts.session_ops import active_session_brief, recent_close_brief
    _start(climber, title="hangboard")
    ws, tok = _token(db, climber)
    me = db.get(User, climber.id)
    brief = active_session_brief(me)
    assert f"hangboard (pull day, session #{ws.id})" in brief and "refer to it as hangboard" in brief, brief
    assert "rest 180 s" in brief                                              # the rest it planned is on the card it is shown
    assert '- day: pull · the card is named "hangboard"' in facts_text(session_facts(ws.id), for_plan=True)
    _finish_all(client, tok, _state(client, tok))
    client.post("/card/api/finish", headers=_auth(tok), json={})
    assert f"hangboard (pull day, session #{ws.id}) closed" in recent_close_brief(me)
    # an untitled session reads as it always did
    other = make_user(db, name="Noor", onboarding_step=3, experience="none", equipment="bodyweight", preferred_channel="imessage")
    _start(other, HANG_DAY)
    ws2, _ = _token(db, other)
    brief = active_session_brief(db.get(User, other.id))
    assert f"pull day (session #{ws2.id})" in brief and "refer to it as pull, never a different day" in brief
    assert facts_text(session_facts(ws2.id), for_plan=True).splitlines()[1].startswith("- day: pull · level:")


def test_the_text_that_goes_with_a_card_calls_it_by_its_title():
    from workouts.start import intro_line
    lift = [{"label": "barbell row", "kind": None, "sets": [{"planned_weight": 95.0, "planned_reps": 8}]}]
    assert intro_line(lift, "pull", first=True, title="hangboard").startswith("Hangboard. Starting you at 95 on barbell row")
    assert intro_line(lift, "pull", first=True, one_off=True).startswith("Today's session. Starting you at 95")
    assert intro_line(lift, "pull", first=True).startswith("Pull day. Starting you at 95")
    setup = intro_line(lift, "pull", first=True, setup=True, title="hangboard")
    assert setup.startswith("Here's your first card, hangboard. Starting you at 95 on barbell row"), setup
    assert intro_line(lift, "pull", first=True, setup=True).startswith("Here's your first card, pull day.")


# ─── the rest on an open card ────────────────────────────────────────────────

def test_a_set_added_on_the_card_keeps_the_rest_and_the_cards_own_forms_add_none(db, coach_on, quiet, climber, client):  # noqa: F811
    _start(climber, HANGBOARD[:2])
    ws, tok = _token(db, climber)
    # "+ set" on the hangs: a seventh hang, with the same rest before it
    r = client.post("/card/api/set", headers=_auth(tok), json={"exercise": "dead_hang"})
    assert r.status_code == 200 and _ex(r.get_json(), "dead_hang")["rest_seconds"] == 180
    assert _rests(db, climber)["dead_hang"] == [180] * 7
    # "+ exercise" on the card: no rest, even if a page sent one
    r = client.post("/card/api/exercise", headers=_auth(tok), json={"name": "lock-off", "kind": "hold", "seconds": 8,
                                                                    "sets": 3, "rest": 60})
    assert r.status_code == 200 and "rest_seconds" not in _ex(r.get_json(), "lock_off")
    # the card's own swap: the new lift is theirs, with no rest planned for it
    r = client.post("/card/api/exercise/weighted_pull_up/swap", headers=_auth(tok),
                    json={"name": "chin-up", "kind": "reps", "reps": 8, "rest": 60})
    assert r.status_code == 200, r.get_data(as_text=True)
    st = r.get_json()
    swapped = next(e for e in st["exercises"] if e["slug"] not in ("dead_hang", "lock_off"))
    assert "rest_seconds" not in swapped and _ex(st, "dead_hang")["rest_seconds"] == 180
    rests = _rests(db, climber)
    assert rests["lock_off"] == [None] * 3 and rests[swapped["slug"]] == [None] * len(swapped["sets"])


def test_the_coach_adds_swaps_and_edits_with_a_rest(db, coach_on, quiet, climber, client):  # noqa: F811
    from agent_tools import dispatch_tool
    _start(climber, [dict(PULL_UP), dict(HANG, rest=180), {"name": "barbell row", "sets": 3, "reps": 8, "weight": 95}])
    ws, tok = _token(db, climber)
    out = dispatch_tool("add_card_exercise", {"name": "lock-off", "kind": "hold", "seconds": 8, "sets": 3, "rest": 60}, climber.id)
    assert out.startswith("ok: added lock-off to their open card (3 sets of 8 s, rest 60 s)"), out
    out = dispatch_tool("swap_card_exercise", {"exercise": "weighted pull up", "to": "chin-up", "kind": "reps", "reps": 8,
                                               "rest": 90}, climber.id)
    assert out.startswith("ok: swapped weighted pull-up → ") and "rest 90 s" in out, out
    st = _state(client, tok)
    assert _ex(st, "lock_off")["rest_seconds"] == 60 and _ex(st, "dead_hang")["rest_seconds"] == 180
    chin = next(e for e in st["exercises"] if "chin" in e["slug"])
    assert chin["rest_seconds"] == 90
    # a rest changed on its own, on a hold and on an ordinary lift: every set of the exercise, nothing else touched
    _tap(client, tok, _ex(st, "dead_hang")["sets"][0]["id"], done=True)
    out = dispatch_tool("edit_card_exercise", {"exercise": "dead hang", "rest": 150}, climber.id)
    assert out.startswith("ok: dead hang on their card now has 150 s rest between sets"), out
    out = dispatch_tool("edit_card_exercise", {"exercise": "barbell row", "rest": 75}, climber.id)
    assert out.startswith("ok: barbell row on their card now has 75 s rest between sets"), out
    rests = _rests(db, climber)
    assert rests["dead_hang"] == [150] * 6 and rests["barbell_row"] == [75] * 3
    hang = _ex(_state(client, tok), "dead_hang")
    assert [(s["done"], s["text"]) for s in hang["sets"]] == [(True, "10 s")] + [(False, "10 s")] * 5
    # with other changes in the same call, and the sets it adds keep the rest
    out = dispatch_tool("edit_card_exercise", {"exercise": "dead hang", "seconds": 12, "sets": 8, "rest": 200}, climber.id)
    assert "8 sets, 12 s a set" in out and "200 s rest between sets" in out, out
    assert _rests(db, climber)["dead_hang"] == [200] * 8
    out = dispatch_tool("edit_card_exercise", {"exercise": "barbell row", "sets": 5}, climber.id)      # no rest said: kept
    assert _rests(db, climber)["barbell_row"] == [75] * 5
    # 0 takes the rest off; a number code cannot take changes nothing
    out = dispatch_tool("edit_card_exercise", {"exercise": "barbell row", "rest": 0}, climber.id)
    assert out.startswith("ok: barbell row on their card now has no planned rest"), out
    assert "rest_seconds" not in _ex(_state(client, tok), "barbell_row")
    out = dispatch_tool("edit_card_exercise", {"exercise": "dead hang", "rest": 2000}, climber.id)
    assert out == "error: nothing to change: give weight, reps, sets, or remove: true", out
    assert _rests(db, climber)["dead_hang"] == [200] * 8


def test_a_day_saved_as_rows_keeps_its_rests_for_every_card_built_from_it(db, coach_on, quiet, climber, client):  # noqa: F811
    from agent_tools import dispatch_tool
    out = dispatch_tool("save_routine", {"day": "pull", "exercises": HANGBOARD}, climber.id)
    assert out.startswith("ok: their pull day is saved") and "dead hang 6 sets of 10 s (20 mm edge), rest 180 s" in out, out
    assert dispatch_tool("start_workout_session", {"template_key": "pull"}, climber.id).startswith("ok: pull session")
    assert _rests(db, climber) == {"weighted_pull_up": [120] * 4, "dead_hang": [180] * 6, "lock_off": [45] * 3,
                                   "hanging_knee_raise": [None] * 3}


# ─── a card that waits keeps both ────────────────────────────────────────────

def test_a_title_and_rests_survive_the_wait_on_the_lift_question(db, coach_on, quiet, monkeypatch):  # noqa: F811
    """A first card with one loaded lift on it waits while the coach asks what they lift. The card that then goes
    out, by either tool, is the one the coach wrote: its list, its name, its rests."""
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "FIRST_CARD_ALONE_ENABLED", True, raising=False)
    mixed = [dict(PULL_UP), dict(HANG, rest=180), {"name": "barbell row", "sets": 3, "reps": 8, "rest": 90}]

    def person():
        return make_user(db, onboarding_step=3, experience="intermediate", equipment="full_gym", current_split="none",
                         preferred_channel="imessage")

    def sent(u):
        ws, rows = _rows(db, u.id)
        return ws.title, {r.exercise: r.rest_seconds for r in rows}

    u = person()                                    # "no clue": the start tool again, with no list and no title
    assert _start(u, mixed, title="hangboard").startswith("error: first card")
    out = dispatch_tool("start_workout_session", {"no_anchors": True}, u.id)
    assert out.startswith("ok: pull session") and 'The card is named "hangboard"' in out, out
    assert sent(u) == ("hangboard", {"weighted_pull_up": None, "dead_hang": 180, "barbell_row": 90})

    v = person()                                    # a number: the lift-numbers tool sends the waiting card
    assert _start(v, mixed, title="hangboard").startswith("error: first card")
    out = dispatch_tool("set_lift_anchors", {"lifts": [{"exercise": "barbell row", "weight": 135, "reps": 8}]}, v.id)
    assert out.startswith("ok: saved"), out
    assert sent(v) == ("hangboard", {"weighted_pull_up": None, "dead_hang": 180, "barbell_row": 90})

    w = person()                                    # a new list in place of the waiting one is a new card: its own name
    assert _start(w, mixed, title="hangboard").startswith("error: first card")
    out = dispatch_tool("start_workout_session", {"template_key": "pull", "no_anchors": True, "exercises": HANG_DAY[:2]}, w.id)
    assert out.startswith("ok: pull session"), out
    assert sent(w)[0] is None


def test_a_card_parked_until_they_head_out_keeps_its_title_and_rests(db, coach_on, quiet, climber, monkeypatch):  # noqa: F811
    from workouts import park
    monkeypatch.setattr(config, "CARD_EARLY_SEND_GATE_ENABLED", True)
    park.park(climber.id, template_key="pull", exercises=HANGBOARD[:2], title="hangboard", reason="hours before their usual time")
    assert park.peek(climber.id)["title"] == "hangboard"
    from agent_tools import handle_start_workout_session
    r = handle_start_workout_session(climber.id, {})                  # they're heading out: the coach's next call
    assert r.startswith("ok:"), r
    ws, rows = _rows(db, climber.id)
    assert ws.title == "hangboard" and {r.exercise: r.rest_seconds for r in rows} == {"weighted_pull_up": 120, "dead_hang": 180}


# ─── who it is on for ────────────────────────────────────────────────────────

def test_title_and_rest_are_in_the_tool_text_only_where_the_coach_switch_is_on(db, coach_on, monkeypatch):  # noqa: F811
    import json
    import agent_tools
    from agent_loop import reply_tools
    u = make_user(db, onboarding_step=3, preferred_channel="imessage")
    tools = reply_tools(u)
    start = _tool(tools, "start_workout_session")
    title = start["input_schema"]["properties"]["title"]
    assert title["type"] == "string" and "24 characters" in title["description"]
    assert "`title`" in start["description"]
    row = start["input_schema"]["properties"]["exercises"]["items"]["properties"]
    assert row["rest"]["type"] == "integer" and "5 to 600" in row["rest"]["description"]
    assert "counts it down" in row["rest"]["description"] and "one after another" not in row["rest"]["description"]
    assert "Rest times" not in row["detail"]["description"]                 # a rest has its own field now
    for n in ("add_card_exercise", "swap_card_exercise", "edit_card_exercise"):
        assert "rest" in _tool(tools, n)["input_schema"]["properties"] and "title" not in _tool(tools, n)["input_schema"]["properties"]
    assert "0 takes it off" in _tool(tools, "edit_card_exercise")["description"]
    assert "rest" in _tool(tools, "save_routine")["input_schema"]["properties"]["exercises"]["items"]["properties"]
    # the hold timer is its own switch: only then is a rest said to run holds one after another
    monkeypatch.setattr(config, "CARD_INTERVALS_ENABLED", True)
    row = _tool(reply_tools(u), "start_workout_session")["input_schema"]["properties"]["exercises"]["items"]["properties"]
    assert "one after another" in row["rest"]["description"]
    # off for them: the tools are the ones everyone is sent, which say neither
    monkeypatch.setattr(config, "CARD_COACH_LAYOUT_ENABLED", False)
    for tools in (reply_tools(u), reply_tools(None)):
        for n in ("start_workout_session", "add_card_exercise", "swap_card_exercise", "edit_card_exercise", "save_routine"):
            said = json.dumps(_tool(tools, n))
            assert '"title"' not in said and '"rest"' not in said and "`title`" not in said and "`rest`" not in said
    assert _tool(reply_tools(u), "start_workout_session") is agent_tools.START_WORKOUT_SESSION_TOOL


def test_someone_the_coach_switch_is_off_for_gets_no_title_and_no_rest_whatever_is_passed(db, quiet, monkeypatch, kinds_on, card_tools, client):  # noqa: F811
    """Row kinds on (their card can draw them), the coach's side off: a field the model was never offered is not read."""
    from agent_tools import dispatch_tool
    from workouts import park
    monkeypatch.setattr(config, "CARD_COACH_LAYOUT_ENABLED", False)
    u = make_user(db, onboarding_step=3, experience="none", equipment="bodyweight", preferred_channel="imessage")
    rows = [{"name": "push up", "reps": 12, "sets": 3, "rest": 60}, {"name": "air squat", "reps": 15, "sets": 3, "rest": 60}]
    out = dispatch_tool("start_workout_session", {"template_key": "push", "title": "hangboard", "exercises": rows}, u.id)
    assert out.startswith("ok: push session") and "is named" not in out and "rest" not in out, out
    ws, tok = _token(db, u)
    assert ws.title is None and {v for rests in _rests(db, u).values() for v in rests} == {None}
    st = _state(client, tok)
    assert "title" not in st["session"] and all("rest_seconds" not in e for e in st["exercises"])
    assert dispatch_tool("edit_card_exercise", {"exercise": "push up", "rest": 60}, u.id) == \
        "error: nothing to change: give weight, reps, sets, or remove: true"
    out = dispatch_tool("add_card_exercise", {"name": "lunge", "weight": 0, "reps": 10, "rest": 60}, u.id)
    assert out.startswith("ok: added") and "rest 60" not in out
    assert {v for rests in _rests(db, u).values() for v in rests} == {None}
    # and with every switch off the state is the one it was, even for a row that somehow carries a rest
    monkeypatch.setattr(config, "CARD_ROW_KINDS_ENABLED", False)
    from models import SetLog, WorkoutSession
    db.query(SetLog).filter(SetLog.session_id == ws.id).update({"rest_seconds": 60})
    db.get(WorkoutSession, ws.id).title = "hangboard"
    db.commit()
    st = _state(client, tok)
    assert "title" not in st["session"] and all(set(e) == {"slug", "label", "sets", "bodyweight"} for e in st["exercises"])
    assert park.peek(u.id) is None
