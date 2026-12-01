# Coach simulation

An offline tool. Edwin acts as the coach: with a simulated user played by a model, or by
replaying a real Cued thread. Spec: the coach-rework planning doc "simulation spec v2" (2026-11-26), kept outside this repo.

Nothing here changes prod or sends a message. Only `export_thread.py` touches the
database, inside a read-only transaction. Real exports, session files and the synthesis
are git-ignored (`sim/.gitignore`); only code and one synthetic fixture are committed.

## Run it

```bash
# 1. Export threads from prod, read-only. The order given is the coaching order.
python -m sim.export_thread --users 88,86,89

# 2. Find commitment candidates and build decision points.
#    Uses a model pass when a key is available, rules otherwise.
python -m sim.decision_points            # add --redetect to run detection again

# 3. Coach. One local page on 127.0.0.1.
python -m sim.capture                # http://127.0.0.1:8765
python -m sim.capture --fixture      # try it on the synthetic thread first

# 4. Build sim/SYNTHESIS.md from the session files.
python -m sim.synthesize

python -m pytest sim/tests -q        # not part of the tier-1 run (pytest.ini testpaths=tests)
```

The database URL comes from `SIM_DATABASE_URL`, else `~/.cache/cued/.pgurl`. The model passes
use `ANTHROPIC_API_KEY`, else `~/.cache/cued/.anthropic_key`; `--rules-only` skips them.

## Practising with a simulated user

Handoff update 5. Edwin is the coach; a model plays the user from a persona card built from one
real adult's thread; code decides whether and when they reply.

```bash
python -m sim.persona_cards            # build the five cards into sim/personas/ (about $0.60, once)
python -m sim.persona_cards --numbers  # just the counted numbers; no model call, nothing written
python -m sim.capture                  # the page; simulated users are the first group on the left
```

- `persona_cards.py`: the five personas (pseudonym, source thread, engaged or drop-off). The numbers
  are counted by code: reply rates for a question, a statement and a text out of the blue (a reply
  is their next text within two hours), the real delays, how often they text first, waking hours,
  training days. Small samples are pulled toward the adult average. The voice (style, example
  texts, what they engage with, life events) is written by a model and scrubbed of names, handles,
  numbers, towns and schools. A source under 18 or with no age on file is refused.
- `persona_user.py`: the dice and the hidden life (which days are heavy, whether a planned session
  really happens, and for a drop-off one invented reason, fixed at the start), and the prompt for
  the model that writes the texts. What Edwin writes never changes the odds.
- `clock.py`: simulated time. It starts at their first text and only moves when something happens:
  a reply, a text of their own, a follow-up coming due, morning, gym time, Sunday evening.
- `practice.py`: the session. Send texts, wait, set a follow-up, write in the notebook, send a
  workout card (a stand-in line). Two modes, on every transcript: Realistic (the real rates) and
  Responsive (they always reply). A session stops to ask before its cost passes $5.

Guarantees, enforced on the server and tested: the page gets only `Practice._view`, which holds
what Cued's coach could see; the hidden life, the queue of what is about to happen and the drop-off
reason are served only after the session ends. Every session file and transcript carries
"Simulated user. Not evidence of how a real user would respond." and its mode.

Not real, and said so on the end screen: which days are heavy, whether an unlogged session
happened (the real logged rate plus 10 points), and the odds of opening a workout card.

## The page

`python -m sim.capture` serves one local page:

- `/` is the chat. Pick a conversation on the left and coach it start to finish: every time
  they text, you reply or say nothing, then you see what Cued actually sent and their next
  text arrives. A day of silence gives you one chance to text first. "See what Cued sent"
  shows Cued's move before you answer and marks that reply as made after seeing it.
  Logic in `chat.py`; answers in `sessions/<id>.chat.jsonl`.
- `/review` is the earlier page: the model coach's decisions on the fixed 30-point sample.

The decision-point flow (`decision_points.py`, the `Store` in `capture.py`) is still there
for the model-coach runs and their tests; the page no longer uses it for coaching.

## What each step writes (all git-ignored)

| File | Written by | Holds |
|---|---|---|
| `threads/<id>.json` | export | one ordered timeline, senders tagged, silent heartbeat looks, what followed each send |
| `threads/<id>.commitments.json` | decision_points, then the page | candidates; confirmed or deleted on the page before a thread starts |
| `threads/<id>.points.json` | decision_points, then the page | the decision points; frozen once the thread has a recorded decision |
| `sessions/<id>.jsonl` | the page | one line per decision and per tag; the notebook is rebuilt from it |
| `personas/<name>.json` | persona_cards | one persona card: counted numbers, scrubbed voice |
| `sessions/persona/<id>.json`, `.md` | the page | one practice session: transcript, actions, notebook, hidden life; the `.md` is written when it ends |
| `SYNTHESIS.md` | synthesize | transcripts, philosophy candidates, missing context, draft schema, divergence |

## Two guarantees, enforced on the server

- History reaches the page only through `timeline.visible_slice`: nothing after the point's time.
  Cued's silent heartbeat reasons and "what followed" are held back as well.
- Cued's action reaches the page only through `timeline.reveal`, and only once a decision is on file.

## Decision points

Sign-up; inbound turns; each confirmed commitment (15 minutes before it is due, and the next
morning); silence at 24 hours, 3 days and 7 days; morning, usual gym time and Sunday evening;
missed planned session, logged session, weigh-in, first meal log.

Target about 20 per thread (hard cap 30). Kept in full: sign-up, commitments, 3-day and 7-day
silence, a 24-hour silence that opens a lapse of 3 days or more, and Sundays within 10 days of
the user's last text. Thinned: routine inbound turns, mornings, gym times, missed sessions and
24-hour gaps inside an active stretch. The page never shows how many points a thread has left.

## Known limits

- Profile, memory and coaching summary are overwritten in place in prod, so the state shown for a
  past moment is approximate. The coaching summary is left out because the only copy is today's.
- Tool calls are not stored, so Cued's non-message actions appear only as the rows they wrote.
- Photos are not kept, so a meal photo shows as "[image attached]".
- A send with no type on it and no user text in the 15 minutes before is marked "unknown sender".
- Once Edwin's reply differs from Cued's, the user's real next message no longer follows from it.
