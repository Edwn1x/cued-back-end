"""Two things from the review of the old PRs #343 and #399 (2026-12-22), and what the founder decided on each.

1. A text the team typed by hand reads to the coach as "Coach: ...", like its own. A trial on the founder's number
   marked those texts "[typed by the team in your voice]"; with the mark, a person who asked whether a real person
   wrote a text was told someone on the team did. Founder, 2026-12-26: "we're not making this change". The mark is
   gone, for every number.
2. Someone with Google Health connected was told the watch was "NOT READY YET", because the switch that offers it to
   new people was off. Founder, same day: "the connected watch one yes". Connected reads as ready, for everyone.
"""
from __future__ import annotations

from datetime import datetime, timezone

import config
from tests.factories import make_user


def _out(db, user, body, message_type):
    from models import Message
    m = Message(user_id=user.id, direction="out", body=body, message_type=message_type, channel="imessage",
                created_at=datetime.now(timezone.utc).replace(tzinfo=None))
    db.add(m)
    db.commit()
    return m


def test_a_text_the_team_typed_reads_as_the_coachs_own_on_every_number(db, monkeypatch):
    from agent_loop import build_loop_context
    listed, other = make_user(db, onboarding_step=3), make_user(db, onboarding_step=3)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({listed.id}))
    for u in (listed, other):
        _out(db, u, "Logged your oats this morning.", "freeform")
        _out(db, u, "Sorry about that, here is the chart you asked for.", "admin")
        ctx = build_loop_context(u, db)
        assert "Coach: Logged your oats this morning." in ctx
        assert "Coach: Sorry about that, here is the chart you asked for." in ctx
        assert "typed by the team" not in ctx


def _status(user, db, cap_id):
    import capability_index as ci
    return ci.status(next(r for r in ci.ROWS if r["id"] == cap_id), user, db)


def test_a_connected_watch_reads_as_ready_for_anyone_while_it_is_not_offered_to_new_people(db, monkeypatch):
    from models import Integration
    monkeypatch.setattr(config, "GOOGLE_HEALTH_ENABLED", True)
    monkeypatch.setattr(config, "GOOGLE_HEALTH_OFFER_ENABLED", False)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset())        # nobody is on the trial list
    linked = make_user(db, onboarding_step=3)
    db.add(Integration(user_id=linked.id, provider="google_health", status="connected"))
    db.commit()
    other = make_user(db, onboarding_step=3)
    assert _status(linked, db, "wearable") == ("ready", "")
    assert _status(other, db, "wearable")[0] == "not_ready"
    monkeypatch.setattr(config, "GOOGLE_HEALTH_ENABLED", False)              # switched off for everyone
    assert _status(linked, db, "wearable")[0] == "not_ready"


def test_the_trial_switch_is_gone():
    import trial
    assert not hasattr(config, "TEAM_TEXTS_AND_WATCH_STATUS_ENABLED")
    assert "TEAM_TEXTS_AND_WATCH_STATUS_ENABLED" not in trial.SWITCHES
