"""
Card setup (workouts/card_setup.py): the extension framing, the first card at onboarding
completion, the one-time tour — and the start tool reusing an untouched setup card.
"""

from __future__ import annotations

import re

import pytest

from tests.factories import make_user

SECRET = "s3cret-internal"
ANCHORS = {"bench": {"weight": 135, "reps": 5, "source": "stated"},
           "squat": {"weight": 185, "reps": 5, "source": "stated"}}


@pytest.fixture
def setup_on(monkeypatch):
    import config
    monkeypatch.setattr(config, "CARD_SETUP_ENABLED", True)
    monkeypatch.setattr(config, "START_WORKOUT_TOOL_ENABLED", True)
    monkeypatch.setattr(config, "LOG_WORKOUT_TOOL_ENABLED", True)
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)
    monkeypatch.setattr(config, "ONBOARDING_RUNDOWN_ENABLED", False)
    for f in ("WATER_OFFER_ENABLED", "WATER_REMINDERS_ENABLED", "REMINDERS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    # The kickoff path: card at completion. With the setup sequence ON the card comes LAST
    # (test_setup_sequence.py); here it's off so the step itself is under test.
    monkeypatch.setattr(config, "SETUP_SEQUENCE_ENABLED", False)
    monkeypatch.setattr(config, "WATER_OFFER_MIN_HOURS_ONBOARDED", 0)
    # This file pins the step as code sends it with no coach reply around it. With a first card going out alone the
    # answer to the lift question is the coach's to read (tests/tier1/test_first_card_goes_out_alone.py).
    monkeypatch.setattr(config, "FIRST_CARD_ALONE_ENABLED", False, raising=False)


@pytest.fixture
def sidecar_ok(monkeypatch):
    import sms
    calls: list = []

    def _fake(phone, body, reply_to=None):
        calls.append(body)
        return f"photon-{len(calls)}"
    monkeypatch.setattr(sms, "_send_imessage", _fake)
    return calls


@pytest.fixture
def card_ok(monkeypatch):
    import photon_cards
    sent: list = []
    updated: list = []
    monkeypatch.setattr(photon_cards, "send_card", lambda phone, url, live=True, layout=None:
                        sent.append(layout) or {"provider_message_id": f"photon-card-{len(sent)}",
                                                 "card_session": {"id": f"photon-card-{len(sent)}"}})
    monkeypatch.setattr(photon_cards, "update_card", lambda phone, cs, url, live=None, layout=None:
                        updated.append((cs, url, layout)))
    return {"sent": sent, "updated": updated}


@pytest.fixture
def sync_threads(monkeypatch):
    import threading
    monkeypatch.setattr(threading, "Thread", lambda target=None, args=(), kwargs=None, daemon=None:
                        type("T", (), {"start": lambda self: target(*args, **(kwargs or {}))})())


def _u(uid):
    from models import get_session, User
    s = get_session()
    try:
        return s.get(User, uid)
    finally:
        s.close()


def _sessions(uid):
    from models import get_session, WorkoutSession
    s = get_session()
    try:
        return [(w.id, w.status, w.card_session) for w in
                s.query(WorkoutSession).filter(WorkoutSession.user_id == uid).order_by(WorkoutSession.id).all()]
    finally:
        s.close()


def _imsg_user(db, **kw):
    base = dict(preferred_channel="imessage", onboarding_step=2, calorie_target=None, protein_target=None,
                gender="male", weight_lbs=170, height_in=70, age=21, goal="build_muscle",
                workout_days=4, workout_time="18:00", current_split="ppl",
                lift_anchors=dict(ANCHORS))
    base.update(kw)
    return make_user(db, **base)


def test_completion_sends_framing_first_card_and_tour_and_defers_water(db, setup_on, sidecar_ok, card_ok,
                                                                        sync_threads, anthropic_stub):
    import onboarding_agent as oa
    from workouts.card_setup import EXTENSION_INTRO, BREAKDOWN_SETUP
    from water_offer import OFFER_TEXT
    anthropic_stub.reply_with(lambda kw: "locked in. lets go")
    u = _imsg_user(db)
    oa._complete_onboarding(_u(u.id), "yes")

    bodies = sidecar_ok
    assert bodies[0].startswith("Ok so far this is what I have: ") and bodies[1].startswith("I'm thinking "), bodies[:2]   # the code summary, two bubbles
    assert bodies[2:4] == list(EXTENSION_INTRO)
    intro = bodies[4]
    assert intro.startswith("Here's your first card") and "Tap it now so you're set for 6pm" in intro, intro
    assert re.search(r"Starting you at \d+ on bench press — weights are off what you told me", intro), intro
    assert bodies[5:7] == list(BREAKDOWN_SETUP)
    assert OFFER_TEXT not in bodies                       # water waits for its sweep
    assert len(card_ok["sent"]) == 1 and card_ok["sent"][0]["caption"].startswith("push")
    row = _u(u.id)
    assert row.card_setup_at and row.card_explained_at and not row.card_opened_at
    assert row.water_offer_status is None
    assert _sessions(u.id) == [(_sessions(u.id)[0][0], "planned", {"id": "photon-card-1"})]


def test_no_lifts_asks_first_and_the_answer_sends_the_setup_card(db, setup_on, sidecar_ok, card_ok,
                                                                  sync_threads, anthropic_stub):
    import onboarding_agent as oa
    from workouts.card_setup import ASK_NEW, EXTENSION_INTRO, BREAKDOWN_SETUP
    from workouts.calibrate import peek_pending_card, peek_pending_setup, handle_pending_card_reply
    anthropic_stub.reply_with(lambda kw: "locked in")
    u = _imsg_user(db, experience="beginner", lift_anchors=None)
    oa._complete_onboarding(_u(u.id), "yes")
    assert sidecar_ok[0].startswith("Ok so far") and sidecar_ok[2:] == [ASK_NEW], sidecar_ok
    assert card_ok["sent"] == []
    assert peek_pending_card(u.id) == "push" and peek_pending_setup(u.id) is True

    assert handle_pending_card_reply(u.id, "bench 65 for 5") is True
    bodies = sidecar_ok[3:]
    assert bodies[:2] == list(EXTENSION_INTRO)
    assert bodies[2].startswith("Here's your first card") and re.search(r"Starting you at \d+ on bench press", bodies[2]), bodies[2]
    assert "weights are off what you told me" in bodies[2]
    assert bodies[3:5] == list(BREAKDOWN_SETUP)
    assert len(card_ok["sent"]) == 1
    assert peek_pending_card(u.id) is None


def test_no_clue_answer_sends_the_estimated_setup_card(db, setup_on, sidecar_ok, card_ok, sync_threads, anthropic_stub):
    import onboarding_agent as oa
    from workouts.calibrate import handle_pending_card_reply
    anthropic_stub.reply_with(lambda kw: "locked in")
    u = _imsg_user(db, experience="none", lift_anchors=None)
    oa._complete_onboarding(_u(u.id), "yes")
    assert handle_pending_card_reply(u.id, "no clue, never really lifted") is True
    intro = [b for b in sidecar_ok if b.startswith("Here's your first card")]
    assert intro and "my best guess from your stats" in intro[0], sidecar_ok
    assert len(card_ok["sent"]) == 1


def test_gym_time_reuses_the_untouched_setup_card_in_place(db, setup_on, sidecar_ok, card_ok, sync_threads, anthropic_stub):
    """'starting push' after the setup card: no 'already open' refusal, the old bubble is
    edited to the new session, the one-line extension reminder (card never opened), no tour again."""
    import onboarding_agent as oa
    from workouts.start import start_workout_session
    from workouts.card_setup import EXTENSION_INTRO, EXTENSION_REMINDER, BREAKDOWN_SETUP
    anthropic_stub.reply_with(lambda kw: "locked in")
    u = _imsg_user(db)
    oa._complete_onboarding(_u(u.id), "yes")
    setup_sid = _sessions(u.id)[0][0]
    del sidecar_ok[:]

    r = start_workout_session(u.id)
    assert r["surface"] == "card" and r["setup"] is False and r["session_id"] != setup_sid
    assert sidecar_ok[0] == EXTENSION_REMINDER
    assert sidecar_ok[1].startswith("Push day.") and "tap it now" not in sidecar_ok[1]
    assert not any(b in BREAKDOWN_SETUP or b in EXTENSION_INTRO for b in sidecar_ok)
    assert len(card_ok["sent"]) == 1                      # no second bubble
    assert len(card_ok["updated"]) == 1 and card_ok["updated"][0][0] == {"id": "photon-card-1"}
    rows = _sessions(u.id)
    assert rows[0] == (setup_sid, "abandoned", {"id": "photon-card-1"})
    assert rows[1][1] == "active" and rows[1][2] == {"id": "photon-card-1"}


def test_a_touched_session_is_still_refused(db, setup_on, sidecar_ok, card_ok, sync_threads):
    from workouts.start import start_workout_session
    from card_page import apply_set_update
    from models import get_session, WorkoutSession, SetLog
    u = _imsg_user(db, onboarding_step=3)
    r = start_workout_session(u.id)
    s = get_session()
    try:
        ws = s.get(WorkoutSession, r["session_id"])
        row = s.query(SetLog).filter(SetLog.session_id == ws.id).first()
        apply_set_update(s, ws, row, done=True, source="card")
    finally:
        s.close()
    with pytest.raises(ValueError, match="already open"):
        start_workout_session(u.id)


def test_opening_the_card_stamps_the_user_and_silences_the_extension_line(db, setup_on, sidecar_ok, card_ok,
                                                                          sync_threads, client):
    from workouts.start import start_workout_session
    from workouts.card_setup import EXTENSION_INTRO, EXTENSION_REMINDER
    from card_page import card_token
    u = _imsg_user(db, onboarding_step=3)
    r = start_workout_session(u.id, setup=True)
    assert sidecar_ok[:2] == list(EXTENSION_INTRO)
    tok = card_token(u.id, r["session_id"])
    assert client.get("/card/api/session", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    assert _u(u.id).card_opened_at is not None
    del sidecar_ok[:]
    start_workout_session(u.id)           # gym time: reuse, and no extension talk at all
    assert not any(b == EXTENSION_REMINDER or b in EXTENSION_INTRO for b in sidecar_ok), sidecar_ok
    assert sidecar_ok[0].startswith("Push day.")


def test_sms_user_gets_no_setup_and_water_waits_for_the_sweep(db, setup_on, sms_capture, card_ok, anthropic_stub):
    import onboarding_agent as oa
    from water_offer import OFFER_TEXT
    from workouts.card_setup import EXTENSION_INTRO
    anthropic_stub.reply_with(lambda kw: "locked in")
    u = _imsg_user(db, preferred_channel="sms")
    oa._complete_onboarding(_u(u.id), "yes")
    bodies = [b for _p, b in sms_capture]
    assert len(bodies) == 2 and bodies[0].startswith("Ok so far"), bodies
    assert OFFER_TEXT not in bodies and card_ok["sent"] == []
    assert _u(u.id).card_setup_at is None


def test_flag_off_keeps_the_kickoff_water_offer(db, setup_on, sidecar_ok, card_ok, anthropic_stub, monkeypatch):
    import config
    import onboarding_agent as oa
    from water_offer import OFFER_TEXT
    monkeypatch.setattr(config, "CARD_SETUP_ENABLED", False)
    anthropic_stub.reply_with(lambda kw: "locked in")
    u = _imsg_user(db)
    oa._complete_onboarding(_u(u.id), "yes")
    assert sidecar_ok[0].startswith("Ok so far") and sidecar_ok[2:] == [OFFER_TEXT], sidecar_ok
    assert card_ok["sent"] == []


def test_refused_card_in_setup_sends_one_line_not_exercise_texts(db, setup_on, sidecar_ok, sync_threads, monkeypatch):
    import photon_cards
    from workouts.start import start_workout_session
    from workouts.card_setup import REFUSED_LINE, BREAKDOWN_SETUP

    def _refuse(*a, **k):
        raise photon_cards.CardError("sidecar /send-card 502: nope")
    monkeypatch.setattr(photon_cards, "send_card", _refuse)
    u = _imsg_user(db, onboarding_step=3)
    r = start_workout_session(u.id, setup=True)
    assert r["surface"] == "refused"
    assert sidecar_ok[-1] == REFUSED_LINE
    assert not any(" × " in b for b in sidecar_ok), sidecar_ok     # no per-exercise texts
    assert not any(b in BREAKDOWN_SETUP for b in sidecar_ok)
    assert _sessions(u.id)[0][1] == "abandoned"


def test_the_sweep_offers_water_once_the_conversation_is_quiet(db, setup_on, sidecar_ok, card_ok, sync_threads,
                                                                anthropic_stub, monkeypatch):
    """With the setup step on, the water offer's sweep is the path: blocked while the
    onboarding conversation is fresh, sent once it's ~30 min quiet."""
    import config
    import onboarding_agent as oa
    from water_offer import sweep, OFFER_TEXT
    from datetime import datetime, timezone, timedelta
    from models import get_session, Message
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "HEARTBEAT_STANDING_QUIET_ENABLED", False)
    anthropic_stub.reply_with(lambda kw: "locked in")
    u = _imsg_user(db, wake_time="00:00", sleep_time="23:59")
    oa._complete_onboarding(_u(u.id), "yes")
    s = get_session()
    try:
        s.add(Message(user_id=u.id, direction="in", body="yes", channel="imessage",
                      created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)))
        s.commit()
    finally:
        s.close()
    assert sweep() == 0 and OFFER_TEXT not in sidecar_ok
    s = get_session()
    try:
        for m in s.query(Message).filter(Message.user_id == u.id).all():
            m.created_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=45)
        s.commit()
    finally:
        s.close()
    assert sweep() == 1 and sidecar_ok[-1] == OFFER_TEXT


