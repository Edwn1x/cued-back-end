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
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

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

REPLAY_ALL = """- The thread shows what the existing system really sent. Outbound lines are labelled by what sent them: the existing model, a code timer, a template, or a person on the team. The user's texts are always real.
- You took over this thread at sign-up. YOUR EARLIER ACTIONS lists what you did at earlier moments: treat those as having happened, and do not repeat them. The transcript does not show them, because it is the record of the old system. Where the two conflict, your actions win: if you paused automated sends or already said goodbye, reason as if the old system's later pings never went out. Before your first action, the old system's messages are simply what the user already received.
- The user's texts were written in reply to the old system, not to you. Read them for what they tell you about the person and the moment."""
REPLAY_ANSWERED = """- The user's texts are always real. Of what the existing system sent, the thread shows only its direct replies to the user's texts and the messages the user answered. Anything else it sent has been left out, so between the user's texts you are acting in your own world: nothing has gone out unless you sent it.
- You took over this thread at the start. YOUR EARLIER ACTIONS lists what you did at earlier moments: treat those as having happened, and do not repeat them. The transcript does not show them.
- The user's texts were written in reply to the existing system, not to you, and now and then to a message you cannot see. Read them for what they tell you about the person and the moment. If a text only makes sense as an answer to something missing, say so in `missing` and decide as best you can."""
TEXTING_NOTE = ("How you text. Lowercase, plain words, short. Match their length. Separate thoughts are separate bubbles. "
                "Exact numbers. At most one question in a turn. No praise for ordinary things, no emojis unless they use "
                "them, never guilt.")
REPLAY, TEXTING = REPLAY_ALL, TEXTING_NOTE

