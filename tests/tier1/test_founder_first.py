"""The ten builds merged on 2026-12-23 are on for the founder's account and off for everyone else (trial.py).

Founder, 2026-12-23: "test them and then merge them and turn on switches only for me". Each build has a switch that
is off by default; the trial list (config.PERSON_FIRST_TRIAL_USER_IDS) gets every one of them. For each build this
checks the two sides with the switches as production has them: someone not on the list is sent and treated as before
the merge, and someone on it gets the build.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import config
import trial
from tests.factories import make_user
from tests.tier1.test_reactions_and_replies import imessage_on, sidecar  # noqa: F401


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def pair(db, monkeypatch):
    """(on the list, not on it), with every switch as production has it: off."""
    for name in trial.SWITCHES:
        monkeypatch.setattr(config, name, False)
    me = make_user(db, name="ed", onboarding_step=3, experience="none", preferred_channel="imessage")
    other = make_user(db, name="sam", onboarding_step=3, experience="none", preferred_channel="imessage")
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    return me, other


def test_each_switch_is_off_by_default_until_it_goes_on_for_everyone_and_the_list_is_the_founders_account():
    env = {k: v for k, v in os.environ.items() if k not in trial.SWITCHES and k != "PERSON_FIRST_TRIAL_USER_IDS"}
    code = ("import json, config, trial; print(json.dumps([sorted(config.PERSON_FIRST_TRIAL_USER_IDS), "
            "{s: getattr(config, s) for s in trial.SWITCHES}]))")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60,
                         cwd=os.path.dirname(os.path.abspath(config.__file__)))
    assert out.returncode == 0, out.stderr[-400:]
    ids, switches = json.loads(out.stdout.strip().splitlines()[-1])
    assert ids == [51]
    assert set(switches) == set(trial.SWITCHES)
    assert {s for s, v in switches.items() if v} == set(trial.ON_FOR_EVERYONE), switches


def test_on_is_the_switch_or_the_list(pair, monkeypatch):
    me, other = pair
    for name in trial.SWITCHES:
        assert trial.on(name, me) and trial.on(name, me.id), name
        assert not trial.on(name, other) and not trial.on(name, other.id) and not trial.on(name), name
    monkeypatch.setattr(config, "GUESS_AS_OPTIONS_ENABLED", True)
    assert trial.on("GUESS_AS_OPTIONS_ENABLED", other) and trial.on("GUESS_AS_OPTIONS_ENABLED")
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset())
    assert not trial.on("WHAT_THEY_TRAIN_ENABLED", me)


def test_guesses_as_options_are_in_the_guide_of_the_list_only(pair):
    import imessage_guide
    me, other = pair
    tools = [{"name": "send_poll"}, {"name": "react_to_message"}]
    assert imessage_guide.GUESS in imessage_guide.for_turn(me, tools)
    theirs = imessage_guide.for_turn(other, tools)
    assert theirs and imessage_guide.GUESS not in theirs
    assert imessage_guide.GUESS not in imessage_guide.build("Sam", ["send_poll"])


def test_what_they_train_is_a_tool_a_fact_and_a_profile_line_for_the_list_only(pair, db):
    import what_they_train
    me, other = pair
    assert [t["name"] for t in what_they_train.tools(me)] == ["set_what_they_train"]
    assert what_they_train.tools(other) == [] and what_they_train.tools() == []
    said = dict(their_words="i climb 4 days a week", what="climbing, 4 days a week", lifting_program=False)
    assert what_they_train.handle_set_what_they_train(me.id, said).startswith("ok:")
    assert what_they_train.handle_set_what_they_train(other.id, said) == "error: not available"
    for u in (me, other):                      # the same fact on file for both: only the list's is read
        db.refresh(u)
        u.features_introduced = {**(u.features_introduced or {}), what_they_train.KEY: {
            "what": "climbing, 4 days a week", "lifting_program": False, "words": "i climb", "at": _now().isoformat()}}
    db.commit()
    assert what_they_train.lifting(me) is False and "WHAT THEY TRAIN" in (what_they_train.context_block(me) or "")
    assert what_they_train.lifting(other) is True and what_they_train.context_block(other) is None
    assert 'Sign-up form, "how long have you been training?": just starting' in me.profile_summary
    assert "Experience: none" in other.profile_summary and "Sign-up form" not in other.profile_summary


def _summary_prompt(db, anthropic_stub, user):
    import app
    from models import Message
    t0 = _now() - timedelta(hours=3)
    for i in range(20):
        db.add(Message(user_id=user.id, direction="in" if i % 2 == 0 else "out", body=f"text {i}",
                       message_type="freeform", created_at=t0 + timedelta(minutes=i)))
    db.commit()
    anthropic_stub.reply_with(lambda kw: "## Adjustments Made\n- ok")
    app.maybe_update_coaching_summary(user.id)
    return anthropic_stub.calls[-1]["messages"][0]["content"]


def test_the_summary_writer_gets_the_food_numbers_rule_for_the_list_only(pair, db, anthropic_stub):
    import app
    me, other = pair
    mine, theirs = _summary_prompt(db, anthropic_stub, me), _summary_prompt(db, anthropic_stub, other)
    assert app.EATEN_BEFORE_NOT_ON_HAND in mine and "EATEN BEFORE" not in theirs
    # Without the rule the prompt is the one from before the merge: the paragraph before runs straight into the summary.
    assert "If the existing summary has such a line, drop it.\n\nExisting summary:" in theirs
    assert "reword it.\n\nExisting summary:" in mine


class _Gate:
    def __init__(self):
        self.asked, self.newer = 0, threading.Event()

    def __call__(self):
        self.asked += 1
        return False


def test_a_newer_text_stops_the_first_call_for_the_list_only(pair):
    import turn_gate
    me, other = pair
    seen = []
    gate = _Gate()
    turn_gate.begin(gate)
    try:
        gate.newer.set()
        assert turn_gate.call_watching(lambda: seen.append(threading.current_thread()) or "kept", user=other.id) == "kept"
        assert gate.asked == 0 and seen == [threading.current_thread()], "made on the turn's own thread, as before"
        release = threading.Event()
        with pytest.raises(turn_gate.TurnSuperseded):
            turn_gate.call_watching(lambda: release.wait(3) and "late", user=me.id)
        release.set()
        assert gate.asked == 1
    finally:
        turn_gate.end()


def test_the_lift_answer_is_read_by_a_model_for_the_list_only(pair, monkeypatch):
    from workouts import lift_answer
    me, other = pair
    asked = []
    monkeypatch.setattr(lift_answer, "_ask_model", lambda uid, prompt: asked.append(uid) or {
        "lifts": [{"exercise": "squat", "weight": 135, "reps": None, "is_max": True}], "no_number": False})
    assert lift_answer.enabled(me.id) and not lift_answer.enabled(other.id) and not lift_answer.enabled()
    assert lift_answer.read(other, "heaviest squat?", "i think heaviest squat was 135") is None and asked == []
    got = lift_answer.read(me, "heaviest squat?", "i think heaviest squat was 135")
    assert got["items"] == [{"exercise": "squat", "weight": 135, "reps": 1}] and asked == [me.id]


def test_the_calendar_file_changes_are_for_the_list_only(pair, db, imessage_on, sidecar, monkeypatch):
    import handoffs
    from agent_tools import dispatch_tool, flush_after_reply, peek_turn_state
    me, other = pair
    for name, value in (("HANDOFFS_ENABLED", True), ("HANDOFFS_BASE_URL", "https://app.test"),
                        ("CALENDAR_FILE_ENABLED", True), ("GCAL_ENABLED", True)):
        monkeypatch.setattr(config, name, value, raising=False)
    assert handoffs._easier(me.id) and not handoffs._easier(other.id)
    args = {"title": "Chem 1A final", "start_local": "2027-05-10T08:00"}
    mine, theirs = dispatch_tool("calendar_link", args, me.id), dispatch_tool("calendar_link", args, other.id)
    # What the coach is told: the wording from before the merge for everyone else, and no offer to connect.
    assert "They tap it and choose Add." in theirs and theirs.endswith("short line saying what it is; no link")
    assert "tap the file, then Add" in mine and "send_connect_link with gcal" in mine
    db.expire_all()
    assert (me.features_introduced or {}).get(handoffs.CONNECT_OFFER_KEY)
    assert not (other.features_introduced or {}).get(handoffs.CONNECT_OFFER_KEY)
    # The file's name: words for the list, the dashed form from before for everyone else.
    for u in (me, other):
        assert flush_after_reply(u.id, peek_turn_state(u.id)) == 1
    assert [sent["name"] for route, sent in sidecar if route == "send-attachment"] == ["Chem 1A final.ics", "Chem-1A-final.ics"]


class _Client:
    def __init__(self, text):
        self.text, self.sent, self.messages = text, [], self

    def create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)], usage=None)


def test_the_lesson_writer_is_the_old_one_for_everyone_else(pair, db, monkeypatch):
    import lessons
    me, other = pair
    answer = json.dumps({"miss": "said the ribeye was uneaten", "correction": "i ate the steak already",
                         "lesson": "Check the food log before suggesting a food for later; they may have eaten it.",
                         "already_held": False, "generalizable": True, "confidence": "high"})
    old, new = _Client(answer), _Client(answer)
    for client, user in ((old, other), (new, me)):
        assert lessons.extract_lesson("I ate the steak already wym?", "Then the ribeye can be dinner.", "My bad.",
                                      user_id=user.id, client=client, held=["Verify the meat in a photo."])
    assert old.sent[0]["model"] == lessons.LESSONS_MODEL_BEFORE and old.sent[0]["max_tokens"] == 300
    assert "output_config" not in old.sent[0]
    assert old.sent[0]["messages"][0]["content"].startswith("You are reviewing one exchange")
    assert "already holds" not in old.sent[0]["messages"][0]["content"]
    assert new.sent[0]["model"] == config.LESSONS_MODEL == "claude-haiku-5-5" and new.sent[0]["max_tokens"] >= 2048
    assert "- Verify the meat in a photo." in new.sent[0]["messages"][0]["content"]
    # A lesson the list had no room for this turn stops the list's writer, and is not seen by the old one.
    for u in (me, other):
        db.refresh(u)
        u.user_profile_memory = {"__history__": [{"category": "coaching_lessons", "text": "x", "id": "h1",
                                                  "ts": datetime.now(timezone.utc).isoformat()}]}
    db.commit()
    assert lessons._lesson_written_recently(me.id) and not lessons._lesson_written_recently(other.id)


def test_the_nightly_lesson_merge_runs_for_the_list_only(pair, monkeypatch):
    import consolidation
    me, other = pair
    seen = []
    monkeypatch.setattr(config, "CONSOLIDATION_ENABLED", True)
    monkeypatch.setattr(config, "LESSONS_ENABLED", True)
    monkeypatch.setattr(consolidation, "consolidate_user", lambda uid: None)
    monkeypatch.setattr(consolidation, "merge_same_lessons", lambda uid: seen.append(uid))
    consolidation.consolidate_all()
    assert seen == [me.id]


def test_the_check_in_and_the_voice_follow_the_list(pair, monkeypatch):
    import agent_loop
    import checkin_person
    import prompt_tool_rules
    me, other = pair
    monkeypatch.setattr(agent_loop, "_voice_cache", None)
    monkeypatch.setattr(agent_loop, "_voice_cache_cut", None)
    assert checkin_person.enabled(me) and not checkin_person.enabled(other)
    assert prompt_tool_rules.enabled(me.id) and not prompt_tool_rules.enabled(other.id)
    assert agent_loop._voice_prompt(other.id) == agent_loop._voice_prompt() != agent_loop._voice_prompt(me.id)
    agent_loop._voice_cache = None
    agent_loop._voice_cache_cut = None


# ── 2026-12-24: two more, merged the same way ────────────────────────────────

def test_the_computer_leads_with_coaching_jobs_for_the_list_only(pair, db):
    import computer
    from models import AgentTask
    me, other = pair
    mine, theirs = computer.tool_for(me), computer.tool_for(other)
    assert theirs is computer.USE_COMPUTER_TOOL and "nutrition calculator" not in theirs["description"]
    assert "nutrition calculator" in mine["description"] and "day pass" in mine["description"]
    assert mine["name"] == theirs["name"]
    # the list's tool also takes a size (ASK_BREAKDOWN_ENABLED, below); everyone else's schema is the one it always was
    assert {k: v for k, v in mine["input_schema"]["properties"].items() if k != "size"} == theirs["input_schema"]["properties"]
    rows = []
    for u in (me, other):
        row = AgentTask(user_id=u.id, kind="computer", goal="chipotle bowl numbers", status="pending", run_at=_now(),
                        computer={"brief": "open the chipotle nutrition calculator", "phase": "collected", "report": "RESULT: 780 cal"})
        db.add(row)
        rows.append(row)
    db.commit()
    assert "cannot change a log" in computer.compose_prompt(rows[0], me)
    assert "cannot change a log" not in computer.compose_prompt(rows[1], other)


def test_copyable_things_alone_in_their_own_text_is_for_the_list_only(pair, db):
    import computer
    import data_layout
    from agent_loop import build_loop_context
    from models import AgentTask
    me, other = pair
    assert build_loop_context(me, db).rstrip().endswith(data_layout.COPYABLE)
    assert data_layout.COPYABLE not in build_loop_context(other, db)
    file = {"name": "rooms.png", "url": "https://cued.test/f/tok"}
    texts = {}
    for u in (me, other):
        row = AgentTask(user_id=u.id, kind="computer", goal="rooms", status="pending", run_at=_now(),
                        computer={"brief": "rooms", "phase": "collected", "files": [file]})
        db.add(row)
        db.commit()
        texts[u.id] = computer.with_missing_file_links(row, "4 rooms are open.", u)
        assert ("alone in its own text" in computer.compose_prompt(row, u)) is (u is me)
    assert texts[me.id] == "4 rooms are open.\n---\nrooms.png: https://cued.test/f/tok"
    assert texts[other.id] == "4 rooms are open.\nrooms.png: https://cued.test/f/tok"      # as before the merge


def test_on_the_one_shared_tool_list_only_the_lists_computer_tool_is_swapped(pair, monkeypatch):
    """The list everyone is sent (shared_tools.py) keeps the description everyone has. For the trial list the
    coaching one replaces it in a block after their text; someone not on the list gets no block for it."""
    import computer
    import shared_tools
    from agent_loop import reply_tools
    me, other = pair
    for name, value in (("TASKS_ENABLED", True), ("COMPUTER_ENABLED", True), ("COMPUTER_AGENT_ID", "agent_x"),
                        ("COMPUTER_ENVIRONMENT_ID", "env_x"), ("COMPUTER_USER_IDS", frozenset())):
        monkeypatch.setattr(config, name, value)
    shared = reply_tools(None)
    assert computer.USE_COMPUTER_TOOL in shared

    def swapped(user):
        return [b["tool"]["definition"] for b in shared_tools.blocks(shared, reply_tools(user))
                if b["type"] == "tool_addition" and b["tool"]["definition"].get("name") == "use_computer"]
    assert swapped(other) == []
    assert swapped(me) == [computer.tool_for(me)] and "nutrition calculator" in swapped(me)[0]["description"]


def test_an_ask_is_broken_down_before_a_look_up_and_jobs_are_sized_for_the_list_only(pair, db, monkeypatch):
    """Founder, 2026-12-26: "we first break down each task. like going back to first principles", built "for my
    account only". Everyone else's reply and tool are what they were."""
    import agent_loop
    import ask_breakdown
    import computer
    me, other = pair
    assert ask_breakdown.context_block(me) == ask_breakdown.BLOCK and ask_breakdown.context_block(other) is None
    mine, theirs = computer.tool_for(me), computer.tool_for(other)
    assert mine["input_schema"]["required"] == ["job", "size"] and "broken the ask down" in mine["description"]
    assert theirs is computer.USE_COMPUTER_TOOL and theirs["input_schema"]["required"] == ["job"]
    assert ask_breakdown.size_of(me.id, {"size": "quick"}) == "quick" and ask_breakdown.size_of(other.id, {"size": "quick"}) is None
    # the block rides reply turns only: it is added where the reply builds its context, not in the context every path shares
    assert "BEFORE YOU LOOK ANYTHING UP" not in agent_loop.build_loop_context(me, db)
    src = open(agent_loop.__file__).read()
    assert src.count("_ask_breakdown.context_block(user)") == 1
    assert "ask_breakdown" not in open(__import__("heartbeat").__file__).read()
    # the food ladder is left as it was, and the block says so
    assert "a named brand or restaurant still gets its look-up" in ask_breakdown.BLOCK


