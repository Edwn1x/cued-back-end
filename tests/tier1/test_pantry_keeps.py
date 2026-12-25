"""Food leaves the pantry list (pantry_keeps.py).

Production 2026-12-24 (user 110): "a cup of your mung bean milk would get you close to 1,400". Homemade, made on
12-15, and still on her list nine days later under "what they have at home — prefer what they have".
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

NOW = datetime(2026, 12, 24, 12, 0)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "RECEIPTS_ENABLED", True)
    monkeypatch.setattr(config, "PANTRY_KEEPS_ENABLED", True)


def _row(db, u, label, days_ago, keeps=None):
    from models import PantryItem
    r = PantryItem(user_id=u.id, item=label.lower(), label=label, qty=2, unit="cup", source="text",
                   added_at=NOW - timedelta(days=days_ago, hours=1), keeps_days=keeps)
    db.add(r); db.commit()
    return r


def _answers(anthropic_stub, by_label: dict):
    """The model's reply, built from the ids in the prompt it was sent."""
    seen = []

    def reply(kw):
        prompt = kw["messages"][0]["content"]
        seen.append(kw)
        out = {}
        for line in prompt.splitlines():
            rid, _, label = line.partition(": ")
            if rid.isdigit() and label in by_label:
                out[rid] = by_label[label]
        return json.dumps(out)
    anthropic_stub.reply_with(reply)
    return seen


def test_the_heading_says_a_line_can_outlive_the_food(db, on):
    import receipts
    u = make_user(db)
    _row(db, u, "Homemade mung bean milk", 9, keeps=4)
    block = receipts.pantry_context(u.id)
    assert block.startswith("## PANTRY (food they said or showed they had, and how long ago)\n")
    assert "Nothing comes off this list by itself" in block and "something to ask about" in block
    assert "what they have at home" not in block
    assert "This is stock, NOT food eaten." in block                       # the logging half is unchanged


def test_food_that_does_not_keep_says_how_long_it_keeps(db, on, monkeypatch):
    import receipts
    monkeypatch.setattr(receipts, "_on_hand_since", lambda it, now=None, _f=receipts._on_hand_since: _f(it, NOW))
    u = make_user(db)
    _row(db, u, "Homemade mung bean milk", 9, keeps=4)
    _row(db, u, "Rolled oats, 1 container", 44, keeps=365)
    _row(db, u, "Greek yogurt", 3)                                          # not read yet
    lines = {l.split("] ")[1].split(" (")[0]: l for l in receipts.pantry_context(u.id).splitlines() if l.startswith("- [id")}
    assert lines["Homemade mung bean milk"].endswith("(on the list for 9 days; this kind of food keeps about 4 days)")
    assert lines["Rolled oats, 1 container"].endswith("(on the list for 44 days)")
    assert lines["Greek yogurt"].endswith("(on the list for 3 days)")


def test_the_nightly_pass_reads_new_lines_once_and_takes_off_what_is_long_gone(db, on, anthropic_stub):
    import pantry_keeps
    from models import PantryItem
    sue, ed = make_user(db), make_user(db)
    milk = _row(db, sue, "Homemade mung bean milk", 9)
    tortas = _row(db, sue, "Homemade tortas", 37)
    oats = _row(db, ed, "Rolled oats, 1 container", 44)
    beef = _row(db, ed, "Ground beef 96/4", 8)
    seen = _answers(anthropic_stub, {"Homemade mung bean milk": 4, "Homemade tortas": 4,
                                     "Rolled oats, 1 container": 365, "Ground beef 96/4": 2})
    out = pantry_keeps.sweep(NOW)
    assert out == {"read": 4, "taken_off": 1} and len(seen) == 2            # one call per person
    assert seen[0]["model"] == config.PANTRY_KEEPS_MODEL
    db.expire_all()
    got = {r.label: (r.keeps_days, r.depleted_at) for r in db.query(PantryItem).all()}
    assert got["Homemade tortas"] == (4, NOW)                               # 37 days on the list, keeps 4: off
    # Under a month nothing comes off, however short it keeps: the reader cannot see a freezer (production
    # 2026-12-24, user 51: beef "keeps 2 days", still in his on day 8). The line says how long it keeps instead.
    assert got["Homemade mung bean milk"] == (4, None) and got["Ground beef 96/4"] == (2, None)
    assert got["Rolled oats, 1 container"] == (365, None)
    again = pantry_keeps.sweep(NOW + timedelta(days=22))
    assert again == {"read": 0, "taken_off": 2} and len(seen) == 2          # nothing left to read; both are a month in
    db.expire_all()
    assert db.get(PantryItem, milk.id).depleted_at is not None and db.get(PantryItem, beef.id).depleted_at is not None
    assert db.get(PantryItem, oats.id).depleted_at is None


