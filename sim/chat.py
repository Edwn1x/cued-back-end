"""Coach a real conversation in full, start to finish, as a chat.

The thread is walked in order. Each time the person texts, Edwin replies (or says nothing);
only then does he see what Cued actually sent, and their next text arrives. When a day
passes with no text from them, he gets one chance to text first. Nothing is thinned: every
turn of the real conversation is a step.

What stays true from the earlier tools: nothing after the current step is shown, Cued's
move for a step is shown only once Edwin has answered it (or asked to see it first, which
is recorded), and nothing here can send a message. Their texts are the real ones, written
in reply to Cued, so after Edwin's reply differs from Cued's the next text no longer
follows from his.

Answers go to the git-ignored sim/sessions/<thread>.chat.jsonl.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

from sim import timeline as tl

BURST = timedelta(seconds=20)          # texts this close together are one turn, even if a reply slipped between
SAME_TURN = timedelta(minutes=30)      # unanswered texts this close together are one turn
REPLY = timedelta(minutes=15)          # what Cued sent this soon after a turn is its reply; the rest came later
GAP = timedelta(hours=24)              # this long with no text from them is a moment of its own
ACTIONS = ("send", "silent", "same_as_cued")
SYNCED = ("gcal", "bcourses", "canvas")
HIDDEN_KINDS = ("memory_fact", "tick_silent", "inbound", "outbound")


def _t(e) -> datetime:
    return tl.parse_t(e["t"])


def _is_text(e) -> bool:
    return e["kind"] == "outbound" and e.get("sender") != "tapback"


def build_steps(thread: dict) -> list[dict]:
    """The whole conversation as ordered steps: an opener (if Cued texted first), every turn
    of theirs, and one step per silence of a day or more. Each step owns the stretch of time
    up to the next step; what Cued did in that stretch is its answer to compare against."""
    ev = tl.events(thread)
    end = tl.parse_t(thread["exported_at"])
    signup = tl.parse_t((thread.get("user") or {}).get("signup_at") or ev[0]["t"])

    bursts: list[list[dict]] = []
    last, replied = None, False
    for e in ev:
        if _is_text(e):
            replied = True
        elif e["kind"] == "inbound":
            t = _t(e)
            if bursts and ((t - last) <= BURST or (not replied and (t - last) <= SAME_TURN)):
                bursts[-1].append(e)
            else:
                bursts.append([e])
            last, replied = t, False

    steps: list[dict] = []
    first_in = _t(bursts[0][0]) if bursts else None
    if not bursts or any(_is_text(e) and _t(e) < first_in for e in ev):
        steps.append({"kind": "open", "t": signup, "start": min(signup, _t(ev[0])) - timedelta(seconds=1), "them": []})
        if not bursts and end - signup >= GAP:
            steps.append({"kind": "gap", "t": signup + GAP, "start": signup + GAP, "them": []})
    for k, burst in enumerate(bursts):
        b_first, b_last = _t(burst[0]), _t(burst[-1])
        nxt = _t(bursts[k + 1][0]) if k + 1 < len(bursts) else None
        steps.append({"kind": "turn", "t": b_last, "start": b_first, "them": burst})
        if (nxt or end) - b_last >= GAP:
            steps.append({"kind": "gap", "t": b_last + GAP, "start": b_last + GAP, "them": []})
    for i, st in enumerate(steps):
        st["until"] = steps[i + 1]["start"] if i + 1 < len(steps) else end + timedelta(seconds=1)
        st["last"] = i + 1 == len(steps)
    return steps


def cued_in(thread: dict, st: dict) -> dict:
    """What Cued did in a step's stretch of time. Shown only after the step is answered."""
    mine = [e for e in tl.events(thread) if st["start"] <= _t(e) < st["until"]]
    texts = [e for e in mine if e["kind"] == "outbound"]
    cut = st["t"] + REPLY
    reply = [e for e in texts if _t(e) <= cut] if st["kind"] != "gap" else texts
    later = [e for e in texts if _t(e) > cut] if st["kind"] != "gap" else []
    records = [e for e in mine if e["kind"] not in HIDDEN_KINDS and e["kind"] != "set"
               and not (e["kind"] == "event_logged" and e.get("source") in SYNCED)]
    return {"sent": reply, "later": later, "records": records,
            "sets": sum(1 for e in mine if e["kind"] == "set"),
            "synced": sum(1 for e in mine if e["kind"] == "event_logged" and e.get("source") in SYNCED),
            "looks": sum(1 for e in mine if e["kind"] == "tick_silent"),
            "days": round((st["until"] - st["start"]).total_seconds() / 86400, 1)}