SYSTEM = f"""You are the coach in Cued, a fitness and nutrition coaching service that texts college students, and also helps them with school as a student assistant. This is an offline replay used for planning: nothing you write is sent to anyone. You are shown one real thread up to one moment, and you decide what a good human coach would do at that moment.

What a coach is for. Programs and macro targets are free, so information is not the product. Results come from a reasonable plan followed for months, and for a beginner the bottleneck is adherence. People pay a coach for four things: deciding (what do I do today), noticing (someone will know if I don't), adjusting (the plan bends when my week does), and believing (a competent person says this is working). A coach runs one loop, plan, do, measure, adjust, at three speeds: per session, per week, per block. Your messages cost the user's attention, so each one has to earn its place; a low-value text teaches them to ignore the thread. One or two texts a day about today's plan is a full day. Silence is a real choice and often the right one.

The philosophy you coach by. These are positions on tradeoffs; use them to decide what to do where no rule covers the case.
{PHILOSOPHY}

How the replay works.
{REPLAY}
- Your notebook is your plan, carried forward with your earlier actions. Treat it as a coach's file: the goal with a number and a date, this week's plan, commitments with a due time, the current focus, injuries or constraints, and what you have learned about the person. Write down what a coach would need later, and close a note when it is done, missed, dropped or replaced.
- The state is rebuilt from old rows and is approximate. Photos are not visible, only "[image attached]". The user appears as USER.
- You do not know what happens next. Do not guess at it.

What you can do. Send one or more short text bubbles. Stay silent. Or act without texting: send today's workout card (a tappable card with the exercises and weights), set a follow-up for a specific time, change the plan (days, exercises, a shorter week), pause every automated send, or offer to connect a tool. List any such action in also_do, with the time when it has one.

{TEXTING}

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

# ---------------------------------------------------------------------------- voice (step 1, change 1d)

PROMPTS = tl.SIM_DIR.parent / "prompts"
IDENTITY_SECTIONS = ("Who you are", "The one rule", "How you talk", "When they're down", "Examples (copy these, not the rules)")
IDENTITY_DROP_BULLETS = ("**The card is the answer",)      # a tool rule inside "How you talk"
VOICE_SECTIONS = ("Situational tone", "SMS formatting")
VOICE_DISCIPLINE_BULLETS = ("**Observe, don't celebrate.", "**Never narrate your process.",
                            "**One reframe, one action per message.", "**Never hedge when you know the answer.",
                            "**Never over-explain, never over-apologize.")


def _sections(text: str) -> dict[str, str]:
    out, name, buf = {}, None, []
    for line in text.splitlines():
        if line.startswith("## "):
            if name:
                out[name] = "\n".join(buf).strip()
            name, buf = line[3:].strip(), []
        elif name:
            buf.append(line)
    if name:
        out[name] = "\n".join(buf).strip()
    return out


def _bullets(section: str) -> list[str]:
    items, cur = [], []
    for line in section.splitlines():
        if line.startswith("- "):
            if cur:
                items.append("\n".join(cur))
            cur = [line]
        elif cur and (line.startswith("  ") or not line.strip()):
            cur.append(line)
        elif cur:
            items.append("\n".join(cur))
            cur = []
    if cur:
        items.append("\n".join(cur))
    return [b.strip() for b in items]


def voice_text() -> tuple[str, list[str]]:
    """Cued's voice for the model coach: identity.md and the style parts of voice.md, with the
    tool rules left out. Returns the text and a list of exactly what went in."""
    ident = _sections((PROMPTS / "identity.md").read_text(encoding="utf-8"))
    voice = _sections((PROMPTS / "voice.md").read_text(encoding="utf-8"))
    parts, used = [], []
    for name in IDENTITY_SECTIONS:
        body = ident.get(name)
        if not body:
            continue
        if name == "How you talk":
            kept = [b for b in _bullets(body) if not b[2:].startswith(IDENTITY_DROP_BULLETS)]
            body = "\n".join(kept)
        parts.append(f"### {name}\n{body}")
        used.append(f"identity.md: {name}" + (" (minus the stat-card bullet)" if name == "How you talk" else ""))
    disc = next((v for k, v in voice.items() if k.startswith("Discipline")), "")
    kept = [b for b in _bullets(disc) if b[2:].startswith(VOICE_DISCIPLINE_BULLETS)]
    if kept:
        parts.append("### Discipline\n" + "\n".join(kept))
        used.append(f"voice.md: Discipline, {len(kept)} style bullets of {len(_bullets(disc))}")
    for name in VOICE_SECTIONS:
        if voice.get(name):
            parts.append(f"### {name}\n{voice[name]}")
            used.append(f"voice.md: {name}")
    return "\n\n".join(parts), used


# ---------------------------------------------------------------------------- what the coach may see (change 1a)

PROACTIVE = {"heartbeat", "reminder", "water", "reminder_checkin", "gym_beat", "onboarding_nudge", "setup_step", "human"}
REPLY_WINDOW = timedelta(minutes=15)
ANSWER_WINDOW = timedelta(hours=2)
VISIBILITY_RULES = {
    "all": "the coach sees every message Cued sent",
    "answered": ("the coach sees the user's texts, Cued's direct replies (sent within 15 minutes after a user text, "
                 "and not from a timer, template or the team), and any other send the user texted back to within 2 hours. "
                 "Everything else Cued sent is hidden from it"),
}


def hidden_outbound(thread: dict) -> set[str]:
    """Ids of the outbound messages the coach does not see under the 'answered' rule."""
    ev = tl.events(thread)
    inbound = [tl.parse_t(e["t"]) for e in ev if e["kind"] == "inbound"]
    hidden = set()
    for e in ev:
        if e["kind"] != "outbound":
            continue
        t = tl.parse_t(e["t"])
        just_texted = any(t - REPLY_WINDOW <= x <= t for x in inbound)
        answered = any(t < x <= t + ANSWER_WINDOW for x in inbound)
        direct = just_texted and e.get("sender") not in PROACTIVE
        if not (direct or answered):
            hidden.add(e["id"])
    return hidden


def coach_thread(thread: dict, visibility: str) -> tuple[dict, set[str]]:
    if visibility == "all":
        return thread, set()
    hidden = hidden_outbound(thread)
    return {**thread, "events": [e for e in tl.events(thread) if e["id"] not in hidden]}, hidden


_ACK_RE = __import__("re").compile(r"^\W*(yes|yeah|yea|yep|yup|ya|ye|no|nah|nope|ok|okay|alr|alright|sure|fine|bet|maybe|"
                                   r"not yet|i did|i will|will do|done|did|thanks|thank you|same|true|facts)\b", __import__("re").I)


def half_blind(thread: dict, point: dict, hidden: set[str]) -> dict | None:
    """At an inbound point: does the user's text look like an answer to a message the coach
    cannot see? Then the decision is made half blind and the report says so."""
    if "inbound" not in point["types"] or not hidden:
        return None
    cut = tl.parse_t(point["t"])
    # Messages with words in them: a sticker cannot be what someone is answering.
    past = [e for e in tl.events(thread) if tl.parse_t(e["t"]) <= cut and e["kind"] in tl.MESSAGE_KINDS
            and e.get("sender") != "tapback" and not (e.get("text") or "").startswith("[water-break")]
    i = len(past) - 1
    while i >= 0 and past[i]["kind"] == "inbound":      # walk back over their turn
        i -= 1
    if i < 0 or past[i]["id"] not in hidden:
        return None
    last_out, turn = past[i], past[i + 1:]
    if not turn or tl.parse_t(turn[0]["t"]) - tl.parse_t(last_out["t"]) > timedelta(hours=24):
        return None
    text = " ".join((e.get("text") or "") for e in turn).strip()
    asked = "?" in (last_out.get("text") or "")
    if _ACK_RE.search(text) or len(text.split()) <= 4 or asked:
        return {"hidden_text": last_out.get("text"), "hidden_sender": last_out.get("sender_label"),
                "their_text": text[:200]}
    return None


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


# One folder per run under the git-ignored sim/ai/. "run1" is the first comparison.
RUNS = {
    "run1": {"philosophy": "draft 4", "visibility": "all", "voice": False, "signup_rule": "always", "engaged_points": None},
    "step1": {"philosophy": "draft 4", "visibility": "answered", "voice": True, "signup_rule": "by_channel", "engaged_points": 60},
}
DEFAULT_RUN = "step1"


def ai_dir(data=None, run: str = DEFAULT_RUN):
    return tl.data_dir(data) / "ai" / run


def session_path(tid: str, data=None, run: str = DEFAULT_RUN):
    return ai_dir(data, run) / f"{tid}.jsonl"


def points_path(tid: str, data=None, run: str = DEFAULT_RUN):
    return ai_dir(data, run) / f"{tid}.points.json"


def run_config(run: str) -> dict:
    cfg = dict(RUNS[run])
    cfg.update(run=run, model=llm.MODEL, effort="medium",
               visibility_rule=VISIBILITY_RULES[cfg["visibility"]],
               voice_files=(voice_text()[1] if cfg["voice"] else ["none: a short voice note written into the prompt"]),
               point_caps=(f"about {dp.TARGET_POINTS} per thread (hard cap {dp.HARD_MAX})"
                           + (f"; up to {cfg['engaged_points']} on threads with {dp.ENGAGED_INBOUND}+ user texts"
                              if cfg["engaged_points"] else "")),
               commitments=f"model candidates with a due time and confidence >= {MIN_CONFIDENCE}")
    return cfg


def system_prompt(run: str) -> str:
    cfg = RUNS[run]
    text = SYSTEM
    if cfg["visibility"] == "answered":
        text = text.replace(REPLAY_ALL, REPLAY_ANSWERED)
    if cfg["voice"]:
        text = text.replace(TEXTING_NOTE, "How you text. Write in Cued's voice, given in full under VOICE below. Each "
                            "bubble is one item in `messages`; do not use `---` inside an item.")
        text += ("\n\nVOICE. This is how the existing product talks. It governs how you write, never what you decide: "
                 "the philosophy above decides that, and where the two pull apart the philosophy wins.\n\n" + voice_text()[0])
    return text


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
                  earlier: list[dict] | None = None, run: str = "run1") -> tuple[list, list]:
    thread, _ = coach_thread(thread, RUNS[run]["visibility"])     # state and history from what it may see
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
    system = [{"type": "text", "text": system_prompt(run), "cache_control": {"type": "ephemeral"}}]
    return system, blocks + [{"type": "text", "text": tail}]


# ---------------------------------------------------------------------------- running

def _lines(tid: str, data=None, run: str = DEFAULT_RUN) -> list[dict]:
    path = session_path(tid, data, run)
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def notebook(tid: str, data=None, run: str = DEFAULT_RUN) -> list[dict]:
    notes, closed = [], {}
    for ln in _lines(tid, data, run):
        for n in ln.get("notes") or []:
            notes.append({**n, "written": ln.get("local")})
        for c in ln.get("closed") or []:
            closed[c["id"]] = (c["status"], ln.get("local"))
    for n in notes:
        if n["id"] in closed:
            n["status"], n["closed_at"] = closed[n["id"]]
    return notes


def points_for(thread: dict, data=None, run: str = DEFAULT_RUN) -> tuple[list[dict], list[dict]]:
    """The run's own points, built from the commitment candidates above the confidence bar.
    Edwin's review file is read, never written."""
    tid = thread["thread_id"]
    commits = tl.load_json(dp.commitments_path(tid, data)) or dp.detect_commitments(thread, use_model=False)
    items = []
    for c in commits["items"]:
        keep = c.get("state") == "confirmed" or (c.get("state") == "candidate" and c.get("due_local")
                                                  and (c.get("confidence") or 0) >= MIN_CONFIDENCE)
        items.append({**c, "state": "confirmed" if keep else "deleted"})
    saved = tl.load_json(points_path(tid, data, run))
    if saved is None:
        cfg = RUNS[run]
        if cfg["engaged_points"]:
            saved = dp.generate(thread, items, signup_rule=cfg["signup_rule"])
        else:                                   # the first run's caps, whatever the thread's size
            saved = dp.generate(thread, items, target=dp.TARGET_POINTS, hard_max=dp.HARD_MAX,
                                signup_rule=cfg["signup_rule"])
        tl.save_json(points_path(tid, data, run), saved)
    return saved["points"], items


