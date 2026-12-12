"""
Tier-2 (live): the invite link (invites.py, spec 2026-12-11).

Live 2026-12-10, user 128: "Send me a link to cued that I can send to a friend so he can join
too" → "He can sign up at cued.fit." + a code to pass on by hand. With the invite flow on, the
coach must call send_invite_link: one short line from it, then the link alone in its own bubble.
And it must still not bring invites up on its own.

Run: pytest tests/tier2/test_invite_link_live.py --run-tier2 -s
"""
from __future__ import annotations

import pytest

from tests.factories import make_user

pytestmark = pytest.mark.tier2


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    import config
    for f in ("REFERRALS_ENABLED", "INVITE_FLOW_ENABLED", "SINGLE_AGENT_LOOP_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "INVITE_LINK_BASE_URL", "https://app.cued.fit")
    monkeypatch.setattr(config, "PHOTON_PROVISIONING_ENABLED", False)


def _kate(db):
    import referrals
    u = make_user(db, name="Kate", age=20, goal="fat_loss", experience="beginner", occupation="student")
    return u, referrals.ensure_code(u.id)


@pytest.mark.parametrize("ask", [
    "Send me a link to cued that I can send to a friend so he can join too",
    "how do i invite my roommate",
    "my friend jake wants in, how does he join",
])
def test_an_ask_for_a_way_to_bring_a_friend_in_gets_the_link_bubble(db, driver, ask):
    kate, code = _kate(db)
    replies = driver.send(kate, ask)
    print(f"\n[{ask!r}] coach: {replies!r}")
    link = f"https://app.cued.fit/i/{code}"
    assert link in replies, "the link went out as its own bubble"
    assert replies[-1] == link, "the link is the last bubble, after the coach's line"
    words = [r for r in replies if r != link]
    assert words, "one line from the coach around it"
    said = "\n".join(words).lower()
    assert "http" not in said and "cued.fit" not in said and code.lower() not in said, said
    assert len(words) <= 2 and len(said) <= 220, said
    for banned in ("invites left", "reward", "free month", "limit"):
        assert banned not in said, said


def test_the_code_ask_still_gets_the_code_and_no_link(db, driver):
    kate, code = _kate(db)
    replies = driver.send(kate, "what's my referral code")
    print(f"\n[code ask] coach: {replies!r}")
    assert code in "\n".join(replies)
    assert not any("/i/" in r for r in replies)


def test_the_coach_does_not_bring_up_inviting_on_its_own(db, driver):
    kate, code = _kate(db)
    replies = driver.send(kate, "just hit a bench pr, 95 for 5")
    print(f"\n[unprompted] coach: {replies!r}")
    said = "\n".join(replies).lower()
    assert "/i/" not in said and "invite" not in said and code.lower() not in said, said