def test_columns_capability_and_voice_rule(db):
    from models import User
    for c in ("card_setup_at", "card_opened_at", "card_explained_at"):
        assert hasattr(User, c), c
    import migrate
    src = open(migrate.__file__).read()
    for c in ("card_setup_at", "card_opened_at", "card_explained_at"):
        assert f"ADD COLUMN IF NOT EXISTS {c}" in src, c
    voice = " ".join(open("prompts/voice.md").read().lower().split())
    assert "gamepigeon" in voice and "never call it an app" in voice


def test_a_timed_out_untouched_card_is_reused_too(db, setup_on, sidecar_ok, card_ok, sync_threads):
    """The 6h sweep abandoned the setup card before they ever lifted: the next start still
    edits that bubble instead of stacking a second one."""
    from workouts.start import start_workout_session
    from workouts.session_ops import abandon_stale
    from datetime import datetime, timezone, timedelta
    u = _imsg_user(db, onboarding_step=3)
    r = start_workout_session(u.id, setup=True)
    assert abandon_stale(now=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=7)) == 1
    assert _sessions(u.id)[0][1] == "abandoned"
    r2 = start_workout_session(u.id)
    assert r2["surface"] == "card" and r2["session_id"] != r["session_id"]
    assert len(card_ok["sent"]) == 1 and len(card_ok["updated"]) == 1
    assert _sessions(u.id)[-1][2] == {"id": "photon-card-1"}


