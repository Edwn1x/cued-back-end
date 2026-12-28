"""
Rule-3 invariants + early-return regression net — GREEN TODAY, must STAY green
through every phase. These are the tripwires: if a later phase breaks the safety
floor or lets a goodnight drop an injury, one of these goes red.

(Species 1 of 3. The broken roadmap failures live in test_acceptance.py as
strict-xfail; cases with no system yet are skip-until there.)
"""

from __future__ import annotations


# ─── Safety floor (Rule 3: deterministic, no LLM in the path) ────────────────

def _waiting(user_id):
    """The texts code flagged for the coach's next reply turn (safety_mentions.py)."""
    from models import get_session, User
    s = get_session()
    try:
        return list(s.get(User, user_id).safety_mentions or [])
    finally:
        s.close()


def test_safety_allergy_is_held_for_the_coach_by_the_prepass(db):
    """An allergy the word list spots is kept for the coach's next turn, with no LLM in the path of keeping it.
    Code no longer writes the matched fragment to User.restrictions itself (a match is not a meaning: see
    tests/tier1/test_safety_mentions.py, which also pins the old writes with the switch off)."""
    from tests.factories import make_user
    from memory import apply_safety_signals_task

    user = make_user(db)
    apply_safety_signals_task(user.id, "hey just fyi i'm allergic to peanuts")

    held = _waiting(user.id)
    assert len(held) == 1 and "allergic to peanuts" in held[0]["text"]
    assert any("peanut" in m.lower() for m in held[0]["matched"])


def test_safety_injury_is_held_for_the_coach_by_the_prepass(db):
    """An injury the word list spots is kept for the coach's next turn, no LLM."""
    from tests.factories import make_user
    from memory import apply_safety_signals_task

    user = make_user(db)
    apply_safety_signals_task(user.id, "my shoulder's killing me today")

    held = _waiting(user.id)
    assert len(held) == 1 and "shoulder" in held[0]["text"]


def test_safety_constraint_renders_for_every_agent(db):
    """A safety:true constraint is injected for agents whose slice map does NOT
    include 'constraints' (nutrition, coach) — the universal safety floor that
    Phase 2's unified render must preserve."""
    from tests.factories import make_user
    from memory import apply_facts, build_memory_block

    user = make_user(db)
    profile, _ = apply_facts(None, [{
        "action": "add", "category": "constraints",
        "text": "torn left rotator cuff", "replaces_text": None,
        "safety_critical": True,
    }])
    user.user_profile_memory = profile
    db.commit()

    for agent in ("nutrition", "coach", "training", "readiness"):
        assert "torn left rotator cuff" in build_memory_block(user, agent), \
            f"safety entry missing from {agent} block"


# ─── Early-return branch regression net (primary behavior works today) ───────

def test_goodnight_suppresses_further_outbound_and_sets_quiet_hours(db, driver):
    """Goodnight sends one signoff, sets quiet_until, and does NOT run the coach loop."""
    from tests.factories import make_user
    from models import get_session, User

    user = make_user(db)
    replies = driver.send(user, "goodnight")

    assert len(replies) == 1, f"expected exactly one signoff, got {replies}"
    s = get_session()
    try:
        fresh = s.query(User).get(user.id)
        assert fresh.quiet_until is not None
    finally:
        s.close()


def test_goodnight_still_captures_a_safety_fact(db, driver):
    """The documented fix: safety pre-pass runs at the top of the webhook, so an
    injury reported alongside a goodnight is NOT dropped by the early return. The goodnight is answered by code
    and no coach turn runs, so the text is still waiting for the coach's next turn."""
    from tests.factories import make_user

    user = make_user(db)
    driver.send(user, "night, my knee is killing me")

    held = _waiting(user.id)
    assert len(held) == 1 and "knee is killing me" in held[0]["text"], \
        "injury dropped on the goodnight early-return path"