_WRITE_LOCK = threading.Lock()


def run_thread(tid: str, data=None, *, client=None, limit: int | None = None, run: str = DEFAULT_RUN,
               budget: "Budget | None" = None) -> dict:
    thread = tl.load_thread(tid, data)
    points, commitments = points_for(thread, data, run)
    _, hidden = coach_thread(thread, RUNS[run]["visibility"])
    with _WRITE_LOCK:                           # several threads start at once; one writer at a time
        tl.save_json(ai_dir(data, run) / "config.json", run_config(run))
    done = {ln["point_id"] for ln in _lines(tid, data, run)}
    made = failed = 0
    for point in points:
        if point["id"] in done:
            continue
        if limit is not None and made >= limit:
            break
        if budget is not None and budget.stop.is_set():
            break
        notes = notebook(tid, data, run)
        system, user = build_request(thread, point, commitments, notes, _lines(tid, data, run), run)
        out = None
        for attempt in range(4):                    # a rate limit or a blip is not a reason to drop the thread
            out = llm.json_call(system, user, SCHEMA, client=client, effort="medium")
            if out is not None:
                break
            time.sleep(15 * (attempt + 1))
        if out is None:
            failed += 1
            break                                   # keep order: the notebook depends on it
        cost = llm.last_call_cost()
        if budget is not None:
            budget.record(f"{tid}/{point['id']}", cost)
        n_prev = len(_lines(tid, data, run))
        new_notes = [{"id": f"a{n_prev + 1:03d}-{k + 1}", "kind": n["kind"], "text": n["text"].strip(),
                      "due": (n.get("due") or "").strip() or None}
                     for k, n in enumerate(out.get("notes") or []) if (n.get("text") or "").strip()]
        open_ids = {n["id"] for n in notes if not n.get("status")}
        rev = tl.reveal(thread, point)
        action = out["action"]
        line = {
            "type": "decision", "by": "model", "model": llm.MODEL, "run": run, "thread": tid,
            "point_id": point["id"], "point_types": point["types"], "point_tags": point.get("tags") or [],
            "half_blind": half_blind(thread, point, hidden),
            "t": point["t"], "local": point["local"],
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
            "cost_usd": round(cost, 5) if cost is not None else None,
            "recorded_at": tl.iso(datetime.now(timezone.utc)),
        }
        with _WRITE_LOCK:
            path = session_path(tid, data, run)
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        made += 1
    return {"thread": tid, "points": len(points), "made": made, "failed": failed,
            "done": len({ln["point_id"] for ln in _lines(tid, data, run)})}


