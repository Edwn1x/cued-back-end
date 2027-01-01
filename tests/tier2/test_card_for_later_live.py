"""
Tier-2 (live): the coach, not a word list, decides whether a card goes now or waits (founder 2026-12-29).

Production 2026-12-29 (a tester, usual time 6pm): "Alr I got like 30 mins to work out / Let's get it" at 12:48pm. The
coach called the start tool; the word list read it as a plan and parked the card, so no card went out.

Each person's usual time is set about five hours from now, as it was that day:
  a. the production texts: the card goes now (no for_later)
  b. "I’m at the gym" with an iPhone apostrophe: the card goes now
  c. a mention hours off: no card goes out (parked with for_later, or no call at all)
  d. a card waiting from earlier, then "omw to the gym": it goes out
Run: python3 -m pytest tests/tier2/test_card_for_later_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tests.tier1.test_workout_phases_3_4_5 import imessage_on, sidecar_ok, card_ok  # noqa: F401 — fixtures

pytestmark = pytest.mark.tier2

TZ = "America/Los_Angeles"


def _usual_in_five_hours() -> str:
    t = datetime.now(ZoneInfo(TZ)) + timedelta(hours=5)
    return f"{t.hour:02d}:00"


def _person(db, phone):
    """Lifts on file and a card sent before, so no first-card question stands in front of the card."""
    from tests.factories import make_user
    from tests.tier1.test_workout_phases_3_4_5 import FOUNDER
    return make_user(db, **dict(FOUNDER, name="ed", phone=phone, preferred_channel="imessage", equipment="full_gym",
                                workout_days="4", workout_time=_usual_in_five_hours(), wake_time="09:00",
                                sleep_time="01:00", goal="muscle_building", calorie_target=2600, protein_target=150,
                                user_timezone=TZ, card_setup_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=10)))


CASES = [
    ("go_now", "Alr I got like 30 mins to work out\nLet’s get it", False, True),
    ("at_gym_curly", "I’m at the gym", False, True),
    ("mention", "Gym later tonight, tryouts got canceled", False, False),
    ("parked_then_go", "omw to the gym", True, True),
]


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("name,text,parked_first,want_card", CASES)
def test_the_coach_says_now_or_later(db, monkeypatch, imessage_on, sidecar_ok, card_ok, run, name, text, parked_first, want_card):
    import agent_tools
    import config
    from agent_loop import run_agent_loop
    from models import Message, User, WorkoutSession, get_session
    from workouts import card, park
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "CARD_EARLY_SEND_GATE_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)
    seen = []
    for tool_name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=tool_name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen.append((_n, dict(tool_input or {}), str(out)[:90]))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, tool_name, spy)
    u = _person(db, f"+1555031{run}{CASES.index((name, text, parked_first, want_card)):03d}")
    if parked_first:
        db.add(Message(user_id=u.id, direction="in", body="gonna lift later", message_type="freeform",
                       created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)))
        db.add(Message(user_id=u.id, direction="out", body="bet, see u at the gym later", message_type="freeform",
                       created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)))
        db.commit()
        park.park(u.id, template_key="push", reason="the coach: for later")
    m = Message(user_id=u.id, direction="in", body=text, message_type="freeform")
    db.add(m)
    db.commit()
    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), text, "freeform", message_id=m.id)
    finally:
        s.close()
    db.expire_all()
    sessions = db.query(WorkoutSession).filter_by(user_id=u.id).count()
    starts = [i for n, i, _ in seen if n == "start_workout_session"]
    print(f"\n[{name} run {run}] starts={starts} sessions={sessions} parked={bool(park.peek(u.id))} reply={reply!r}")
    if want_card:
        assert sessions == 1, (starts, reply)
        if parked_first:
            assert db.query(WorkoutSession).filter_by(user_id=u.id).one().template_key == "push"
    else:
        assert sessions == 0, (starts, reply)
