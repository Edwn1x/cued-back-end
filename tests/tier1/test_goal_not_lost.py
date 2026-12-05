"""A goal that was talked about is not lost (GOAL_NOT_LOST_ENABLED).

Simulated 2026-12-05 (simulated user, not evidence of how a real user would respond), three days, 43 texts:

    Cued:  I'd aim at the end of April, April 30. That's 16 weeks ... Does that work as the target?
    Casey: yeah sure
    Casey: wait can i get a workout card tho

Setup ended early in code (they asked for a workout), so no coach turn ran that could save the goal. Nothing was
on file. The invite for people with no goal then rode on the next two conversations they opened ("write me a
launch video script", "wait sorry got busy"); the coach rightly said nothing about a goal on either, both counted
as showings, and the invite rested for two weeks. A person who had agreed to a goal had none.

Two things, both off until the switch is on:
  - a yes to a target proposed during setup is carried to their next text, where the coach saves it
  - the invite counts as shown only when the coach actually raised it
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

PROPOSAL = ("Five hours is probably most of the energy problem, so sleep is likely where we start. I'd aim at the end "
            "of April, April 30. That's 16 weeks. Does that work as the target?")
YES = "yeah sure\nwait can i get a workout card tho"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    import goal_invite as gi
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)
    monkeypatch.setattr(config, "GOAL_INVITE_ENABLED", True)
    monkeypatch.setattr(config, "GOAL_NOT_LOST_ENABLED", True)
    monkeypatch.setattr(gi, "_PENDING", {})


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Casey", user_timezone="America/Los_Angeles", calorie_target=1950, protein_target=92,
              created_at=_now() - timedelta(days=3))
    kw.update(over)
    return make_user(db, **kw)


def _row(db, user):
    from models import User
    db.expire_all()
    return db.get(User, user.id)


def _said(db, user, text="had a burrito bowl", ago=timedelta(seconds=5)):
    from models import Message
    db.add(Message(user_id=user.id, direction="in", body=text, message_type="freeform", created_at=_now() - ago))
    db.commit()


# ── a yes from setup is carried ───────────────────────────────────────────────

def test_a_yes_to_a_proposed_target_is_kept_when_setup_ends_early(db):
    import goal_invite as gi
    u = _user(db)
    assert gi.carry_from_setup(u.id, PROPOSAL, YES) is True
    block = gi.carry_block(_row(db, u))
    assert block.startswith("## THEIR GOAL: AGREED IN SETUP, NOT SAVED YET")
    assert "April 30" in block and "yeah sure" in block and "set_goal NOW" in block and "Do not ask them again" in block
    assert "Never say or imply you don't know their goal" in block


@pytest.mark.parametrize("coach,them", [
    ("What does getting healthier actually look like for you a few months from now?", "like idk just be healthier"),  # nothing proposed
    (PROPOSAL, "wait can i get a workout card tho"),                       # no yes
    (PROPOSAL, "hmm idk that seems far"),                                  # not a yes
    ("Got it, I'd aim at April 30.", "yeah sure"),                         # not asked as a question
    (None, "yeah sure"), (PROPOSAL, ""),
])
def test_nothing_is_kept_when_nothing_was_agreed(db, coach, them):
    import goal_invite as gi
    u = _user(db)
    assert gi.carry_from_setup(u.id, coach, them) is False
    assert gi.carry_block(_row(db, u)) is None


def test_it_rides_on_their_next_reply_turns_in_place_of_the_invite_and_stops_once_the_goal_is_saved(db):
    import goal_invite as gi
    u = _user(db)
    gi.carry_from_setup(u.id, PROPOSAL, YES)
    _said(db, u, "ok whats the first workout")                              # seconds later: no conversation gap needed
    first = gi.for_reply_turn(_row(db, u), db)
    assert first.startswith("## THEIR GOAL: AGREED IN SETUP") and "MADE SPECIFIC" not in first
    row = _row(db, u)
    row.goal_record = {"destination": "have energy all day", "by": "2027-04-30", "status": "active", "history": [],
                       "week": {"text": "in bed by 12 four nights"}, "focus": ["sleep"]}
    db.commit()
    assert gi.for_reply_turn(_row(db, u), db) is None


def test_it_is_shown_three_times_at_most_and_for_a_week_at_most(db):
    import goal_invite as gi
    u = _user(db)
    gi.carry_from_setup(u.id, PROPOSAL, YES)
    assert [bool(gi.carry_block(_row(db, u))) for _ in range(4)] == [True, True, True, False]
    v = _user(db, phone="+15550009911")
    gi.carry_from_setup(v.id, PROPOSAL, YES)
    assert gi.carry_block(_row(db, v), now=_now() + timedelta(days=8)) is None


def test_the_early_exit_keeps_it(db, monkeypatch):
    """The real path: setup closing early because they asked for a workout, goal talk unfinished."""
    import goal_invite as gi
    import onboarding_agent as oa
    u = _user(db, onboarding_step=2)
    absorbed = oa.Absorbed(u, {}, {}, None, PROPOSAL, [("goal_talk", "the goal conversation")], YES)
    monkeypatch.setattr(oa, "close_state", lambda missing, msg, uid=None, *, strict=False: (True, [], True))
    monkeypatch.setattr(oa, "_build_completion_reaction", lambda *a, **k: "")
    monkeypatch.setattr(oa, "_complete_onboarding", lambda user_row, msg, *, early, reaction: True)
    assert oa.maybe_complete(absorbed, YES, system_prompt="x") is True
    assert (gi.state(_row(db, u)).get("carry") or {}).get("them", "").startswith("yeah sure")


def test_switched_off_nothing_is_kept(db, monkeypatch):
    import goal_invite as gi
    monkeypatch.setattr(config, "GOAL_NOT_LOST_ENABLED", False)
    u = _user(db)
    assert gi.carry_from_setup(u.id, PROPOSAL, YES) is False and gi.carry_block(_row(db, u)) is None


# ── the invite counts only when the coach raised it ───────────────────────────

@pytest.mark.parametrize("reply,was", [
    ("Here's a 60-second draft. --- Btw, you put down getting healthier when you signed up. Got a couple of minutes "
     "now to get specific about it, or should I check back later?", True),
    ("One thing: what does getting healthier actually look like for you a few months from now?", True),
    ("Yes. I'll aim for about 60 seconds unless you need a different length. --- What does the product do, and who's it for?", False),
    ("Here's a 60-second draft. I used [APP] for the name, so swap yours in.", False),
    ("That sucks.", False), ("", False), (None, False),
    ("Your goal is on the form already.", False),                          # mentions it, asks nothing
])
def test_what_counts_as_raising_it(reply, was):
    import goal_invite as gi
    assert gi.raised(reply) is was


def test_a_turn_where_the_coach_kept_quiet_does_not_use_up_the_invite(db):
    import goal_invite as gi
    u = _user(db, created_at=_now() - timedelta(days=40))
    for n in range(3):                                                     # three conversations, never the moment
        _said(db, u, "write me a launch video script")
        assert gi.for_reply_turn(_row(db, u), db), n
        assert gi.state(_row(db, u)).get("shown") in (None, [])            # not counted at show time
        gi.settle(u.id, "Yes. What does the product do, and who's it for?")
        from models import Message
        db.query(Message).filter(Message.user_id == u.id).update({"created_at": _now() - timedelta(hours=3)})
        db.commit()
    st = gi.state(_row(db, u))
    assert st.get("skipped") == 3 and not st.get("shown")
    _said(db, u, "hey")
    assert gi.due(db, _row(db, u), _now()) is True                         # still to come


def test_raised_twice_with_no_answer_it_rests_as_before(db):
    import goal_invite as gi
    from models import Message
    u = _user(db, created_at=_now() - timedelta(days=40))
    for _ in range(2):
        _said(db, u, "hey")
        assert gi.for_reply_turn(_row(db, u), db)
        gi.settle(u.id, "Hey. Got a couple of minutes now to get specific about the goal, or should I check back later?")
        db.query(Message).filter(Message.user_id == u.id).update({"created_at": _now() - timedelta(hours=3)})
        db.commit()
    assert len(gi.state(_row(db, u)).get("shown")) == 2
    _said(db, u, "hey")
    assert gi.due(db, _row(db, u), _now()) is False


def test_six_quiet_turns_rest_it_too(db):
    import goal_invite as gi
    from models import Message
    u = _user(db, created_at=_now() - timedelta(days=40))
    for _ in range(gi.SKIPS_PER_ROUND):
        _said(db, u, "ugh")
        assert gi.for_reply_turn(_row(db, u), db)
        gi.settle(u.id, "That sucks.")
        db.query(Message).filter(Message.user_id == u.id).update({"created_at": _now() - timedelta(hours=3)})
        db.commit()
    _said(db, u, "hey")
    assert gi.due(db, _row(db, u), _now()) is False
    assert gi.due(db, _row(db, u), _now() + timedelta(days=gi.REST_DAYS + 1)) is True


def test_an_answer_given_in_the_same_turn_is_not_also_counted_as_a_skip(db):
    import goal_invite as gi
    u = _user(db, created_at=_now() - timedelta(days=40))
    _said(db, u, "hey")
    assert gi.for_reply_turn(_row(db, u), db)
    gi.answer(u.id, "later", when_utc=_now() + timedelta(days=1))
    gi.settle(u.id, "Ok, tomorrow evening.")
    st = gi.state(_row(db, u))
    assert st.get("status") == "later" and not st.get("skipped")


def test_switched_off_a_showing_counts_when_shown_as_before(db, monkeypatch):
    import goal_invite as gi
    monkeypatch.setattr(config, "GOAL_NOT_LOST_ENABLED", False)
    u = _user(db, created_at=_now() - timedelta(days=40))
    _said(db, u, "hey")
    assert gi.for_reply_turn(_row(db, u), db)
    assert len(gi.state(_row(db, u)).get("shown")) == 1
    gi.settle(u.id, "That sucks.")                                         # nothing pending: no effect
    assert not gi.state(_row(db, u)).get("skipped")


def test_a_showing_left_behind_by_a_turn_with_no_text_is_not_settled_by_a_later_reply(db):
    import goal_invite as gi
    u = _user(db, created_at=_now() - timedelta(days=40))
    _said(db, u, "hey")
    assert gi.for_reply_turn(_row(db, u), db)
    gi._PENDING[u.id] = _now() - timedelta(minutes=20)                     # that turn ended in a tapback, no text
    gi.settle(u.id, "Got a couple of minutes now to get specific about the goal, or should I check back later?")
    st = gi.state(_row(db, u))
    assert not st.get("shown") and not st.get("skipped") and u.id not in gi._PENDING

