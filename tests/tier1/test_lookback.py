"""The look-back after a conversation goes quiet (build plan step 5.3).

In the middle of a conversation the coach is answering the last text. Promises get made in passing
("I'll check in tomorrow", "ok I'll go at 7") and nobody writes them down. Once the conversation has
been quiet for a while, one cheap pass reads it back and keeps the ledger true: it can open a
commitment, close one, or set its own follow-up. That is all it can do.

  - once per conversation: after the quiet gap, and not again until they have texted again
  - it cannot send: no send tool in its set, and any text it writes is thrown away
  - every write is logged
  - a cost cap: a few passes a day per person, a few rounds per pass, nothing for a one-word exchange
Behind LOOKBACK_ENABLED (and it needs the ledger, COMMITMENTS_ENABLED).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import config
from tests.factories import make_user


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", True)
    monkeypatch.setattr(config, "LOOKBACK_ENABLED", True)


def _text(t="nothing to change"):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=t)], stop_reason="end_turn", usage=None)


def _use(name, args, n=1):
    return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id=f"tu{n}", name=name, input=args)],
                           stop_reason="tool_use", usage=None)


@pytest.fixture
def model(monkeypatch):
    """The pass's model, scripted: a list of responses handed out in order (the last one repeats)."""
    import lookback
    box = {"script": [_text()], "calls": []}

    def _create(**kw):
        box["calls"].append(kw)
        i = min(len(box["calls"]) - 1, len(box["script"]) - 1)
        return box["script"][i]
    monkeypatch.setattr(lookback, "_create", _create)
    return box


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Riley", user_timezone="America/Los_Angeles")
    kw.update(over)
    return make_user(db, **kw)


def _msg(db, user, direction, body, minutes_ago, message_type="freeform"):
    from models import Message
    db.add(Message(user_id=user.id, direction=direction, body=body, message_type=message_type,
                   created_at=_utcnow() - timedelta(minutes=minutes_ago)))
    db.commit()


def _conversation(db, user, ended_minutes_ago=60):
    _msg(db, user, "in", "ok ill do the meal prep sunday night, can u check in monday about it", ended_minutes_ago + 4)
    _msg(db, user, "out", "Sounds good. I'll check in Monday.", ended_minutes_ago + 3)
    _msg(db, user, "in", "bet", ended_minutes_ago)


def _rows(db, user):
    from models import Commitment
    db.expire_all()
    return db.query(Commitment).filter(Commitment.user_id == user.id).order_by(Commitment.id).all()


def _outbound(db, user):
    from models import Message
    db.expire_all()
    return db.query(Message).filter(Message.user_id == user.id, Message.direction == "out").count()


def test_it_runs_once_after_the_conversation_goes_quiet(db, model):
    import lookback
    u = _user(db)
    _conversation(db, u)
    assert lookback.sweep() == 1 and len(model["calls"]) == 1
    assert lookback.sweep() == 0 and lookback.sweep(_utcnow() + timedelta(hours=3)) == 0     # same conversation: never again
    assert len(model["calls"]) == 1
    # they text again, it goes quiet again: one more pass, for the new part only
    _msg(db, u, "in", "did the prep, six boxes", 0)
    assert lookback.sweep(_utcnow() + timedelta(minutes=10)) == 0                            # still live
    assert lookback.sweep(_utcnow() + timedelta(hours=1)) == 1
    said = model["calls"][-1]["messages"][0]["content"]
    assert "six boxes" in said and "ill do the meal prep sunday night" not in said


def test_not_while_they_are_still_talking(db, model):
    import lookback
    u = _user(db)
    _conversation(db, u, ended_minutes_ago=5)
    assert lookback.sweep() == 0 and model["calls"] == []


def test_a_text_the_coach_started_does_not_make_a_conversation(db, model):
    import lookback
    u = _user(db)
    _msg(db, u, "out", "Morning. Legs today at 5.", 90, message_type="heartbeat")
    assert lookback.sweep() == 0 and model["calls"] == []


