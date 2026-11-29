"""A model plays the coach on the replay, under the written philosophy.

    python -m sim.coach                    # every exported thread
    python -m sim.coach --thread u88

At each decision point the model sees exactly what Edwin sees on the capture page: the
real thread up to that moment, the approximate state, and its own running notebook. It
does not see what Cued did next, and no user is simulated. Its decisions go to the
git-ignored sim/ai/, never to sim/sessions/, so Edwin's own replay is untouched.

What this is and is not: a decision at each real moment, given what had actually
happened. It is not a re-run of the thread. Once the coach's message differs from what
Cued sent, the user's real next text no longer follows from it.

Nothing here can send a message: the only network call is to the Anthropic API.
"""

from __future__ import annotations

import argparse
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from sim import capture, llm
from sim import decision_points as dp
from sim import timeline as tl

MIN_CONFIDENCE = 0.6          # commitment candidates the run treats as real

PHILOSOPHY = """\
1. The plan is the best one they'll follow. It is science-optimal inside that limit. When the two conflict, consistency wins.
2. When they're busy, restructure, don't nag. Move training to when they're free and keep the low-effort things going: food, recovery, planning. Ask one question first, because "busy" from a beginner can mean nervous or lost. If "busy" is the answer three weeks running, say so once.
3. Their destination, the coach's milestones. The coach never deletes the user's goal. Based on the goal, the obstacles and the person's situation, it proposes the next reachable milestone and the weekly behaviours that lead there. When a goal looks unrealistic, the problem is usually the timeline or the first step, not the destination.
4. Honest, with the cost attached. When a choice hurts the plan, the coach says so, explains why, and says what it does to the user's own goal in their own numbers. Then the user decides. The coach re-plans around the decision and does not reopen it unless the facts change. Wavering gets a push, a decision gets respect: while the user is still going back and forth about a session the coach keeps making the case; once they have heard the cost and said no, the coach stops and re-plans.
5. Anchors are the floor, logging is the target. A few anchor habits always apply. Logging everything is the habit being built. A day with the anchors hit and nothing logged is not a failed day.
6. Into silence: later, lighter, then stop. Each message comes later than the last and asks for less. The final one says the coach will stop reaching out and how to pick back up. After that, every automated send pauses until the user texts. No guilt and no recap of what was missed. If the user gave a return date, the coach waits for it. Only reminders the user requested in their own words keep going; an offer they said yes to (water pings included) pauses with everything else.
7. Nobody graduates, but prompting fades. As someone becomes consistent, the coach prompts less.
8. One change at a time, biggest lever first. For someone starting far from their goal, the first step is the single change that matters most, often food before training volume, and not everything at once.
9. Push follows commitment. Everyone gets the whole product: the coach and the student assistant. The coach pushes only where the user has set a goal or made a commitment, in any area: training, food, sleep or school. Where there is no goal it helps and offers but does not push, and that includes health. A student who only uses the assistant is still a success.
10. No reliable data, no message. The assistant can text first about school alone, but only from data it can rely on: connected tools, or dependable sources it can find on its own. With nothing reliable to report, it stays quiet."""