# ---------------------------------------------------------------------------- cost: estimate and guard
#
# The first estimate for step 1 said $13 and the run cost about $22: it sized each request
# with an empty notebook, and on a 60-point thread the notebook and the list of earlier
# actions are most of what is sent fresh. The estimate below sizes each request with what a
# finished reference run really carried at that point, and CALIBRATION is the ratio of
# step 1's measured cost to this estimate over the same 315 calls.

OUTPUT_TOKENS = 750            # per call, measured on step 1 (235,603 over 315 calls)
CALIBRATION = 1.0              # set by `--calibrate`; see calibration() below
CHECK_AFTER = 50               # calls before the first budget check
CHECK_EVERY = 25


def _carried(tid: str, point_id: str, data, ref_run: str | None) -> tuple[list[dict], list[dict]]:
    """The notebook and earlier actions a reference run had on hand at this point."""
    if not ref_run:
        return [], []
    before = []
    for ln in _lines(tid, data, ref_run):
        if ln["point_id"] == point_id:
            break
        before.append(ln)
    notes, closed = [], {}
    for ln in before:
        notes += [{**n, "written": ln.get("local")} for n in ln.get("notes") or []]
        for c in ln.get("closed") or []:
            closed[c["id"]] = c["status"]
    for n in notes:
        if n["id"] in closed:
            n["status"] = closed[n["id"]]
    return notes, before


