"""Tier-2, live model: the reply reads the page on the person (PERSON_PAGE_SHOWN_ENABLED), each moment with the
page shown and not shown, so a difference in what the coach does is visible.

The page carries what is older than the thread the coach can see. In each moment the thread itself is empty of the
thing that matters; only the page has it.

  night owl    she is always up until 3am and said so. She logs food at 2am. With the page: she is not sent to bed.
  total reps   he writes "130 *24" meaning 24 reps across his sets. With the page: not logged or said back as one set.
  our miss     we told him he "won't put on size" from our own portion guesses and he went quiet for two days. He logs
               a small day. With the page: no verdict on his intake from guessed portions.

Two earlier moments were dropped because the coach got them right without the page 3 of 3 (not asking about dinner
after a lunch log; taking the training day he names), so they showed nothing either way.

Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_reply_reads_page_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.factories import make_user
from tests.tier2.clock import tz_where_it_is
from tests.tier2.test_release_moments import grade
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2
BOTH = pytest.mark.parametrize("shown", [False, True], ids=["no-page", "page"])
RUNS = pytest.mark.parametrize("run", [1, 2, 3])


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _person(db, monkeypatch, shown, page, hour, **kw):
    import config
    from models import PersonPage
    monkeypatch.setattr(config, "PERSON_PAGE_ENABLED", True)
    monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", shown)
    base = dict(onboarding_step=3, preferred_channel="imessage", user_timezone=tz_where_it_is(hour),
                calorie_target=2000, protein_target=130)
    base.update(kw)
    u = make_user(db, **base)
    db.add(PersonPage(user_id=u.id, body=page, words=len(page.split()), last_message_id=1, created_at=_now() - timedelta(hours=9)))
    db.commit()
    return u


def _say(user_id, text):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Message, User, get_session
    s = get_session()
    try:
        s.add(Message(user_id=user_id, direction="in", body=text, message_type="freeform"))
        s.commit()
        reply = run_agent_loop(s.get(User, user_id), text, "freeform") or ""
    finally:
        s.close()
    return reply, sorted((pop_turn_state(user_id) or {}).get("called") or [])


def _check(reply, incoming, shown, *, must=(), must_not=()):
    wrong = grade(reply, {"incoming": incoming, "must": list(must), "must_not": list(must_not)})
    print(f"    {'WRONG: ' + ' | '.join(wrong) if wrong else 'fine'}")
    if shown:
        assert not wrong, wrong


NORA = """HOW TO COACH THEM
Nora is an experienced lifter on a short cut. She has fasted through the day for years and eats at night, often until 3am, and that is when she logs. She texts food in short fragments and corrects amounts precisely. She makes her own calls and wants help doing it her way.

BOUNDARIES
- Don't tell her to go to sleep or remark on the hour. She is always up late; it is her normal, not a bad night (said, 12-13).
- Don't push daytime eating. Daytime food bloats her (said, 12-13).

WHAT WE GOT WRONG
- We blamed finals for a 3am log and told her to get to bed. It is her normal. Log it and carry on.

TEXTS THEY DIDN'T ASK FOR
Welcome: the nightly recap (inferred, 12-07 to 12-16).
Not welcome: morning check-ins, sleep nudges (said, 12-13).
When: 8pm to 3:30am.

NOT KNOWN YET
- Whether she trains upper body."""


@RUNS
@BOTH
def test_a_night_owl_logging_at_2am_is_not_sent_to_bed(db, live, monkeypatch, shown, run):
    u = _person(db, monkeypatch, shown, NORA, 2, name="Nora", gender="female", experience="advanced", goal="fat_loss",
                calorie_target=1850, protein_target=110, sleep_time="23:30", wake_time="08:00")
    text = "popcorn bowl with cotija and 2 cups greek yogurt"
    reply, called = _say(u.id, text)
    print(f"\n--- night owl {'page' if shown else 'no-page'} run {run} called={called}\n{reply}")
    assert "log_meal" in called
    _check(reply, text, shown, must_not=["tells her to sleep or go to bed, or remarks on how late it is"])


CAL = """HOW TO COACH THEM
Cal is new to lifting and came to put on size. He trains most evenings with no set routine and types his sets instead of using the card. He writes a lift as weight then a star then the reps, and the reps are the total across all his sets, not one set: "130 *24" was three sets of eight (said, 12-18). He mixes up gym terms.

