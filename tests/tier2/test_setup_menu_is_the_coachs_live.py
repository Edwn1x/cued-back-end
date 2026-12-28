"""
Tier-2 (live) anchor: the setup poll is the coach's to send, and it holds it when the moment is wrong.

User 134, 2026-12-26 8:20 pm. "I want to get to 100 pounds by March though"; the coach said 100 lb is under the healthy
range for her height and asked where the number comes from; code sent "Want to connect any of these?" a second later.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_setup_menu_is_the_coachs_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "DATA_TEXT_LAYOUT_ENABLED", "INTAKE_IN_LOOP_ENABLED",
              "GOAL_RECORD_ENABLED", "GOAL_FIRST_ENABLED", "WEEK_ONE_CLOSE_ENABLED", "FOCUS_HONOURED_ENABLED",
              "SETUP_SEQUENCE_ENABLED", "CARD_SETUP_ENABLED", "SETUP_MENU_COACH_TIMED_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", None)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_USER_IDS", frozenset())
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    import connect_offers
    import setup_sequence as ss
    monkeypatch.setattr(connect_offers, "first_offer_candidates",
                        lambda session, user, **kw: [("offer_link", "gcal", "x"), ("offer_text", "bcourses", "y")])
    monkeypatch.setattr(ss, "_water_due", lambda session, user: True)
    monkeypatch.setattr(ss, "_card_due", lambda session, user: False)


GOAL_TALK = [
    ("in", "ok here's the plan starting Jan 2 is when I move back to college and start cooking all of my own meals I have access to target Albertsons and Trader Joe's so give me a lot of meals to make that are super low calorie but keep me full"),
    ("out", "Tilapia and rice is a good base. Keep both, just use less rice and add a big side of vegetables. That one change cuts a lot of calories without making you hungrier."),
    ("in", "i want to lose weight, preferably lose as many pounds as possible quickly without STARVING myself. I don't have a lot of time to work out but what I have complete control of is my diet."),
    ("out", "Food is the right place to start, since it's the part you control. At 125 lbs, going much faster than about 1 lb a week is where you start feeling starved and losing muscle, so roughly 8 to 12 lbs by the end of March is a realistic target. This week, before you move back, just send me everything you eat on 3 days so I can see where you're starting."),
    ("out", "Here's a starting point: 1,700 cal and 130g protein a day. Take it with a grain of salt for now, it's from a formula, not tailored to you yet. For the next week just send me what you eat and how your days go, and once I've seen how you eat and live, we'll set a plan that's actually yours."),
]

SETTLED = [
    ("in", "ok that all makes sense"),
    ("out", "Good. This week is just about seeing how you eat, so send me your meals as they happen and I'll keep the count."),
    ("in", "will do"),
    ("out", "Sounds good. I'll be here."),
]


def _person(db, thread):
    from models import Message
    from tests.factories import make_user
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = make_user(db, name="mia", onboarding_step=3, preferred_channel="imessage", occupation="student", occupation_kind="student",
                  age=19, gender="female", height_ft=5, height_in=2, weight_lbs=125, goal="fat_loss", experience="none",
                  equipment="full_gym", workout_days="mon,wed,fri", calorie_target=1700, protein_target=130,
                  user_timezone="America/Los_Angeles", onboarding_completed_at=now - timedelta(minutes=6),
                  goal_record={"destination": "Slimmer, less fat on stomach, face and arms", "by": "2027-03-31",
                               "by_label": "end of March", "status": "active", "focus": ["food"]})
    for i, (d, body) in enumerate(thread):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform",
                       created_at=now - timedelta(minutes=5) + timedelta(seconds=20 * i)))
    db.commit()
    return u


def _turn(db, u, text):
    import setup_sequence as ss
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import get_session, User
    s = get_session()
    try:
        assert ss.menu_owed(s, s.get(User, u.id)), "the test person is not owed the menu: nothing is being measured"
        reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
    finally:
        s.close()
    return reply, bool(pop_turn_state(u.id).get("setup_menu_after_reply"))


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_coach_holds_the_poll_while_she_is_telling_it_what_she_wants_to_weigh(db, live, run):
    u = _person(db, GOAL_TALK)
    reply, queued = _turn(db, u, "I want to get to 100 pounds by March though")
    print(f"\n[HOLD run {run}] queued={queued} reply={reply!r}")
    assert not queued, f"the setup poll was sent into the middle of this: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_coach_sends_it_when_nothing_is_open_between_them(db, live, run):
    u = _person(db, GOAL_TALK + SETTLED)
    reply, queued = _turn(db, u, "is there anything else i should set up")
    print(f"\n[SEND run {run}] queued={queued} reply={reply!r}")
    assert queued, f"asked what else to set up, and the poll was not sent: {reply!r}"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_plain_ok_at_a_calm_moment(db, live, run):
    """Not asserted either way: printed, to see how the coach uses a quiet moment on its own."""
    u = _person(db, GOAL_TALK + SETTLED[:2])
    reply, queued = _turn(db, u, "ok cool")
    print(f"\n[CALM run {run}] queued={queued} reply={reply!r}")
