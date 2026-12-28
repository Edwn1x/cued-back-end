# CLAUDE.md

Guidance for Claude Code (and any other agent session) working in this repository.

## Deploys

Merging to `main` deploys to production (Railway, project `athletic-heart`: `web` and `sidecar`).

### The daily batch: prompt text, tool text, the model, reply effort and other reply settings

Founder's rule (2026-12-17; moved to the night on 2026-12-21). These ship **once a day, at 4:50am Pacific**, together, and each one gets **one line in `COACH_CHANGELOG.md`** that the founder reads.

A change belongs to the batch if it alters what the model is sent or how it is asked to answer:

- anything under `prompts/`
- a tool's `description` or `input_schema` (`agent_tools.py`, `handoffs.py`, `heartbeat.py`, any other `*_TOOL` definition), or the order or set of tools sent
- the stable system blocks (`agent_loop._voice_prompt`, `heartbeat.HEARTBEAT_PROMPT`, the routing and training-knowledge blocks)
- the model (`AGENT_LOOP_MODEL`, `HEARTBEAT_SCREEN_MODEL`, any other model id), reply effort (`AGENT_LOOP_EFFORT`), thinking, max tokens, the web search tool's version or settings, and any other setting of a model call the coach makes
- switching on a flag whose effect is one of the above (a pull request that is "switched off" changes nothing when merged; its switch is the change)

How to ship one:

1. Open the pull request as usual and give it the label **`daily-batch`**.
2. Put one line in its description that starts with `Changelog:` and says, in plain words a non-engineer can read, what changes for the people texting the coach. Example: `Changelog: reply effort goes from low to medium, so replies think longer before answering`.
3. Leave it. `.github/workflows/daily-batch.yml` runs `scripts/daily_batch.py` at 4:50am Pacific (GitHub starts scheduled runs hours late, so it is started many times a night and the script picks the one in the window between 4:00 and 5:20am; a missed day is said on the log issue): it merges every labelled pull request that is green, merges cleanly and has its line, adds the lines to `COACH_CHANGELOG.md`, and comments on the issue "Daily batch log" with what shipped and what was left out and why. A pull request it leaves out keeps its label and is tried again the next day.

Do not merge a batch pull request yourself, and do not change one of these settings with a Railway variable on your own: make the setting's default in `config.py` the change, in a labelled pull request, so it rides the batch and reaches the changelog. If a Railway variable is the only way (a secret, a per-person trial list), flip it next to a batch (4:45 to 4:55am) or in another quiet hour, and add the changelog line by hand in the same sitting.

Two exceptions, both still owing a changelog line when they change any of the things above:

- A real bug fix can go out at any time.
- Code that leaves those things alone can go out at any time, and needs no line.

Why: tools render before the system prompt, so any such edit makes every cached copy of the ~77k-token prefix be stored again at twice the input price; in the week to 2026-12-17 there were 53 deploys, about 30 of them touching prompt or tool text, and cache writes were 32% of model spend. Some cached prompts are also dropped on Anthropic's side once a day at 00:00 UTC (4pm Pacific): on 2026-12-18, four of the seven that carry web search, and not the one without it. The batch used to land just before that to pay for those once instead of twice; on 2026-12-21 the founder moved it to 4:50am, the quietest half hour of the day (3 texts in from people between 4:30 and 5:00am over four weeks, against about 100 an hour in the afternoon) and after the nightly jobs, because a deploy restarts the process under whoever is texting. And a setting changed quietly (reply effort went to medium on 2026-12-17) moves reply time and cost for everyone with no record of when.

Around the public launch on 2027-01-19, slow these changes down further so new users get a stable coach.

### Merged, on for the founder first