class Chat:
    def __init__(self, data=None):
        self.data = tl.data_dir(data)
        self.lock = threading.Lock()
        self._threads: dict[str, dict] = {}
        self._steps: dict[str, list[dict]] = {}

    # ---- files
    def order(self) -> list[str]:
        idx = tl.load_json(tl.threads_dir(self.data) / "index.json", {"order": []})
        return [t for t in idx.get("order", []) if (tl.threads_dir(self.data) / f"{t}.json").exists()]

    def thread(self, tid: str) -> dict:
        if tid not in self._threads:
            if tid not in self.order():
                raise KeyError(tid)
            self._threads[tid] = tl.load_thread(tid, self.data)
            self._steps[tid] = build_steps(self._threads[tid])
        return self._threads[tid]

    def steps(self, tid: str) -> list[dict]:
        self.thread(tid)
        return self._steps[tid]

    def path(self, tid: str):
        return tl.sessions_dir(self.data) / f"{tid}.chat.jsonl"

    def lines(self, tid: str) -> list[dict]:
        p = self.path(tid)
        if not p.exists():
            return []
        with open(p, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def _append(self, tid: str, line: dict) -> None:
        p = self.path(tid)
        p.parent.mkdir(parents=True, exist_ok=True)
        line["recorded_at"] = tl.iso(datetime.now(timezone.utc))
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    # ---- views
    def _label(self, thread: dict, e: dict) -> dict:
        d = tl.to_local(thread, e["t"])
        out = {k: v for k, v in e.items() if k != "followed"}
        out.update(local=tl.local_label(thread, e["t"]), day=d.strftime("%A, %B %-d"))
        return out

    def _cued_view(self, thread: dict, st: dict) -> dict:
        c = cued_in(thread, st)
        for key in ("sent", "later", "records"):
            c[key] = [self._label(thread, e) for e in c[key]]
        return c

    def index(self) -> dict:
        out = []
        for tid in self.order():
            form = (tl.load_thread(tid, self.data).get("user") or {}).get("form") or {} if tid not in self._threads \
                else (self._threads[tid].get("user") or {}).get("form") or {}
            lines = self.lines(tid)
            answered = sum(1 for ln in lines if ln.get("type") == "reply")
            bits = [str(form["age"])] if form.get("age") else []
            if form.get("experience"):
                bits.append({"none": "never lifted"}.get(form["experience"], form["experience"]))
            if form.get("goal"):
                bits.append(form["goal"].split(",")[0].replace("_", " "))
            out.append({"id": tid, "blurb": " · ".join(bits), "answered": answered,
                        "finished": any(ln.get("type") == "finished" for ln in lines)})
        return {"threads": out}

    def state(self, tid: str) -> dict:
        thread, steps = self.thread(tid), self.steps(tid)
        lines = self.lines(tid)
        answers = {ln["step"]: ln for ln in lines if ln.get("type") == "reply"}
        peeks = {ln["step"] for ln in lines if ln.get("type") == "peek"}
        k = 0
        while k in answers:
            k += 1
        items: list[dict] = []
        for i, st in enumerate(steps[:k + 1]):
            if st["kind"] == "open":
                items.append({"type": "gap", "day": tl.to_local(thread, st["t"]).strftime("%A, %B %-d"),
                              "text": "They just signed up and haven't texted yet."})
            elif st["kind"] == "gap":
                items.append({"type": "gap", "day": tl.to_local(thread, st["t"]).strftime("%A, %B %-d"),
                              "text": "A day goes by. Nothing from them."})
            for e in st["them"]:
                items.append({"type": "them", **self._label(thread, e)})
            if i in answers:
                a = answers[i]
                items.append({"type": "you", "kind": st["kind"], "action": a["action"], "messages": a.get("messages") or [], "why": a.get("why"),
                              "saw_cued_first": a.get("saw_cued_first"), "same_as_cued": a.get("same_as_cued")})
                items.append({"type": "cued", "kind": st["kind"], "last": st["last"], **self._cued_view(thread, st)})
        done = k >= len(steps)
        cur = None
        if not done:
            st = steps[k]
            cur = {"step": k, "kind": st["kind"], "local": tl.local_label(thread, st["t"]), "peeked": k in peeks}
            if k in peeks:
                cur["cued"] = self._cued_view(thread, st)
        now = steps[min(k, len(steps) - 1)]["t"] if steps else tl.parse_t(thread["exported_at"])
        notes = [{"id": ln["id"], "text": ln["text"], "local": ln.get("local")} for ln in lines if ln.get("type") == "note"]
        user = thread.get("user") or {}
        return {"thread": {"id": tid, "channel": user.get("channel")}, "items": items, "current": cur, "done": done,
                "answered": k, "about": tl.state_at(thread, tl.iso(now)), "notes": notes, "limits": tl.LIMITS}

    # ---- writes
    def _current(self, tid: str, body: dict) -> tuple[int, dict]:
        steps = self.steps(tid)
        answered = {ln["step"] for ln in self.lines(tid) if ln.get("type") == "reply"}
        k = 0
        while k in answered:
            k += 1
        if k >= len(steps) or body.get("step") != k:
            raise ValueError("that is not the current step; reload")
        return k, steps[k]

    def peek(self, tid: str, body: dict) -> dict:
        with self.lock:
            k, _ = self._current(tid, body)
            if not any(ln.get("type") == "peek" and ln["step"] == k for ln in self.lines(tid)):
                self._append(tid, {"type": "peek", "step": k})
        return self.state(tid)

    def reply(self, tid: str, body: dict) -> dict:
        with self.lock:
            k, st = self._current(tid, body)
            thread = self.thread(tid)
            action = body.get("action")
            if action not in ACTIONS:
                raise ValueError("send a text or say nothing")
            saw = any(ln.get("type") == "peek" and ln["step"] == k for ln in self.lines(tid))
            cued = cued_in(thread, st)
            same = action == "same_as_cued"
            if same:
                if not saw:
                    raise ValueError("look at what Cued sent first")
                words = [e for e in cued["sent"] if _is_text(e) and e.get("sender") != "water"]
                if st["kind"] == "gap" and words:          # over a long gap, "Cued's" means its first move
                    first = _t(words[0])
                    words = [e for e in words if _t(e) - first <= timedelta(minutes=10)]
                messages = [e.get("text") or "" for e in words]
                action = "send" if messages else "silent"
            else:
                raw = body.get("messages")
                if raw is None:
                    raw = (body.get("text") or "").split("\n")
                messages = [m.strip() for m in raw if isinstance(m, str) and m.strip()] if action == "send" else []
                if action == "send" and not messages:
                    raise ValueError("write the text first")
            self._append(tid, {
                "type": "reply", "thread": tid, "step": k, "kind": st["kind"], "t": tl.iso(st["t"]),
                "local": tl.local_label(thread, st["t"]), "action": action, "messages": messages,
                "why": (body.get("why") or "").strip(), "saw_cued_first": saw, "same_as_cued": same,
                "their_texts": [e.get("text") for e in st["them"]],
                "cued": {"action": "sent" if any(_is_text(e) for e in cued["sent"]) else "silent",
                         "sent": [{"text": e.get("text"), "sender": e.get("sender"), "sender_label": e.get("sender_label")}
                                  for e in cued["sent"] if _is_text(e)][:40],
                         "later_count": len(cued["later"])}})
            if st["last"]:
                self._append(tid, {"type": "finished"})
        return self.state(tid)

    def note(self, tid: str, body: dict) -> dict:
        text = (body.get("text") or "").strip()
        if not text:
            raise ValueError("write the note first")
        with self.lock:
            thread, steps = self.thread(tid), self.steps(tid)
            lines = self.lines(tid)
            k = sum(1 for ln in lines if ln.get("type") == "reply")
            at = steps[min(k, len(steps) - 1)]["t"]
            self._append(tid, {"type": "note", "id": f"n{sum(1 for ln in lines if ln.get('type') == 'note') + 1:03d}",
                               "text": text, "at_step": k, "local": tl.local_label(thread, at)})
        return self.state(tid)
