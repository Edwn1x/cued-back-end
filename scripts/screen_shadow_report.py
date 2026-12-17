"""
Read the cheap-model shadow (heartbeat._screen_verdict, HEARTBEAT_SCREEN_SHADOW). READ-ONLY.

Before every check-in decision the cheap model (HEARTBEAT_SCREEN_MODEL) is shown the same request and its
choice is stored on the tick (heartbeat_ticks.screen_verdict: silent | speak | error). The coach's decision
never reads it. This prints how the two compared, which is the whole question: if the cheap model had gone
first and only its "speak" ticks had been passed to the coach, what would have been saved and what lost?

    python scripts/screen_shadow_report.py [days=7]

The two numbers that decide it are printed first, side by side:
  CLEARED AS SILENT   the share of all decisions the cheap model answered "silent" (what it would take off
                      the coach if it went first)
  MISS RATE           the share of the coach's texts that fall inside that cleared share (what it would cost)

Only decisions from COUNT_FROM on are counted, whatever `days` says. Before the check-in timer fix
(job_clock.py) a run of deploys could stop the sweeps for hours, so earlier ticks are a thinner and
differently-timed sample than a normal week.

PASS MARK (agreed with the founder before the run, 2026-12-17): it should block almost none of the texts
the coach really sent. Read as: "silent" on at most 1 in 50 of them, and every one of those read by hand
(they are listed below, by tick id and reason, never by message text). With about 8 regular users the
first week is a first read, not a verdict.
"""
from __future__ import annotations

import collections
import sys
from datetime import datetime, timedelta, timezone

import config
from models import HeartbeatTick, TokenUsage, get_session

# The timer fix went live 2026-12-17 at about 10:30 UTC; counting starts at the next round hour after it.
COUNT_FROM = datetime(2026, 12, 17, 12, 0)


def main(days: int = 7) -> None:
    since = max(COUNT_FROM, datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days))
    s = get_session()
    try:
        ticks = (s.query(HeartbeatTick)
                 .filter(HeartbeatTick.decided_at >= since, HeartbeatTick.screen_verdict.isnot(None)).all())
        table = collections.Counter((bool(t.spoke), t.screen_verdict) for t in ticks)
        texts = sum(n for (spoke, _v), n in table.items() if spoke)
        silences = sum(n for (spoke, _v), n in table.items() if not spoke)
        missed = table[(True, "silent")]
        saved = table[(False, "silent")]
        cleared = missed + saved
        print(f"since {since:%Y-%m-%d %H:%M}Z: {len(ticks)} decisions with a shadow verdict "
              f"({texts} became texts, {silences} stayed silent)")
        if ticks:
            miss = f"{missed} of {texts} texts ({100 * missed / texts:.1f}%)" if texts else "no texts yet"
            print(f"  CLEARED AS SILENT: {cleared} of {len(ticks)} decisions ({100 * cleared / len(ticks):.0f}%)"
                  f"   |   MISS RATE: {miss}   (pass mark: at most 2%)")
        print(f"  coach TEXTED:      screen said speak {table[(True, 'speak')]:4d} | silent {missed:4d} | error {table[(True, 'error')]:4d}")
        print(f"  coach SILENT:      screen said speak {table[(False, 'speak')]:4d} | silent {saved:4d} | error {table[(False, 'error')]:4d}")
        errors = table[(True, "error")] + table[(False, "error")]
        if errors:
            print(f"  screen calls that failed: {errors} (counted as decisions, never as cleared)")
        users = collections.Counter(t.user_id for t in ticks if t.spoke and t.screen_verdict == "silent")
        for t in sorted((t for t in ticks if t.spoke and t.screen_verdict == "silent"), key=lambda t: t.decided_at):
            print(f"    MISS tick={t.id} user={t.user_id} at={t.decided_at:%m-%d %H:%M}Z reason={(t.reason or '')[:90]!r}")
        if users:
            print(f"  misses by user: {dict(users)}")
        cost = collections.Counter()
        for site, usd in (s.query(TokenUsage.site, TokenUsage.cost_usd)
                          .filter(TokenUsage.created_at >= since,
                                  TokenUsage.site.in_(("heartbeat.screen", "heartbeat.decide")))):
            cost[site] += usd or 0
            cost[site + "#"] += 1
        for site in ("heartbeat.decide", "heartbeat.screen"):
            n = cost[site + "#"]
            print(f"  {site}: {n} calls, ${cost[site]:.2f}" + (f" (${cost[site] / n:.4f} each)" if n else ""))
        print(f"  screen model: {config.HEARTBEAT_SCREEN_MODEL}, shadow on: {config.HEARTBEAT_SCREEN_SHADOW}")
    finally:
        s.close()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
