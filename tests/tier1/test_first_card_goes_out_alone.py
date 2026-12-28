"""
A first workout card at workout time goes out by itself (config.FIRST_CARD_ALONE_ENABLED).

Production 2026-12-27 06:40 PT (user 133, standing in the gym, his first card): the two add-on lines, a two-bubble
note with a squat video, the card, the layout line, then the coach's own two bubbles saying the same starting
numbers. Eight texts and a card in 20 seconds. Founder: "this is a lot, we need to rework how that first workout
card is given out. im thinking we just strip everything and just hand over the card by itself."

Pins: (1) nothing is texted around a first card, and the result says so; (2) the once-ever lines do not arrive late
with the second card, which keeps its one-line reminder and its note; (3) the coach is told the facts the person was
not given (first card, where the weights came from, the add-on) and is not told to stay silent; (4) a card edited in
place, the at-home setup card and a blank card are as they were; (5) the switch off is the old behaviour.
"""

from __future__ import annotations

import pytest

from tests.factories import make_user

SECRET = "s3cret-internal"
ANCHORS = {"bench": {"weight": 135, "reps": 5, "source": "stated"},
           "squat": {"weight": 185, "reps": 5, "source": "stated"}}


@pytest.fixture
def cards_on(monkeypatch):
    import config
    for f in ("CARD_SETUP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED", "IMESSAGE_CHANNEL_ENABLED",
              "FIRST_CARD_ALONE_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)
    monkeypatch.setattr(config, "PRE_SESSION_PLAN_ENABLED", False)      # the generic line stands in for the model's note


@pytest.fixture
def texts(monkeypatch):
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
    monkeypatch.setattr(photon_cards, "send_card", lambda phone, url, live=True, layout=None:
                        sent.append(layout) or {"provider_message_id": f"photon-card-{len(sent)}",
                                                 "card_session": {"id": f"photon-card-{len(sent)}"}})
    monkeypatch.setattr(photon_cards, "update_card", lambda phone, cs, url, live=None, layout=None: None)
    return sent


def _person(db, **kw):
    base = dict(preferred_channel="imessage", onboarding_step=3, gender="male", weight_lbs=170, height_in=70, age=21,
                goal="build_muscle", workout_days=4, workout_time="18:00", current_split="ppl",
                lift_anchors=dict(ANCHORS))
    base.update(kw)
    return make_user(db, **base)


def _row(uid):
    from models import get_session, User
    s = get_session()
    try:
        return s.get(User, uid)
    finally:
        s.close()


def _finish_a_set(session_id):
    """They did a set on the card: it is no longer anyone's first."""
    from models import get_session, SetLog, WorkoutSession
    s = get_session()
    try:
        row = s.query(SetLog).filter(SetLog.session_id == session_id).order_by(SetLog.id).first()
        row.done, row.actual_weight, row.actual_reps = True, row.planned_weight, row.planned_reps
        ws = s.get(WorkoutSession, session_id)
        ws.status = "done"
        s.commit()
    finally:
        s.close()


# ── 1. the card, and nothing else ────────────────────────────────────────────────────────────────────────────────

def test_a_first_card_arrives_with_no_text_before_or_after_it(db, cards_on, texts, card_ok):
    from workouts.start import start_workout_session
    u = _person(db)
    r = start_workout_session(u.id, "push")
    assert r["surface"] == "card" and r["first"] is True
    assert texts == []                                  # no add-on lines, no note, no layout line
    assert len(card_ok) == 1
    assert r["alone"] is True and r["needs_add_on"] is True and r["plan_text"] is False


def test_the_once_ever_lines_do_not_turn_up_with_the_second_card(db, cards_on, texts, card_ok):
    from workouts.card_setup import BREAKDOWN, EXTENSION_INTRO, EXTENSION_REMINDER
    from workouts.start import start_workout_session
    u = _person(db)
    first = start_workout_session(u.id, "push")
    row = _row(u.id)
    assert row.card_setup_at is not None and row.card_explained_at is not None
    _finish_a_set(first["session_id"])

    r = start_workout_session(u.id, "pull")
    assert r["alone"] is False and r["first"] is False
    assert texts[0] == EXTENSION_REMINDER              # still never opened a card: the one line, as before
    assert len(texts) == 2                              # the reminder and that card's own note
    assert not any(t in EXTENSION_INTRO or t in BREAKDOWN for t in texts)


def test_someone_who_has_opened_a_card_elsewhere_is_not_told_about_the_add_on(db, cards_on, texts, card_ok):
    from datetime import datetime
    from workouts.start import start_workout_session
    u = _person(db, card_opened_at=datetime(2026, 12, 1, 12, 0))
    r = start_workout_session(u.id, "push")
    assert r["alone"] is True and r["needs_add_on"] is False and texts == []


# ── 2. what the coach is told ────────────────────────────────────────────────────────────────────────────────────

def _result(**over):
    base = {"session_id": 77, "template_key": "lower", "surface": "card", "sets": 16, "first": True,
            "estimated": False, "setup": False, "used_default": False, "defaults_noted_today": False,
            "one_off": False, "blank": False, "has_routine": True, "novice": False, "plan_text": False,
            "alone": True, "needs_add_on": True, "card": ["squat 125×5", "leg press 225×10"]}
    base.update(over)
    return base


def _patch_start(monkeypatch, result):
    import workouts.start as start_mod
    monkeypatch.setattr(start_mod, "start_workout_session", lambda *a, **k: result)


def test_the_coach_is_given_the_facts_and_is_not_told_to_stay_silent(db, monkeypatch):
    from agent_tools import handle_start_workout_session
    u = make_user(db)
    _patch_start(monkeypatch, _result())
    r = handle_start_workout_session(u.id, {"template_key": "lower"})
    assert r.startswith("ok:")
    assert "first card" in r and "went out by itself" in r and "your reply is the only words" in r
    assert "set from what they told you they lift" in r
    assert "iMessage add-on" in r and "one tap on the card adds it" in r
    assert "The card shows: squat 125×5, leg press 225×10" in r
    assert "[silent]" not in r


def test_guessed_weights_are_called_a_guess_and_an_opened_card_drops_the_add_on_line(db, monkeypatch):
    from agent_tools import handle_start_workout_session
    u = make_user(db)
    _patch_start(monkeypatch, _result(estimated=True, needs_add_on=False))
    r = handle_start_workout_session(u.id, {"template_key": "lower"})
    assert "a starting guess from their stats" in r
    assert "add-on" not in r and "[silent]" not in r


def test_default_exercises_are_still_said_and_the_numbers_are_still_the_cards(db, monkeypatch):
    from agent_tools import handle_start_workout_session
    u = make_user(db)
    _patch_start(monkeypatch, _result(used_default=True, novice=True))
    r = handle_start_workout_session(u.id, {"template_key": "lower"})
    assert "went out by itself" in r and "The card shows: squat 125×5" in r
    assert "Reply with exactly [silent]" not in r


def test_a_later_card_is_told_what_it_always_was(db, monkeypatch):
    from agent_tools import handle_start_workout_session
    u = make_user(db)
    _patch_start(monkeypatch, _result(first=False, alone=False, needs_add_on=False))
    r = handle_start_workout_session(u.id, {"template_key": "lower"})
    assert r.endswith("Reply with exactly [silent].") and "went out by itself" not in r


def test_the_card_sent_on_their_lift_numbers_tells_the_coach_the_same(db, cards_on, texts, card_ok):
    """The path user 133 took: asked what he squats, his answer saved through set_lift_anchors, and the parked
    card sent from there."""
    from agent_tools import handle_set_lift_anchors
    from workouts.calibrate import set_pending_card
    u = _person(db, lift_anchors={})
    set_pending_card(u.id, "legs", setup=False)
    r = handle_set_lift_anchors(u.id, {"lifts": [{"exercise": "squat", "weight": 125, "reps": 5}]})
    assert r.startswith("ok: saved") and "already went out" in r
    assert "went out by itself" in r and "one tap on the card adds it" in r and "The card shows:" in r
    assert "Reply with exactly [silent]" not in r
    assert texts == [] and len(card_ok) == 1


# ── 3. what is left as it was ────────────────────────────────────────────────────────────────────────────────────

def test_the_switch_off_is_the_old_first_card(db, cards_on, texts, card_ok, monkeypatch):
    import config
    from workouts.card_setup import BREAKDOWN, EXTENSION_INTRO
    from workouts.start import start_workout_session
    monkeypatch.setattr(config, "FIRST_CARD_ALONE_ENABLED", False)
    u = _person(db)
    r = start_workout_session(u.id, "push")
    assert r["alone"] is False and r["needs_add_on"] is False
    assert texts[:2] == list(EXTENSION_INTRO) and texts[-1] == BREAKDOWN[0] and len(texts) == 4


def test_the_at_home_setup_card_keeps_its_words(db, cards_on, texts, card_ok):
    from workouts.card_setup import EXTENSION_INTRO
    from workouts.start import start_workout_session
    u = _person(db)
    r = start_workout_session(u.id, "push", setup=True)
    assert r["alone"] is False and texts[:2] == list(EXTENSION_INTRO)
    assert any("tap it now" in t.lower() for t in texts)


def test_a_card_changed_in_place_keeps_its_line(db, cards_on, texts, card_ok):
    """They hold an untouched setup card; at the gym it is edited where it sits. With no text, nothing new would
    appear in the thread at all."""
    from workouts.start import start_workout_session
    u = _person(db)
    start_workout_session(u.id, "push", setup=True)
    del texts[:]
    r = start_workout_session(u.id, "push")
    assert r["first"] is True and r["alone"] is False
    assert texts and any("push day" in t.lower() for t in texts)


def test_a_blank_card_keeps_its_line(db, cards_on, texts, card_ok):
    from workouts.start import start_workout_session
    u = _person(db)
    r = start_workout_session(u.id, "push", one_off=[])
    assert r["blank"] is True and r["alone"] is False
    assert any("blank" in t for t in texts)


def test_a_refused_card_still_leads_the_exercise_texts(db, cards_on, texts, monkeypatch):
    """The phone refused the card: the exercises go as texts, and since the note ahead of the card was skipped
    the first of them says what this is."""
    import photon_cards
    from workouts.start import start_workout_session

    def _refuse(*a, **k):
        raise photon_cards.CardError("refused")
    monkeypatch.setattr(photon_cards, "send_card", _refuse)
    u = _person(db)
    r = start_workout_session(u.id, "push")
    assert r["surface"] == "messages" and r["alone"] is False
    assert texts and "push day" in texts[0].lower()
    assert _row(u.id).card_explained_at is None


def test_the_switch_is_on_by_default():
    import config
    assert config.FIRST_CARD_ALONE_ENABLED is True
