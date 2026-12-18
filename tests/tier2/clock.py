"""A person whose clock reads a chosen hour whenever the test runs.

Live tests that say "dinner" or "morning" fail by the hour they run at, not by what they test (release checks,
2026-12-17: at 4am every reply to a dinner log ended "go to sleep"; at 5pm "morning" got "it's almost 5 lol").
Giving the fixture person a fixed-offset zone where it is the right hour now keeps the real clock and every
relative time in the fixture working."""
from __future__ import annotations

from datetime import datetime, timezone


def tz_where_it_is(hour: int) -> str:
    """A zone name where the local time is about `hour` o'clock right now. Etc/GMT signs are inverted: Etc/GMT-5
    is UTC+5."""
    offset = (hour - datetime.now(timezone.utc).hour) % 24
    if offset > 12:
        offset -= 24
    return f"Etc/GMT-{offset}" if offset >= 0 else f"Etc/GMT+{-offset}"
