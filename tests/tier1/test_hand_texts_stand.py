"""A text typed by hand stands, and a number set by hand holds (hand_texts.py, HAND_TEXTS_STAND_ENABLED).

Production, 2026-12-27, one thread in one hour. A text typed on the admin page gave a calorie rule of thumb; the next
check-in sent "I need to fix my last text". A second one offered a lower calorie number; the person said yes; the
coach called set_targets with it, the tool refused (outside its range), and the coach took the offer back and saved a
lesson against making it again. Nothing told the coach, the tool, the nightly adjust or the summary's writer that
those words were a decision. The founder: "it needs to go along with the texts im sending".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

PERSON = dict(onboarding_step=3, height_ft=5, height_in=4, weight_lbs=140, age=24, gender="female", goal="fat_loss",
              workout_days="mon,wed,fri", user_timezone="America/Los_Angeles", name="Sam")
OFFER = "But if you're feeling confident and want to give 1200 a go, I'd be down to coach you through that."


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _out(db, user, body, message_type="admin", mins_ago=5, **kw):
    from models import Message
    m = Message(user_id=user.id, direction="out", body=body, message_type=message_type, channel="imessage",
                created_at=_now() - timedelta(minutes=mins_ago), **kw)
    db.add(m)
    db.commit()
    return m


def _row(db, user_id):
    from models import User
    db.expire_all()
    return db.get(User, user_id)


def _computed(db, user):
    """Give them the formula's numbers, as a finished sign-up does."""
    import macro_calculator as mc
    t = mc.calculate_targets(user)
    user.calorie_target, user.protein_target, user.targets_source = t["calories"], t["protein"], "computed"
    user.calorie_target_computed, user.protein_target_computed = t["calories"], t["protein"]
    db.commit()
    return t


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "HAND_TEXTS_STAND_ENABLED", True)


# ─── the coach's view ────────────────────────────────────────────────────────

def test_a_hand_typed_text_is_listed_as_standing_and_the_coachs_own_is_not(db):
    from agent_loop import build_loop_context
    u = make_user(db, **PERSON)
    _out(db, u, "Logged your oats this morning.", "freeform", mins_ago=30)
    _out(db, u, OFFER)
    ctx = build_loop_context(u, db)
    assert "Coach: " + OFFER in ctx                                   # still one of its own texts in the thread
    block = ctx.split("## TEXTS OF YOURS THAT STAND", 1)[1].split("\n## ", 1)[0]
    assert OFFER in block and "Logged your oats" not in block
    assert "Never take one back, correct it, soften it, apologise for it" in block
    assert ctx.index("## RECENT CONVERSATION") < ctx.index("## TEXTS OF YOURS THAT STAND")


def test_they_are_listed_oldest_first_and_the_later_one_is_the_call(db):
    import hand_texts
    u = make_user(db, **PERSON)
    _out(db, u, "Eat about 1,100 a day.", mins_ago=90)
    _out(db, u, "Let's do 1,200 a day.", mins_ago=10)
    block = hand_texts.block(u, db)
    assert block.index("Eat about 1,100") < block.index("Let's do 1,200")
    assert "Where two of the texts below differ, the later one is the call." in block


def test_the_block_never_says_who_typed_it(db):
    """The mark that did ("typed by the team") made the coach tell people someone on the team wrote a text."""
    import hand_texts
    u = make_user(db, **PERSON)
    _out(db, u, OFFER)
    hand_texts.set_by_hand(u.id, 1200, 120)
    block = hand_texts.block(_row(db, u.id), db).lower()
    for word in ("team", "typed", "admin", "founder", "by hand", "someone", "staff", "human", "person wrote"):
        assert word not in block, word


def test_what_counts_as_standing(db):
    import hand_texts
    u = make_user(db, **PERSON)
    _out(db, u, "an old one", mins_ago=60 * 24 * (hand_texts.WINDOW_DAYS + 1))
    _out(db, u, "[gif preview: water]")
    _out(db, u, "this one never arrived", delivery_status="failed")
    kept = _out(db, u, OFFER)
    assert [m.id for m in hand_texts.standing(db, u.id)] == [kept.id]


def test_nothing_is_added_for_a_thread_with_no_hand_typed_text_or_with_the_switch_off(db, monkeypatch):
    from agent_loop import build_loop_context
    u = make_user(db, **PERSON)
    _out(db, u, "Logged your oats this morning.", "freeform")
    assert "THAT STAND" not in build_loop_context(u, db)
    _out(db, u, OFFER)
    monkeypatch.setattr(config, "HAND_TEXTS_STAND_ENABLED", False)
    ctx = build_loop_context(u, db)
    assert "THAT STAND" not in ctx and "SET ON PURPOSE" not in ctx and "Coach: " + OFFER in ctx


def test_the_check_in_reads_the_same_block(db):
    import heartbeat
    u = make_user(db, **PERSON)
    _out(db, u, OFFER)
    assert "## TEXTS OF YOURS THAT STAND" in heartbeat._proactive_context(u, db)


# ─── the number a text names ─────────────────────────────────────────────────

