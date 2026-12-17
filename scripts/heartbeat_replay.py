"""Replay candidate "skip this check-in decision" rules against what the coach actually did.

Read-only. Every heartbeat tick is on file (heartbeat_ticks: when, whether the model ran, whether it
texted, the recheck time it asked for). This walks the last N days and, for each candidate rule, counts the
model decisions it would have skipped, what those cost, and — the number that matters — how many of the
texts the coach DID send it would have silenced. A rule is only safe to turn on if that last number is ~0.

    railway ssh -- sh -c "cd /app && PYTHONPATH=/app python scripts/heartbeat_replay.py --days 7"

First run, 2026-12-17, 7 days (910 model decisions, 89 texts, ~$0.084 a decision):
    honour the coach's own recheck time   skips 665  ($56/wk)   silences 46 of 89 texts   -> not safe
    skip when nothing new from them (3h)  skips 602  ($51/wk)   silences 23 of 89 texts   -> not safe
    no look midnight-6am local, unless    skips  76  ($6/wk)    silences  0 of 89 texts   -> safe that week
      they texted in the last 90 min
The first two are why a cheaper FIRST-PASS model (shadowed against the real decision) is the open question,
not another code rule: a quarter to a half of the proactive texts come out of "nothing new" moments.

Add a candidate by adding a function to RULES: it gets the decision and the state so far and returns True
to skip.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def _ran_model(spoke: bool, reason: str | None) -> bool:
    r = (reason or "").lower()
    return bool(spoke) or not (r.startswith("guardrail") or r.startswith("skipped") or r.startswith("error"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--cost", type=float, default=0.0, help="$ per model decision; 0 = measure it from token_usage")
    args = ap.parse_args()

    from sqlalchemy import func
    from models import get_session, HeartbeatTick as H, Message, Meal, TokenUsage as T, User
    s = get_session()
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=args.days)

    cost = args.cost
    if not cost:
        n, usd = s.query(func.count(T.id), func.sum(T.cost_usd)).filter(T.created_at > since, T.site == "heartbeat.decide").one()
        cost = (usd or 0) / n if n else 0.0

    ticks = defaultdict(list)
    for u, at, spoke, reason, rc in (s.query(H.user_id, H.decided_at, H.spoke, H.reason, H.recheck_at)
                                     .filter(H.decided_at > since).order_by(H.decided_at).all()):
        ticks[u].append({"at": at, "spoke": bool(spoke), "ran": _ran_model(spoke, reason), "recheck": rc})
    acts = defaultdict(list)          # anything new from them: a text or a logged meal
    for u, at in s.query(Message.user_id, Message.created_at).filter(Message.created_at > since - timedelta(days=1), Message.direction == "in").all():
        acts[u].append(at)
    for u, at in s.query(Meal.user_id, Meal.eaten_at).filter(Meal.eaten_at > since - timedelta(days=1)).all():
        if at:
            acts[u].append(at)
    tz = {u: (z or "America/Los_Angeles") for u, z in s.query(User.id, User.user_timezone).all()}

    def new_between(u, t0, t1) -> bool:
        return any(t0 < x <= t1 for x in acts.get(u, []))

    def honour_recheck(u, d, st) -> bool:
        a = st.get("anchor")          # the last model decision, if it chose silence
        return bool(a and a["recheck"] and d["at"] < a["recheck"] and not new_between(u, a["at"], d["at"]))

    def nothing_new(u, d, st) -> bool:
        p = st.get("prev")
        return bool(p and (d["at"] - p["at"]).total_seconds() <= 3 * 3600 and not new_between(u, p["at"], d["at"]))

    def night(u, d, st) -> bool:
        try:
            hour = d["at"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz.get(u, "America/Los_Angeles"))).hour
        except Exception:  # noqa: BLE001
            return False
        return hour < 6 and not any(0 <= (d["at"] - x).total_seconds() <= 5400 for x in acts.get(u, []))

    RULES = {"honour the coach's own recheck time": honour_recheck,
             "skip when nothing new from them (<=3h)": nothing_new,
             "no look midnight-6am local unless they texted in the last 90 min": night}

    out = {k: [0, 0] for k in RULES}
    decisions = texts = 0
    for u, ts in ticks.items():
        st: dict = {}
        for d in ts:
            if not d["ran"]:
                continue
            decisions += 1
            texts += d["spoke"]
            for name, rule in RULES.items():
                if rule(u, d, st):
                    out[name][0] += 1
                    out[name][1] += d["spoke"]
            st["prev"] = d
            st["anchor"] = None if d["spoke"] else d
    print(f"{args.days} days: {decisions} model decisions, {texts} texts sent, ${cost:.3f} a decision")
    for name, (skips, lost) in out.items():
        print(f"  {name:<66} skips {skips:>4} (${skips * cost:6.2f})   silences {lost} of {texts} texts")


if __name__ == "__main__":
    main()
