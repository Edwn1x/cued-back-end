"""One view of what went out to a person (went_out.py), and the "should we text now?" checks that read it.

Production 2026-12 (a made-up person stands in here): the nightly recap went at 9:06pm and, nine minutes later, a
follow-up asked "how did legs go?". The rule that stops a second unanswered text the coach started
(engagement_tracker.has_unanswered_proactive, three hours) knew check-ins, reminders, follow-ups and a few setup
steps; it did not know the nightly recap, the card after it, the Sunday review, a gym beat or a workout review.
Each check kept its own partial list of message types.

The checks, what each counted, and what each counts with SENT_VIEW_GATES_ENABLED on (off for everyone, on for the
trial list; off = exactly as before):

  anti-stack (heartbeat proactive_stack; through heartbeat.guardrail_reason also the nightly recap, the Sunday
  review, gym beats, the water offer, connect offers, the setup menu and a follow-up about their own plans):
      before  the last landed text, if its type is one of heartbeat, reminder, water_offer, task, connect_offer,
              connect_link, card_setup, poll, follow_up
      with it every text the coach started (went_out.counts_for_stack): adds nightly_recap and the progress card a
              recap job sent, sunday_review (and its card), workout_review, every gym beat, last_message,
              pings_stopped, reminder_checkin, reminders_held, onboarding_nudge, setup_menu, program_brief,
              poll_question. Still never: a reply, a card or poll a reply sent... (a poll always counts), a
              hand-typed text, a tapback, a standing water ping.
  one text per stretch of silence (checkin_person.held):
      before  person_page.UNASKED types less THEIR_OWN, since their last text, failed rows included
      with it texts the coach started, less what they set up themselves, that landed: adds a check-in sent as a
              poll, every gym beat, setup steps; a macros card counts only when a job sent it. The words the check-in
              is shown (silence_block) still count the old list.
  the last message (gone_quiet.due):
      before  every outbound since their last text except their reminders, tapbacks and failed texts included
      with it the same less tapbacks and texts that never landed. The number its text is written from is unchanged.

Not moved (each rations its own kind, or reads its own log, and says so where it lives): commitments.unanswered and
the one-a-day follow-up gap (follow_up rows), nightly_recap.due (its own log, also stamped by recap_day),
quiet_pings.due and reminders' quiet check-in (reminder_checkin rows), gym_beats.gym_beat_sent_today (gym_* rows),
setup_sequence, onboarding_reengage, polls.gate, heartbeat's morning open and evening close (they ask whether the
coach has talked, not whether a text is unanswered).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TZ = ZoneInfo("America/Los_Angeles")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def gates(monkeypatch):
    """The switch as production has it (off); the test turns it on for one person through the trial list."""
    monkeypatch.setattr(config, "SENT_VIEW_GATES_ENABLED", False)

    def on_for(user):
        monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({user.id}))
    return on_for


def _out(db, user, mtype, *, ago_min=10, body="x", sender=None, status="sent", at=None):
    from models import Message
    m = Message(user_id=user.id, direction="out", body=body, message_type=mtype, sender=sender,
                delivery_status=status, created_at=at or (_now() - timedelta(minutes=ago_min)))
    db.add(m)
    db.commit()
    return m


def _in(db, user, *, ago_min=60, at=None, body="hey"):
    from models import Message
    db.add(Message(user_id=user.id, direction="in", body=body, message_type="freeform",
                   created_at=at or (_now() - timedelta(minutes=ago_min))))
    db.commit()


# ── what a row is ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mtype,sender,kind,started,theirs", [
    ("freeform", None, "reply", False, False),
    ("image", None, "reply", False, False),
    ("admin", None, "reply", False, False),                     # typed by hand: read like a reply, never marked
    ("heartbeat", None, "check-in", True, False),
    ("nightly_recap", None, "recap", True, False),
    ("stat_card_progress", "nightly_recap", "recap", True, False),
    ("stat_card_macros", None, "reply", False, False),          # a card they asked for in a reply
    ("stat_card_progress", "sunday_review", "Sunday review", True, False),
    ("poll", "heartbeat", "check-in", True, False),
    ("poll", None, "poll", True, False),                        # an ask in the thread, whoever sent it
    ("poll", "reply", "reply", True, False),
    ("follow_up", None, "follow-up", True, False),
    ("reminder", None, "reminder", True, True),
    ("water_reminder", None, "water reminder", True, True),
    ("task", None, "lookup", True, True),
    ("gym_quiet", None, "gym", True, False),
    ("gym_reply", None, "reply", False, False),
    ("workout_review", None, "workout review", True, False),
    ("workout_summary", None, "reply", False, False),
    ("card_setup", None, "setup", True, False),
    ("last_message", "heartbeat", "last message", True, False),     # its type names it, whoever was running
    ("water_reminder", "heartbeat", "water reminder", True, True),
    ("poll", "reminder", "reminder", True, True),
])
def test_what_each_row_is(mtype, sender, kind, started, theirs):
    import went_out
    from types import SimpleNamespace
    row = SimpleNamespace(message_type=mtype, sender=sender, delivery_status="sent")
    assert went_out.kind(row) == kind
    assert went_out.started_by_coach(row) is started
    assert went_out.their_own(row) is theirs
    assert went_out.counts_for_stack(row) is (started and mtype != "water_reminder")


def test_a_job_stamps_what_it_sends_and_a_reply_does_not(db):
    import sms
    import went_out
    from models import Message
    u = make_user(db)
    with went_out.sent_by("nightly_recap"):
        sms._log_message(u.id, "the recap", "nightly_recap")
        with went_out.sent_by("heartbeat"):
            sms._log_message(u.id, "[poll]", "poll")
        sms._log_message(u.id, "[progress card]", "stat_card_progress")
    sms._log_message(u.id, "a reply", "freeform")

    @went_out.sent_by("follow_up")
    def job():
        sms._log_message(u.id, "how did it go?", "follow_up")
    job()
    db.expire_all()
    got = [(m.body, m.sender) for m in db.query(Message).filter(Message.user_id == u.id).order_by(Message.id)]
    assert got == [("the recap", "nightly_recap"), ("[poll]", "heartbeat"), ("[progress card]", "nightly_recap"),
                   ("a reply", None), ("how did it go?", "follow_up")]


def test_the_jobs_that_send_on_their_own_say_who_they_are():
    import inspect
    import agent_tasks, commitments, heartbeat, nightly_recap, reminders, sunday_review
    import went_out
    for fn, sender in ((heartbeat.heartbeat_tick, "heartbeat"), (nightly_recap.send, "nightly_recap"),
                       (sunday_review.sweep, "sunday_review"), (commitments.run_due, "follow_up"),
                       (reminders._fire_one, "reminder"), (agent_tasks.run_task, "task")):
        stamps = [c.cell_contents for c in (fn.__closure__ or ()) if isinstance(c.cell_contents, went_out.sent_by)]
        assert [s.sender for s in stamps] == [sender], fn
    # and the sender comes through a stat card written straight to the table (stat_cards.send_stat_card)
    assert "sender=current_sender()" in inspect.getsource(__import__("stat_cards").send_stat_card)


# ── the texts ──────────────────────────────────────────────────────────────────

def test_outbound_today_is_their_local_day_with_who_sent_it_when_and_whether_they_answered(db):
    import went_out
    u = make_user(db, user_timezone="America/Los_Angeles")
    now = datetime(2026, 12, 29, 21, 30, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)
    L = lambda h, m=0, d=29: datetime(2026, 12, d, h, m, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)
    _out(db, u, "heartbeat", at=L(23, 0, 28), body="yesterday's")             # not today
    _out(db, u, "heartbeat", at=L(9, 5), body="morning")
    _in(db, u, at=L(9, 40))
    _out(db, u, "freeform", at=L(9, 41), body="nice")
    _out(db, u, "reaction", at=L(9, 42), body="👍")                           # a tapback is not a text
    _out(db, u, "follow_up", at=L(19, 0), body="how was it?", status="failed")  # never reached them
    _out(db, u, "nightly_recap", at=L(21, 6), body="FOOD ...", sender="nightly_recap")
    _out(db, u, "stat_card_progress", at=L(21, 6, ), body="[progress card]", sender="nightly_recap")
    got = went_out.outbound_today(u, now=now, session=db)
    assert [(s.body, s.kind, s.local, s.answered, s.started) for s in got] == [
        ("morning", "check-in", "9:05am", True, True),
        ("nice", "reply", "9:41am", False, False),
        ("FOOD ...", "recap", "9:06pm", False, True),
        ("[progress card]", "recap", "9:06pm", False, True),
    ]
    every = went_out.outbound_today(u, now=now, session=db, landed_only=False)
    assert [s.body for s in every if not s.landed] == ["how was it?"]


# ── anti-stack ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mtype,sender,before,with_view", [
    ("heartbeat", None, True, True),
    ("follow_up", None, True, True),
    ("poll", None, True, True),
    ("reminder", None, True, True),
    ("nightly_recap", None, False, True),          # the legs case: a check-in or a follow-up minutes after the recap
    ("stat_card_progress", "nightly_recap", False, True),   # the card that follows the recap is the last text
    ("sunday_review", None, False, True),
    ("workout_review", None, False, True),
    ("gym_quiet", None, False, True),
    ("poll_question", None, False, True),          # the question bubble of a poll that then failed
    ("reminder_checkin", None, False, True),
    ("setup_menu", None, False, True),
    ("stat_card_macros", None, False, False),      # a card they asked for in a reply
    ("freeform", None, False, False),              # the coach answering them never holds its own next text
    ("admin", None, False, False),
    ("water_reminder", None, False, False),        # a standing ping, never meant to be answered
])
def test_anti_stack_counts_every_text_the_coach_started_for_the_list_only(db, gates, mtype, sender, before, with_view):
    from engagement_tracker import has_unanswered_proactive
    u = make_user(db)
    _in(db, u, ago_min=120)
    _out(db, u, mtype, ago_min=9, sender=sender)
    assert has_unanswered_proactive(u.id, 180) is before
    gates(u)
    assert has_unanswered_proactive(u.id, 180) is with_view


def test_anti_stack_with_the_view_still_clears_on_their_answer_on_time_and_on_a_text_that_never_landed(db, monkeypatch):
    from engagement_tracker import has_unanswered_proactive
    monkeypatch.setattr(config, "SENT_VIEW_GATES_ENABLED", False)
    answered, old, failed, tapped = (make_user(db) for _ in range(4))
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({answered.id, old.id, failed.id, tapped.id}))
    _out(db, answered, "nightly_recap", ago_min=30)
    _in(db, answered, ago_min=5)
    assert has_unanswered_proactive(answered.id, 180) is False
    _out(db, old, "nightly_recap", ago_min=200)
    assert has_unanswered_proactive(old.id, 180) is False
    _out(db, failed, "nightly_recap", ago_min=10, status="failed")
    assert has_unanswered_proactive(failed.id, 180) is False
    _out(db, tapped, "nightly_recap", ago_min=10)
    _out(db, tapped, "reaction", ago_min=2, body="👍")                      # our tapback is not the last text
    assert has_unanswered_proactive(tapped.id, 180) is True


def test_the_heartbeat_holds_a_check_in_after_an_unanswered_recap_for_the_list(db, gates, monkeypatch):
    import heartbeat
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    u = make_user(db)
    _in(db, u, ago_min=300)
    _out(db, u, "nightly_recap", ago_min=9, sender="nightly_recap")
    _out(db, u, "stat_card_progress", ago_min=9, sender="nightly_recap")
    assert heartbeat.guardrail_reason(u, db) != "proactive_stack"
    gates(u)
    assert heartbeat.guardrail_reason(u, db) == "proactive_stack"


# ── one text per stretch of silence ─────────────────────────────────────────────

def test_the_silence_ceiling_sees_a_check_in_sent_as_a_poll_for_the_list(db, gates, monkeypatch):
    import checkin_person
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", True)
    u = make_user(db)
    _in(db, u, ago_min=5 * 24 * 60)                                            # quiet five days: stretch 3-7
    _out(db, u, "poll_question", ago_min=24 * 60, body="lift today?", sender="heartbeat")
    _out(db, u, "poll", ago_min=24 * 60, body='[poll "lift today?": yes / no]', sender="heartbeat")
    assert checkin_person.held(db, u) is None                                 # the old list did not know a poll
    gates(u)
    assert checkin_person.held(db, u) == checkin_person.HELD_REASON
    # what the check-in is shown is counted as before: this switch changes no words
    assert "started no text" in checkin_person.silence_block(db, u)


def test_the_silence_ceiling_with_the_view_leaves_out_their_own_and_a_card_they_asked_for(db, gates, monkeypatch):
    import checkin_person
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", True)
    u = make_user(db)
    _in(db, u, ago_min=5 * 24 * 60)
    _out(db, u, "reminder", ago_min=24 * 60)
    _out(db, u, "task", ago_min=24 * 60)
    _out(db, u, "stat_card_macros", ago_min=24 * 60)                          # sent in their last reply turn
    gates(u)
    assert checkin_person.held(db, u) is None


# ── the last message ───────────────────────────────────────────────────────────

def test_the_last_message_with_the_view_does_not_count_tapbacks_or_texts_that_never_landed(db, gates, monkeypatch):
    import gone_quiet
    monkeypatch.setattr(config, "LAST_MESSAGE_THEN_SILENCE_ENABLED", True)
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", False)
    monkeypatch.setattr(config, "GONE_QUIET_MIN_UNANSWERED", 3)
    import checkin_person                                    # the list also has one-per-stretch: pin the setting's 3
    monkeypatch.setattr(checkin_person, "last_message_after", lambda default, user=None: default)
    u = make_user(db)
    _in(db, u, ago_min=30 * 24 * 60)
    _out(db, u, "heartbeat", ago_min=20 * 24 * 60)
    _out(db, u, "reaction", ago_min=19 * 24 * 60, body="👍")
    _out(db, u, "heartbeat", ago_min=10 * 24 * 60, status="failed")
    f = gone_quiet.due(db, u)
    assert f and f["unanswered"] == 3                                         # as before: the tapback and the failed one
    gates(u)
    assert gone_quiet.due(db, u) is None                                      # one text reached them, not three
    _out(db, u, "heartbeat", ago_min=5 * 24 * 60)
    _out(db, u, "heartbeat", ago_min=2 * 24 * 60)
    f = gone_quiet.due(db, u)
    assert f and f["unanswered_landed"] == 3 and f["unanswered"] == 5         # the text is written from the old count
