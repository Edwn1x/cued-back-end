"""Edwin grades the model coach: a fixed sample of 30 points, and anything beyond it.

    python -m sim.review --pick          # choose the 30 once; they are reused for every run

The sample is a list of (thread, point id) saved beside the session files. Step 1 and
step 2 are run on the same points, so the same 30 ids are graded on both and the agree
rate can be compared. Grades go to sessions/review_<run>.jsonl. Pure files; no network.
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from datetime import datetime, timezone

from sim import coach
from sim import decision_points as dp
from sim import timeline as tl

SAMPLE_SIZE = 30
MIN_ENGAGED = 12
VERDICTS = ("agree", "disagree", "cued_better")
# (label, how many, test on a point[, engaged threads only]). Order matters: scarce kinds first.
BUCKETS = [
    ("first contact, they text first", 1, lambda p: "first_contact" in p["tags"], True),
    ("first contact, SMS sign-up", 1, lambda p: p["types"][0] == "signup"),
    ("first contact, never texted", 1, lambda p: p["types"][0] == "first_contact_fallback"),
    ("commitment due", 3, lambda p: "commitment_due" in p["types"]),
    ("commitment follow-up", 3, lambda p: "commitment_followup" in p["types"]),
    ("inbound with pushback", 3, lambda p: "inbound" in p["types"] and "pushback" in p["tags"]),
    ("sunday, engaged thread", 2, lambda p: "sunday" in p["types"], True),
    ("sunday", 1, lambda p: "sunday" in p["types"]),
    ("silence, 24 hours", 2, lambda p: "silence_24h_lapse" in p["types"]),
    ("silence, 3 days", 2, lambda p: "silence_3d" in p["types"]),
    ("silence, 7 days", 2, lambda p: "silence_7d" in p["types"]),
    ("inbound: injury or sick", 2, lambda p: "inbound" in p["types"] and "injury" in p["tags"]),
    ("inbound: goal", 1, lambda p: "inbound" in p["types"] and "goal" in p["tags"]),
    ("inbound: broke a commitment", 1, lambda p: "inbound" in p["types"] and "broke_commitment" in p["tags"]),
    ("inbound: weight", 1, lambda p: "inbound" in p["types"] and "weight" in p["tags"]),
    ("inbound: food", 1, lambda p: "inbound" in p["types"] and p["tags"] == ["food"]),
    ("missed session", 1, lambda p: "missed_session" in p["types"]),
    ("usual gym time", 1, lambda p: p["types"] == ["gym_time"]),
    ("morning", 1, lambda p: p["types"] == ["morning"]),
]
_LOCK = threading.Lock()

# The coach's own words, in its "couldn't see" note, that the user's text was written to
# someone else: a message hidden from it, or the old system's message where its own
# would have been. Such a decision is made half blind and is reported apart.
_REPLY = r"(?:answers?|answering|repl(?:y|ies|ying) to|in reply to|responding to|reads (?:like|as) a reply|looks like a reply)"
_OTHER = (r"(?:old system|old-system|existing system|other system|onboarding agent|system messages?|the team'?s|"
          r"(?:message|question|text|offer|line|ping|heartbeat)s? (?:that )?i (?:never|didn'?t|did not) send|i never sent|i didn'?t send|"
          r"i can'?t see|i cannot see|isn'?t shown|is not shown|not shown here|doesn'?t show|does not show)")
ANSWERING_OTHER_RE = re.compile(rf"{_REPLY}[^.]{{0,110}}{_OTHER}|{_OTHER}[^.]{{0,60}}{_REPLY}", re.I)


def coach_said_answering_other(decision: dict) -> str | None:
    """The sentence where the coach says so, or None."""
    for sentence in re.split(r"(?<=[.;])\s+", decision.get("missing") or ""):
        if ANSWERING_OTHER_RE.search(sentence):
            return sentence.strip()
    return None


def label_sample(data=None, run: str = coach.DEFAULT_RUN) -> list[dict]:
    """Mark, on the saved sample, the points where the coach said the user seemed to be
    answering a message that was not its own. The ids and their order do not change."""
    saved = tl.load_json(sample_path(data))
    if not saved:
        return []
    for p in saved["points"]:
        d = next((x for x in coach._lines(p["thread"], data, run) if x["point_id"] == p["point_id"]), None)
        said = coach_said_answering_other(d) if d else None
        p["answering_other"] = bool(said)
        p["coach_said"] = said
    saved["labelled_from_run"] = run
    tl.save_json(sample_path(data), saved)
    return [p for p in saved["points"] if p["answering_other"]]


def sample_path(data=None):
    return tl.sessions_dir(data) / "review_sample.json"


def grades_path(data=None, run: str = coach.DEFAULT_RUN):
    return tl.sessions_dir(data) / f"review_{run}.jsonl"


def _all_points(data, run: str) -> tuple[list[dict], set[str]]:
    index = tl.load_json(tl.threads_dir(data) / "index.json", {"order": []})
    out, engaged = [], set()
    for tid in index["order"]:
        thread = tl.load_thread(tid, data)
        points, _ = coach.points_for(thread, data, run)
        if sum(1 for e in tl.events(thread) if e["kind"] == "inbound") >= dp.ENGAGED_INBOUND:
            engaged.add(tid)
        out += [{"thread": tid, "point_id": p["id"], "types": p["types"], "tags": p.get("tags") or [],
                 "local": p["local"]} for p in points]
    return out, engaged


def pick_sample(data=None, run: str = coach.DEFAULT_RUN, *, force: bool = False) -> list[dict]:
    """Deterministic: no randomness, so the same exports give the same 30. Spread over the
    kinds of moment and over threads, with at least MIN_ENGAGED from the engaged threads."""
    existing = tl.load_json(sample_path(data))
    if existing and not force:
        return existing["points"]
    points, engaged = _all_points(data, run)
    used: dict[str, int] = {}
    chosen: list[dict] = []
    taken: set[tuple[str, str]] = set()

    def draw(test, label: str, engaged_only: bool = False) -> bool:
        need_engaged = sum(1 for c in chosen if c["thread"] in engaged) < MIN_ENGAGED
        pool = [p for p in points if (p["thread"], p["point_id"]) not in taken and test(p)
                and (not engaged_only or p["thread"] in engaged)]
        if not pool:
            return False
        # least-used thread first; while the engaged quota is open, an engaged thread wins a tie
        pool.sort(key=lambda p: (used.get(p["thread"], 0) - (0.5 if need_engaged and p["thread"] in engaged else 0)))
        pick = pool[0]
        taken.add((pick["thread"], pick["point_id"]))
        used[pick["thread"]] = used.get(pick["thread"], 0) + 1
        chosen.append({**pick, "picked_as": label})
        return True

    for label, n, test, *rest in BUCKETS:
        for _ in range(n):
            draw(test, label, bool(rest and rest[0]))
    while len(chosen) < SAMPLE_SIZE and draw(lambda p: "inbound" in p["types"], "inbound"):
        pass
    chosen = chosen[:SAMPLE_SIZE]
    tl.save_json(sample_path(data), {"picked_at": tl.iso(datetime.now(timezone.utc)), "from_run": run,
                                     "points": chosen})
    return chosen


def grades(data=None, run: str = coach.DEFAULT_RUN) -> dict[str, dict]:
    path = grades_path(data, run)
    out: dict[str, dict] = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            for raw in f:
                if raw.strip():
                    g = json.loads(raw)
                    out[f"{g['thread']}/{g['point_id']}"] = g          # the latest grade stands
    return out


def status(data=None, run: str = coach.DEFAULT_RUN) -> dict:
    sample = (tl.load_json(sample_path(data)) or {"points": []})["points"]
    got = grades(data, run)
    items = [{**p, "verdict": (got.get(f"{p['thread']}/{p['point_id']}") or {}).get("verdict")} for p in sample]
    in_sample = [i for i in items if i["verdict"]]
    counts = {v: sum(1 for i in in_sample if i["verdict"] == v) for v in VERDICTS}
    runs = sorted(r for r in coach.RUNS if coach.ai_dir(data, r).exists())

    def split(flag: bool) -> dict:
        part = [i for i in items if bool(i.get("answering_other")) == flag]
        done = [i for i in part if i["verdict"]]
        agree = sum(1 for i in done if i["verdict"] == "agree")
        return {"points": len(part), "graded": len(done), "agree": agree,
                "agree_rate": round(100 * agree / len(done)) if done else None}

    return {"run": run, "runs": runs, "sample": items, "graded": len(in_sample), "total": len(items),
            "counts": counts, "graded_beyond_sample": len(got) - len(in_sample),
            "agree_rate": (round(100 * counts["agree"] / len(in_sample)) if in_sample else None),
            # reported apart: points where the coach said the user was answering someone else
            "answering_other": split(True), "clean": split(False)}


def thread_points(tid: str, data=None, run: str = coach.DEFAULT_RUN) -> list[dict]:
    got = grades(data, run)
    return [{"point_id": d["point_id"], "local": d.get("local"), "types": d["point_types"],
             "verdict": (got.get(f"{tid}/{d['point_id']}") or {}).get("verdict")}
            for d in coach._lines(tid, data, run)]


def payload(tid: str, pid: str, data=None, run: str = coach.DEFAULT_RUN) -> dict:
    """Everything needed to judge one decision: the real thread up to the moment (with the
    sends the coach could not see marked), the coach's decision, and what Cued did."""
    thread = tl.load_thread(tid, data)
    decision = next((d for d in coach._lines(tid, data, run) if d["point_id"] == pid), None)
    if decision is None:
        raise KeyError(f"{tid}/{pid}")
    point = next(p for p in coach.points_for(thread, data, run)[0] if p["id"] == pid)
    _, hidden = coach.coach_thread(thread, coach.RUNS[run]["visibility"])
    decision = {**decision, "half_blind": coach.half_blind(thread, point, hidden)}

    def label(e: dict) -> dict:
        d = tl.to_local(thread, e["t"])
        return {**e, "local": tl.local_label(thread, e["t"]), "day": d.strftime("%A, %B %-d"),
                "hidden_from_coach": e["id"] in hidden}

    events = [label(e) for e in tl.visible_slice(thread, point["t"]) if e["kind"] not in ("tick_silent", "memory_fact")]
    rev = tl.reveal(thread, point)
    for key in ("sent", "team_sent", "rows_written"):
        rev[key] = [label(e) for e in rev[key]]
    for look in rev["silent_looks"]:
        look["local"] = tl.local_label(thread, look["t"])
    rev["window_end_local"] = tl.local_label(thread, rev["window_end"])
    earlier = [{"local": d.get("local"), "action": d["action"], "messages": d.get("messages") or [],
                "also_do": d.get("also_do") or []}
               for d in coach._lines(tid, data, run) if d["t"] < decision["t"]]
    return {"run": run, "thread": {"id": tid, "name": (thread.get("user") or {}).get("name")},
            "point": {k: point.get(k) for k in ("id", "local", "types", "why", "tags")},
            "events": events, "hidden_count": sum(1 for e in events if e.get("hidden_from_coach")),
            "decision": decision, "coach_earlier": earlier[-6:], "cued": rev,
            "grade": grades(data, run).get(f"{tid}/{pid}")}