def test_link_preferring_user_gets_the_tour_but_no_extension_talk_and_no_opened_stamp(db, setup_on, sidecar_ok,
                                                                                        card_ok, sync_threads, client,
                                                                                        monkeypatch):
    """PR #113's browser-link users: same card in Safari, so the tour still applies, but the
    extension framing is moot and an open in the browser must not count as 'extension installed'."""
    import config
    monkeypatch.setattr(config, "CARD_LINK_FALLBACK_ENABLED", True)
    from workouts.start import start_workout_session
    from workouts.card_setup import EXTENSION_INTRO, EXTENSION_REMINDER, BREAKDOWN_SETUP, context_line
    from card_page import card_token
    u = _imsg_user(db, onboarding_step=3, prefers_card_link=True)
    r = start_workout_session(u.id, setup=True)
    assert r["surface"] == "card" and card_ok["sent"] == []                    # went as a link, not a bubble
    assert not any(b in EXTENSION_INTRO or b == EXTENSION_REMINDER for b in sidecar_ok), sidecar_ok
    assert any("card.html" in b or "/card/" in b for b in sidecar_ok), sidecar_ok
    assert sidecar_ok[-2:] == list(BREAKDOWN_SETUP)
    tok = card_token(u.id, r["session_id"])
    assert client.get("/card/api/session", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    assert _u(u.id).card_opened_at is None
    assert "browser link" in (context_line(_u(u.id)) or "")


def test_context_line_states(db, setup_on):
    from workouts.card_setup import context_line
    from datetime import datetime
    u = _imsg_user(db, onboarding_step=3)
    assert context_line(_u(u.id)) is None                                       # no card ever sent
    for col, needle in (("card_setup_at", "NEVER opened"), ("card_opened_at", "extension is installed")):
        from models import get_session, User
        s = get_session()
        try:
            setattr(s.get(User, u.id), col, datetime(2026, 9, 24)); s.commit()
        finally:
            s.close()
        assert needle in context_line(_u(u.id)), col
    assert "set_card_delivery" in context_line(type("U", (), {"prefers_card_link": True})())


def test_the_link_is_never_offered_up_front():
    """Founder 2026-09-24: the browser link is for pushback only — not in the framing, the
    reminder, or the tour."""
    from workouts.card_setup import EXTENSION_INTRO, EXTENSION_REMINDER, BREAKDOWN_SETUP, TOUR
    for line in (*EXTENSION_INTRO, EXTENSION_REMINDER, *BREAKDOWN_SETUP, *TOUR):
        assert "link" not in line.lower() and "browser" not in line.lower(), line


# ─── the setup flag survives the model's set_lift_anchors; generic days are labelled ───

def test_set_lift_anchors_keeps_the_setup_card_in_setup_mode(db, setup_on, sidecar_ok, card_ok, sync_threads, anthropic_stub):
    """Live 2026-10-05 (user 48): the ask's answer went through the model's
    set_lift_anchors tool, which dropped setup= → an ACTIVE live session ('start the
    card, tap each set') to someone at home. Now: the same 'tap it now' setup card."""
    import onboarding_agent as oa
    from agent_tools import handle_set_lift_anchors
    from workouts.card_setup import ASK_TRAINED, EXTENSION_INTRO, BREAKDOWN_SETUP
    from workouts.calibrate import peek_pending_card, peek_pending_setup
    anthropic_stub.reply_with(lambda kw: "locked in")
    u = _imsg_user(db, experience="intermediate", lift_anchors=None)
    oa._complete_onboarding(_u(u.id), "yes")
    assert sidecar_ok[2] == ASK_TRAINED and peek_pending_card(u.id) == "push" and peek_pending_setup(u.id) is True

    out = handle_set_lift_anchors(u.id, {"lifts": [{"exercise": "bench", "weight": 135, "reps": 10}]})
    bodies = sidecar_ok[3:]
    assert bodies[:2] == list(EXTENSION_INTRO)
    assert bodies[2].startswith("Here's your first card") and "Tap it now" in bodies[2], bodies[2]
    assert bodies[3:5] == list(BREAKDOWN_SETUP)
    assert _sessions(u.id)[-1][1] == "planned"                      # setup card: planned, not active
    assert peek_pending_card(u.id) is None
    # no saved push routine → the tool result makes the coach flag the defaults (not [silent])
    assert "STARTING DEFAULT exercises" in out and "Reply with exactly [silent]" not in out


def test_code_sent_setup_cards_label_a_generic_day_after_the_tour(db, setup_on, sidecar_ok, card_ok, sync_threads, anthropic_stub):
    import onboarding_agent as oa
    from workouts.card_setup import BREAKDOWN_SETUP
    from workouts.start import defaults_note
    from workouts.calibrate import handle_pending_card_reply
    anthropic_stub.reply_with(lambda kw: "locked in")
    # kickoff with anchors already on file → card straight away, then the note
    u = _imsg_user(db)
    oa._complete_onboarding(_u(u.id), "yes")
    assert sidecar_ok[5:7] == list(BREAKDOWN_SETUP) and sidecar_ok[7] == defaults_note("push"), sidecar_ok
    # the ask → code-answered → card → tour → the note
    sidecar_ok.clear()
    v = _imsg_user(db, experience="beginner", lift_anchors=None, phone="+15550003333")
    oa._complete_onboarding(_u(v.id), "yes")
    assert handle_pending_card_reply(v.id, "bench 65 for 5") is True
    assert sidecar_ok[-1] == defaults_note("push") and sidecar_ok[-3:-1] == list(BREAKDOWN_SETUP)


def test_a_saved_routine_gets_no_note_at_setup(db, setup_on, sidecar_ok, card_ok, sync_threads, anthropic_stub):
    import onboarding_agent as oa
    from workouts.start import defaults_note
    anthropic_stub.reply_with(lambda kw: "locked in")
    rows = [{"slug": "bench_press", "label": "bench press", "sets": 4, "reps": 5, "default_weight": 135, "plate_step": 5}]
    u = _imsg_user(db, custom_templates={"push": rows})
    oa._complete_onboarding(_u(u.id), "yes")
    assert defaults_note("push") not in sidecar_ok


@pytest.fixture(autouse=True)
def _legacy_completion_shape(monkeypatch):
    """These tests pin the 2026-10-09 shape (two-bubble summary + tiered rundown), still
    supported behind the flags; the 2026-10-10 one-bubble shape is tests/tier1/test_short_completion.py."""
    import config as _cfg
    monkeypatch.setattr(_cfg, "ONBOARDING_SUMMARY_ONE_BUBBLE", False)
    monkeypatch.setattr(_cfg, "ONBOARDING_RUNDOWN_STYLE", "tiered")
    monkeypatch.setattr(_cfg, "SETUP_STEPS_DIRECTIVE_ENABLED", False)
