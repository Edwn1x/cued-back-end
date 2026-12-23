"""The coaching summary is folded with their LOCAL times and never records a schedule.

Live 2026-12-16 (user 108): her 9:28am briefings were folded in as "~5:30pm weather/water message with gym poll" (UTC
read as local) and an 8:22pm log as "as of 4:23am". The coach then skipped every check-in that day, waiting for a 5:30pm
text that nothing sends.
"""
from __future__ import annotations

from datetime import datetime

from tests.tier1.test_summary_parse_opus55 import _seed_messages


def test_the_fold_sees_local_times_and_the_no_schedule_rule(db, anthropic_stub):
    import app
    from models import get_session, Message
    from tests._fake_anthropic import MultiText
    from tests.factories import make_user
    user = make_user(db, user_timezone="America/Los_Angeles")
    s = get_session()
    try:
        s.add(Message(user_id=user.id, direction="out", body="53° and partly cloudy. Big glass of water.",
                      message_type="heartbeat", created_at=datetime(2026, 12, 16, 17, 28)))   # 9:28am Pacific
        s.commit()
    finally:
        s.close()
    _seed_messages(user.id, 20)
    seen = {}

    def handler(kw):
        seen["prompt"] = kw["messages"][0]["content"]
        return MultiText(("thinking", ""), "## Recent Themes\n- folded")
    anthropic_stub.reply_with(handler)
    app.maybe_update_coaching_summary(user.id)
    p = seen["prompt"]
    assert "[Dec 16 09:28 AM] Coach: 53°" in p
    # The one line, not the bare time: the other seeded messages are stamped now, so at 5:28pm Pacific the bare
    # "05:28 PM" is in the prompt honestly (CI, 2026-12-17 5:29pm).
    assert "05:28 PM] Coach: 53°" not in p
    assert "NEVER record what goes out on a schedule" in p and "If the existing summary has such a line, drop it" in p


def test_the_summary_writer_is_told_food_numbers_are_from_past_logs(db, anthropic_stub):
    """Production 2026-12-19 to 12-23 (user 110): the summary kept "Food refs: ... Barebells 200/20g" and the coach
    told her five times to take one in her bag; she last ate one two weeks earlier in another country."""
    import app
    from datetime import datetime, timedelta, timezone
    from models import Message
    from tests.factories import make_user
    u = make_user(db, onboarding_step=3, coaching_summary="## Adjustments Made\n- Food refs: Barebells 200/20g")
    t0 = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=3)
    for i in range(20):
        db.add(Message(user_id=u.id, direction="in" if i % 2 == 0 else "out", body=f"text {i}", message_type="freeform",
                       created_at=t0 + timedelta(minutes=i)))
    db.commit()
    anthropic_stub.reply_with(lambda kw: "## Adjustments Made\n- ok")
    app.maybe_update_coaching_summary(u.id)
    asked = anthropic_stub.calls[-1]["messages"][0]["content"]
    assert "foods they have EATEN BEFORE" in asked and "numbers from past logs" in asked
    assert "never write them as food they have" in asked