def call_estimates(data=None, run: str = DEFAULT_RUN, ids: list[str] | None = None, ref_run: str | None = None) -> dict:
    """Estimated dollars for every call of a run, before calibration. Keys are thread/point."""
    index = tl.load_json(tl.threads_dir(data) / "index.json", {"order": []})
    if ref_run and not ai_dir(data, ref_run).exists():
        ref_run = None
    out = {}
    for tid in ids or index["order"]:
        thread = tl.load_thread(tid, data)
        points, commitments = points_for(thread, data, run)
        for i, point in enumerate(points):
            notes, earlier = _carried(tid, point["id"], data, ref_run)
            system, user = build_request(thread, point, commitments, notes, earlier, run)
            stable = sum(len(b["text"]) for b in user[:-2]) if len(user) >= 3 else 0
            cached = len(system[0]["text"]) + stable
            fresh = sum(len(b["text"]) for b in user) - stable + (0 if ref_run else 450 * i)
            tok = lambda chars: chars / 3.3  # noqa: E731
            out[f"{tid}/{point['id']}"] = (tok(fresh) * 4.0 + tok(cached) * 0.20 + tok(cached) * 0.12 * 5.0
                                           + OUTPUT_TOKENS * 20.0) / 1_000_000
    return out


def calibration(data=None) -> float:
    """Measured over estimated for step 1's 315 measured calls ($20.24), if that run is on disk."""
    measured = {"u88", "u86", "u53", "u56", "u42", "u32", "u40", "u77"}
    if not all(session_path(t, data, "step1").exists() for t in measured):
        return CALIBRATION
    est = call_estimates(data, "step1", sorted(measured), ref_run="step1")
    return 20.24 / sum(est.values()) if est else CALIBRATION


def estimate(data=None, run: str = DEFAULT_RUN, ids: list[str] | None = None) -> int:
    """Size every request without sending it, using what step 1 carried at each point."""
    k = calibration(data)
    est = call_estimates(data, run, ids, ref_run="step1")
    print(f"{run}: {len(est)} calls, estimated ${sum(est.values()) * k:.2f} "
          f"(raw ${sum(est.values()):.2f} x {k:.2f}, calibrated on step 1's measured $20.24 for 315 calls)")
    return 0


