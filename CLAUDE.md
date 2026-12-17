# CLAUDE.md

Guidance for Claude Code (and any other agent session) working in this repository.

## Deploys

Merging to `main` deploys to production (Railway, project `athletic-heart`: `web` and `sidecar`).

### Prompt and tool-text changes ship once a day, just before 4pm Pacific (00:00 UTC)

Founder's rule, 2026-12-17. A change counts as prompt or tool text if it alters anything in the cached part of a model request:

- anything under `prompts/`
- a tool's `description` or `input_schema` (`agent_tools.py`, `handoffs.py`, `heartbeat.py`, and any other `*_TOOL` definition), or the order or set of tools sent
- the stable system blocks (`agent_loop._voice_prompt`, `heartbeat.HEARTBEAT_PROMPT`, the routing and training-knowledge blocks)

Hold these and merge them together in one batch just before 4pm Pacific. When you open such a PR, say in it that it is prompt or tool text and is waiting for the daily batch; do not merge it on its own.

Two exceptions:

- A real bug fix can go out at any time, prompt text included.
- Code that leaves those bytes alone can go out at any time.

Why: tools render before the system prompt, so any such edit makes every cached copy of the ~77k-token prefix be stored again at twice the input price. In the week to 2026-12-17 there were 53 deploys, about 30 of them touching prompt or tool text, and cache writes were 32% of model spend. Every tool-bearing prefix is also stored again once a day just after 00:00 UTC, so a batch that lands just before it pays for one re-store instead of two.

Around the public launch on 2027-01-19, slow prompt changes down further so new users get a stable coach.

### Avoid trickling merges

Stack related changes into one merge rather than several a few minutes apart. Every deploy restarts the process, and interval jobs count from process start. The check-in sweep now resumes its clock across a deploy (`job_clock.py`); the other interval jobs (calendar, Google Health and Canvas syncs, onboarding re-engagement, the episodic digest, the 6-hour bCourses sync) still start from zero each time.

## Tests

```bash
python -m pytest tests/tier1 -q -p no:cacheprovider
```

Tier 1 runs against a throwaway Postgres with the model stubbed (`tests/_fake_anthropic.py`); it never calls a real API and never texts anyone. CI does not install `time_machine`: pin clocks by passing `now=` or patching the module's own clock helper.