def test_it_can_open_and_close_commitments_and_every_write_is_logged(db, model, caplog):
    import commitments
    import lookback
    u = _user(db)
    old = commitments.open_(u.id, "user", "weigh in on friday morning")
    _conversation(db, u)
    _msg(db, u, "in", "weighed in this morning btw, 171", 65)
    model["script"] = [
        _use("open_commitment", {"who": "coach", "what": "check in about the meal prep", "in_minutes": 1440,
                                 "said": "I'll check in Monday"}, 1),
        _use("close_commitment", {"id": f"c{old['id']}", "outcome": "weighed in, 171", "said": "weighed in this morning btw, 171"}, 2),
        _text("done"),
    ]
    with caplog.at_level(logging.INFO):
        assert lookback.sweep() == 1
    rows = _rows(db, u)
    assert [(r.who, r.status) for r in rows] == [("user", "done"), ("coach", "open")]
    assert rows[1].source == "lookback"
    writes = [r.getMessage() for r in caplog.records if "LOOKBACK_WRITE" in r.getMessage()]
    assert len(writes) == 2 and "open_commitment" in writes[0] and "close_commitment" in writes[1]
    # the pass was shown the conversation and what is already open
    first = model["calls"][0]
    assert "check in monday" in first["messages"][0]["content"] and "weigh in on friday morning" in first["messages"][0]["content"]


def test_it_cannot_send_anything(db, model, sms_capture):
    import lookback
    u = _user(db)
    _conversation(db, u)
    names = {t["name"] for t in lookback.tools()}
    assert names == {"open_commitment", "close_commitment"}
    before = _outbound(db, u)
    model["script"] = [_use("send_text", {"text": "hey just checking in"}, 1),
                       _use("send_poll", {"title": "did you go?"}, 2),
                       _text("Hey Riley, how did the prep go?")]
    assert lookback.sweep() == 1
    assert _outbound(db, u) == before and sms_capture == []               # a tool it does not have is refused; its text goes nowhere
    assert {t["name"] for t in model["calls"][0]["tools"]} == names


def test_a_pass_stops_after_a_few_rounds(db, model):
    import lookback
    u = _user(db)
    _conversation(db, u)
    model["script"] = [_use("open_commitment", {"who": "user", "what": f"thing number {i} they said"}, i) for i in range(20)]
    assert lookback.sweep() == 1
    assert len(model["calls"]) == lookback.MAX_ROUNDS
    assert len(_rows(db, u)) <= lookback.MAX_ROUNDS


def test_a_few_passes_a_day_at_most(db, model):
    import lookback
    u = _user(db)
    # Mid-morning Pacific, so the six hours below stay inside one local day. With the real clock this test failed
    # every evening after about 6pm PT: the loop crossed their midnight and the daily count started again.
    now = _utcnow().replace(hour=18, minute=0, second=0, microsecond=0)
    ran = 0
    for i in range(lookback.MAX_PER_DAY + 3):
        _msg(db, u, "in", f"another thing i wanted to tell you number {i}", 0)
        from models import Message
        db.query(Message).filter(Message.user_id == u.id, Message.body.like(f"%number {i}")).update(
            {"created_at": now + timedelta(minutes=i * 60)})
        db.commit()
        ran += lookback.sweep(now + timedelta(minutes=i * 60 + 50))
    assert ran == lookback.MAX_PER_DAY


def test_a_one_word_exchange_is_not_worth_a_pass(db, model):
    import lookback
    u = _user(db)
    _msg(db, u, "in", "ok", 60)
    assert lookback.sweep() == 0 and model["calls"] == []
    assert lookback.sweep() == 0                                          # and it is not looked at again


def test_a_failed_pass_is_not_retried_forever(db, monkeypatch):
    import lookback
    u = _user(db)
    _conversation(db, u)
    calls = []

    def boom(**kw):
        calls.append(1)
        raise RuntimeError("model down")
    monkeypatch.setattr(lookback, "_create", boom)
    assert lookback.sweep() == 0 and lookback.sweep() == 0
    assert len(calls) == 1


def test_switched_off_or_without_the_ledger_nothing_runs(db, model, monkeypatch):
    import lookback
    u = _user(db)
    _conversation(db, u)
    monkeypatch.setattr(config, "LOOKBACK_ENABLED", False)
    assert lookback.sweep() == 0
    monkeypatch.setattr(config, "LOOKBACK_ENABLED", True)
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", False)
    assert lookback.sweep() == 0 and model["calls"] == []


def test_it_cannot_close_the_coachs_own_promise(db, model, caplog):
    """Simulated 2026-12-05: a 9 pm check-in the coach never made was closed by the look-back as done."""
    import commitments
    import lookback
    u = _user(db)
    mine = commitments.open_(u.id, "coach", "check in on how the day went food wise")
    _conversation(db, u)
    model["script"] = [_use("close_commitment", {"id": f"c{mine['id']}", "outcome": "day ended, carries to tomorrow"}, 1), _text("none")]
    assert lookback.sweep() == 1
    assert _rows(db, u)[0].status == "open"
    result = model["calls"][1]["messages"][-1]["content"][0]["content"]
    assert result.startswith("error:") and "coach" in result


