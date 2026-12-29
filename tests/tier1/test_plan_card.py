"""The plan card (plan_card.py): their week as a card at the end of setup, the coach's line under it, and the page's
next workout before its card exists. On for the trial list only (PLAN_CARD_ENABLED, trial.py).

Founder 2026-12-28, on the mockup: "yes" to building it, his number first; "no" to the coach naming the app the tap
asks them to add. The people here are made up.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest

import config
from tests.factories import make_user

SUN_NIGHT = datetime(2027, 1, 4, 5, 11, tzinfo=timezone.utc)        # Sunday 9:11pm Pacific
WED_NOON = datetime(2027, 1, 6, 20, 0, tzinfo=timezone.utc)         # Wednesday noon Pacific
WEEK = {"mon": "upper", "wed": "lower", "fri": "upper"}


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name, value in (("WEEK_ONE_CLOSE_ENABLED", True), ("INTAKE_IN_LOOP_ENABLED", True),
                        ("INTAKE_IN_LOOP_USER_IDS", frozenset()), ("INTAKE_IN_LOOP_SINCE", None),
                        ("ONBOARDING_RUNDOWN_ENABLED", False), ("WATER_OFFER_ENABLED", False),
                        ("PHOTON_PROVISIONING_ENABLED", False), ("CARD_SETUP_ENABLED", True),
                        ("EPISODIC_ENABLED", False), ("CARD_LINK_FALLBACK_ENABLED", True),
                        ("PROFILE_BASE_URL", "https://site.test/profile.html"), ("PLAN_CARD_ENABLED", False)):
        monkeypatch.setattr(config, name, value, raising=False)


@pytest.fixture
def listed(monkeypatch):
    """Put a user on the trial list."""
    def _list(user):
        monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({user.id}))
        return user
    return _list


@pytest.fixture
def imessage(monkeypatch):
    import sms
    monkeypatch.setattr(sms, "_resolve_channel", lambda user_id: "imessage")


@pytest.fixture
def cards(monkeypatch):
    """What reaches the sidecar as a card; .refuse_image makes a picture fail, .refuse makes every card fail."""
    import photon_cards

    class _Cards(list):
        refuse_image = False
        refuse = False

    sent = _Cards()

    def fake(phone, url, live=True, layout=None):
        if sent.refuse or (sent.refuse_image and layout and "imageBase64" in layout):
            raise photon_cards.CardError("photon said no")
        sent.append({"phone": phone, "url": url, "live": live, "layout": layout or {}})
        return {"provider_message_id": f"PH{len(sent)}", "card_session": None}

    monkeypatch.setattr(photon_cards, "send_card", fake)
    return sent


@pytest.fixture
def line(monkeypatch):
    """The coach's line under the card: what the model is asked, and what it says."""
    import onboarding_agent

    class _Line:
        asked: list = []
        says = "That's your week. Tap it once and it opens right here, with your workouts and food totals."

    got = _Line()
    got.asked = []
    monkeypatch.setattr(onboarding_agent, "_generate", lambda system, ask, user_id=None: got.asked.append(ask) or got.says)
    return got


def _person(db, **over):
    kw = dict(onboarding_step=3, name="Maya", user_timezone="America/Los_Angeles",
              calorie_target=1900, protein_target=120, program={"days": dict(WEEK), "times": {"mon": "17:00"}},
              current_split="upper_lower", equipment="full_gym", experience="beginner")
    kw.update(over)
    return make_user(db, **kw)


def _out(db, user_id):
    from models import Message
    db.expire_all()
    return [(m.message_type, m.body) for m in
            db.query(Message).filter_by(user_id=user_id, direction="out").order_by(Message.id).all()]


# ── the picture ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_sunday_night_shows_the_week_about_to_start(db):
    import plan_card
    st = plan_card.state(_person(db), now=SUN_NIGHT)
    assert [(d["dow"], d["label"]) for d in st["week"]] == [
        ("m", "up"), ("t", ""), ("w", "low"), ("t", ""), ("f", "up"), ("s", ""), ("s", "")]
    assert not any(d["today"] or d["past"] for d in st["week"])
    assert (st["calories"], st["protein_g"], st["lift_days"]) == (1900, 120, 3)


def test_midweek_it_is_this_week_with_today_ringed_and_the_past_muted(db):
    import plan_card
    st = plan_card.state(_person(db), now=WED_NOON)
    assert [d["today"] for d in st["week"]] == [False, False, True, False, False, False, False]
    assert [d["past"] for d in st["week"]][:3] == [True, True, False]