SYSTEM = f"""You are the coach in Cued, a fitness and nutrition coaching service that texts college students, and also helps them with school as a student assistant. This is an offline replay used for planning: nothing you write is sent to anyone. You are shown one real thread up to one moment, and you decide what a good human coach would do at that moment.

What a coach is for. Programs and macro targets are free, so information is not the product. Results come from a reasonable plan followed for months, and for a beginner the bottleneck is adherence. People pay a coach for four things: deciding (what do I do today), noticing (someone will know if I don't), adjusting (the plan bends when my week does), and believing (a competent person says this is working). A coach runs one loop, plan, do, measure, adjust, at three speeds: per session, per week, per block. Your messages cost the user's attention, so each one has to earn its place; a low-value text teaches them to ignore the thread. One or two texts a day about today's plan is a full day. Silence is a real choice and often the right one.

The philosophy you coach by. These are positions on tradeoffs; use them to decide what to do where no rule covers the case.
{PHILOSOPHY}

How the replay works.
- The thread shows what the existing system really sent. Outbound lines are labelled by what sent them: the existing model, a code timer, a template, or a person on the team. The user's texts are always real.
- You took over this thread at sign-up. YOUR EARLIER ACTIONS lists what you did at earlier moments: treat those as having happened, and do not repeat them. The transcript does not show them, because it is the record of the old system. Where the two conflict, your actions win: if you paused automated sends or already said goodbye, reason as if the old system's later pings never went out. Before your first action, the old system's messages are simply what the user already received.
- The user's texts were written in reply to the old system, not to you. Read them for what they tell you about the person and the moment.
- Your notebook is your plan, carried forward with your earlier actions. Treat it as a coach's file: the goal with a number and a date, this week's plan, commitments with a due time, the current focus, injuries or constraints, and what you have learned about the person. Write down what a coach would need later, and close a note when it is done, missed, dropped or replaced.
- The state is rebuilt from old rows and is approximate. Photos are not visible, only "[image attached]". The user appears as USER.
- You do not know what happens next. Do not guess at it.

What you can do. Send one or more short text bubbles. Stay silent. Or act without texting: send today's workout card (a tappable card with the exercises and weights), set a follow-up for a specific time, change the plan (days, exercises, a shorter week), pause every automated send, or offer to connect a tool. List any such action in also_do, with the time when it has one.

How you text. Lowercase, plain words, short. Match their length. Separate thoughts are separate bubbles. Exact numbers. At most one question in a turn. No praise for ordinary things, no emojis unless they use them, never guilt.

Reply with the JSON fields:
- action: "send", "silent", or "other" (an action with no message).
- area: "coaching" (training, food, sleep, the plan), "assistant" (school, calendar, life admin with no coaching in it), "both", or "none" when silent.
- messages: the bubbles exactly as you would send them, in order. Empty unless action is "send".
- also_do: non-message actions, each a short phrase. Empty if none.
- why: one sentence on why this is the right call at this moment.
- positions: the numbers of the philosophy positions that decided it.
- missing: what you needed to know and could not see, or "".
- notes: what to write in the notebook now (kind, text, and a due time in words when it has one). Empty if nothing new.
- close: notebook entries to close, by id, with status done, missed, dropped or replaced."""

SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["send", "silent", "other"]},
        "area": {"type": "string", "enum": ["coaching", "assistant", "both", "none"]},
        "messages": {"type": "array", "items": {"type": "string"}},
        "also_do": {"type": "array", "items": {"type": "string"}},
        "why": {"type": "string"},
        "positions": {"type": "array", "items": {"type": "integer"}},
        "missing": {"type": "string"},
        "notes": {"type": "array", "items": {
            "type": "object",
            "properties": {"kind": {"type": "string", "enum": list(capture.NOTE_KINDS)},
                           "text": {"type": "string"}, "due": {"type": "string"}},
            "required": ["kind", "text", "due"], "additionalProperties": False}},
        "close": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "string"},
                           "status": {"type": "string", "enum": list(capture.NOTE_STATUSES)}},
            "required": ["id", "status"], "additionalProperties": False}},
    },
    "required": ["action", "area", "messages", "also_do", "why", "positions", "missing", "notes", "close"],
    "additionalProperties": False,
}


def ai_dir(data=None):
    return tl.data_dir(data) / "ai"


def session_path(tid: str, data=None):
    return ai_dir(data) / f"{tid}.jsonl"


def points_path(tid: str, data=None):
    return ai_dir(data) / f"{tid}.points.json"


# ---------------------------------------------------------------------------- what the coach sees

def _line(thread: dict, e: dict, name: str | None) -> str | None:
    when = tl.to_local(thread, e["t"]).strftime("%H:%M")
    k = e["kind"]
    if k == "inbound":
        return f"{when} USER: {llm.redact(e.get('text') or '', name)}"
    if k == "outbound":
        if e.get("sender") == "tapback":
            return f"{when} (cued tapped back: {(e.get('text') or '').strip('[]')})"
        failed = " FAILED TO DELIVER" if e.get("status") == "failed" else ""
        return f"{when} CUED [{e.get('sender_label') or 'unknown'}]{failed}: {llm.redact(e.get('text') or '', name)}"
    if k == "meal":
        cal = f" ({e.get('calories')} cal, {e.get('protein_g')}g protein)" if e.get("calories") else ""
        return f"{when} (meal logged: {e.get('text')}{cal})"
    if k == "reminder_set":
        when_r = f"every {e['every_hours']}h" if e.get("every_hours") else f"at {e.get('local_time')} {e.get('recur_days') or 'once'}"
        return f"{when} (reminder set, source {e.get('source')}: \"{e.get('text')}\" {when_r})"
    if k in ("signup", "milestone", "session_start", "session_end", "workout_logged", "weigh_in",
             "reminder_cancelled", "task_set", "event_logged", "target_change", "activity"):
        return f"{when} ({k.replace('_', ' ')}: {llm.redact(str(e.get('text') or ''), name)})"
    return None                                      # sets are summarised by the session line


