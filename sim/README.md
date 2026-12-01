# Coach simulation: Edwin coaches the replay

An offline tool. Edwin steps through real Cued threads one decision point at a time and
acts as the coach. Spec: the coach-rework planning doc "simulation spec v2" (2026-11-26), kept outside this repo.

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