def test_no_number_on_the_card_when_the_close_gave_none(db):
    import plan_card
    st = plan_card.state(_person(db), now=SUN_NIGHT, numbers=False)
    assert st["calories"] is None and st["protein_g"] is None


def test_the_picture_draws_at_two_to_one(db):
    from PIL import Image
    import plan_card
    from stat_card_image import render_png, render_jpeg
    for numbers in (True, False):
        png = render_png(plan_card.state(_person(db), now=SUN_NIGHT, numbers=numbers))
        assert Image.open(io.BytesIO(png)).size == (1200, 600)
    assert render_jpeg(plan_card.state(_person(db), now=WED_NOON))[:2] == b"\xff\xd8"


# ── who gets it ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_off_for_everyone_but_the_list(db, imessage, cards, line, listed, sms_capture):
    import plan_card
    other = _person(db, phone="+15550101")
    me = listed(_person(db, phone="+15550102"))
    assert plan_card.send(other.id, close="week") == "off" and cards == [] and line.asked == []
    assert plan_card.send(me.id, close="week") == "sent"
    assert len(cards) == 1


@pytest.mark.parametrize("why,over,close,channel", [
    ("SMS: a card does not render there", {}, "week", "sms"),
    ("they chose plain links", {"prefers_card_link": True}, "week", "imessage"),
    ("the close was the first workout card, which is the ask", {}, "card", "imessage"),
    ("a quiet close sends nothing", {}, "quiet", "imessage"),
])
def test_not_sent(db, cards, line, listed, monkeypatch, why, over, close, channel):
    import plan_card
    import sms
    monkeypatch.setattr(sms, "_resolve_channel", lambda user_id: channel)
    u = listed(_person(db, **over))
    assert plan_card.send(u.id, close=close) != "sent", why
    assert cards == [] and line.asked == []


def test_once_per_person(db, imessage, cards, line, listed, sms_capture):
    import plan_card
    u = listed(_person(db))
    assert plan_card.send(u.id, close="week") == "sent"
    assert plan_card.send(u.id, close="week") == "sent_before"
    assert len(cards) == 1


# ── what goes ────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_card_opens_their_page_and_the_coach_writes_the_line(db, imessage, cards, line, listed, sms_capture):
    import plan_card
    import profile_page
    u = listed(_person(db))
    assert plan_card.send(u.id, close="week", now=SUN_NIGHT) == "sent"
    c = cards[0]
    assert c["url"] == profile_page.profile_url(u) and c["live"] is False
    assert c["layout"].get("imageBase64") and c["layout"].get("imageTitle")       # the picture is the bubble
    assert _out(db, u.id)[:2] == [("plan_card", "[plan card: your week · 3 training days · 1,900 cal · 120g protein]"),
                                  ("onboarding", line.says)]
    ask = line.asked[0]
    # the coach is told what the card is and what not to say; the words are its own
    for banned in ("install", "App Store", "extension", "name of any app"):
        assert banned in ask
    assert "tap it once" in ask and "nothing goes on their home screen" in ask


def test_someone_who_already_opens_cards_is_not_pitched(db, imessage, cards, line, listed, sms_capture):
    import plan_card
    u = listed(_person(db, card_opened_at=datetime(2026, 12, 1)))
    plan_card.send(u.id, close="week")
    assert "already open cards" in line.asked[0] and "tap it once" not in line.asked[0]


def test_no_line_from_the_model_means_the_card_goes_alone(db, imessage, cards, line, listed, sms_capture):
    import plan_card
    line.says = ""
    u = listed(_person(db))
    assert plan_card.send(u.id, close="week") == "sent"
    assert [t for t, _b in _out(db, u.id)] == ["plan_card"]


def test_a_refused_picture_goes_as_captions(db, imessage, cards, line, listed, sms_capture):
    import plan_card
    cards.refuse_image = True
    u = listed(_person(db))
    assert plan_card.send(u.id, close="week") == "sent_captions"
    assert cards[0]["layout"] == {"caption": "your plan", "subcaption": "tap to open"}


def test_a_refused_card_sends_nothing_and_can_go_later(db, imessage, cards, line, listed, sms_capture):
    import plan_card
    cards.refuse = True
    u = listed(_person(db))
    assert plan_card.send(u.id, close="week") == "refused"
    assert _out(db, u.id) == [] and line.asked == []
    cards.refuse = False
    assert plan_card.send(u.id, close="week") == "sent"


