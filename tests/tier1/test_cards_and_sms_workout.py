"""From two real threads on 2026-12-07.

User 56 (iMessage) logged two meals and asked "are these good metrics", then "is this a good proportion ihave no
clue". She got three bubbles of numbers each time and no card. Asking whether today's numbers are any good is asking
to see them.

User 110 (on SMS) said she was heading to the gym and listed her session: "hip thrust 20lbs * 12 reps * 3 sets +
side plunge * 20lbs same routine + hip abduction + hip adduction". SMS has no card, so the workout goes out as one
text per exercise. What she got opened "Upper day.", started her hip thrusts at 15, was missing the hip adduction
line (dropped as a near-duplicate of hip abduction), and later told her to "change the number on the card when you
tap the set".
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user


# ── the macros card on "is this any good" ────────────────────────────────────

def _ate(db, u):
    from datetime import datetime, timezone
    from models import Meal
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(Meal(user_id=u.id, eaten_at=now, logged_at=now, description="2 scallion pancakes", calories=480, protein_g=10))
    db.commit()


@pytest.mark.parametrize("text", [
    "are these good metrics", "is this a good proportion ihave no clue", "is that a good ratio",
    "how do my numbers look", "how are my macros looking", "am i on track today", "are my macros ok",
])
def test_asking_if_todays_numbers_are_good_is_asking_to_see_them(db, text):
    import agent_loop
    u = make_user(db, onboarding_step=3)
    _ate(db, u)
    assert agent_loop._stat_card_asked(text, u) == "macros"


def test_with_nothing_logged_today_the_same_words_are_a_question_for_the_coach(db):
    """Simulated 2026-12-07: "are these good metrics" right after being given targets, with nothing eaten yet. A card
    of zeros is not the answer to that."""
    import agent_loop
    u = make_user(db, onboarding_step=3)
    assert agent_loop._stat_card_asked("are these good metrics", u) is None
    assert agent_loop._stat_card_asked("send me my macros", u) == "macros"          # an outright ask still is one


@pytest.mark.parametrize("text", [
    "is this a good protein bar", "are these good shoes for lifting", "is that a good split for 4 days",
    "walked", "having a salted caramel latte 16oz iced from sodoi now", "am i on track for my goal",
])
def test_other_questions_are_left_to_the_coach(db, text):
    import agent_loop
    u = make_user(db, onboarding_step=3)
    _ate(db, u)
    assert agent_loop._stat_card_asked(text, u) is None


# ── the workout as texts ─────────────────────────────────────────────────────

def test_two_exercise_lines_that_look_alike_both_go_out(db, sms_capture):
    import sms
    u = make_user(db, preferred_channel="sms")
    sms.reset_outbound_dedup()
    for line in ("Hip abduction machine · 12 × 3", "Hip adduction machine · 12 × 3"):
        assert sms.send_sms(u.phone, line, user_id=u.id, message_type="workout_exercise")
    sent = [b for _p, b in sms_capture][-2:]
    assert sent[0].startswith("Hip abduction machine") and sent[1].startswith("Hip adduction machine")
    assert sms.send_sms(u.phone, "Hip adduction machine · 12 × 3", user_id=u.id, message_type="workout_exercise") is None   # identical: still dropped


def test_a_near_duplicate_reply_is_still_dropped(db, sms_capture, monkeypatch):
    import sms
    monkeypatch.setattr(config, "OUTBOUND_NEAR_DEDUP_ENABLED", True)
    u = make_user(db, preferred_channel="sms")
    sms.reset_outbound_dedup()
    assert sms.send_sms(u.phone, "I logged the hip thrusts at 25 for 12, three sets.", user_id=u.id, message_type="freeform")
    assert sms.send_sms(u.phone, "I logged the hip thrusts at 25 for 12, three sets!", user_id=u.id, message_type="freeform") is None


def test_their_own_list_for_today_is_not_called_a_split_day():
    from workouts.start import intro_line
    ex = [{"label": "hip thrust", "sets": [{"planned_weight": 20, "planned_reps": 12}]}]
    one_off = intro_line(ex, "upper", first=True, estimated=False, bubbles=True, one_off=True)
    assert one_off.startswith("today's session. starting u at 20 on hip thrust") and "upper" not in one_off.lower()
    usual = intro_line(ex, "upper", first=True, estimated=False, bubbles=True)
    assert usual.startswith("upper day.")
    card = intro_line(ex, "upper", first=True, estimated=False, one_off=True)
    assert card.startswith("today's session.") and "tap a set" in card


def test_the_tool_tells_the_coach_to_pass_the_numbers_they_said():
    from agent_tools import START_WORKOUT_SESSION_TOOL as T
    assert "what they said is the plan" in T["description"]
    weight = T["input_schema"]["properties"]["exercises"]["items"]["properties"]["weight"]["description"]
    assert "pass exactly that" in weight and "their number beats any estimate" in weight


def _in_session(db, monkeypatch, channel):
    import agent_loop
    from workouts import session_ops
    monkeypatch.setattr(config, "HEARTBEAT_SESSION_GUARD_ENABLED", True)
    monkeypatch.setattr(session_ops, "session_in_progress", lambda uid: (61, 4))
    u = make_user(db, onboarding_step=3, preferred_channel=channel)
    from models import User
    return agent_loop.build_loop_context(db.get(User, u.id), db)


def test_someone_on_plain_texts_is_never_told_about_a_card_mid_session(db, monkeypatch):
    ctx = _in_session(db, monkeypatch, "sms")
    assert "## SESSION IN PROGRESS" in ctx and "There is NO card and nothing to tap" in ctx
    assert "never say 'the card', 'tap'" in ctx


def test_someone_on_imessage_gets_the_block_as_before(db, monkeypatch):
    import sms
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    ctx = _in_session(db, monkeypatch, "imessage")
    assert "## SESSION IN PROGRESS" in ctx and "NO card and nothing to tap" not in ctx


# ── "put it on my calendar" with no calendar connected ───────────────────────

def _said(db, u, body):
    from models import Message
    m = Message(user_id=u.id, direction="in", body=body, message_type="freeform")
    db.add(m)
    db.commit()
    return m.id


def test_asked_for_their_calendar_with_none_connected_the_coach_is_sent_to_the_link(db, monkeypatch):
    """Simulated 2026-12-07: "put my math 1b final on my calendar, thursday 4 to 6pm in wheeler 150" was saved on our
    side and answered with a thumbs-up. That evening: "did the math final go on my calendar"."""
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    mid = _said(db, u, "put my math 1b final on my calendar, thursday 4 to 6pm in wheeler 150")
    out = dispatch_tool("log_event", {"description": "Math 1B final, Wheeler 150", "date": "thursday", "starts_at": "16:00",
                                      "ends_at": "18:00"}, u.id, message_id=mid)
    assert "Call calendar_link now" in out and "A reaction alone is not an answer" in out
    other = _said(db, u, "i have my math 1b final thursday at 4")
    plain = dispatch_tool("log_event", {"description": "Math 1B final", "date": "thursday", "starts_at": "16:00"}, u.id,
                          message_id=other)
    assert "calendar_link" not in plain                                       # they did not ask for their calendar
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", False)
    assert "calendar_link" not in dispatch_tool("log_event", {"description": "Math 1B final again", "date": "friday",
                                                              "starts_at": "09:00"}, u.id, message_id=mid)