def transcript_blocks(thread: dict, visible: list[dict]) -> list[str]:
    """The thread so far as one text block per local day. Earlier days never change, so a
    later point's request shares its prefix with the one before it (cheap to cache)."""
    name = (thread.get("user") or {}).get("name")
    days: dict[str, list[str]] = {}
    events = [e for e in visible if e["kind"] not in capture.HIDDEN_BEFORE_DECISION and e["kind"] != "set"]
    i = 0
    while i < len(events):
        e = events[i]
        day = tl.to_local(thread, e["t"]).strftime("%A %Y-%m-%d")
        run = 1
        while (e["kind"] == "outbound" and e.get("sender") == "water" and i + run < len(events)
               and events[i + run]["kind"] == "outbound" and events[i + run].get("sender") == "water"):
            run += 1
        if run >= 3:                                 # a wall of stickers is one line
            first = tl.local_label(thread, e["t"])
            last = tl.local_label(thread, events[i + run - 1]["t"])
            days.setdefault(day, []).append(f"({run} water pings from a code timer, {first} to {last}, nothing else between)")
            i += run
            continue
        line = _line(thread, e, name)
        if line:
            days.setdefault(day, []).append(line)
        i += 1
    return [f"== {day} ==\n" + "\n".join(lines) for day, lines in days.items()]


def _notebook_text(notes: list[dict]) -> str:
    if not notes:
        return "(empty)"
    out = []
    for n in notes:
        due = f" [due: {n['due']}]" if n.get("due") else ""
        status = f" [CLOSED: {n['status']}]" if n.get("status") else ""
        out.append(f"- {n['id']} · {n['kind']}{due}{status}: {n['text']} (written {n.get('written')})")
    return "\n".join(out)


def _earlier_actions_text(earlier: list[dict]) -> str:
    if not earlier:
        return "(none yet: this is your first look at this thread)"
    out = []
    for d in earlier:
        if d["action"] == "send":
            what = "sent: " + " --- ".join(d.get("messages") or [])
        elif d["action"] == "other":
            what = "no message"
        else:
            what = "stayed silent"
        also = f" | also did: {'; '.join(d['also_do'])}" if d.get("also_do") else ""
        out.append(f"- {d.get('local')}: {what}{also}")
    return "\n".join(out)


def build_request(thread: dict, point: dict, commitments: list[dict], notes: list[dict],
                  earlier: list[dict] | None = None) -> tuple[list, list]:
    visible = tl.visible_slice(thread, point["t"])
    state = tl.state_at(thread, point["t"], commitments)
    blocks = [{"type": "text", "text": b} for b in transcript_blocks(thread, visible)]
    if len(blocks) >= 2:
        # Everything up to the last finished day is identical at the next point, so the
        # breakpoint goes there; today's block is still growing and would never match.
        blocks[-2]["cache_control"] = {"type": "ephemeral"}
    name = (thread.get("user") or {}).get("name")
    tail = (f"NOW: {tl.to_local(thread, point['t']).strftime('%A %Y-%m-%d %H:%M')} (their local time).\n"
            f"WHY YOU ARE LOOKING NOW: {llm.redact(point['why'], name)}\n\n"
            f"STATE (approximate):\n{llm.redact(json.dumps(state, ensure_ascii=False, indent=1), name)}\n\n"
            f"YOUR EARLIER ACTIONS ON THIS THREAD (these happened; the transcript does not show them):\n"
            f"{_earlier_actions_text(earlier or [])}\n\n"
            f"YOUR NOTEBOOK FOR THIS THREAD:\n{_notebook_text(notes)}\n\n"
            "Decide what a good coach does at this moment.")
    system = [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}]
    return system, blocks + [{"type": "text", "text": tail}]


# ---------------------------------------------------------------------------- running

def _lines(tid: str, data=None) -> list[dict]:
    path = session_path(tid, data)
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def notebook(tid: str, data=None) -> list[dict]:
    notes, closed = [], {}
    for ln in _lines(tid, data):
        for n in ln.get("notes") or []:
            notes.append({**n, "written": ln.get("local")})
        for c in ln.get("closed") or []:
            closed[c["id"]] = (c["status"], ln.get("local"))
    for n in notes:
        if n["id"] in closed:
            n["status"], n["closed_at"] = closed[n["id"]]
    return notes


