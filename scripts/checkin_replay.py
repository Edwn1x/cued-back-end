"""Put saved check-in decisions to another model, and compare with what the coach did. READ-ONLY on prod.

Every check-in decision that reaches the model is saved for 14 days (heartbeat._save_seen): the per-person block
it was shown, the tools it had, and what it chose. This asks a candidate setup the same question, one saved
decision at a time, and counts where the two part ways. It is how a cheaper way to decide gets judged on real
cases in an afternoon; before the decisions were saved, each idea needed a week of live shadow.

    python scripts/checkin_replay.py --days 7                    # what would run and what it would cost; no model call
    python scripts/checkin_replay.py --days 7 --yes              # run it: BILLED, needs the founder's yes
    python scripts/checkin_replay.py --days 7 --model claude-sonnet-5-6 --effort low --silent-sample 150 --yes

The candidate is claude-sonnet-5-6 unless --model says otherwise (founder, 2026-12-24: "we'll use sonnet 5.6").
Check-in decisions were $63 of a $210 week on claude-opus-5-5; at Sonnet's prices the same calls are about half.

What is replayed: every saved decision where the coach TEXTED, and a sample of the ones where it stayed silent
(--silent-sample, 0 = all). The texts are the point: a cheaper decider that drops them is no saving.

What it prints:
    coach texted,   candidate texts        both speak (the texts are side by side in the pairs file, to be read)
    coach texted,   candidate silent       DROPPED: each one listed with the coach's text and the candidate's reason
    coach silent,   candidate texts        ADDED: each one listed with the text it would have sent
    coach silent,   candidate silent       agreed
    and the candidate's measured cost per decision beside the coach's own from token_usage.

Limits, so the numbers are read for what they are. The candidate's FIRST decision is compared with the coach's
final one: a poll handed back, a second look or a guard after the decision is not replayed. The standing
instructions are today's, not the day's the decision was made: each saved row carries a fingerprint of the ones it
was sent, and the count that no longer match is printed. A search the candidate asks for really runs ($0.01 each).

Where the pairs go: ~/.cache/cued/checkin_replay/<stamp>/pairs.jsonl. Never the repo: they hold people's context.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PGURL_FILE = Path("~/.cache/cued/.pgurl").expanduser()
OUT = Path("~/.cache/cued/checkin_replay").expanduser()
# $ per million tokens: input, 5-minute write, 1-hour write, read, output (Anthropic's price page, 2026-12-24)
PRICES = {"claude-sonnet-5-6": (2.0, 2.5, 4.0, 0.10, 10.0), "claude-sonnet-5-5": (2.0, 2.5, 4.0, 0.10, 10.0),
          "claude-opus-5-5": (4.0, 5.0, 8.0, 0.20, 20.0), "claude-opus-5-6": (4.0, 5.0, 8.0, 0.20, 20.0),
          "claude-haiku-5-5": (0.10, 0.125, 0.20, 0.01, 0.50)}


def connect():
    """A connection that cannot write: read-only at the session level and per transaction."""
    import psycopg
    url = os.environ.get("SIM_DATABASE_URL") or (PGURL_FILE.read_text().strip() if PGURL_FILE.exists() else "")
    if not url:
        sys.exit("no database url: set SIM_DATABASE_URL or put it in ~/.cache/cued/.pgurl")
    conn = psycopg.connect(url, connect_timeout=15,
                           options="-c default_transaction_read_only=on -c statement_timeout=60000")
    conn.read_only = True
    return conn


def _production_switches() -> int:
    """The app's switches as production has them (the saved copy the live tests use), set before config is read, so
    the standing instructions built here are the ones production sends. Never the database url or a key."""
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if not saved.exists():
        return 0
    n = 0
    for k, v in json.loads(saved.read_text()).items():
        if k.endswith(("_ENABLED", "_SHADOW")) or k in ("HEARTBEAT_WEB_SEARCH", "PROMPT_CACHE_TTL"):
            os.environ.setdefault(k, str(v))
            n += 1
    return n


def load(conn, days: int) -> list[dict]:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    cur = conn.cursor()
    cur.execute("select id, user_id, created_at, context, actions from turn_contexts "
                "where kind = 'checkin' and actions is not null and created_at >= %s order by id", (since,))
    out = []
    for rid, uid, at, ctx, act in cur.fetchall():
        try:
            did = json.loads(zlib.decompress(bytes(act)).decode("utf-8"))
            text = zlib.decompress(bytes(ctx)).decode("utf-8")
        except Exception:  # noqa: BLE001
            continue
        extra = did.get("extra") or {}
        out.append({"id": rid, "user": uid, "at": at, "context": text, "spoke": bool(extra.get("spoke")),
                    "reply": did.get("reply") or "", "reason": extra.get("reason"), "extra": extra,
                    "calls": did.get("calls") or []})
    return out


def coach_cost(conn, days: int) -> tuple[int, float]:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    cur = conn.cursor()
    cur.execute("select count(*), coalesce(sum(cost_usd), 0) from token_usage where site = 'heartbeat.decide' "
                "and created_at >= %s", (since,))
    n, usd = cur.fetchone()
    return int(n or 0), float(usd or 0)


def request(row: dict, model: str, effort: str) -> dict:
    """The decision's request as heartbeat._decide builds it, with the saved per-person block in place of a fresh one."""
    import heartbeat
    from agent_loop import _voice_prompt, stable_cache_control
    from agent_tools import SEND_POLL_TOOL, WEB_SEARCH_TOOL
    x = row["extra"]
    system = [{"type": "text", "text": _voice_prompt(row["user"]), "cache_control": stable_cache_control()}]
    if int(x.get("cached_blocks") or 2) >= 2:
        # The fixed instructions were their own stored block (HEARTBEAT_STATIC_CACHE_ENABLED, production's setting).
        # With it off they are inside the saved block already, as they were sent.
        system.append({"type": "text", "text": heartbeat.standing_prompt(bool(x.get("person_first"))),
                       "cache_control": stable_cache_control()})
    system.append({"type": "text", "text": row["context"]})
    tools = [heartbeat.SEND_TEXT_TOOL, heartbeat.STAY_SILENT_TOOL]
    if "send_poll" in (x.get("tools") or []):
        tools.append(SEND_POLL_TOOL)
    if "web_search" in (x.get("tools") or []):
        tools.append(WEB_SEARCH_TOOL if x.get("search_localized")
                     else {k: v for k, v in WEB_SEARCH_TOOL.items() if k != "user_location"})
    import config
    return dict(model=model, max_tokens=config.HEARTBEAT_DECIDE_MAX_TOKENS, thinking={"type": "adaptive"},
                output_config={"effort": effort}, system=system, tools=tools,
                messages=[{"role": "user", "content": heartbeat.TICK_LINE}])


