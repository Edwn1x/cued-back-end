"""Run one build simulation with the live model. Controlled by environment variables:

    SIMB_PERSONA=jordan [SIMB_MODE=realistic] [SIMB_DAYS=14] [SIMB_SEED=1] [SIMB_KIND=student]
    [SIMB_SCHOOL="uc berkeley"] [SIMB_BUDGET=5] ANTHROPIC_API_KEY=... \\
        pytest tests/simulation/test_run_build_sim.py --run-tier2 -q -s

Skipped unless SIMB_PERSONA is set. Costs real money: the coach is the app's own model calls.
"""
from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.tier2


def test_run(client, monkeypatch):
    persona = os.getenv("SIMB_PERSONA")
    if not persona:
        pytest.skip("set SIMB_PERSONA to run a build simulation")
    from tests.simulation.harness import BuildSim
    sim = BuildSim(client, monkeypatch, persona=persona, mode=os.getenv("SIMB_MODE", "realistic"),
                   seed=int(os.getenv("SIMB_SEED", "1")), days=int(os.getenv("SIMB_DAYS", "14")),
                   kind=os.getenv("SIMB_KIND", "student"), school=os.getenv("SIMB_SCHOOL") or None,
                   budget=float(os.getenv("SIMB_BUDGET", "5")),
                   probes=[p.strip() for p in os.getenv("SIMB_PROBES", "").split("|") if p.strip()],
                   # SIMB_FLAGS="INTAKE_IN_LOOP_ENABLED=true;OTHER=false"   SIMB_MID_PROBES="2:text|4:text"   SIMB_TAG=oneloop
                   flag_overrides=dict(x.split("=", 1) for x in os.getenv("SIMB_FLAGS", "").split(";") if "=" in x),
                   mid_probes={int(x.split(":", 1)[0]): x.split(":", 1)[1].strip()
                               for x in os.getenv("SIMB_MID_PROBES", "").split("|") if ":" in x},
                   tag=os.getenv("SIMB_TAG") or None)
    if os.getenv("SIMB_MOVED"):                    # "old1|old2>>new1|new2": stalled on the old flow, then moved to the new coach
        old_part, new_part = os.getenv("SIMB_MOVED").split(">>", 1)
        r = sim.run_moved([x.strip() for x in old_part.split("|") if x.strip()], [x.strip() for x in new_part.split("|") if x.strip()])
    else:
        r = sim.run_probes(sim.probes[:]) if os.getenv("SIMB_PROBES_ONLY") else sim.run()
    c = r["checks"]
    print(f"\n{persona} {r['mode']} seed {r['seed']}: {c['coach_texts']} coach texts, {c['their_texts']} from them, "
          f"most in a day {c['most_in_a_day']}, most in one go {c['largest_burst']}, setup finished {c['setup_finished']}, "
          f"errors {c['errors']}, cost {r['cost']}, stopped {r['stopped']}, prod flags {r['prod_flags_applied']}")
    for p in r["probe_answers"]:
        print("ASKED:", p["asked"], "\n   CUED:", " / ".join(p["cued"])[:600])
    print("transcript:", sim.out_dir)
