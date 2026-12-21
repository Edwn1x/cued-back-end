"""
Fixture-user factory. Only `phone` and `name` are non-null on User; everything
else is nullable, so a fixture user is a post-onboarding shell with just enough
set to reach the normal (non-onboarding) inbound path.
"""

from __future__ import annotations

import itertools

_phone_counter = itertools.count(1)


def _template_anchors() -> dict:
    """users.lift_anchors that reproduce the global templates' loads exactly: a stated
    135×5 round-trips to 135 for 5, so a fixture with these gets the pre-calibration
    card numbers (mechanics tests) and is never asked for its lifts."""
    from workouts.templates import TEMPLATES, PART_TEMPLATES
    out = {}
    for exs in (*TEMPLATES.values(), *PART_TEMPLATES.values()):
        for e in exs:
            if e.default_weight and e.slug not in out:
                out[e.slug] = {"weight": e.default_weight, "reps": e.reps, "source": "test"}
    return out


TEMPLATE_ANCHORS = _template_anchors()


def midday_tz() -> str:
    """A timezone where it is about noon right now, for a test that needs "earlier today" to be today. Written
    against Pacific time, such a test fails for the few minutes around midnight there (CI, 2026-12-20 23:57)."""
    from datetime import datetime, timezone
    ahead = 12 - datetime.now(timezone.utc).hour
    return f"Etc/GMT{'-' if ahead >= 0 else '+'}{abs(ahead)}"       # the Etc names count the other way round


def make_user(session, **overrides):
    """Create + commit a post-onboarding User. Override any column via kwargs."""
    from models import User

    n = next(_phone_counter)
    defaults = dict(
        phone=f"+1555010{n:04d}",
        name="Test User",
        onboarding_step=3,            # >=3 == onboarding complete (past the onboarding branch)
        user_timezone="America/Los_Angeles",
        wake_time="07:00",
        sleep_time="23:00",
        experience="intermediate",
        equipment="full_gym",
        # The sign-up used to default these on insert; since 2026-11-15 a skipped field is
        # NULL and onboarding asks for it. A factory user is one who answered the form,
        # so the old defaults live here now — tests about the skip path override them.
        gender="prefer_not_to_say",
        goal="general_fitness",
        reported_intake=0,            # the setup intake ask was answered ("no idea") — tests that care override it
        active=True,
    )
    defaults.update(overrides)

    user = User(**defaults)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user