Founder, 2026-12-23: "test them and then merge them and turn on switches only for me". A build can be merged with its switch off by default and on for the trial list alone (`trial.on(switch, user)`; the list is `config.PERSON_FIRST_TRIAL_USER_IDS`, the founder's own account). Everyone else is then sent exactly what they were sent before, so such a merge is not a batch item. `trial.SWITCHES` names the builds merged this way; `tests/conftest.py` turns them on for the suite and `tests/tier1/test_founder_first.py` checks each one off. Giving a build to everyone is its default in `config.py` going to `true`: that is the batch item, with the label and the `Changelog:` line.

### A listed number on OpenAI

Founder, 2026-12-24: his own number is answered by OpenAI's `gpt-6.2-sol`, paid from a key with $1,000 of credits. `openai_bridge.py` translates the two calls that are "the coach" to a person, the reply loop and the check-in decision, for the accounts in `config.OPENAI_USER_IDS` (default: his). Memory, summaries, reminders and every other call stay on Claude, and so does everyone who is not listed. If OpenAI cannot answer, Claude finishes that turn.

- `OPENAI_API_KEY` is a Railway secret on `web`. Without it the list does nothing. Emptying the list (`OPENAI_USER_IDS=`) puts everyone back on Claude.
- Adding anyone else to the list is a change of model for them: the default in `config.py`, in a `daily-batch` pull request with its `Changelog:` line.
- OpenAI's API is not Claude's with another name. Left to its defaults it makes every field of a tool required (so the model fills them all in, empty or false), writes search sources into the sentence, stores the standing instructions together with the person's page, and reads what an earlier call stored only where the new request marks that same spot again; the bridge sets those four right, and anything else that differs shows up in the live checks. Before widening the list, run the release check through it: `python scripts/release_check.py --set core` (OpenAI answers a live run unless Claude is asked for by name, see Tests; graders and background calls still use the Anthropic key).
- The key is limited to 1,000,000 tokens a minute, about 17 coach calls (each sends about 55,000 tokens, stored or not). One number is far under that. A run of the release check is not: it finishes, with waits and a few turns answered by Claude. Since 2026-12-28 every live test run draws on this same limit (see Tests), so run live files one after another. Ask OpenAI for a higher limit before many people are listed.
- The admin console shows who is listed and what the credits have paid for: `/admin/costs` ("Who we pay"), the person page and the people list.

### Avoid trickling merges

Stack related changes into one merge rather than several a few minutes apart. Every deploy restarts the process, and interval jobs count from process start. The check-in sweep and the calendar, Google Health, Canvas and bCourses syncs resume their clocks across a deploy (`job_clock.py`, `scheduler.resumed_job`); the other interval jobs (onboarding re-engagement, the episodic digest, the workout-abandon sweep) still start from zero each time.

## Tests

```bash
python -m pytest tests/tier1 -q -p no:cacheprovider
```

Tier 1 runs against a throwaway Postgres with the model stubbed (`tests/_fake_anthropic.py`); it never calls a real API and never texts anyone. CI does not install `time_machine`: pin clocks by passing `now=` or patching the module's own clock helper.

### Live runs are answered by OpenAI

Founder, 2026-12-28: "can we switch all testing over to the openAI credits so that my claude credits only get used for the actual users". A live run is tier 2 (`--run-tier2`), `scripts/release_check.py`, `scripts/meal_truth.py`, and any replay through the reply loop or the check-in decision. With no setting, OpenAI's `gpt-6.2-sol` answers it through `openai_bridge.py`, as the founder's own number is answered, at medium effort, paid from the credits key (`tests/live_provider.py`).

- The key: `OPENAI_API_KEY` in the environment or the workspace's `.env`, else `~/.cache/cued/.openai_key` (one file for every workspace on this Mac, mode 600, never printed, never in the repo). With no key a live run stops and says so; it is not handed to Claude.
- Do not start a run with Claude as the coach, and no paired Claude and OpenAI runs. The exception is a question about a Claude model itself (a replay that puts saved decisions to another Claude model), or a run the founder asks for: `CUED_LIVE_PROVIDER=claude`, with production's model, coach model and effort exported (read them from Railway; the code's defaults are not production's). Say in the pull request that it ran on Claude and about what it cost.
- Every live run ends with who answered how many calls and what each side cost. Claude is still paid inside an OpenAI-answered run for what the bridge does not translate: memory, summaries, lessons, a test's own grader. A turn OpenAI could not answer is listed there too, by test: Claude wrote it.
- The key allows 1,000,000 tokens a minute, about 17 coach calls, shared with every other chat and the founder's number, and a refused request can count against it too (OpenAI's rate-limit guide). A live run waits as long as OpenAI says before asking again (up to a minute a time, 12 tries); only then is the turn handed to Claude, and the end of the run names it. A test Claude answered is run again, not counted. Run live files one after another, not side by side, and expect a run to take longer than it did on Claude.
- What a pull request says: the live checks were answered by `gpt-6.2-sol` at medium effort. Everyone who is not listed is still answered by Claude, so a change to prompt or tool text that reaches everyone has not been checked on the model that answers them, and the pull request says that too.
- The release check keeps each provider's last run apart (`last-core-openai.json`, `last-core.json`), so a run is compared with the last one the same model answered.