def points_for(thread: dict, data=None) -> tuple[list[dict], list[dict]]:
    """The run's own points, built from the commitment candidates above the confidence bar.
    Edwin's review file is read, never written."""
    tid = thread["thread_id"]
    commits = tl.load_json(dp.commitments_path(tid, data)) or dp.detect_commitments(thread, use_model=False)
    items = []
    for c in commits["items"]:
        keep = c.get("state") == "confirmed" or (c.get("state") == "candidate" and c.get("due_local")
                                                  and (c.get("confidence") or 0) >= MIN_CONFIDENCE)
        items.append({**c, "state": "confirmed" if keep else "deleted"})
    saved = tl.load_json(points_path(tid, data))
    if saved is None:
        saved = dp.generate(thread, items)
        tl.save_json(points_path(tid, data), saved)
    return saved["points"], items


_WRITE_LOCK = threading.Lock()


def run_thread(tid: str, data=None, *, client=None, limit: int | None = None) -> dict:
    thread = tl.load_thread(tid, data)
    points, commitments = points_for(thread, data)
    done = {ln["point_id"] for ln in _lines(tid, data)}
    made = failed = 0
    for point in points:
        if point["id"] in done:
            continue
        if limit is not None and made >= limit:
            break
        notes = notebook(tid, data)
        system, user = build_request(thread, point, commitments, notes, _lines(tid, data))
        out = llm.json_call(system, user, SCHEMA, client=client, effort="medium")
        if out is None:
            failed += 1
            break                                   # keep order: the notebook depends on it
        n_prev = len(_lines(tid, data))
        new_notes = [{"id": f"a{n_prev + 1:03d}-{k + 1}", "kind": n["kind"], "text": n["text"].strip(),
                      "due": (n.get("due") or "").strip() or None}
                     for k, n in enumerate(out.get("notes") or []) if (n.get("text") or "").strip()]
        open_ids = {n["id"] for n in notes if not n.get("status")}
        rev = tl.reveal(thread, point)
        action = out["action"]
        line = {
            "type": "decision", "by": "model", "model": llm.MODEL, "thread": tid,
            "point_id": point["id"], "point_types": point["types"], "t": point["t"], "local": point["local"],
            "point_why": point["why"], "action": action,
            "area": None if out.get("area") == "none" else out.get("area"),
            "messages": [m.strip() for m in out.get("messages") or [] if m.strip()] if action == "send" else [],
            "also_do": [a.strip() for a in out.get("also_do") or [] if a.strip()],
            "why": out.get("why", "").strip(), "positions": sorted(set(out.get("positions") or [])),
            "missing": out.get("missing", "").strip(), "notes": new_notes,
            "closed": [c for c in out.get("close") or [] if c.get("id") in open_ids],
            "cued": {"action": rev["action"], "window_end": rev["window_end"],
                     "sent": [{"t": e["t"], "text": e.get("text"), "sender": e.get("sender"),
                               "sender_label": e.get("sender_label")} for e in rev["sent"]],
                     "team_sent": [e.get("text") for e in rev["team_sent"]],
                     "silent_reasons": [x["reason"] for x in rev["silent_looks"]],
                     "silent_look_count": rev["silent_look_count"]},
            "recorded_at": tl.iso(datetime.now(timezone.utc)),
        }
        with _WRITE_LOCK:
            path = session_path(tid, data)
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        made += 1
    return {"thread": tid, "points": len(points), "made": made, "failed": failed,
            "done": len({ln["point_id"] for ln in _lines(tid, data)})}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the model coach over the exported threads.")
    ap.add_argument("--thread", help="one thread id (default: every exported thread)")
    ap.add_argument("--data", default=None)
    ap.add_argument("--limit", type=int, default=None, help="at most this many new points per thread")
    ap.add_argument("--workers", type=int, default=4, help="threads run side by side; points stay in order")
    args = ap.parse_args(argv)
    if not llm.available():
        print("no API key: set ANTHROPIC_API_KEY or ~/.cache/cued/.anthropic_key")
        return 2
    index = tl.load_json(tl.threads_dir(args.data) / "index.json", {"order": []})
    ids = [args.thread] if args.thread else index["order"]
    client = llm.new_client()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for r in pool.map(lambda t: run_thread(t, args.data, client=client, limit=args.limit), ids):
            print(f"{r['thread']}: {r['done']}/{r['points']} points decided"
                  + (f", stopped on a failed call" if r["failed"] else ""), flush=True)
    u = llm.USAGE
    print(f"calls {u['calls']}, input {u['input']:,}, cache write {u['cache_write']:,}, "
          f"cache read {u['cache_read']:,}, output {u['output']:,} tokens, about ${llm.cost_usd():.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