# ── in the close ─────────────────────────────────────────────────────────────────────────────────────────────────

def _ready(db, **over):
    kw = dict(onboarding_step=2, name="Maya", age=19, gender="female", height_ft=5, height_in=5, weight_lbs=140,
              goal="fat_loss", experience="beginner", equipment="full_gym", occupation="sophomore",
              activity_level="sedentary", avg_steps=7000, workout_days="mon,wed,fri", workout_time="17:00",
              cooking_situation="dorm dining", diet="omnivore", injuries="none", wake_time="08:00", sleep_time="00:00",
              existing_tools="none", reported_intake=1800, preferred_channel="sms", user_timezone="America/Los_Angeles")
    kw.update(over)
    return make_user(db, **kw)


def test_in_the_close_the_card_and_line_come_before_the_weeks_question(db, imessage, cards, line, listed, sms_capture,
                                                                         monkeypatch):
    import onboarding_agent as oa
    import week_one
    import setup_sequence as ss
    monkeypatch.setattr(week_one, "_channel", lambda uid: "imessage")
    monkeypatch.setattr(ss, "kickoff", lambda uid: None)
    u = listed(_ready(db))
    oa._complete_onboarding(u, "sounds good")
    types = [t for t, _b in _out(db, u.id)]
    assert types.index("plan_card") > types.index("onboarding")         # after the numbers
    assert types[-1] == "program_brief"                                 # the week, with its question, last
    assert types[types.index("plan_card") + 1] == "onboarding"          # the coach's line right under the card
    assert len(cards) == 1 and cards[0]["layout"].get("imageBase64")


def test_in_the_close_nothing_changes_for_anyone_else(db, imessage, cards, line, sms_capture, monkeypatch):
    import onboarding_agent as oa
    import week_one
    import setup_sequence as ss
    monkeypatch.setattr(week_one, "_channel", lambda uid: "imessage")
    monkeypatch.setattr(ss, "kickoff", lambda uid: None)
    u = _ready(db)
    oa._complete_onboarding(u, "sounds good")
    assert cards == [] and line.asked == []
    types = [t for t, _b in _out(db, u.id)]
    assert "plan_card" not in types and types[-1] == "program_brief"


def test_said_numbers_reads_the_first_bubble(db):
    import week_one
    u = _person(db)
    assert week_one.said_numbers("Your numbers: 1,900 cal and 120g protein a day.", u)
    assert week_one.said_numbers("1900 cal", u)
    assert not week_one.said_numbers("Send me what you eat today and I'll go from there.", u)


# ── the page ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_page_shows_the_next_workout_before_its_card_with_zeros(db, listed):
    import plan_card
    u = listed(_person(db))
    nxt = plan_card.next_session(db, u, now=SUN_NIGHT)
    assert (nxt["weekday"], nxt["date"], nxt["time"], nxt["first"], nxt["today"]) == ("mon", "2027-01-04", "5pm", True,
                                                                                      False)
    assert nxt["label"] and nxt["exercises"]
    assert all(e["weight"] == 0 and e["sets"] and e["reps"] for e in nxt["exercises"])


def test_not_on_the_page_for_anyone_else_or_once_that_days_card_exists(db, listed):
    from models import WorkoutSession
    import plan_card
    assert plan_card.next_session(db, _person(db, phone="+15550111"), now=SUN_NIGHT) is None
    u = listed(_person(db, phone="+15550112"))
    db.add(WorkoutSession(user_id=u.id, template_key="upper", status="planned",
                          date=datetime(2027, 1, 4, 18, 0)))
    db.commit()
    assert plan_card.next_session(db, u, now=SUN_NIGHT) is None


def test_after_a_first_card_the_page_leaves_weights_to_the_card(db, listed):
    from models import WorkoutSession
    import plan_card
    u = listed(_person(db))
    db.add(WorkoutSession(user_id=u.id, template_key="upper", status="done", date=datetime(2026, 12, 20, 18, 0)))
    db.commit()
    nxt = plan_card.next_session(db, u, now=SUN_NIGHT)
    assert nxt["first"] is False and all("weight" not in e for e in nxt["exercises"])


def test_the_profile_payload_carries_it(db, listed):
    import profile_page
    u = listed(_person(db))
    p = profile_page.build_profile_payload(db, u, now=SUN_NIGHT)
    assert p["training"]["next_session"]["weekday"] == "mon"
    other = _person(db, phone="+15550121")
    assert profile_page.build_profile_payload(db, other, now=SUN_NIGHT)["training"]["next_session"] is None
