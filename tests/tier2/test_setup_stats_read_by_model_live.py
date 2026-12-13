"""
Tier-2 (live) anchor: the setup extractor, alone, reads the stats code's patterns used to store, and does not read
other people's numbers, lifts, goals or sick days as the person's own.

User 120, 2026-12-09: "What if my homie does 80lbs dumbbells incline for 6 reps 2 sets" replaced his 170 lb with 80.
Run: python3 -m pytest tests/tier2/test_setup_stats_read_by_model_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.tier2

ASK = "Got it. How tall are you, what do you weigh, and which days can you train? Any injuries I should know about?"
CASES = [
    # (message, coach's previous message, expected subset)
    ("I weight 50 kg and 168 cm for height", ASK, {"height": (5, 6), "weight": 110}),
    ("168cm and 50kg", ASK, {"height": (5, 6), "weight": 110}),
    ("1.68m 50kg", ASK, {"height": (5, 6), "weight": 110}),
    ("5'6 and 120", ASK, {"height": (5, 6), "weight": 120}),
    ("im 5 ft 10, 180 pounds", ASK, {"height": (5, 10), "weight": 180}),
    ("6'2\" 200 lbs, mon wed fri, no injuries", ASK, {"height": (6, 2), "weight": 200, "days": "mon,wed,fri", "injuries": "none"}),
    ("Morning on Monday, Tuesday and Thursday", "Which days and what time of day do you usually train?", {"days": "mon,tue,thu"}),
    ("3 days a week", "How many days a week can you train?", {"days": "3"}),
    ("4x a week, nothing hurts", ASK, {"days": "4", "injuries": "none"}),
    ("168 and 50", "How tall are you and what do you weigh?", {"height": (5, 6), "weight": 110}),
    ("145 lbs", "And what do you weigh right now?", {"weight": 145}),
    ("around 61 kg", "And what do you weigh right now?", {"weight": 134.5}),
    ("5'10 170", "How tall are you and what do you weigh?", {"height": (5, 10), "weight": 170}),
    ("had a burrito, im 5'10 170", "What have you eaten today? Also, how tall are you and what do you weigh?", {"height": (5, 10), "weight": 170}),
    ("mon-fri", "Which days do you train?", {"days": "mon,tue,wed,thu,fri"}),
    ("weekdays except wednesday", "Which days do you train?", {"days": "mon,tue,thu,fri"}),
    ("every day but sunday", "Which days do you train?", {"days": "mon,tue,wed,thu,fri,sat"}),
    ("weekends only", "Which days do you train?", {"days": "sat,sun"}),
    ("ran 5 days in a row then crashed", "How's the week going?", {"days": None}),
    # things that are NOT their stats
    ("What if my homie does 80lbs dumbbells incline for 6 reps 2 sets", "Does May 14 work as your deadline for 225?", {"weight": None, "height": None}),
    ("i bench 225 lbs", "What's your best bench right now, weight and reps?", {"weight": None}),
    ("185 lbs x 5", "What's your best bench right now, weight and reps?", {"weight": None}),
    ("my best deadlift is 140 kg", "What lifts are you doing now?", {"weight": None}),
    ("lost 65 lbs since last year", "What does a normal day look like?", {"weight": None}),
    ("i can do like 5", "How many pull-ups can you do?", {"height": None, "days": None}),
    ("have a 70 quiz at 4", "What's today look like?", {"height": None, "weight": None}),
    ("been sick for 3 days", "How's the week going?", {"days": None}),
    ("my back hurts sometimes", ASK, {"injuries_not": "none"}),
    ("I have no injury. The only thing is my right shoulder feels weird sometimes from volleyball", ASK, {"injuries_not": "none"}),
    ("my roommate is 6'4 and like 230", "Who do you train with?", {"height": None, "weight": None}),
    ("i want to get down to 150 lbs", "What does that look like for you a few months from now?", {"weight": None}),
    ("my homie curls 80 lbs, im 170", "How much do you weigh?", {"weight": 170}),
]


def norm(got):
    from signup_stats import cm_to_ft_in, kg_to_lbs
    h = None
    if got.get("height_cm"):
        h = cm_to_ft_in(got["height_cm"])
    elif got.get("height_ft"):
        h = (int(got["height_ft"]), int(got.get("height_in") or 0))
    w = got.get("weight_lbs") or (kg_to_lbs(got["weight_kg"]) if got.get("weight_kg") else None)
    d = got.get("workout_days")
    d = str(d).replace(" ", "").lower() if d not in (None, "") else None
    inj = got.get("injuries")
    return {"height": h, "weight": float(w) if w else None, "days": d, "injuries": (str(inj).strip().lower() if inj else None)}


def check(got, want):
    g = norm(got)
    bad = []
    for k, v in want.items():
        if k == "injuries_not":
            if g["injuries"] == v or not g["injuries"]:
                bad.append(f"injuries={g['injuries']!r} (wanted the injury itself)")
        elif k == "weight" and v is not None:
            if g["weight"] is None or abs(g["weight"] - v) > 1:
                bad.append(f"weight={g['weight']} want {v}")
        elif k == "height" and v is not None:
            if tuple(g["height"] or ()) != tuple(v):
                bad.append(f"height={g['height']} want {v}")
        elif k == "injuries":
            if not g["injuries"] or g["injuries"] not in ("none", "no", "no injuries", "nothing"):
                bad.append(f"injuries={g['injuries']!r} want none")
        elif g[k] != v:
            bad.append(f"{k}={g[k]!r} want {v!r}")
    return bad


@pytest.mark.parametrize("message,coach,want", CASES)
def test_the_model_alone_reads_setup_stats(db, message, coach, want):
    import onboarding_agent as oa
    from tests.tier1.test_berkeley_friend_onboarding import _new_signup
    user = _new_signup(db, onboarding_step=2)
    got = oa._extract_data_from_message(message, user, last_coach_message=coach) or {}
    bad = check(got, want)
    print(f"\n[EX] {'OK ' if not bad else 'BAD'} {message!r} -> {json.dumps({k: v for k, v in got.items() if v not in (None, '', [])})[:200]} {bad or ''}")
    assert not bad, bad