def standing_matches(row: dict, req: dict) -> bool:
    standing = "\n".join(b.get("text", "") for b in req["system"][:-1])
    return hashlib.sha1(standing.encode("utf-8")).hexdigest()[:12] == (row["extra"].get("standing_sha") or "")


def ask(client, req: dict) -> dict:
    """One decision from the candidate: its first choice, resumed only through a paused search."""
    usage = {"in": 0, "w5": 0, "w1h": 0, "r": 0, "out": 0, "search": 0}
    messages = list(req["messages"])
    for _ in range(4):
        resp = client.messages.create(**{**req, "messages": messages})
        u = resp.usage
        w = getattr(u, "cache_creation_input_tokens", 0) or 0
        w1h = min(w, getattr(getattr(u, "cache_creation", None), "ephemeral_1h_input_tokens", 0) or 0)
        usage["in"] += u.input_tokens or 0
        usage["w1h"] += w1h
        usage["w5"] += w - w1h
        usage["r"] += getattr(u, "cache_read_input_tokens", 0) or 0
        usage["out"] += u.output_tokens or 0
        usage["search"] += getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0
        if resp.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": resp.content})
            continue
        break
    calls = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
    text = " ".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", None) == "text").strip()
    by = {b.name: (b.input or {}) for b in calls}
    if "send_text" in by and str(by["send_text"].get("message") or "").strip():
        out = {"spoke": True, "said": str(by["send_text"]["message"]).strip()}
        if "send_poll" in by:
            out["said"] += f" --- [poll \"{by['send_poll'].get('title')}\"]"
    elif "send_poll" in by:
        out = {"spoke": True, "said": f"[poll \"{by['send_poll'].get('title')}\": "
                                      + " / ".join(map(str, by["send_poll"].get("options") or [])) + "]"}
    elif "stay_silent" in by:
        out = {"spoke": False, "said": str(by["stay_silent"].get("reason") or "chose silence")}
    elif text:
        out = {"spoke": True, "said": text}                  # words without the tool: the live code sends them
    else:
        out = {"spoke": False, "said": f"nothing ({resp.stop_reason})"}
    out.update(stop=resp.stop_reason, usage=usage)
    return out


