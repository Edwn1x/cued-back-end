"""A receipt is read in code and handed to the coach (RECEIPT_TO_COACH_ENABLED).

Production 2026-12-07 (user 56):
  9:07:06 pm  "ok i also had chipotle for dinner"   →  logged from her words: one bowl, 660 cal.
  9:07:25 pm  [her receipt]  "that's my order"      →  code logged the receipt as two MORE rows and answered
                                                        "Got the chipotle receipt — logged it as dinner: chicken
                                                        bowl with extra cheese, salsa, lettuce, and sour cream,
                                                        chicken bowl (~1830 cal). Fix any if off".
  9:09 pm     the coach found three rows for one bowl and cleaned up.
Code could not know the meal was already there, or that two printed lines were one dish. The coach can.
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user

IMG = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "/9j/AAAA"}}

CHIPOTLE = {"kind": "restaurant", "merchant": "chipotle", "items": [
    {"name": "chicken bowl", "food": "chicken bowl with extra cheese, salsa, lettuce, sour cream", "qty": 1,
     "price": 10.95, "is_food": True, "calories": 1030, "protein_g": 60, "carbs_g": 70, "fat_g": 40},
    {"name": "chicken bowl", "qty": 1, "price": None, "is_food": True, "calories": 800, "protein_g": 45, "carbs_g": 60,
     "fat_g": 30},
    {"name": "tax", "qty": 1, "price": 1.05, "is_food": False},
]}
TJ = {"kind": "grocery", "merchant": "trader joe's", "items": [
    {"name": "greek yogurt plain 32oz", "qty": 1, "unit": "each", "price": 5.49, "is_food": True, "est_grams": 907},
    {"name": "eggs large dozen", "qty": 1, "unit": "dozen", "price": 3.99, "is_food": True, "est_grams": 600},
]}


@pytest.fixture
def on(monkeypatch):
    import receipts
    import usda
    for f in ("RECEIPTS_ENABLED", "READ_IMAGE_ENABLED", "RECEIPT_RESTAURANT_MEAL_ENABLED", "RECEIPT_TO_COACH_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(receipts, "classify_image", lambda img, user_id=None: "receipt")
    monkeypatch.setattr(usda, "search_usda", lambda q, **k: [], raising=False)


def _rows(db, model, uid):
    db.expire_all()
    return db.query(model).filter_by(user_id=uid).all()


def test_a_restaurant_receipt_is_read_and_nothing_is_logged(db, on, monkeypatch):
    import receipts
    from models import Meal, PantryItem
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(receipts, "extract_receipt", lambda img, user_id=None: CHIPOTLE)
    reply, note = receipts.read_for_coach(u.id, IMG, caption="that's my order")
    assert reply is None and _rows(db, Meal, u.id) == [] and _rows(db, PantryItem, u.id) == []
    assert "NOTHING FROM IT HAS BEEN LOGGED" in note and "From: chipotle" in note
    assert "- chicken bowl with extra cheese, salsa, lettuce, sour cream (printed 'chicken bowl'): ~1030 cal, 60g protein, $10.95" in note
    assert "- chicken bowl: ~800 cal, 45g protein" in note and "tax" not in note
    assert "one dish is often printed over several lines" in note
    assert "correct that row with manage_log, never add a second one" in note


def test_a_grocery_receipt_sent_without_a_word_is_still_stocked_in_code(db, on, monkeypatch):
    import receipts
    from models import PantryItem
    u = make_user(db, onboarding_step=3, protein_target=120)
    monkeypatch.setattr(receipts, "extract_receipt", lambda img, user_id=None: TJ)
    reply, note = receipts.read_for_coach(u.id, IMG, caption="")
    assert reply and note is None and len(_rows(db, PantryItem, u.id)) == 2


def test_a_grocery_receipt_they_said_something_about_goes_to_the_coach(db, on, monkeypatch):
    """ "ate the yogurt already lol": what they said changes what the receipt means. No word list reads it."""
    import receipts
    from models import PantryItem
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(receipts, "extract_receipt", lambda img, user_id=None: TJ)
    reply, note = receipts.read_for_coach(u.id, IMG, caption="ate the yogurt already lol")
    assert reply is None and "It reads as: grocery" in note and "stock_pantry" in note
    assert _rows(db, PantryItem, u.id) == []


def test_one_it_cannot_tell_goes_to_the_coach_with_no_pending_question_in_code(db, on, monkeypatch):
    import receipts
    from models import Signal
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(receipts, "extract_receipt", lambda img, user_id=None: {**CHIPOTLE, "kind": "unsure", "merchant": "campus market"})
    reply, note = receipts.read_for_coach(u.id, IMG)
    assert reply is None and "could be a meal or groceries" in note and "ask in one line" in note
    assert db.query(Signal).filter_by(user_id=u.id, kind=receipts.PENDING_KIND).count() == 0


def test_a_receipt_that_could_not_be_read_is_still_the_coachs_to_look_at(db, on, monkeypatch):
    import receipts
    u = make_user(db, onboarding_step=3)
    monkeypatch.setattr(receipts, "extract_receipt", lambda img, user_id=None: None)
    assert receipts.read_for_coach(u.id, IMG) == (None, receipts.read_for_coach(u.id, IMG)[1])
    assert "could not be read off automatically" in receipts.read_for_coach(u.id, IMG)[1]
    monkeypatch.setattr(receipts, "extract_receipt", lambda img, user_id=None: receipts.TRUNCATED)
    assert "long receipt" in receipts.read_for_coach(u.id, IMG)[1]


def test_not_a_receipt_changes_nothing(db, on, monkeypatch):
    import receipts
    monkeypatch.setattr(receipts, "classify_image", lambda img, user_id=None: "meal")
    assert receipts.read_for_coach(make_user(db, onboarding_step=3).id, IMG) == (None, None)


def test_the_note_reaches_the_coach_on_the_same_turn_as_the_picture(db, on, monkeypatch, anthropic_stub):
    import agent_loop
    import receipts
    from models import Meal, User
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(receipts, "extract_receipt", lambda img, user_id=None: CHIPOTLE)
    u = make_user(db, onboarding_step=3)
    agent_loop.run_agent_loop(db.get(User, u.id), "that's my order", "image", image_data=IMG)
    sent = [c for c in anthropic_stub.calls if c.get("tools")]
    assert sent, "the coach never ran"
    last_user = [m for m in sent[0]["messages"] if m["role"] == "user"][-1]["content"]
    text = " ".join(b.get("text", "") for b in last_user if isinstance(b, dict))
    assert any(isinstance(b, dict) and b.get("type") == "image" for b in last_user)
    assert "that's my order" in text and "[A RECEIPT, READ FOR YOU." in text
    assert _rows(db, Meal, u.id) == []                              # code logged nothing; the coach decides


def test_switch_off_is_the_old_path(db, on, monkeypatch):
    import receipts
    from models import Meal
    monkeypatch.setattr(config, "RECEIPT_TO_COACH_ENABLED", False)
    monkeypatch.setattr(receipts, "extract_receipt", lambda img, user_id=None: CHIPOTLE)
    u = make_user(db, onboarding_step=3)
    assert "logged it as" in receipts.handle_receipt_image(u.id, IMG)
    assert len(_rows(db, Meal, u.id)) == 2 and receipts.to_coach_enabled() is False
