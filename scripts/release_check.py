"""Release check: rerun the release set against the live model and compare with the last run.

    python scripts/release_check.py                 # core set (this month's real misses)
    python scripts/release_check.py --set full      # everything in tests/release_set.py
    python scripts/release_check.py --only claims   # files whose name contains "claims"

A MOMENT is one test, with its repeated runs folded together (test_x[1], test_x[2], test_x[3] are one moment). The
model is not deterministic, so a moment passes on 2 of 3: a moment that already has three runs needs two of them; a
moment with fewer is rerun until it has three attempts, but only when it failed.

The result is saved under ~/.cache/cued/release/ (never in the repo) and compared with the last saved run:
  REGRESSED   passed last time, fails now   → exit 1, do not release
  STILL FAILS failed last time too          → exit 1 unless --allow-known
  FIXED / NEW / ok

Who answers. OpenAI, through openai_bridge as the founder's own number is, paid from the credits key (founder,
2026-12-28: all testing on the OpenAI credits, Claude's for the people texting; tests/live_provider.py). The run ends
with who answered how many calls and what each side cost. To put the set to Claude on purpose, which is the check
for a change that reaches the people Claude answers:

    CUED_LIVE_PROVIDER=claude AGENT_LOOP_MODEL=... COACH_MODEL=... AGENT_LOOP_EFFORT=... python scripts/release_check.py

Each provider keeps its own last run (last-core-openai.json, last-core.json), so a run is compared with the last one
the same model answered.

It needs the OpenAI key (OPENAI_API_KEY, .env or ~/.cache/cued/.openai_key) and ANTHROPIC_API_KEY (or
~/.cache/cued/.anthropic_key: memory, summaries and the graders are Claude's whoever answers), and costs real money:
the core set is roughly 130 live tests. Nothing here reaches production or sends a message (tier-2 tests run on the
local test database with sends stubbed).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = Path(os.getenv("CUED_RELEASE_DIR", "~/.cache/cued/release")).expanduser()
WHY: dict[str, list[str]] = {}          # moment → what each failed attempt said (kept so a failure can be read, not rerun)
RUN_RE = re.compile(r"(?:\[|-)([1-5])\]$")          # a trailing run index: test_x[2], test_x[case-2]
ATTEMPTS = 3


def moment_of(node: str) -> str:
    """tests/tier2/test_x.py::test_y[case-2] → tests/tier2/test_x.py::test_y[case]."""
    m = RUN_RE.search(node)
    if not m:
        return node
    head = node[:m.start()]
    return head + ("]" if node[m.start()] == "-" else "")


SPEND = None                            # a file each pytest run adds its count of calls and dollars to


def _env() -> dict:
    from tests import live_provider
    env = dict(os.environ)
    if not env.get("ANTHROPIC_API_KEY"):
        key = Path("~/.cache/cued/.anthropic_key").expanduser()
        if key.exists():
            env["ANTHROPIC_API_KEY"] = key.read_text().strip()
    live_provider.prepare(env)          # who answers, the credits key, production's effort (main() has checked the key)
    if SPEND:
        env["CUED_LIVE_SPEND"] = SPEND
    return env


def saved_as(which: str, who: str) -> str:
    """The name a set's runs are kept under: Claude's keep the name they always had."""
    return which if who == "claude" else f"{which}-{who}"


def run_pytest(targets: list[str]) -> dict[str, str]:
    """{node id: 'pass' | 'fail' | 'skip'} for one pytest run over `targets` (files or node ids)."""
    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as f:
        xml = f.name
    cmd = [sys.executable, "-m", "pytest", *targets, "--run-tier2", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}"]
    subprocess.run(cmd, cwd=ROOT, env=_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out: dict[str, str] = {}
    try:
        for case in ET.parse(xml).getroot().iter("testcase"):
            node = f"{case.get('classname', '').replace('.', '/')}.py::{case.get('name')}"
            if case.find("skipped") is not None:
                out[node] = "skip"
            elif case.find("failure") is not None or case.find("error") is not None:
                out[node] = "fail"
                bad = case.find("failure") if case.find("failure") is not None else case.find("error")
                WHY.setdefault(moment_of(node), []).append(" ".join((bad.get("message") or "").split())[:500])
            else:
                out[node] = "pass"
    finally:
        try:
            os.unlink(xml)
        except OSError:
            pass
    return out


def fold(results: list[dict[str, str]]) -> dict[str, dict]:
    """Attempts per moment across runs: {moment: {'pass': n, 'fail': n}}."""
    moments: dict[str, dict] = {}
    for r in results:
        for node, status in r.items():
            if status == "skip":
                continue
            m = moments.setdefault(moment_of(node), {"pass": 0, "fail": 0, "nodes": []})
            m[status] += 1
            if node not in m["nodes"]:
                m["nodes"].append(node)
    return moments


def verdict(m: dict) -> bool:
    n = m["pass"] + m["fail"]
    return m["pass"] >= math.ceil(2 * n / 3) if n else False


def check(files: list[str], *, log=print) -> dict[str, dict]:
    first = run_pytest(files)
    results = [first]
    moments = fold(results)
    # A failed moment with fewer than three attempts gets the rest of its attempts.
    for _ in range(ATTEMPTS - 1):
        again = [n for m in moments.values() if not verdict(m) and m["pass"] + m["fail"] < ATTEMPTS for n in m["nodes"]]
        if not again:
            break
        log(f"  rerunning {len(again)} failed test(s) for their remaining attempts")
        results.append(run_pytest(again))
        moments = fold(results)
    return moments


def compare(now: dict[str, dict], last: dict | None) -> list[tuple[str, str]]:
    rows = []
    before = (last or {}).get("moments", {})
    for name in sorted(now):
        ok = verdict(now[name])
        was = before.get(name, {}).get("ok")
        if ok:
            label = "FIXED" if was is False else ("NEW" if was is None and last else "ok")
        else:
            label = "REGRESSED" if was is True else ("STILL FAILS" if was is False else "FAILS")
        rows.append((label, name))
    return rows


def main(argv=None) -> int:
    global SPEND
    from tests import live_provider, release_set
    ap = argparse.ArgumentParser(description="Rerun the release set against the live model.")
    ap.add_argument("--set", choices=("core", "full"), default="core")
    ap.add_argument("--only", help="only files whose name contains this")
    ap.add_argument("--allow-known", action="store_true", help="exit 0 when the only failures also failed last time")
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args(argv)

    files = [f for f in release_set.files(args.set) if not args.only or args.only in f]
    if not files:
        print("nothing to run")
        return 2
    who = live_provider.name()
    missing = live_provider.prepare(dict(os.environ))
    if missing:
        print(missing)
        return 2
    started = time.time()
    print(f"release check: {len(files)} file(s), set={args.set}, answered by "
          + ("OpenAI, paid from the credits key" if who == "openai" else "Claude (CUED_LIVE_PROVIDER=claude)"))
    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as f:
        SPEND = f.name
    moments = check(files)
    spend = live_provider.Spend()
    for row in live_provider.read_spend(SPEND):
        spend.add(row)
    try:
        os.unlink(SPEND)
    except OSError:
        pass
    name = saved_as(args.set, who)
    last_path = OUT / f"last-{name}.json"
    last = json.loads(last_path.read_text()) if last_path.exists() and not args.only else None
    rows = compare(moments, last)

    by_file: dict[str, list] = {}
    for label, name in rows:
        by_file.setdefault(name.split("::")[0], []).append((label, name))
    for f in sorted(by_file):
        bad = [(l, n) for l, n in by_file[f] if l in ("REGRESSED", "STILL FAILS", "FAILS")]
        print(f"\n{'✗' if bad else '✓'} {f.rsplit('/', 1)[-1]}  ({len(by_file[f]) - len(bad)}/{len(by_file[f])} moments)")
        if bad:
            print(f"    guards: {release_set.guards(f)}")
        for label, name in by_file[f]:
            if label != "ok":
                m = moments[name]
                print(f"    {label:<11} {name.split('::', 1)[1]}  ({m['pass']} of {m['pass'] + m['fail']} attempts passed)")
                if label in ("REGRESSED", "STILL FAILS", "FAILS"):
                    for why in WHY.get(name, [])[:3]:
                        print(f"        - {why}")

    counts = {k: sum(1 for l, _ in rows if l == k) for k in ("ok", "NEW", "FIXED", "FAILS", "STILL FAILS", "REGRESSED")}
    mins = (time.time() - started) / 60
    print(f"\n{len(rows)} moments in {mins:.0f} min: " + ", ".join(f"{v} {k}" for k, v in counts.items() if v))
    print("\n".join(spend.lines(who)))
    if not args.no_save and not args.only:
        OUT.mkdir(parents=True, exist_ok=True)
        record = {"at": datetime.now().isoformat(timespec="seconds"), "set": args.set, "minutes": round(mins, 1),
                  "answered_by": who, "spend": spend.as_dict(),
                  "moments": {n: {"ok": verdict(m), "pass": m["pass"], "fail": m["fail"],
                                  **({"why": WHY[n][:3]} if n in WHY else {})} for n, m in moments.items()}}
        (OUT / f"{datetime.now():%Y%m%d-%H%M}-{name}.json").write_text(json.dumps(record, indent=1))
        last_path.write_text(json.dumps(record, indent=1))
    failing = counts["FAILS"] + counts["REGRESSED"] + (0 if args.allow_known else counts["STILL FAILS"])
    print("RELEASE CHECK: " + ("PASS" if not failing else "DO NOT RELEASE"))
    return 1 if failing else 0


if __name__ == "__main__":
    raise SystemExit(main())