# ── 2026-12-27: the story card, merged the same way ──────────────────────────

def test_the_story_card_after_a_workout_and_its_tool_are_for_the_list_only(pair, db, imessage_on, sidecar):
    """Founder, 2026-12-27: a picture of a finished workout for an Instagram story, on his own number before anyone
    else gets it. Everyone else finishes a workout and is sent what they were sent before, and has no such tool."""
    import agent_loop
    from models import Message, SetLog, User, WorkoutSession
    from workouts import share_send
    me, other = pair
    done = {}
    for u in (me, other):
        t = _now() - timedelta(minutes=5)
        ws = WorkoutSession(user_id=u.id, status="done", template_key="push", date=t, started_at=t - timedelta(minutes=40),
                            finished_at=t)
        db.add(ws)
        db.commit()
        db.add(SetLog(session_id=ws.id, exercise="bench_press", exercise_label="Bench press", set_index=0, planned_weight=185,
                      planned_reps=5, actual_weight=185, actual_reps=5, done=True, done_at=t - timedelta(minutes=30)))
        db.commit()
        done[u.id] = ws.id
    assert share_send.after_session(done[other.id]) is None and sidecar == []
    assert share_send.after_session(done[me.id]) == "lineup"
    together = [j for route, j in sidecar if route == "send-attachments"]
    from workouts import share_card
    assert len(together) == 1 and len(together[0]["items"]) == len(share_card.STYLES), "every style, as one message"
    assert all(j["phone"] == me.phone for _, j in sidecar)
    db.expire_all()
    assert db.query(Message).filter(Message.user_id == other.id).count() == 0 and db.get(User, other.id).share_card is None
    # the tool is his alone, and it is never on the list everyone is sent
    names = lambda u: [t.get("name") for t in agent_loop.reply_tools(u)]
    assert "send_share_card" in names(me) and "send_share_card" not in names(other) and "send_share_card" not in names(None)
    assert share_send.handle_send_share_card(other.id, {"show": "one"}) == "error: not available"
    # a heart on a card row sets a style only where it is on
    assert share_send.pick_from_tapback(other.id, "[share card: pass]", "share_card", "❤️") is None
    assert share_send.pick_from_tapback(me.id, "[share card: pass]", "share_card", "❤️") == "pass"
