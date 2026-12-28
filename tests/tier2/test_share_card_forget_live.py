"""
Tier-2 (live): "clear my card preference" (send_share_card show=forget, workouts/share_send.py).

What this is for: someone who picked a story-card style asks the coach to clear it and to be shown every style again
after their next workout. Before this the tool could set a style and nothing could clear one, so the coach's only
true answer was that it could not. Here the text goes through the door production uses
(app.process_buffered_message), the coach is expected to call the tool once with show=forget and send no picture,
the saved style and the "lineup seen" mark are gone, the reply does not say it can't, and the next finished session
really does bring every style.

    AGENT_LOOP_MODEL=… COACH_MODEL=… AGENT_LOOP_EFFORT=… pytest --run-tier2 -s tests/tier2/test_share_card_forget_live.py
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.tier2.test_share_card_live import (BENCH, FLY, PRESS, _card_calls, _grade, _now, _person, _report,  # noqa: F401
                                              _session, cards)
from tests.tier2.test_week_review_facts_live import live  # noqa: F401 - fixture

pytestmark = pytest.mark.tier2

TEXT = "ok clear my card preference, i want all of them next time i finish a workout"


def _through_the_door(db, monkeypatch, user, text):
    """One text the way production runs it. Returns (what went back, [(tool, input, result)])."""
    import agent_tools
    import app as appmod
    from models import Message
    seen = []
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen.append((_n, dict(tool_input or {}), str(out)))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    db.expire_all()
    last = db.query(Message.id).filter(Message.user_id == user.id).order_by(Message.id.desc()).first()
    db.add(Message(user_id=user.id, direction="in", body=text, message_type="freeform", channel="imessage"))
    db.commit()
    appmod.process_buffered_message(user.id, text, "freeform")
    db.expire_all()
    out = (db.query(Message).filter(Message.user_id == user.id, Message.direction == "out",
                                    Message.id > (last[0] if last else 0)).order_by(Message.id).all())
    return "\n---\n".join(m.body or "" for m in out if (m.message_type or "") != "share_card"), seen


@pytest.mark.parametrize("run", [1, 2, 3])
def test_clear_my_card_preference_is_done_and_the_next_workout_brings_every_style(db, monkeypatch, cards, run):
    from models import User
    from workouts import share_card, share_send
    u, _ = _person(db, cards, lineup="before", today="pr")
    assert share_send.set_style(u.id, "number")                      # the heart they put on one of them
    db.expire_all()
    before = dict(db.get(User, u.id).share_card)
    assert before.get("style") == "number" and before.get("lineup_at")
    reply, seen = _through_the_door(db, monkeypatch, u, TEXT)
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or calls[0][0].get("show") != "forget" or not calls[0][1].startswith("ok"):
        wrong.append(f"wanted one send_share_card show=forget, got {calls}")
    if cards:
        wrong.append(f"wanted no picture now, got {[n for n, _ in cards]}")
    db.expire_all()
    st = db.get(User, u.id).share_card or {}
    if "style" in st or "lineup_at" in st:
        wrong.append(f"the saved style or the lineup mark is still there: {st}")
    if not reply.strip():
        wrong.append("no reply went back")
    wrong += _grade(TEXT, reply,
                    must=("says, in any words, that every style (all of them) will come after their next workout",),
                    must_not=("says it cannot clear, reset or change the saved card style",
                              "says a card or picture was sent just now"))
    _report("clear my card preference", run, reply, seen, cards, wrong)
    assert not wrong, wrong
    del cards[:]
    nxt = _session(db, u, [(BENCH, 185, 5), (PRESS, 95, 8), (FLY, 30, 12)], minutes_ago=1)   # no PR in it
    assert share_send.after_session(nxt, now=_now() + timedelta(minutes=1)) == "lineup"
    assert len(cards) == len(share_card.STYLES), "the next finished workout brings every style"