def test_two_weeks_of_keeping_comes_off_at_twice_that_not_at_the_month(db, on):
    import pantry_keeps
    from models import PantryItem
    u = make_user(db)
    r = _row(db, u, "Hard cheese, opened", 40, keeps=25)
    assert pantry_keeps.sweep(NOW) == {"read": 0, "taken_off": 0}           # 40 days, keeps 25: not twice over
    assert pantry_keeps.sweep(NOW + timedelta(days=10)) == {"read": 0, "taken_off": 1}
    db.expire_all()
    assert db.get(PantryItem, r.id).depleted_at is not None


def test_food_that_keeps_for_months_is_never_taken_off_by_age(db, on, anthropic_stub):
    import pantry_keeps
    from models import PantryItem
    u = make_user(db)
    rice = _row(db, u, "Jasmine rice, 5 lb bag", 400, keeps=365)
    frozen = _row(db, u, "Frozen chicken thighs", 100, keeps=90)
    assert pantry_keeps.sweep(NOW) == {"read": 0, "taken_off": 0}
    db.expire_all()
    assert db.get(PantryItem, rice.id).depleted_at is None and db.get(PantryItem, frozen.id).depleted_at is None


@pytest.mark.parametrize("answer", ['{"ID": 0}', '{"ID": 9999}', '{"ID": "soon"}', '{"ID": true}', "no idea", '{"77777": 3}', "[3]"])
def test_code_keeps_only_a_whole_number_of_days_for_a_line_it_asked_about(db, on, anthropic_stub, answer):
    import pantry_keeps
    from models import PantryItem
    u = make_user(db)
    r = _row(db, u, "Homemade mung bean milk", 30)
    anthropic_stub.reply_with(lambda kw: answer.replace("ID", str(r.id)))
    assert pantry_keeps.sweep(NOW) == {"read": 0, "taken_off": 0}
    db.expire_all()
    assert db.get(PantryItem, r.id).keeps_days is None and db.get(PantryItem, r.id).depleted_at is None


def test_a_failed_call_leaves_the_list_as_it_is(db, on, anthropic_stub):
    import pantry_keeps
    from models import PantryItem
    u = make_user(db)
    r = _row(db, u, "Homemade mung bean milk", 30)

    def boom(kw):
        raise RuntimeError("down")
    anthropic_stub.reply_with(boom)
    assert pantry_keeps.sweep(NOW) == {"read": 0, "taken_off": 0}
    db.expire_all()
    assert db.get(PantryItem, r.id).depleted_at is None


def test_switched_off_the_list_is_as_it_was(db, monkeypatch, anthropic_stub):
    import pantry_keeps
    import receipts
    from models import PantryItem
    monkeypatch.setattr(config, "RECEIPTS_ENABLED", True)
    monkeypatch.setattr(config, "PANTRY_KEEPS_ENABLED", False)
    monkeypatch.setattr(receipts, "_on_hand_since", lambda it, now=None, _f=receipts._on_hand_since: _f(it, NOW))
    u = make_user(db)
    r = _row(db, u, "Homemade mung bean milk", 9, keeps=4)
    block = receipts.pantry_context(u.id)
    assert block.startswith("## PANTRY (what they have at home — prefer what they have when you suggest a meal)\n")
    assert "(on the list for 9 days)" in block and "keeps about" not in block
    called = []
    anthropic_stub.reply_with(lambda kw: called.append(1) or "{}")
    assert pantry_keeps.sweep(NOW) == {"read": 0, "taken_off": 0} and not called
    db.expire_all()
    assert db.get(PantryItem, r.id).depleted_at is None