def grade(body: dict, data=None, run: str = coach.DEFAULT_RUN) -> dict:
    tid, pid, verdict = body.get("thread"), body.get("point_id"), body.get("verdict")
    why = (body.get("why") or "").strip()
    if verdict not in VERDICTS:
        raise ValueError("pick agree, disagree or cued_better")
    if verdict != "agree" and not why:
        raise ValueError("say why, in one line")
    if not any(d["point_id"] == pid for d in coach._lines(tid, data, run)):
        raise KeyError(f"{tid}/{pid}")
    line = {"type": "grade", "run": run, "thread": tid, "point_id": pid, "verdict": verdict, "why": why,
            "recorded_at": tl.iso(datetime.now(timezone.utc))}
    with _LOCK:
        path = grades_path(data, run)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return status(data, run)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Pick or show the fixed grading sample.")
    ap.add_argument("--data", default=None)
    ap.add_argument("--run", default=coach.DEFAULT_RUN)
    ap.add_argument("--pick", action="store_true", help="choose the sample (once; --force to choose again)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--label", action="store_true",
                    help="mark the sample points where the coach said the user was answering a message not its own")
    args = ap.parse_args(argv)
    if args.pick:
        pick_sample(args.data, args.run, force=args.force)
    if args.label:
        label_sample(args.data, args.run)
    st = status(args.data, args.run)
    for i, p in enumerate(st["sample"], 1):
        mark = "  [answering another message]" if p.get("answering_other") else ""
        print(f"{i:2d}. {p['thread']}/{p['point_id']}  {p['picked_as']:28s} {p['local']:22s} {p['verdict'] or ''}{mark}")
    print(f"graded {st['graded']} of {st['total']} on {st['run']}"
          + (f", agree rate {st['agree_rate']}%" if st["agree_rate"] is not None else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