def dollars(usage: dict, model: str) -> float:
    i, w5, w1h, r, o = PRICES.get(model, PRICES["claude-sonnet-5-6"])
    return (usage["in"] * i + usage["w5"] * w5 + usage["w1h"] * w1h + usage["r"] * r + usage["out"] * o) / 1e6 \
        + usage["search"] * 0.01


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--model", default="claude-sonnet-5-6")
    ap.add_argument("--effort", default="low", help="the live decision runs at low")
    ap.add_argument("--silent-sample", type=int, default=150, help="how many silent decisions to replay; 0 = all")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many (a first look)")
    ap.add_argument("--seed", type=int, default=1224)
    ap.add_argument("--yes", action="store_true", help="really call the model (billed)")
    args = ap.parse_args()

    n_flags = _production_switches()
    conn = connect()
    rows = load(conn, args.days)
    n_live, usd_live = coach_cost(conn, args.days)
    conn.close()
    spoke = [r for r in rows if r["spoke"]]
    silent = [r for r in rows if not r["spoke"]]
    random.Random(args.seed).shuffle(silent)
    picked = spoke + (silent if not args.silent_sample else silent[:args.silent_sample])
    picked.sort(key=lambda r: r["id"])
    if args.limit:
        picked = picked[:args.limit]
    per_live = usd_live / n_live if n_live else 0.0
    # A first guess before anything runs: the per-person block is fresh input, the standing part a read, a short answer.
    chars = sum(len(r["context"]) for r in picked)
    i, _, w1h, rd, o = PRICES.get(args.model, PRICES["claude-sonnet-5-6"])
    guess = (chars / 3.3 * i + len(picked) * (30000 * rd + 250 * o)) / 1e6 + 41000 * w1h / 1e6
    print(f"saved check-in decisions, last {args.days} days: {len(rows)} ({len(spoke)} texted, {len(silent)} silent)")
    print(f"to replay on {args.model} at effort {args.effort}: {len(picked)} "
          f"({sum(r['spoke'] for r in picked)} texted, {sum(not r['spoke'] for r in picked)} silent)")
    print(f"the coach's own cost for the period: {n_live} model calls, ${usd_live:.2f} (${per_live:.4f} each)")
    print(f"rough cost of this replay: ${guess:.2f}   (production switches read: {n_flags})")
    if not rows:
        print("nothing saved yet: decisions are saved from the deploy that carries heartbeat._save_seen.")
        return
    if not args.yes:
        print("\nnot run: add --yes to call the model (billed).")
        return

    from llm_client import make_client
    client = make_client()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = OUT / f"{stamp}-{args.model}-{args.effort}"
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs = (out_dir / "pairs.jsonl").open("w", encoding="utf-8")
    grid = {(a, b): [] for a in (True, False) for b in (True, False)}
    total, stale, failed = 0.0, 0, 0
    for k, row in enumerate(picked, 1):
        req = request(row, args.model, args.effort)
        stale += not standing_matches(row, req)
        try:
            got = ask(client, req)
        except Exception as e:  # noqa: BLE001 — one refused request must not lose the run
            failed += 1
            print(f"  [{k}/{len(picked)}] row {row['id']} failed: {str(e)[:160]}")
            continue
        cost = dollars(got["usage"], args.model)
        total += cost
        grid[(row["spoke"], got["spoke"])].append((row, got))
        pairs.write(json.dumps({"row": row["id"], "user": row["user"], "at": row["at"].isoformat(),
                                "coach_spoke": row["spoke"], "coach": row["reply"] or row["reason"],
                                "candidate_spoke": got["spoke"], "candidate": got["said"], "stop": got["stop"],
                                "cost": round(cost, 5), "usage": got["usage"]}, ensure_ascii=False) + "\n")
        if k % 25 == 0:
            print(f"  {k}/{len(picked)} done, ${total:.2f} so far")
    pairs.close()

    done = sum(len(v) for v in grid.values())
    print(f"\n{args.model} at effort {args.effort}, {done} decisions replayed ({failed} failed)")
    print(f"  coach texted,  candidate texts    {len(grid[(True, True)])}")
    print(f"  coach texted,  candidate silent   {len(grid[(True, False)])}   <- dropped")
    print(f"  coach silent,  candidate texts    {len(grid[(False, True)])}   <- added")
    print(f"  coach silent,  candidate silent   {len(grid[(False, False)])}")
    sent = len(grid[(True, True)]) + len(grid[(True, False)])
    if sent:
        print(f"  of the {sent} texts the coach sent, the candidate would have dropped {len(grid[(True, False)])}")
    if done:
        print(f"  cost per decision: candidate ${total / done:.4f}, coach ${per_live:.4f}   (this run: ${total:.2f})")
    if stale:
        print(f"  {stale} of them were asked with standing instructions that have changed since the day they were made")
    for label, key in (("DROPPED (the coach sent this; the candidate stayed silent)", (True, False)),
                       ("ADDED (the coach stayed silent; the candidate would send this)", (False, True))):
        if grid[key]:
            print(f"\n{label}")
        for row, got in grid[key]:
            print(f"  u{row['user']} {row['at']:%m-%d %H:%M} UTC")
            print(f"     coach:     {(row['reply'] or row['reason'] or '')[:300]}")
            print(f"     candidate: {got['said'][:300]}")
    print(f"\nevery pair, to read side by side: {out_dir / 'pairs.jsonl'}")


if __name__ == "__main__":
    main()
