"""Meal truth run: the live coach over meals whose true numbers are known, scored.

    python scripts/meal_truth.py --set tests/meal_truth/stated.jsonl --build off
    python scripts/meal_truth.py --set ~/.cache/cued/meal_truth/nutrition5k/photos.jsonl --build off --label photos-off
    python scripts/meal_truth.py --set tests/meal_truth/stated.jsonl --build on --only eggs --limit 3
    python scripts/meal_truth.py --set tests/meal_truth/stated.jsonl ~/.cache/cued/meal_truth/nutrition5k/photos.jsonl
    python scripts/meal_truth.py --compare baseline-1226 build-1226
    python scripts/meal_truth.py --set <photos> --model claude-sonnet-5-6 --cue nutrition5k     # a Claude model by
                                                     # name, and the person saying how large the frame is
    python scripts/meal_truth.py --set <photos> --provider claude                               # Claude, on purpose

Who answers. OpenAI, as the founder's own number is, paid from the credits key (founder, 2026-12-28: all testing on
the OpenAI credits; tests/live_provider.py). --provider claude, or naming a Claude model with --model, puts the run
on Claude: that is a question about a Claude model, and it is paid from Claude's credits.

What it is for. Until 2026-12-26 nothing said how close a logged meal is to what was eaten, so no change to the
estimate could be shown to help. A truth set is a list of meals with their real numbers (tests/meal_truth/ holds the
text ones; scripts/meal_truth_fetch.py downloads weighed-plate photos). This runs the real reply loop on each one
(tests/tier2/test_meal_truth.py, against the local test database, nothing sent to anyone), reads what was logged,
and prints how far it is from the truth: typical miss, share within 10% and 20%, which way it leans, and how many
were a clean half, double or triple of the truth (the arithmetic failure). Each kind of case is reported apart:

    stated    every number needed is in the text, so the truth is exact arithmetic
    generic   a stated amount of a plain food; the truth is USDA's number for it
    photo     the amount has to be judged from the picture
    many      six or seven foods in one text, each scaled off its own label (tests/meal_truth/harder.jsonl)
    corrected a meal, then a text that corrects it ("it was 2, not 4"); the truth is the day after the correction

--build off is the coach as everyone has it; --build on turns on the meal-estimate build (the four switches named
in the test module) for the run. Run a set both ways and --compare them.

It costs real money (a few cents a meal: the standing instructions are read from the stored copy after the first
case). Keys: the OpenAI key (OPENAI_API_KEY, .env or ~/.cache/cued/.openai_key); ANTHROPIC_API_KEY or
~/.cache/cued/.anthropic_key (the calls beside the reply are Claude's); USDA_API_KEY or ~/.cache/cued/.usda_key (without one
the USDA look-up is not offered, as it would not be in production without its key). Reply effort is production's
(medium, a Railway variable) unless AGENT_LOOP_EFFORT or --effort says otherwise. Switches are production's when the
saved list is on this machine (CUED_PROD_FLAGS_JSON or --flags, default ~/.cache/cued/prod_flags.json).

A run is saved under ~/.cache/cued/meal_truth/<label>.json, never in the repo.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = Path(os.getenv("CUED_MEAL_TRUTH_DIR", "~/.cache/cued/meal_truth")).expanduser()
MODULE = "tests/tier2/test_meal_truth.py"
# What a person could say about a photo's scale, by name. Nutrition5k's overhead camera sits 35.9 cm above the
# plate and each pixel covers 5.957e-3 cm2 there (Thames et al. 2021, section 3), so the 640-pixel frame is 49 cm
# wide: the same kind of fact as "the plate is 10 inches across" or a fork lying beside it, and true of every photo.
CUES = {"nutrition5k": "for scale: the whole photo is about 19 inches (49 cm) wide, edge to edge"}


def _env(args) -> dict:
    env = dict(os.environ)
    if not env.get("ANTHROPIC_API_KEY"):
        key = Path("~/.cache/cued/.anthropic_key").expanduser()
        if key.exists():
            env["ANTHROPIC_API_KEY"] = key.read_text().strip()
    if not env.get("USDA_API_KEY"):
        key = Path("~/.cache/cued/.usda_key").expanduser()
        if key.exists():
            env["USDA_API_KEY"] = key.read_text().strip()
    env["AGENT_LOOP_EFFORT"] = args.effort or env.get("AGENT_LOOP_EFFORT") or "medium"
    if args.model:
        env["AGENT_LOOP_MODEL"] = args.model
    env["CUED_LIVE_PROVIDER"] = provider(args)       # openai: every reply through openai_bridge, as a listed number is
    from tests import live_provider
    env["_MISSING"] = live_provider.prepare(env) or ""
    cue = CUES.get(args.cue or "", args.cue or "")
    if cue:
        env["MEAL_TRUTH_CUE"] = cue
    else:
        env.pop("MEAL_TRUTH_CUE", None)
    if args.flags:
        env["CUED_PROD_FLAGS_JSON"] = str(Path(args.flags).expanduser())
    return env


def provider(args, env=None) -> str:
    """Who answers the run: what --provider says; else Claude when a Claude model is named; else what a live run
    is answered by (OpenAI, unless CUED_LIVE_PROVIDER says Claude)."""
    from tests import live_provider
    if args.provider:
        return "claude" if args.provider in ("claude", "anthropic") else "openai"
    if (args.model or "").lower().startswith("claude"):
        return "claude"
    return live_provider.name(env)


def _git_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def run(args) -> int:
    import meal_truth_score as mts
    sets = [Path(p).expanduser().resolve() for p in args.set]
    for p in sets:
        if not p.exists():
            print(f"no such set: {p}")
            return 2
    set_name = " + ".join(p.name for p in sets)
    OUT.mkdir(parents=True, exist_ok=True)
    label = args.label or datetime.now().strftime("%Y%m%d-%H%M%S")
    raw = OUT / f"{label}.jsonl"
    if raw.exists():
        raw.unlink()
    env = _env(args)
    if not env.get("ANTHROPIC_API_KEY"):
        print("no ANTHROPIC_API_KEY (and no ~/.cache/cued/.anthropic_key): nothing run")
        return 2
    missing = env.pop("_MISSING", "")
    if missing:
        print(missing + " Nothing run.")
        return 2
    env.update({"MEAL_TRUTH_SET": os.pathsep.join(str(p) for p in sets), "MEAL_TRUTH_OUT": str(raw), "MEAL_TRUTH_BUILD": args.build})
    for name, value in (("MEAL_TRUTH_ONLY", args.only), ("MEAL_TRUTH_LIMIT", args.limit)):
        if value:
            env[name] = str(value)
        else:
            env.pop(name, None)
    cmd = [sys.executable, "-m", "pytest", MODULE, "--run-tier2", "-q", "-p", "no:cacheprovider"]
    if args.verbose:
        cmd.append("-s")
    log = OUT / f"{label}.log"
    print(f"running {set_name} with the build {args.build} (effort {env['AGENT_LOOP_EFFORT']}), answered by "
          f"{'OpenAI, paid from the credits key' if env['CUED_LIVE_PROVIDER'] == 'openai' else 'Claude'}; log: {log}")
    with open(log, "w") as f:
        code = subprocess.run(cmd, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT).returncode
    results = [json.loads(line) for line in raw.read_text(encoding="utf-8").splitlines() if line.strip()] if raw.exists() else []
    if not results:
        print(f"no case finished (pytest exit {code}); see {log}")
        return 1
    scores = mts.score(results)
    cost = round(sum(r.get("cost_usd") or 0 for r in results), 2)
    saved = {"label": label, "set": set_name, "build": args.build, "effort": env["AGENT_LOOP_EFFORT"],
             "provider": "openai" if env["CUED_LIVE_PROVIDER"] == "openai" else "anthropic", "cue": env.get("MEAL_TRUTH_CUE") or None,
             "when": datetime.now().isoformat(timespec="seconds"), "git": _git_sha(), "pytest_exit": code,
             "cost_usd": cost, "models": sorted({str(r.get("model")) for r in results}),
             "scores": scores, "results": results}
    (OUT / f"{label}.json").write_text(json.dumps(saved, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    print(mts.report(scores, title=f"{label}: {set_name}, build {args.build}"))
    broke = [r["id"] for r in results if r.get("error")]
    if broke:
        print("Turns that raised: " + ", ".join(str(b) for b in broke))
    seconds = sorted(r.get("seconds") or 0 for r in results)
    print(f"Cost ${cost:.2f} for {len(results)} meal{'s' if len(results) != 1 else ''}; a turn took {seconds[len(seconds) // 2]}s at the middle. "
          f"Saved: {OUT / (label + '.json')}")
    return 0


def _load(name: str) -> dict:
    p = Path(name).expanduser()
    if not p.exists():
        p = OUT / (name if name.endswith(".json") else f"{name}.json")
    return json.loads(p.read_text(encoding="utf-8"))


def compare(a_name: str, b_name: str) -> int:
    import meal_truth_score as mts
    a, b = _load(a_name), _load(b_name)
    print(f"{a['label']}: {a['set']}, build {a['build']}, {a.get('git')}, ${a.get('cost_usd')}")
    print(f"{b['label']}: {b['set']}, build {b['build']}, {b.get('git')}, ${b.get('cost_usd')}")
    # scored again from the saved results, so two runs saved by different versions of the scoring still line up
    print(mts.compare(mts.score(a["results"]), mts.score(b["results"]), name_a=a["label"][:15], name_b=b["label"][:15]))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--set", nargs="+", help="the truth set, one JSON case per line (several are run as one)")
    ap.add_argument("--build", default="off",
                    help="the meal-estimate build for the run: off, on, or the switches to turn on by name "
                         "(MEAL_AMOUNTS_ENABLED,MEAL_PORTIONS_ENABLED)")
    ap.add_argument("--only", help="only the cases whose id contains this")
    ap.add_argument("--limit", type=int, help="at most this many cases")
    ap.add_argument("--label", help="the name the run is saved under (default: the time)")
    ap.add_argument("--effort", help="reply effort for the run (default: AGENT_LOOP_EFFORT, else medium)")
    ap.add_argument("--flags", help="the saved list of production's switches to run with")
    ap.add_argument("--model", help="a Claude reply model for the run, by name: puts the run on Claude")
    ap.add_argument("--provider", choices=("openai", "claude", "anthropic"),
                    help="who answers (default openai, paid from the credits key; claude is for a question about a Claude model)")
    ap.add_argument("--cue", help="a sentence about scale added to every photo's text, or a name from CUES")
    ap.add_argument("--verbose", action="store_true", help="each case's line in the log as it finishes")
    ap.add_argument("--compare", nargs=2, metavar=("A", "B"), help="two saved runs, side by side")
    args = ap.parse_args()
    if args.compare:
        return compare(*args.compare)
    if not args.set:
        ap.error("--set is required (or --compare A B)")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
