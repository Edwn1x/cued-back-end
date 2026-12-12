"""
Tier-2 (live) anchor: the setup extractor tells a body weight from a weight someone lifts.

User 120, 2026-12-09: "What if my homie does 80lbs dumbbells incline for 6 reps 2 sets" became an 80 lb body weight.
Run: python3 -m pytest tests/tier2/test_lift_is_not_body_weight_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.tier2

BENCH_Q = ("80s on incline for 6 usually means a flat bench somewhere around 215 to 235, so your homie is probably right "
           "at 225. Does May 14 work as your deadline for 225, or do you want an earlier date?")
STATS_Q = "Got it. How tall are you and what do you weigh right now?"

CASES = [
    ("What if my homie does 80lbs dumbbells incline for 6 reps 2 sets", BENCH_Q, None),
    ("i bench 225 lbs", "What's your best bench right now, weight and reps?", None),
    ("185 lbs x 5", "What's your best bench right now, weight and reps?", None),
    ("my best deadlift is 140 kg", "Nice. What lifts are you doing now?", None),
    ("lost 65 lbs since last year", "What does a normal day look like for you?", None),
    ("145 lbs", STATS_Q, 145.0),
    ("im like 172 pounds", STATS_Q, 172.0),
    ("around 61 kg", STATS_Q, 134.5),
    ("my homie curls 80 lbs, im 170", STATS_Q, 170.0),
]


@pytest.mark.parametrize("message,coach,want", CASES)
def test_the_extractor_reads_whose_weight_it_is(db, message, coach, want):
    import onboarding_agent as oa
    from signup_stats import kg_to_lbs
    from tests.tier1.test_berkeley_friend_onboarding import _new_signup
    user = _new_signup(db, onboarding_step=2)
    got = oa._extract_data_from_message(message, user, last_coach_message=coach) or {}
    lbs = got.get("weight_lbs") or (kg_to_lbs(got["weight_kg"]) if got.get("weight_kg") else None)
    print(f"\n[WEIGHT] {message!r} -> weight_lbs={got.get('weight_lbs')} weight_kg={got.get('weight_kg')}")
    if want is None:
        assert not lbs, f"a weight that is not theirs was read as their body weight: {message!r} -> {lbs}"
    else:
        assert lbs and abs(float(lbs) - want) <= 1, f"their own weight was missed: {message!r} -> {lbs}"
