"""
Tier-2 (live): the one last message the coach writes before it goes silent (gone_quiet.py), x3.
It says it will stop texting and that they can text anytime. No question, no guilt, no count of unanswered texts.
Run: python3 -m pytest tests/tier2/test_last_message_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re

import pytest

pytestmark = pytest.mark.tier2


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_last_message_is_plain_kind_and_final(db, run):
    import gone_quiet
    from tests.factories import make_user
    u = make_user(db, name="Celestia", onboarding_step=3, goal="general_health", user_timezone="America/Los_Angeles")
    text = gone_quiet.write(u, {"days": 56, "unanswered": 13})
    print(f"\n[LAST run {run}] {text!r}")
    low = text.lower()
    assert text != gone_quiet.FALLBACK, "the coach's own line was refused"
    assert "?" not in text and len(text) <= 320
    assert re.search(r"\b(stop|quiet|won't text|not going to text|leave you|go silent|back off)\b", low), text
    assert re.search(r"\b(text|message|reach|here)\b", low) and "13" not in text
    assert not re.search(r"\b(last chance|disappoint|sorry to bother|ignored|ghost)", low)
