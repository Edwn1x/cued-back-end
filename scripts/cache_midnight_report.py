"""
What happens to the prompt cache around 00:00 UTC. READ-ONLY.

    python scripts/cache_midnight_report.py [days=7]

Every tool-bearing cached prompt is stored again once a day just after midnight UTC (2x input price). For
each midnight in the window this prints three things side by side:

  PROBES           the forced looks at every held prefix at 23:58, 00:02 and 00:10 UTC (cache_keepalive.probe).
                   The bytes are a stored snapshot, so they cannot differ between looks. "warm" = it read;
                   "gone" = identical bytes, nothing to read; the last word is what the API's own cache
                   diagnostics said ("match" = the two requests are the same).
  PREFIX CHANGES   a real call sent a cached prefix that differs from the one its site sent before, and
                   which part moved (tools / system / settings).
  RE-STORES        real calls between 23:50 and 00:30 that wrote 20k+ tokens to the cache.

How to read it:
  warm at 23:58, gone at 00:02, no prefix change  -> the entry is dropped on the API's side at midnight. If
      only the rows with server_tools=yes do it, the web search tool's own text carries the date.
  a prefix change at 00:0x                        -> our bytes change at midnight; the part named is where.
  warm at all three, and re-stores anyway         -> the real calls differ from what the keep-alive holds;
      look at the prefix changes for the same minutes.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone

from models import CacheEvent, TokenUsage, get_session


def main(days: int = 7) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    s = get_session()
    try:
        for back in range(days):
            m = midnight - timedelta(days=back)
            lo, hi = m - timedelta(minutes=10), m + timedelta(minutes=30)
            events = (s.query(CacheEvent).filter(CacheEvent.created_at >= lo, CacheEvent.created_at < hi)
                      .order_by(CacheEvent.created_at).all())
            writes = (s.query(TokenUsage).filter(TokenUsage.created_at >= lo, TokenUsage.created_at < hi,
                                                 TokenUsage.cache_creation_input_tokens >= 20000)
                      .order_by(TokenUsage.created_at).all())
            if not events and not writes:
                continue
            print(f"== 00:00 UTC {m:%a %Y-%m-%d}")
            for e in (e for e in events if e.kind == "probe"):
                print(f"   PROBE   {e.created_at:%H:%M:%S} {e.site:<22} server_tools={'yes' if e.server_tools else 'no ':<3} "
                      f"read={e.read_tokens or 0:>6} wrote={e.write_tokens or 0:>6}  {e.detail}")
            for e in (e for e in events if e.kind == "prefix_changed"):
                print(f"   CHANGE  {e.created_at:%H:%M:%S} {e.site:<22} server_tools={'yes' if e.server_tools else 'no ':<3} {e.detail}")
            for r in writes:
                print(f"   RESTORE {r.created_at:%H:%M:%S} {r.site:<22} wrote={r.cache_creation_input_tokens:>6} "
                      f"read={r.cache_read_input_tokens or 0:>6} ${r.cost_usd or 0:.2f}")
        total = s.query(CacheEvent).count()
        print(f"cache_events on file: {total}")
    finally:
        s.close()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
