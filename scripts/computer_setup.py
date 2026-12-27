#!/usr/bin/env python3
"""One-time setup for the coach's computer (computer.py): make the worker and its sandbox template
on Anthropic's side and print the two ids the app needs.

    ANTHROPIC_API_KEY=... python scripts/computer_setup.py            # first time: creates both
    ANTHROPIC_API_KEY=... python scripts/computer_setup.py --update   # after editing the worker's
                                                                      # prompt or tools in computer.py
    ANTHROPIC_API_KEY=... python scripts/computer_setup.py --check    # is the stored worker the one in
                                                                      # computer.py? changes nothing

A deploy does not move the worker: it is stored on Anthropic's side, so a merged change to its prompt, tools
or model reaches people only when `--update` is run (in the live container: `railway ssh --service web --
python scripts/computer_setup.py --update`). It is a change to what a model is sent, so it goes with the
daily batch and its changelog line, run in the same sitting as the merge. `--check` says whether that is owed.

Then set in Railway (web):  COMPUTER_AGENT_ID, COMPUTER_ENVIRONMENT_ID, and when ready
COMPUTER_ENABLED=true (optionally COMPUTER_USER_IDS=<your user id> to try it alone first).

The worker ("agent") and the sandbox template ("environment") are stored objects: they are made once
and every job starts a session against them. Never create them from the request path. `--update`
reads COMPUTER_AGENT_ID / COMPUTER_ENVIRONMENT_ID from the environment and writes a new version of
the worker; jobs already running keep the version they started on.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    import anthropic
    import computer

    client = anthropic.Anthropic()
    spec = computer.agent_spec()
    env_spec = computer.environment_spec()

    if "--check" in sys.argv:
        agent_id = os.getenv("COMPUTER_AGENT_ID", "").strip()
        if not agent_id:
            print("--check needs COMPUTER_AGENT_ID in the environment", file=sys.stderr)
            return 2
        current = client.beta.agents.retrieve(agent_id)
        model = getattr(current.model, "id", current.model)
        behind = [what for what, same in (("model", model == spec["model"]),
                                          ("instructions", (current.system or "") == spec["system"])) if not same]
        print(f"worker {agent_id} version {current.version}, model {model}: "
              + ("same as computer.py" if not behind else "BEHIND computer.py on " + " and ".join(behind) + " (run --update)"))
        return 1 if behind else 0

    if "--update" in sys.argv:
        agent_id = os.getenv("COMPUTER_AGENT_ID", "").strip()
        env_id = os.getenv("COMPUTER_ENVIRONMENT_ID", "").strip()
        if not agent_id or not env_id:
            print("--update needs COMPUTER_AGENT_ID and COMPUTER_ENVIRONMENT_ID in the environment", file=sys.stderr)
            return 2
        current = client.beta.agents.retrieve(agent_id)
        agent = client.beta.agents.update(agent_id, version=current.version, name=spec["name"], model=spec["model"],
                                          system=spec["system"], tools=spec["tools"])
        client.beta.environments.update(env_id, config=env_spec["config"])
        print(f"updated worker {agent.id} to version {agent.version}; sandbox template {env_id} refreshed")
        return 0

    env = client.beta.environments.create(name=env_spec["name"], config=env_spec["config"])
    agent = client.beta.agents.create(name=spec["name"], model=spec["model"], system=spec["system"], tools=spec["tools"])
    print("set these on the web service:")
    print(f"  COMPUTER_AGENT_ID={agent.id}")
    print(f"  COMPUTER_ENVIRONMENT_ID={env.id}")
    print("then COMPUTER_ENABLED=true (and COMPUTER_USER_IDS=<id> to limit who gets it)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
