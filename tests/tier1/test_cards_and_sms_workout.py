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
# The card is the coach's call. What changed is what the tool tells it: the card is the answer whenever the answer
# is the day's numbers, in whatever words they ask. No list of phrases in code.

def test_the_coach_is_told_the_card_is_the_answer_when_the_answer_is_the_days_numbers():
    from agent_tools import SEND_STAT_CARD_TOOL
    d = SEND_STAT_CARD_TOOL["description"]
    assert "whenever the answer is the day's numbers" in d and "in whatever words they ask it" in d
    # Until 2026-12-12 it said "two or more of today's totals or percentages, send this instead", which the layout
    # rule's `today` group contradicted on every log. Now: asked about the day, the card goes first and the text
    # carries what it does not show; an ordinary log keeps its today line.
    assert "send it with first=true" in d and "never repeats the totals" in d
    assert "After an ordinary log or a correction, the 'today' line in your text is enough" in d
    assert "With nothing logged yet today it shows zeros" in d and "can be a nudge" in d


@pytest.mark.parametrize("text", ["are these good metrics", "is this a good proportion ihave no clue",
                                  "how do my numbers look", "am i on track today"])
def test_code_does_not_decide_it_from_their_wording(text):
    import agent_loop
    assert agent_loop._stat_card_asked(text) is None
    assert not hasattr(agent_loop, "_STAT_CARD_JUDGE_RE")


def test_an_outright_ask_is_still_answered_in_code():
    import agent_loop
    assert agent_loop._stat_card_asked("send me my macros") == "macros"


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
    assert one_off.startswith("Today's session. Starting you at 20 on hip thrust") and "upper" not in one_off.lower()
    usual = intro_line(ex, "upper", first=True, estimated=False, bubbles=True)
    assert usual.startswith("Upper day.")
    card = intro_line(ex, "upper", first=True, estimated=False, one_off=True)
    assert card.startswith("Today's session.") and "Tap a set" in card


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


def test_with_no_calendar_connected_the_coach_is_told_where_the_row_lives_and_what_it_can_do(db, monkeypatch):
    """Simulated 2026-12-07: "put my math 1b final on my calendar, thursday 4 to 6pm in wheeler 150" was saved on our
    side and answered with a thumbs-up. That evening: "did the math final go on my calendar". The coach is given the
    fact every time; whether they wanted it on their own calendar is its read of what they said."""
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    for said in ("put my math 1b final on my calendar, thursday 4 to 6pm in wheeler 150",
                 "can u add my math final to my phone thursday 4-6"):                      # no word list decides it
        mid = _said(db, u, said)
        out = dispatch_tool("log_event", {"description": "Math 1B final " + said[:6], "date": "thursday",
                                          "starts_at": "16:00", "ends_at": "18:00"}, u.id, message_id=mid)
        assert "NOT on the calendar on their phone" in out and "call calendar_link now" in out
        assert "If they were only telling you about it" in out
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", False)
    assert "calendar_link" not in dispatch_tool("log_event", {"description": "Math 1B final again", "date": "friday",
                                                              "starts_at": "09:00"}, u.id, message_id=mid)
