"""
Per-user reply hold (config.REPLY_HOLD_USER_IDS).

Live 2026-12-02 23:25-23:33 PT, user 101: she asked "What's ur main feature", the setup flow
answered and went straight to its next form question, and the founder then answered her by
hand from the admin console. Her next text would have gone back through the setup flow and
been answered over him. There was no way to stop automatic replies for one person.

On the list: the text is logged and nothing answers it. Off the list: unchanged.
"""

from __future__ import annotations

import logging


def _rows(db, user_id, direction):
    from models import Message
    db.expire_all()
    return db.query(Message).filter(Message.user_id == user_id, Message.direction == direction).order_by(Message.id).all()


def test_a_held_users_text_is_logged_and_never_answered(db, driver, anthropic_stub, monkeypatch, caplog):
    import app
    import config
    from tests.factories import make_user

    def never(*a, **k):
        raise AssertionError("a held user reached the model")
    monkeypatch.setattr(app, "run_agent_loop", never)
    for step in (2, 3):                                   # mid-setup (the live case) and fully set up
        user = make_user(db, onboarding_step=step)
        monkeypatch.setattr(config, "REPLY_HOLD_USER_IDS", frozenset({user.id}))
        with caplog.at_level(logging.INFO):
            replies = driver.send(user, "i want to be able to do a pull up by may")
            replies += driver.send(user, "ok")            # a bare ack gets no tapback path either
        assert replies == []
        assert [m.body for m in _rows(db, user.id, "in")] == ["i want to be able to do a pull up by may", "ok"]
        assert _rows(db, user.id, "out") == []
        assert any("REPLY_HELD user=%s" % user.id in r.getMessage() for r in caplog.records)


def test_a_turn_buffered_before_the_hold_is_dropped_at_the_flush(db, sms_capture, monkeypatch, caplog):
    import app
    import config
    from tests.factories import make_user

    user = make_user(db)
    monkeypatch.setattr(config, "REPLY_HOLD_USER_IDS", frozenset({user.id}))
    monkeypatch.setattr(app, "run_agent_loop", lambda *a, **k: (_ for _ in ()).throw(AssertionError("reached the model")))
    with caplog.at_level(logging.INFO):
        app.process_buffered_message(user.id, "what should i eat", "freeform")
    assert sms_capture == [] and _rows(db, user.id, "out") == []
    assert any("REPLY_HELD_AT_FLUSH" in r.getMessage() for r in caplog.records)


def test_stop_still_works_for_a_held_user(db, driver, monkeypatch):
    import config
    from tests.factories import make_user

    user = make_user(db)
    monkeypatch.setattr(config, "STOP_OPTOUT_ENABLED", True)
    monkeypatch.setattr(config, "REPLY_HOLD_USER_IDS", frozenset({user.id}))
    assert len(driver.send(user, "STOP")) == 1            # the opt-out confirmation is never held
    driver.send(user, "STOP")
    db.expire_all()
    from models import User
    assert db.get(User, user.id).opted_out is True


def test_everyone_else_is_answered_as_before(db, driver, monkeypatch):
    import app
    import config
    from tests.factories import make_user

    held, other = make_user(db), make_user(db)
    monkeypatch.setattr(config, "REPLY_HOLD_USER_IDS", frozenset({held.id}))
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    called = []
    monkeypatch.setattr(app, "run_agent_loop", lambda *a, **k: called.append(1) or (_ for _ in ()).throw(RuntimeError("stub")))
    assert driver.send(other, "what should i eat for lunch?") != []      # the safe line: the turn ran
    assert called and driver.send(held, "hello?") == []


def test_the_list_is_empty_unless_set():
    import config
    assert isinstance(config.REPLY_HOLD_USER_IDS, frozenset)
    import os
    if not os.getenv("REPLY_HOLD_USER_IDS"):
        assert config.REPLY_HOLD_USER_IDS == frozenset()
