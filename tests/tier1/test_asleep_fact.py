"""How long they have been quiet, for the coach's check-ins in the small hours (asleep_fact.py).

Production 2026-12-08 (user 42): "Have you eaten anything today?" at 2:13 am, inside his stated waking hours (sleep
4 am), after eighteen hours without a word from him. A fact for the coach, never a block.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

LA = "America/Los_Angeles"


def _utc(y, mo, d, h, mi=0):
    from zoneinfo import ZoneInfo
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(LA)).astimezone(timezone.utc).replace(tzinfo=None)


TUE_0213 = _utc(2026, 12, 8, 2, 13)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "PROBABLY_ASLEEP_FACT_ENABLED", True)


def _him(db, last_in, outs=()):
    from models import Message
    u = make_user(db, onboarding_step=3, user_timezone=LA, wake_time="13:00", sleep_time="04:00")
    db.add(Message(user_id=u.id, direction="in", body="At like 5 and 8 pm", message_type="freeform", created_at=last_in))
    for i, t in enumerate(outs):
        db.add(Message(user_id=u.id, direction="out", body=f"reminder {i}", message_type="reminder", created_at=t))
    db.commit()
    return u


def test_his_2am_check_in_gets_the_fact(db, on):
    import asleep_fact
    mon_0749 = _utc(2026, 12, 7, 7, 49)
    u = _him(db, mon_0749, outs=[mon_0749 + timedelta(hours=h) for h in (3, 4, 9, 12)])
    text = asleep_fact.block(db, u, TUE_0213)
    assert text.startswith("## PROBABLY ASLEEP (code-computed; your call)")
    assert "It is 2:13 am for them. Their last text was at 7:49 am Monday, 18 hours ago." in text
    assert "4 texts from you since then got no answer." in text
    assert "Their stated bedtime is 4:00 am, so their quiet hours have not started" in text
    assert "Unless it cannot wait, hold it for the morning." in text


def test_someone_who_texted_forty_minutes_ago_at_1am_gets_nothing(db, on):
    import asleep_fact
    u = _him(db, TUE_0213 - timedelta(minutes=40))
    assert asleep_fact.block(db, u, TUE_0213) is None


@pytest.mark.parametrize("hour", [21, 23, 5, 9, 14])
def test_outside_the_small_hours_nothing(db, on, hour):
    import asleep_fact
    now = _utc(2026, 12, 8, hour, 13)
    u = _him(db, now - timedelta(hours=18))
    assert asleep_fact.block(db, u, now) is None


def test_someone_who_never_texted_gets_nothing(db, on):
    import asleep_fact
    u = make_user(db, onboarding_step=3, user_timezone=LA)
    assert asleep_fact.block(db, u, TUE_0213) is None


def test_switched_off_it_is_logged_and_not_shown(db, monkeypatch, caplog):
    import logging
    import asleep_fact
    monkeypatch.setattr(config, "PROBABLY_ASLEEP_FACT_ENABLED", False)
    u = _him(db, _utc(2026, 12, 7, 7, 49))
    with caplog.at_level(logging.INFO):
        assert asleep_fact.block(db, u, TUE_0213) is None
    assert f"ASLEEP_FACT_SHADOW user={u.id} local=02:13 quiet_h=18.4" in caplog.text


def test_it_reaches_the_check_in_context(db, on, monkeypatch):
    import asleep_fact
    import heartbeat
    from models import User
    u = _him(db, _utc(2026, 12, 7, 7, 49))
    monkeypatch.setattr(asleep_fact, "block", lambda session, user, now=None: "## PROBABLY ASLEEP (code-computed; your call)\nx")
    ctx = heartbeat._proactive_context(db.get(User, u.id), db)
    assert "## PROBABLY ASLEEP (code-computed; your call)" in ctx