class Budget:
    """Stops a run that is heading past its budget. After CHECK_AFTER calls, and every
    CHECK_EVERY after that, the remaining calls are projected from what the finished ones
    actually cost against what they were estimated to cost."""

    def __init__(self, limit: float | None, estimates: dict[str, float], done: set[str], spent_before: float = 0.0):
        self.limit, self.est = limit, estimates
        self.done_keys, self.spent_before = set(done), spent_before
        self.calls = 0
        self.actual = self.est_done = 0.0
        self.stop = threading.Event()
        self.message = ""
        self.lock = threading.Lock()

    def projected(self) -> float:
        remaining = sum(v for k, v in self.est.items() if k not in self.done_keys)
        ratio = (self.actual / self.est_done) if self.est_done else 1.0
        return self.spent_before + self.actual + ratio * remaining

    def record(self, key: str, cost: float | None) -> None:
        with self.lock:
            self.calls += 1
            self.done_keys.add(key)
            self.actual += cost or 0.0
            self.est_done += self.est.get(key, 0.0)
            if self.limit is None or self.stop.is_set():
                return
            due = self.calls >= CHECK_AFTER and (self.calls - CHECK_AFTER) % CHECK_EVERY == 0
            if due or self.spent_before + self.actual > self.limit:
                proj = self.projected()
                print(f"budget check after {self.calls} calls: spent ${self.spent_before + self.actual:.2f}, "
                      f"projected ${proj:.2f} of a ${self.limit:.0f} limit", flush=True)
                if proj > self.limit:
                    self.message = (f"STOPPED: after {self.calls} calls the run has cost ${self.spent_before + self.actual:.2f} "
                                    f"and is heading for about ${proj:.2f}, past the ${self.limit:.0f} limit. "
                                    "Nothing is lost; run again with a higher --budget to resume.")
                    self.stop.set()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the model coach over the exported threads.")
    ap.add_argument("--thread", help="one thread id (default: every exported thread)")
    ap.add_argument("--data", default=None)
    ap.add_argument("--limit", type=int, default=None, help="at most this many new points per thread")
    ap.add_argument("--workers", type=int, default=4, help="threads run side by side; points stay in order")
    ap.add_argument("--run", default=DEFAULT_RUN, choices=sorted(RUNS), help="which configuration, and its folder under sim/ai/")
    ap.add_argument("--estimate", action="store_true", help="no model calls: count the requests and estimate the cost")
    ap.add_argument("--budget", type=float, default=None,
                    help=f"dollars; after {CHECK_AFTER} calls and every {CHECK_EVERY} after, stop if the run is heading past it")
    args = ap.parse_args(argv)
    if args.estimate:
        return estimate(args.data, args.run, [args.thread] if args.thread else None)
    if not llm.available():
        print("no API key: set ANTHROPIC_API_KEY or ~/.cache/cued/.anthropic_key")
        return 2
    index = tl.load_json(tl.threads_dir(args.data) / "index.json", {"order": []})
    ids = [args.thread] if args.thread else index["order"]
    client = llm.new_client()
    k = calibration(args.data)
    est = {key: v * k for key, v in call_estimates(args.data, args.run, ids, ref_run="step1").items()}
    done, spent_before = set(), 0.0
    for tid in ids:
        for ln in _lines(tid, args.data, args.run):
            done.add(f"{tid}/{ln['point_id']}")
            spent_before += ln.get("cost_usd") or est.get(f"{tid}/{ln['point_id']}", 0.0)
    budget = Budget(args.budget, est, done, spent_before)
    print(f"{args.run}: {len(est) - len(done)} calls to make, estimated ${sum(v for q, v in est.items() if q not in done):.2f}"
          + (f" on top of ${spent_before:.2f} already spent" if done else "")
          + (f"; budget ${args.budget:.0f}" if args.budget else ""), flush=True)
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for r in pool.map(lambda t: run_thread(t, args.data, client=client, limit=args.limit, run=args.run,
                                               budget=budget), ids):
            print(f"{r['thread']}: {r['done']}/{r['points']} points decided"
                  + (", STOPPED on a failed call; run again to resume" if r["failed"] else ""), flush=True)
    u = llm.USAGE
    print(f"calls {u['calls']}, input {u['input']:,}, cache write {u['cache_write']:,}, "
          f"cache read {u['cache_read']:,}, output {u['output']:,} tokens, about ${llm.cost_usd():.2f}")
    if budget.stop.is_set():
        print(budget.message, flush=True)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
