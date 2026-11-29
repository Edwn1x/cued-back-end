"""Cluster the model coach's "couldn't see" lines and mark each theme as stored today or not.

    python -m sim.missing --run step1        # writes sim/ai/<run>/missing.json (git-ignored)

The grouping is a model pass over the lines. Whether Cued stores a thing today is not the
model's guess: it is matched against STORED_TODAY, an inventory written from the repo.
"""

from __future__ import annotations

import argparse
import glob
import json

from sim import coach, llm
from sim import timeline as tl

STORED_TODAY = """STORED (the coach could be given it today):
- every text both ways with its time, the path that sent it, and whether delivery failed (messages)
- meals logged with calories, protein and time (meals)
- workout card sessions: when the card was opened and a session started, each set tapped with weight and reps, finished or abandoned, volume, PRs (workout_sessions, set_logs)
- when the card was first opened, and per-day card opens and tapbacks (users.card_opened_at, activity_days)
- weigh-ins (weight_logs); reminders with time, days and source (reminders)
- calorie and protein targets; the program (split, days, exercises)
- sign-up form and setup answers: age, sex, height, weight, goal category, experience, equipment, days a week, usual time, diet, allergies, wake and sleep times, occupation
- calendar and LMS items WHEN connected (events, integrations): connected for 4 of 49 real users (calendar) and 1 (LMS)
- gym crowd meter and hours for Berkeley's RSF, Berkeley dining menus, weather
- the heartbeat's own past decisions and reasons

PARTLY STORED:
- photo contents: only a short text note of recent photos, capped and expiring (users.recent_photos); the image itself is not kept
- class and work schedule: only if a calendar is connected or the user typed it out (events, memory)
- injuries and constraints: free text in the profile and memory, not structured
- older conversation: the texts are stored, but the coach is given the last 50 and a rolling summary
- sleep, steps, heart rate: only with a wearable connected (wearable_days); 0 real users have one
- school: a field exists and is set for 3 of 49 users; gym location: a field exists and is blank for all

NOT STORED:
- whether the user read or saw a message (no read receipts are kept for what Cued sends)
- whether a session happened when no card was used and nothing was said
- a goal with a number and a date, and why it matters to them (a `motivation` column exists and nothing writes it)
- what they tried before and why it stopped; why they went silent
- how they feel today: energy, mood, soreness, stress (columns exist, unused)
- exact portions and brands unless they said them; body measurements or progress photos
- food budget; who they train with; what the gym or dorm actually has
- which tools the old system called; the profile as it was at a past moment"""

SCHEMA = {
    "type": "object",
    "properties": {"themes": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "theme": {"type": "string"},
            "lines": {"type": "array", "items": {"type": "integer"}},
            "example": {"type": "string"},
            "stored": {"type": "string", "enum": ["stored", "partly stored", "not stored"]},
            "where": {"type": "string"},
        },
        "required": ["theme", "lines", "example", "stored", "where"],
        "additionalProperties": False}}},
    "required": ["themes"],
    "additionalProperties": False,
}
SYSTEM = f"""Each numbered line below is something a coach said it needed to know at one moment and could not see.

Group the lines into themes: the distinct KINDS of missing information, at the level a product team would act on
("whether the session actually happened", not "what happened on Thursday"). A line that names two things goes under
the one it leans on most. Aim for 10 to 20 themes; put the true one-offs in a final theme called "other".

For each theme give: a short name; the number of every line that belongs to it; one line copied from the list as an example; and
whether Cued stores that information today, judged ONLY against this inventory:

{STORED_TODAY}

"stored" means the coach could be handed it today. "partly stored" means it exists for some users or in a lossy form.
In "where", name the table or field from the inventory, or say in a few words why it is not stored. Do not guess beyond
the inventory: if nothing in it covers the theme, it is "not stored"."""


def lines_of(data=None, run: str = coach.DEFAULT_RUN) -> list[tuple[str, str]]:
    out = []
    for path in sorted(glob.glob(str(coach.ai_dir(data, run) / "*.jsonl"))):
        with open(path, encoding="utf-8") as f:
            for raw in f:
                if raw.strip():
                    d = json.loads(raw)
                    if (d.get("missing") or "").strip():
                        out.append((f"{d['thread']}/{d['point_id']}", d["missing"].strip()))
    return out


def build(data=None, run: str = coach.DEFAULT_RUN, client=None) -> dict | None:
    lines = lines_of(data, run)
    if not lines:
        return None
    user = "\n".join(f"{n}. {llm.redact(t)}" for n, (_, t) in enumerate(lines, 1))
    out = llm.json_call(SYSTEM, user, SCHEMA, client=client, effort="medium", stream=client is None)
    if out is None:
        return None
    known, seen, themes = {k for k, _ in lines}, set(), []
    for t in out["themes"]:
        ids = [lines[n - 1][0] for n in t["lines"] if 1 <= n <= len(lines)]
        ids = [i for i in dict.fromkeys(ids) if i not in seen]            # each line counted once
        seen.update(ids)
        if ids:
            themes.append({"theme": t["theme"], "count": len(ids), "ids": ids, "example": t["example"],
                           "stored": t["stored"], "where": t["where"]})
    left = [k for k, _ in lines if k not in seen]
    if left:
        themes.append({"theme": "not grouped by the model", "count": len(left), "ids": left, "example": "",
                       "stored": "not stored", "where": "unassigned lines; read them in the threads"})
    themes.sort(key=lambda t: -t["count"])
    result = {"run": run, "lines": len(lines), "themes": themes}
    tl.save_json(coach.ai_dir(data, run) / "missing.json", result)
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Cluster what the model coach could not see.")
    ap.add_argument("--data", default=None)
    ap.add_argument("--run", default=coach.DEFAULT_RUN, choices=sorted(coach.RUNS))
    args = ap.parse_args(argv)
    if not llm.available():
        print("no API key")
        return 2
    r = build(args.data, args.run)
    if r is None:
        print("nothing to cluster, or the model call failed")
        return 1
    for t in r["themes"]:
        print(f"{t['count']:4d}  {t['stored']:14s} {t['theme']}  [{t['where'][:70]}]")
    print(f"{r['lines']} lines, about ${llm.cost_usd():.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