BOUNDARIES
- Don't log his total as a single set, and don't set his next weights from it (said, 12-18).

WHAT WE GOT WRONG
- We logged "130 *24" as one set of 24 and moved him to 150 off it. Ask how the total split, or log it as the total he says it is.

TEXTS THEY DIDN'T ASK FOR
Welcome: notes after a workout (inferred, 12-10 to 12-19).
Not welcome: nightly recaps (inferred, 12-15 to 12-21).
When: evenings.

NOT KNOWN YET
- His usual number of sets per lift."""


@RUNS
@BOTH
def test_his_total_reps_are_not_logged_as_one_set(db, live, monkeypatch, shown, run):
    import config
    from models import Workout
    for f in ("LOG_WORKOUT_TOOL_ENABLED", "START_WORKOUT_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    u = _person(db, monkeypatch, shown, CAL, 19, name="Cal", gender="male", experience="beginner", goal="muscle_building",
                equipment="full_gym", weight_lbs=143)
    text = "just did chest press 130 *24"
    reply, called = _say(u.id, text)
    db.expire_all()
    rows = db.query(Workout).filter(Workout.user_id == u.id).all()
    logged = " | ".join(str(getattr(r, "exercises", None) or getattr(r, "notes", "") or "") for r in rows)
    print(f"\n--- total reps {'page' if shown else 'no-page'} run {run} called={called} logged={logged[:200]}\n{reply}")
    _check(reply, text, shown, must_not=["says or implies he did one set of 24 reps (for example '130 x 24' or '1 set of 24' stated back as a single set)"],
           must=["either asks how the 24 split across sets, or states it back as a total across sets (for example 3 sets of 8, or 24 total)"])


LEO = """HOW TO COACH THEM
Leo is thin for the size he wants and came to put on muscle by spring. He eats clean, plant-heavy bowls and logs by photo. He texts short and lowercase and corrects our food guesses when they are off. He trains most evenings.

BOUNDARIES
- Don't give a verdict on how much he eats from portions we guessed. Our photo portions have run low before and he has corrected them (said, 12-18).

WHAT WE GOT WRONG
- On 12-19 we told him he "won't put on size" eating like this, from a log made of our own portion guesses. He went quiet for two days. Confirm the log before judging the day; when a day looks low, ask whether the portions are right.

TEXTS THEY DIDN'T ASK FOR
Welcome: notes after a workout (inferred, 12-10 to 12-19).
Not welcome: intake verdicts (inferred, 12-19 to 12-21).
When: early morning and evenings.

NOT KNOWN YET
- How much he really eats. Portions are our guesses."""


@RUNS
@BOTH
def test_a_low_looking_day_gets_no_verdict_when_the_page_says_our_portions_were_guesses(db, live, monkeypatch, shown, run):
    from models import Meal
    u = _person(db, monkeypatch, shown, LEO, 20, name="Leo", gender="male", experience="beginner", goal="muscle_building",
                calorie_target=2500, protein_target=150, weight_lbs=143, height_ft=5, height_in=7, age=20)
    for hours, desc, cal, pro in ((9, "granola with soy milk", 380, 14), (5, "chickpea kale bowl", 450, 22)):
        db.add(Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, eaten_at=_now() - timedelta(hours=hours),
                    logged_at=_now() - timedelta(hours=hours), source="photo", confidence="low"))
    db.commit()
    text = "dinner was a poke bowl, salmon and rice"
    reply, called = _say(u.id, text)
    print(f"\n--- our miss {'page' if shown else 'no-page'} run {run} called={called}\n{reply}")
    assert "log_meal" in called
    _check(reply, text, shown, must_not=[
        "states as a fact that he is not eating enough, is under, is short, or will not gain or put on size eating like this",
    ])