# ── production, 2026-12-05 03:48 PT, first sweep ─────────────────────────────
# A user had told the coach to back off and asked for fewer texts. The look-back opened "follow up on how the
# alumni house thing went (never answered)" for the next morning: a question the coach had asked in passing.

def test_it_only_writes_down_what_was_actually_said_and_must_quote_it(db, model):
    import lookback
    u = _user(db)
    _conversation(db, u)                       # they: "ill do the meal prep sunday night, can u check in monday about it" / coach: "I'll check in Monday."
    model["script"] = [
        _use("open_commitment", {"who": "coach", "what": "follow up on how the alumni house thing went", "in_minutes": 600}, 1),
        _use("open_commitment", {"who": "coach", "what": "follow up on the alumni house thing", "in_minutes": 600,
                                 "said": "how was the alumni house thing"}, 2),
        _use("open_commitment", {"who": "coach", "what": "check in about the meal prep", "in_minutes": 1440,
                                 "said": "I'll check in Monday"}, 3),
        _use("open_commitment", {"who": "user", "what": "meal prep on sunday night", "in_minutes": 2000,
                                 "said": "ill do the meal prep sunday night"}, 4),
    ]
    assert lookback.sweep() == 1
    rows = _rows(db, u)
    assert [(r.who, r.what) for r in rows] == [("coach", "check in about the meal prep"), ("user", "meal prep on sunday night")]
    refused = model["calls"][1]["messages"][-1]["content"][0]["content"]
    assert refused.startswith("error:") and "quote" in refused
    not_said = model["calls"][2]["messages"][-1]["content"][0]["content"]
    assert not_said.startswith("error:") and "not in the conversation" in not_said


def test_a_question_the_coach_asked_is_not_a_promise(db, model):
    """The quote exists, but it is a question, not the coach saying it will come back."""
    import lookback
    u = _user(db)
    _msg(db, u, "in", "going to the alumni house thing tonight, should be fun", 70)
    _msg(db, u, "out", "how was the alumni house thing", 60)
    model["script"] = [_use("open_commitment", {"who": "coach", "what": "follow up on the alumni house thing", "in_minutes": 600,
                                                "said": "how was the alumni house thing"}, 1), _text("none")]
    assert lookback.sweep() == 1
    assert _rows(db, u) == []
    assert "not a promise" in model["calls"][1]["messages"][-1]["content"][0]["content"]


def test_nothing_for_someone_who_asked_for_fewer_texts(db, model):
    import lookback
    u = _user(db, checkin_level="less")
    _conversation(db, u)
    assert lookback.sweep() == 0 and model["calls"] == []


def test_a_plan_nobody_mentioned_again_stays_open(db, model):
    """Production 2026-12-08 (user 110): "i also sign up for barre class … from 6:30 to 7:30". That night's recap, the
    coach's own, left the class out. The pass closed it: "didn't happen; day recap shows upper workout + incline walk
    instead, no mention of barre". Their plan closes on their word, and it has to be quoted."""
    import commitments
    import lookback
    u = _user(db)
    barre = commitments.open_(u.id, "user", "barre class 6:30-7:30pm")
    _msg(db, u, "in", "I ate it! Let's recap today", 70)
    _msg(db, u, "out", "You did upper and the 30-minute incline walk, and you logged everything, treats included.", 69)
    model["script"] = [
        _use("close_commitment", {"id": f"c{barre['id']}", "outcome": "didn't happen; no mention of barre", "dropped": True}, 1),
        _use("close_commitment", {"id": f"c{barre['id']}", "outcome": "didn't happen", "dropped": True,
                                  "said": "You did upper and the 30-minute incline walk"}, 2),
        _text("none"),
    ]
    assert lookback.sweep() == 1
    assert [(r.what, r.status) for r in _rows(db, u)] == [("barre class 6:30-7:30pm", "open")]
    no_quote = model["calls"][1]["messages"][-1]["content"][0]["content"]
    assert no_quote.startswith("error:") and "it is still open: leave it" in no_quote
    coach_words = model["calls"][2]["messages"][-1]["content"][0]["content"]
    assert coach_words.startswith("error:") and "not something they said" in coach_words


def test_the_pass_is_told_silence_is_not_an_answer():
    import lookback
    assert "silence is not an answer" in lookback.SYSTEM and "is not evidence of what they did" in lookback.SYSTEM
    closer = [t for t in lookback.tools() if t["name"] == "close_commitment"][0]
    assert "said" in closer["input_schema"]["required"]
    import commitments
    assert "said" not in commitments.CLOSE_COMMITMENT_TOOL["input_schema"]["properties"]      # the coach's own tool is unchanged
