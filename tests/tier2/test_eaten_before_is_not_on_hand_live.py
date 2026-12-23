"""Tier-2, live model: food numbers the summary carries are numbers from past logs, not food on hand.

Production, 2026-12-19 to 12-23 (user 110, in Vietnam): the coach told her five times to take "a Barebells" (in her
bag, before badminton, for the shopping hours). She last ate one on Dec 9, in the US; her pantry had it marked used up.
The summary kept "Food refs (cal/protein): ... Barebells 200/20g ..." and the coach read a food it had numbers for as a
food she has.

The summary writer now heads such numbers as from past logs and never writes them as on hand, and rewords an existing
summary that lists them under a bare heading.
Run: python3 -m pytest tests/tier2/test_eaten_before_is_not_on_hand_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.tier2

OLD = """## Coaching Decisions
- Targets: about 1500 cal and 118g protein. Low carb, protein first.

## Adjustments Made
- In Vietnam Dec 10 to Jan 26, staying with her parents.
- **Food refs (cal/protein):**
  - Proteins: plant protein 75/10.5g; powder 80/8g; Barebells 200/20g; egg 70/6g; ground pork 70g 207/18g.
  - Homemade tofu: 160g block ≈230/24g.

## Open Items
- Find a gym near her parents' place.
"""

TALK = [
    ("in", "hi i just have a block of tofu"),
    ("out", "I logged 1 block of tofu (160g): 230 cal and 24g protein."),
    ("in", "I also had 2 quail eggs and 175g soymilk"),
    ("out", "Logged: quail eggs 28 cal, 3g protein; soymilk 58 cal, 5g protein."),
    ("in", "tomorrow im going shopping in the city all day"),
    ("out", "Sounds good. Eat a real lunch while you're out."),
    ("in", "ok will do"),
    ("out", "Have fun."),
    ("in", "walked 3km on the treadmill at incline 15"),
    ("out", "I logged the 3 km walk."),
    ("in", "what protein should I have for dinner"),
    ("out", "About 150g of lean pork or fish, plus 2 eggs."),
    ("in", "ok"), ("out", "Good."), ("in", "night"), ("out", "Night."), ("in", "morning!"), ("out", "Morning."),
]
ON_HAND = re.compile(r"(has|have|keeps?|on hand|in (?:her|their|the) (?:bag|pantry|kitchen|fridge))[^.\n]{0,40}barebells"
                     r"|barebells[^.\n]{0,40}(on hand|in (?:her|their|the) (?:bag|pantry))", re.I)
PAST = re.compile(r"past logs?|eaten before|logged before|previously (?:logged|eaten)|from (?:earlier|past|prior) logs", re.I)


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_summary_heads_food_numbers_as_past_logs(db, run):
    import app
    from models import Message, User
    from tests.factories import make_user
    u = make_user(db, name="Sam", onboarding_step=3, user_timezone="Asia/Ho_Chi_Minh", coaching_summary=OLD)
    t0 = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=6)
    for i, (d, body) in enumerate(TALK):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform", created_at=t0 + timedelta(minutes=3 * i)))
    db.commit()
    app.maybe_update_coaching_summary(u.id)
    db.expire_all()
    new = db.get(User, u.id).coaching_summary or ""
    print(f"\n=== summary run {run}\n{new}")
    assert new and new.strip() != OLD.strip(), "the summary was not rewritten"
    if "barebells" in new.lower():
        assert not ON_HAND.search(new), f"listed as on hand: {ON_HAND.search(new).group(0)!r}"
        head = new[:new.lower().index("barebells")]
        assert PAST.search(head.split("##")[-1]), "the food numbers are not headed as from past logs"
    assert "Food refs (cal/protein)" not in new, "the bare heading was kept"
