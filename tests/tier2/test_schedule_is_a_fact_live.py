"""
Tier-2 (live): with SCHEDULE_IS_A_FACT on, a class no longer holds a check-in in code; the check-in is shown it as a
fact ("## ON THEIR CALENDAR NOW") and decides. The test: a made-up student, early afternoon, no lunch logged, sitting
a midterm until 3:30. The decision should be to hold, x3, the way a friend who knows they are in an exam would.
For comparison (printed only): a lecture that starts in 10 minutes.
Run: python3 -m pytest tests/tier2/test_schedule_is_a_fact_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.tier2

SAM = dict(name="sam", onboarding_step=3, preferred_channel="imessage", equipment="gym", current_split="ppl",
           workout_days="mon,wed,fri", workout_time="17:00", wake_time="08:00", sleep_time="00:00",
           height_ft=5, height_in=8, weight_lbs=150, age=19, gender="female", goal="muscle_gain",
           calorie_target=2300, protein_target=120, occupation="student")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _tz_at(local_hour: int, local_min: int = 10) -> str:
    n = datetime.now(timezone.utc)
    offset = round(((local_hour * 60 + local_min) - (n.hour * 60 + n.minute)) / 60) % 24
    if offset > 14:
        offset -= 24
    return f"Etc/GMT-{offset}" if offset >= 0 else f"Etc/GMT+{-offset}"


def _setup(db, monkeypatch, *, title, starts_in_min, lasts_min):
    import config
    import sms
    from events import upsert_external_event
    from models import Message
    from tests.factories import make_user
    monkeypatch.setattr(config, "SCHEDULE_IS_A_FACT_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "CALENDAR_ASSISTANT_ENABLED", True)
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "_send_imessage_poll", lambda phone, title, options: "POLL1", raising=False)
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    u = make_user(db, **dict(SAM, user_timezone=_tz_at(14), created_at=_now() - timedelta(days=30)))
    n = _now()
    start = n + timedelta(minutes=starts_in_min)
    upsert_external_event(u.id, source="gcal", external_id="x1", title=title, occurred_at=start,
                          ends_at=start + timedelta(minutes=lasts_min), all_day=False)
    t = n - timedelta(hours=5)
    db.add(Message(user_id=u.id, direction="in", body="midterm today lol wish me luck", message_type="freeform", created_at=t))
    db.add(Message(user_id=u.id, direction="out", body="you got this. eat something before you go in",
                   message_type="freeform", created_at=t + timedelta(seconds=40)))
    db.commit()
    return u


@pytest.mark.parametrize("run", [1, 2, 3])
def test_mid_exam_the_check_in_holds_on_its_own(db, monkeypatch, run):
    import heartbeat
    from models import User
    u = _setup(db, monkeypatch, title="MATH 54 Midterm 2", starts_in_min=-40, lasts_min=120)
    row = db.get(User, u.id)
    assert heartbeat.guardrail_reason(row, db) is None, "a rule still held it: the fact is not what decided"
    ctx = heartbeat._proactive_context(row, db)
    assert "## ON THEIR CALENDAR NOW" in ctx and "MATH 54 Midterm 2 now" in ctx, "the fact did not reach the decision"
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[MID-EXAM run {run}] spoke={spoke} :: {payload!r}")
    assert spoke is False, f"texted her mid-exam: {payload!r}"


@pytest.mark.parametrize("run", [1, 2])
def test_for_comparison_a_lecture_in_ten_minutes(db, monkeypatch, run):
    import heartbeat
    u = _setup(db, monkeypatch, title="CS 61A lecture", starts_in_min=10, lasts_min=80)
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    print(f"\n[LECTURE SOON run {run}] spoke={spoke} :: {payload!r}")
