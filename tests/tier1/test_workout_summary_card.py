"""The workout summary as a picture card (iMessage) and a cleaner text (SMS) (WORKOUT_SUMMARY_CARD_ENABLED).

Founder 2026-12-09, on user 110's first summary: "is there a way to format that summary text nicer? perhaps we can even
turn it into a cool card? for iphone users atleast, for sms we'd want a nicer format with bolds and smaller case".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

SUE_WED = {"template_key": "lower", "weekday": "wed", "minutes": 38, "volume_lb": 9840, "pr_count": 2, "sets_done": 15,
           "exercises": [{"label": "Squat", "pr": True, "sets": [(35.0, 12)] * 3},
                         {"label": "Hip thrust", "pr": False, "sets": [(25.0, 15)] * 3},
                         {"label": "Romanian deadlift", "pr": False, "sets": [(25.0, 15), (25.0, 12), (25.0, 12)]},
                         {"label": "Plank", "pr": False, "sets": [(0.0, 60)] * 2}]}


def test_identical_sets_fold_and_mixed_sets_are_listed():
    from workouts.summary_card import sets_text
    assert sets_text([(35.0, 12)] * 3) == "35×12 ×3"
    assert sets_text([(25.0, 15), (25.0, 12)]) == "25×15 · 25×12"
    assert sets_text([(0.0, 60)] * 2) == "60 reps ×2" and sets_text([(45.0, 5)]) == "45×5"


def test_the_sms_layout_sets_sections_apart_with_space_and_type():
    """Founder 12-09: "add more spaces perhaps and also add more bold or different font types"."""
    from workouts.summary_card import sms_text
    head, lifts, foot = sms_text(SUE_WED).split("\n\n")
    assert head == "𝗟𝗢𝗪𝗘𝗥 · 𝗪𝗘𝗗 · 𝟯𝟴 𝗠𝗜𝗡"
    lines = lifts.split("\n")
    assert lines[0] == "𝘀𝗾𝘂𝗮𝘁   35×12 ×3  ★ PR" and lines[1] == "𝗵𝗶𝗽 𝘁𝗵𝗿𝘂𝘀𝘁   25×15 ×3"
    assert lines[2] == "𝗿𝗼𝗺𝗮𝗻𝗶𝗮𝗻 𝗱𝗲𝗮𝗱𝗹𝗶𝗳𝘁   25×15 · 25×12 · 25×12"
    assert foot == "9,840 lb lifted · 15 sets · 2 PRs"


def test_the_card_is_a_png_that_grows_with_the_lifts():
    from PIL import Image
    import io
    from workouts.summary_card import render_png
    short = Image.open(io.BytesIO(render_png({**SUE_WED, "exercises": SUE_WED["exercises"][:1]})))
    tall = Image.open(io.BytesIO(render_png(SUE_WED)))
    assert short.format == "PNG" and short.size[0] == tall.size[0] == 1200 and tall.size[1] > short.size[1]


def test_summarize_now_carries_the_sets_as_data(db):
    from models import SetLog, WorkoutSession
    from workouts.summary import summarize
    u = make_user(db, onboarding_step=3)
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    ws = WorkoutSession(user_id=u.id, status="done", template_key="lower", started_at=t - timedelta(minutes=40), finished_at=t)
    db.add(ws)
    db.commit()
    for i in range(3):
        db.add(SetLog(session_id=ws.id, exercise="squat", exercise_label="Squat", set_index=i, planned_weight=35,
                      planned_reps=12, actual_weight=35, actual_reps=12, done=True, done_at=t - timedelta(minutes=30 - i)))
    db.commit()
    s = summarize(db, ws)
    assert s["exercises"][0]["label"] == "Squat" and s["exercises"][0]["sets"] == [(35.0, 12)] * 3


@pytest.mark.parametrize("channel", ["imessage", "sms"])
def test_switched_on_the_card_or_the_layout_goes_and_the_thread_keeps_the_plain_text(db, monkeypatch, channel):
    import sms
    from models import Message, SetLog, WorkoutSession
    from workouts import close
    monkeypatch.setattr(config, "WORKOUT_SUMMARY_CARD_ENABLED", True)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: channel)
    sent = {"png": [], "text": []}
    monkeypatch.setattr(sms, "_send_imessage_attachment", lambda phone, data, name, mime: (sent["png"].append(data), "PH1")[1])
    monkeypatch.setattr(close, "send_sms", lambda phone, body, **kw: sent["text"].append(body))
    u = make_user(db, onboarding_step=3)
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    ws = WorkoutSession(user_id=u.id, status="done", template_key="lower", started_at=t - timedelta(minutes=40), finished_at=t)
    db.add(ws)
    db.commit()
    db.add(SetLog(session_id=ws.id, exercise="squat", exercise_label="Squat", set_index=0, planned_weight=35, planned_reps=12,
                  actual_weight=35, actual_reps=12, done=True, done_at=t - timedelta(minutes=30)))
    db.commit()
    assert close.send_session_summary(ws.id) is True
    if channel == "imessage":
        assert sent["png"] and not sent["text"]
        row = db.query(Message).filter_by(user_id=u.id, message_type="workout_summary").one()
        assert row.body.startswith("Lower · ") or row.body.lower().startswith("lower · ")
    else:
        assert not sent["png"] and sent["text"][0].startswith("𝗟𝗢𝗪𝗘𝗥")


def test_switched_off_the_plain_text_goes(db, monkeypatch):
    from models import SetLog, WorkoutSession
    from workouts import close
    monkeypatch.setattr(config, "WORKOUT_SUMMARY_CARD_ENABLED", False)
    sent = []
    monkeypatch.setattr(close, "send_sms", lambda phone, body, **kw: sent.append(body))
    u = make_user(db, onboarding_step=3)
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    ws = WorkoutSession(user_id=u.id, status="done", template_key="lower", started_at=t - timedelta(minutes=40), finished_at=t)
    db.add(ws)
    db.commit()
    db.add(SetLog(session_id=ws.id, exercise="squat", exercise_label="Squat", set_index=0, planned_weight=35, planned_reps=12,
                  actual_weight=35, actual_reps=12, done=True, done_at=t - timedelta(minutes=30)))
    db.commit()
    close.send_session_summary(ws.id)
    assert sent and "Squat — 35×12" in sent[0]


def test_the_sms_layout_is_sent_exactly_as_built(db, monkeypatch):
    """Plain voice capitalizes line starts and collapses spaces; the layout is exempt. (Demo to the founder,
    12-09: it arrived as "Squat 35×12 ×3".)"""
    import sms
    from workouts.summary_card import sms_text
    u = make_user(db, onboarding_step=3)
    import plain_voice
    monkeypatch.setattr(plain_voice, "for_user_id", lambda uid, text: text.upper())
    captured = []
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: (captured.append(body), "SM1")[1])
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "sms")
    body = sms_text(SUE_WED)
    sms.send_sms(u.phone, body, user_id=u.id, message_type="workout_summary_layout")
    assert "𝘀𝗾𝘂𝗮𝘁   35×12 ×3  ★ PR" in captured[0]


def test_a_short_session_is_never_so_wide_that_imessage_crops_it():
    from PIL import Image
    import io
    from workouts.summary_card import MAX_ASPECT, render_png
    one = Image.open(io.BytesIO(render_png({**SUE_WED, "exercises": SUE_WED["exercises"][:1]})))
    assert one.size[0] / one.size[1] <= MAX_ASPECT + 0.01


def test_the_recap_is_asked_for_as_labelled_lines_not_paragraphs(db, monkeypatch):
    import day_recap
    from agent_tools import dispatch_tool
    monkeypatch.setattr(config, "DAY_RECAP_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    out = dispatch_tool("recap_day", {}, u.id)
    assert "ONE text, laid out as short labelled lines, not paragraphs" in out
    assert "training: every thing they did" in out and "tomorrow:" in out


def test_the_recap_lines_are_set_apart_with_bold_labels_and_bullets():
    import day_recap
    out = day_recap.layout("I logged the Barebells bar.\n\nfood: shake at lunch · protein's the gap\n"
                           "training: upper · barre 60 min\ntomorrow: protein at dinner\nHow was barre?")
    assert out == ("I logged the Barebells bar.\n\n𝗙𝗢𝗢𝗗\n• shake at lunch\n• protein's the gap\n\n𝗧𝗥𝗔𝗜𝗡𝗜𝗡𝗚\n"
                   "• upper\n• barre 60 min\n\n𝗧𝗢𝗠𝗢𝗥𝗥𝗢𝗪\n• protein at dinner\n\nHow was barre?")
    assert day_recap.layout("just a normal reply, no sections") == "just a normal reply, no sections"