@pytest.mark.parametrize("body,field,n,want", [
    (OFFER, "calories", 1200, True),
    ("Let's try 1,200 a day.", "calories", 1200, True),
    ("Let's try 1,200 a day.", "calories", 200, False),              # part of a longer number
    ("About 12000 steps is plenty.", "calories", 1200, False),
    ("1300 is your burn at rest.", "calories", 1200, False),
    ("Aim for 120g protein.", "protein", 120, True),
    ("Aim for 120 grams.", "protein", 120, True),
    ("That snack is 120 cal.", "protein", 120, False),               # a small number has to be written as grams
])
def test_a_number_is_named_only_when_it_is_written_out(db, body, field, n, want):
    import hand_texts
    u = make_user(db, **PERSON)
    _out(db, u, body)
    assert hand_texts.named(db, u.id, field, n) is want


def test_set_targets_sets_a_number_a_standing_text_named_and_it_then_holds(db):
    from agent_tools import handle_set_targets
    import hand_texts
    u = make_user(db, **PERSON)
    t = _computed(db, u)
    import macro_calculator as mc
    lo, _hi = mc.override_bounds(t["calories"])
    assert lo > 1200
    assert handle_set_targets(u.id, {"calories": 1200}).startswith("error")          # refused: nothing named it
    _out(db, u, OFFER)
    out = handle_set_targets(u.id, {"calories": 1200, "reason": "they took the offer"})
    assert out.startswith("ok: set calories 1200"), out
    row = _row(db, u.id)
    assert (row.calorie_target, row.targets_source) == (1200, "user")
    assert hand_texts.held(row)["calories"] == 1200 and hand_texts.held(row)["from"] == "text"
    assert handle_set_targets(u.id, {"calories": 1000}).startswith("error")          # a number no text named


def test_with_the_switch_off_the_tool_refuses_as_before(db, monkeypatch):
    from agent_tools import handle_set_targets
    u = make_user(db, **PERSON)
    _computed(db, u)
    _out(db, u, OFFER)
    monkeypatch.setattr(config, "HAND_TEXTS_STAND_ENABLED", False)
    assert handle_set_targets(u.id, {"calories": 1200}).startswith("error")
    assert _row(db, u.id).calorie_target != 1200


# ─── a number set by hand ────────────────────────────────────────────────────

def test_a_number_set_on_the_admin_page_is_written_whatever_the_range(db, client):
    import hand_texts
    u = make_user(db, **PERSON)
    _computed(db, u)
    r = client.post("/admin/targets/set", data={"user_id": str(u.id), "calories": "1200", "protein": "120"})
    assert r.status_code == 200 and r.get_json()["status"] == "ok", r.get_json()
    row = _row(db, u.id)
    assert (row.calorie_target, row.protein_target, row.targets_source) == (1200, 120, "user")
    assert hand_texts.held(row)["from"] == "page"
    block = hand_texts.block(row, db)
    assert "## A NUMBER SET ON PURPOSE" in block and "1,200 cal and 120g protein a day" in block
    bad = client.post("/admin/targets/set", data={"user_id": str(u.id), "calories": "twelve hundred"})
    assert bad.status_code == 400
    assert client.post("/admin/targets/set", data={"user_id": str(u.id)}).status_code == 400


def test_the_tools_range_opens_as_far_as_the_hand_set_number_and_no_further(db):
    from agent_tools import handle_set_targets
    import hand_texts
    import macro_calculator as mc
    u = make_user(db, **PERSON)
    t = _computed(db, u)
    lo, _hi = mc.override_bounds(t["calories"])
    hand_texts.set_by_hand(u.id, calories=1200)
    assert handle_set_targets(u.id, {"calories": 1300}).startswith("ok")             # they asked to come up a little
    out = handle_set_targets(u.id, {"calories": 1100})
    assert out.startswith("error") and "1200" in out, out                           # the hand-set number is the edge
    assert handle_set_targets(u.id, {"calories": 1200}).startswith("ok")             # and they can come back to it
    assert lo > 1300


def test_the_nightly_adjust_leaves_a_hand_set_number(db):
    import adaptive_targets
    import hand_texts
    u = make_user(db, **PERSON)
    _computed(db, u)
    hand_texts.set_by_hand(u.id, calories=1200)
    r = adaptive_targets.evaluate(_row(db, u.id), db, _now())
    assert not r["change"] and r["new"] == 1200 and r["reason"].startswith("set by hand")


def test_the_plan_step_does_not_propose_over_a_hand_set_number(db, monkeypatch):
    import day_one
    import hand_texts
    monkeypatch.setattr(config, "FIRST_PLAN_ENABLED", True)
    u = make_user(db, **PERSON)
    _computed(db, u)
    day_one.start(u.id, now=_now() - timedelta(days=8))
    assert "STARTING POINT" in day_one.context_block(_row(db, u.id), db)
    hand_texts.set_by_hand(u.id, calories=1200)
    assert day_one.plan_facts(_row(db, u.id), db) is None
    assert "STARTING POINT" not in (day_one.context_block(_row(db, u.id), db) or "")


def test_the_summary_writer_is_told_they_are_decisions(db):
    import hand_texts
    u = make_user(db, **PERSON)
    assert hand_texts.note_for_summary(db, u.id) == ""
    _out(db, u, OFFER)
    note = hand_texts.note_for_summary(db, u.id)
    assert OFFER in note and "Never write one up as a conflict" in note
