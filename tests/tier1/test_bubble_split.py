"""
Voice rewrite (2026-09-15): a coach reply with `---` sends as separate bubbles on
BOTH channels; typing-speed delay between them; cap 3; failover intact.
"""

from __future__ import annotations

import pytest

from tests.factories import make_user


def test_split_bubbles_cap_and_fold():
    from sms import split_bubbles
    assert split_bubbles("a --- b") == ["a", "b"]
    assert split_bubbles("just one") == ["just one"]
    assert split_bubbles("a --- b --- c --- d --- e") == ["a", "b", "c\n\nd\n\ne"]   # cap 3, extras fold
    assert split_bubbles("  ---  a  ---  ") == ["a"]                                   # empty parts dropped


def test_bubble_delay_scales_with_length(monkeypatch):
    import config
    from sms import bubble_delay
    monkeypatch.setattr(config, "BUBBLE_PAUSE_MIN_S", 0.5)
    monkeypatch.setattr(config, "BUBBLE_PAUSE_MAX_S", 1.75)
    monkeypatch.setattr(config, "BUBBLE_PAUSE_CHARS_PER_S", 50.0)
    assert bubble_delay("go") == 0.5
    assert bubble_delay("x" * 500) == 1.75
    assert bubble_delay("x" * 50) == 1.0


def test_bubble_delay_is_tunable_and_never_inverted(monkeypatch):
    import config
    from sms import bubble_delay
    monkeypatch.setattr(config, "BUBBLE_PAUSE_MIN_S", 1.0)
    monkeypatch.setattr(config, "BUBBLE_PAUSE_MAX_S", 3.5)
    monkeypatch.setattr(config, "BUBBLE_PAUSE_CHARS_PER_S", 25.0)
    assert bubble_delay("go") == 1.0 and bubble_delay("x" * 500) == 3.5      # the old pacing, by env
    monkeypatch.setattr(config, "BUBBLE_PAUSE_MAX_S", 0.2)                   # max under min: min wins
    assert bubble_delay("x" * 500) == 1.0


def test_imessage_sends_each_bubble_separately(db, monkeypatch):
    import config, sms
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://s.test:8080")
    monkeypatch.setattr(sms.time, "sleep", lambda *_: None)
    sent = []
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: (sent.append((body, reply_to)), f"pm-{len(sent)}")[1])
    user = make_user(db, preferred_channel="imessage")
    sid = sms.send_sms(user.phone, "damn ok --- u eat yet", user_id=user.id, message_type="freeform", reply_to_sid="spc-q")
    assert [b for b, _ in sent] == ["damn ok", "u eat yet"]
    assert sent[0][1] == "spc-q" and sent[1][1] is None       # threaded on the first bubble only
    assert sid == "pm-1"                                        # returns the first bubble's id
    from models import get_session, Message
    s = get_session()
    try:
        rows = s.query(Message).filter_by(user_id=user.id, direction="out", channel="imessage").order_by(Message.id).all()
        assert [r.body for r in rows] == ["damn ok", "u eat yet"] and all(r.delivery_status == "sent" for r in rows)
    finally:
        s.close()


def test_imessage_first_bubble_failure_falls_the_whole_message_over_to_sms(db, monkeypatch, sms_capture):
    import config, sms
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://s.test:8080")

    def _boom(phone, body, reply_to=None):
        raise RuntimeError("sidecar /send 502: down")
    monkeypatch.setattr(sms, "_send_imessage", _boom)
    from models import User
    user = make_user(db, preferred_channel="imessage")
    sms.send_sms(user.phone, "bubble one --- bubble two", user_id=user.id, message_type="freeform")
    # SMS fallover carries the FULL message (bubbles rejoined by the SMS splitter)
    assert [b for _, b in sms_capture] == ["bubble one", "bubble two"]
    db.expire_all()
    assert db.get(User, user.id).channel_failed_over is True


def test_imessage_later_bubble_failure_keeps_the_earlier_ones(db, monkeypatch, sms_capture):
    import config, sms
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://s.test:8080")
    monkeypatch.setattr(sms.time, "sleep", lambda *_: None)
    calls = []

    def _second_fails(phone, body, reply_to=None):
        calls.append(body)
        if len(calls) == 2:
            raise RuntimeError("bubble 2 down")
        return f"pm-{len(calls)}"
    monkeypatch.setattr(sms, "_send_imessage", _second_fails)
    from models import User
    user = make_user(db, preferred_channel="imessage")
    sid = sms.send_sms(user.phone, "one --- two", user_id=user.id, message_type="freeform")
    assert sid == "pm-1" and sms_capture == []                       # no SMS fallover on a late bubble
    db.expire_all()
    assert db.get(User, user.id).channel_failed_over is False        # breaker not tripped


def test_bubble_pause_defaults_are_the_short_ones():
    """2026-12-17: the pause between bubbles of one reply is 150 chars/s in [0.25, 0.75] unless an env var says otherwise
    (it was 50 chars/s in [0.5, 1.75]: 1.5s of every 2.9s gap between bubbles)."""
    import os
    import config
    if any(os.getenv(k) for k in ("BUBBLE_PAUSE_MIN_S", "BUBBLE_PAUSE_MAX_S", "BUBBLE_PAUSE_CHARS_PER_S")):
        return
    from sms import bubble_delay
    assert (config.BUBBLE_PAUSE_MIN_S, config.BUBBLE_PAUSE_MAX_S, config.BUBBLE_PAUSE_CHARS_PER_S) == (0.25, 0.75, 150.0)
    assert bubble_delay("Ok.") == 0.25 and bubble_delay("x" * 400) == 0.75 and bubble_delay("x" * 75) == 0.5


def test_a_br_on_its_own_line_is_the_part_boundary_it_stood_for():
    """Production 2026-12-24, user 110: the person read "<br>" between two parts of a food log."""
    from sms import _imessage_body, split_bubbles
    said = "That covers most of your protein before 1pm.\n\n<br>\n\nNote: you'd land in your range tonight."
    assert split_bubbles(said) == ["That covers most of your protein before 1pm.", "Note: you'd land in your range tonight."]
    assert _imessage_body(said) == "That covers most of your protein before 1pm.\n\nNote: you'd land in your range tonight."
    for tag in ("<br/>", "<BR />", "  <br>  "):
        assert split_bubbles(f"a\n{tag}\nb") == ["a", "b"]
    assert split_bubbles("use a <br> tag in html") == ["use a <br> tag in html"]      # inside a sentence: their words, left alone
