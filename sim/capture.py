"""The local page: Edwin coaches a simulated user, or replays a real thread.

    python -m sim.capture                 # http://127.0.0.1:8765
    python -m sim.capture --fixture       # the synthetic thread, in a temp folder

A single local page bound to 127.0.0.1. For each point it shows the thread up to that
moment, the state Cued had (approximate) and the running notebook, and hides everything
after. Only once a decision is recorded does it reveal what Cued actually did.

Two rules are enforced here on the server, not in the browser:
  * history comes only from timeline.visible_slice (nothing after the point's time);
  * Cued's action comes only from timeline.reveal, and only if a decision is on file.

Standard library only. Nothing here imports the app, the database or a send path.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sim import decision_points as dp
from sim import timeline as tl

PAGE = Path(__file__).with_name("page.html")
REVIEW_PAGE = Path(__file__).with_name("review_page.html")
ACTIONS = ("send", "silent", "other", "skip")
TAGS = ("same", "different", "cued_better", "skipped")
NOTE_KINDS = ("goal", "commitment", "this week's plan", "plan change", "current focus",
              "injury or constraint", "about the person", "other")
NOTE_STATUSES = ("done", "missed", "dropped", "replaced")
# What the action is about: the coaching loop, or the student assistant (school, calendar,
# life admin). Asked whenever Edwin acts; a silent point has nothing to label.
AREAS = ("coaching", "assistant", "both")
HIDDEN_BEFORE_DECISION = ("tick_silent", "memory_fact")   # Cued's reasoning / state, not the thread


class Conflict(Exception):
    pass


class Store:
    """All reads and writes for the page. One instance per data folder."""

    def __init__(self, data=None):
        self.data = tl.data_dir(data)
        self.lock = threading.Lock()
        self._threads: dict[str, dict] = {}

    # ---- files
    def order(self) -> list[str]:
        idx = tl.load_json(tl.threads_dir(self.data) / "index.json", {"order": []})
        have = [t for t in idx.get("order", []) if (tl.threads_dir(self.data) / f"{t}.json").exists()]
        return have

    def thread(self, tid: str) -> dict:
        if tid not in self._threads:
            if tid not in self.order():
                raise KeyError(tid)
            self._threads[tid] = tl.load_thread(tid, self.data)
        return self._threads[tid]

    def commitments(self, tid: str) -> dict:
        c = tl.load_json(dp.commitments_path(tid, self.data))
        if c is None:
            c = dp.detect_commitments(self.thread(tid))
            tl.save_json(dp.commitments_path(tid, self.data), c)
        return c

    def points(self, tid: str) -> list[dict]:
        p = tl.load_json(dp.points_path(tid, self.data))
        if p is None:
            p = dp.generate(self.thread(tid), self.commitments(tid)["items"])
            tl.save_json(dp.points_path(tid, self.data), p)
        return p["points"]

    def session_path(self, tid: str) -> Path:
        return tl.sessions_dir(self.data) / f"{tid}.jsonl"

    def lines(self, tid: str) -> list[dict]:
        path = self.session_path(tid)
        if not path.exists():
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def _append(self, tid: str, line: dict) -> None:
        path = self.session_path(tid)
        path.parent.mkdir(parents=True, exist_ok=True)
        line["recorded_at"] = tl.iso(datetime.now(timezone.utc))
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    # ---- derived
    def progress(self, tid: str) -> tuple[dict, dict]:
        decisions, tags = {}, {}
        for ln in self.lines(tid):
            if ln.get("type") == "decision":
                decisions[ln["point_id"]] = ln
            elif ln.get("type") == "tag":
                tags[ln["point_id"]] = ln["tag"]
        return decisions, tags

    def notebook(self, tid: str) -> list[dict]:
        """Everything Edwin wrote down for this thread, in order. Persists across sittings
        because it is rebuilt from the session file."""
        notes, closed = [], {}
        for ln in self.lines(tid):
            if ln.get("type") != "decision":
                continue
            for n in ln.get("notes") or []:
                notes.append({**n, "point_id": ln["point_id"], "written": ln.get("local")})
            for c in ln.get("closed") or []:
                closed[c["id"]] = {"status": c["status"], "at": ln.get("local")}
        for n in notes:
            if n["id"] in closed:
                n["status"], n["closed_at"] = closed[n["id"]]["status"], closed[n["id"]]["at"]
        return notes

    def index(self) -> dict:
        out, total = [], 0
        for tid in self.order():
            decisions, tags = self.progress(tid)
            pts = tl.load_json(dp.points_path(tid, self.data))
            total += sum(1 for d in decisions.values() if d.get("action") != "skip")
            # How many points a thread has left is the future, so the page gets no totals.
            out.append({"id": tid, "done": len(tags),
                        "finished": bool(pts and decisions and len(tags) >= len(pts["points"]))})
        return {"threads": out, "decisions_recorded": total, "limits": tl.LIMITS,
                "note_kinds": NOTE_KINDS, "note_statuses": NOTE_STATUSES, "areas": AREAS}

    def _label(self, thread: dict, e: dict) -> dict:
        d = tl.to_local(thread, e["t"])
        return {**e, "local": tl.local_label(thread, e["t"]), "day": d.strftime("%A, %B %-d")}

    def current(self, tid: str) -> dict:
        thread = self.thread(tid)
        base = {"thread": {"id": tid, "name": (thread.get("user") or {}).get("name"), "tz": thread.get("tz")}}
        commits = self.commitments(tid)
        decisions, tags = self.progress(tid)
        if not commits.get("reviewed") and not decisions:
            items = [{**c, "said_local": tl.local_label(thread, c["said_at"])} for c in commits["items"]]
            return {**base, "phase": "commitments", "commitments": items, "source": commits.get("source")}

        points = self.points(tid)
        point = next((p for p in points if p["id"] not in tags), None)
        progress = {"index": len(tags) + (1 if point else 0)}
        if point is None:
            return {**base, "phase": "done", "progress": progress, "notebook": self.notebook(tid)}

        visible = [self._label(thread, e) for e in tl.visible_slice(thread, point["t"])
                   if e["kind"] not in HIDDEN_BEFORE_DECISION]
        payload = {**base, "phase": "decide", "progress": progress,
                   "point": {k: point[k] for k in ("id", "local", "types", "why")},
                   "events": visible,
                   "state": tl.state_at(thread, point["t"], commits["items"]),
                   "notebook": self.notebook(tid)}
        decision = decisions.get(point["id"])
        if decision is not None:                       # recorded, not yet tagged: show the reveal
            payload.update(phase="reveal", decision=decision, reveal=self._reveal(thread, point))
        elif self.peeked(tid, point["id"]):            # he asked to see Cued's move first; it is on record
            payload.update(peeked=True, reveal=self._reveal(thread, point))
        return payload

    def peeked(self, tid: str, point_id: str) -> bool:
        return any(ln.get("type") == "peek" and ln.get("point_id") == point_id for ln in self.lines(tid))

    def peek(self, tid: str, body: dict) -> dict:
        """Show what Cued did before he decides. Allowed, and written down: a decision made
        after seeing Cued's move is marked, because it is no longer an independent one."""
        with self.lock:
            cur = self.current(tid)
            if cur["phase"] != "decide" or body.get("point_id") != cur["point"]["id"]:
                raise Conflict("nothing to show; reload")
            if not cur.get("peeked"):
                self._append(tid, {"type": "peek", "point_id": cur["point"]["id"]})
        return self.current(tid)

    def _reveal(self, thread: dict, point: dict) -> dict:
        r = tl.reveal(thread, point)
        for key in ("sent", "team_sent", "rows_written"):
            r[key] = [self._label(thread, e) for e in r[key]]
        for look in r["silent_looks"]:
            look["local"] = tl.local_label(thread, look["t"])
        r["window_end_local"] = tl.local_label(thread, r["window_end"])
        return r

    # ---- writes
    def review_commitments(self, tid: str, body: dict) -> dict:
        with self.lock:
            decisions, _ = self.progress(tid)
            if decisions:
                raise Conflict("this thread already has decisions; its points are frozen")
            thread, commits = self.thread(tid), self.commitments(tid)
            edits = {x["id"]: x for x in body.get("items") or []}
            for c in commits["items"]:
                e = edits.get(c["id"], {})
                c["state"] = "confirmed" if e.get("keep") else "deleted"
                due = (e.get("due_local") or "").strip()
                if due:
                    try:
                        c["due_local"] = datetime.fromisoformat(due).strftime("%Y-%m-%dT%H:%M")
                    except ValueError as err:
                        raise ValueError(f"bad due time for {c['id']}: {due}") from err
                elif "due_local" in e:
                    c["due_local"] = None
            commits["reviewed"] = True
            tl.save_json(dp.commitments_path(tid, self.data), commits)
            tl.save_json(dp.points_path(tid, self.data), dp.generate(thread, commits["items"]))
        return self.current(tid)

    def submit_decision(self, tid: str, body: dict) -> dict:
        with self.lock:
            cur = self.current(tid)
            if cur["phase"] != "decide":
                raise Conflict(f"not waiting for a decision (phase: {cur['phase']})")
            point = next(p for p in self.points(tid) if p["id"] == cur["point"]["id"])
            if body.get("point_id") != point["id"]:
                raise Conflict("that is not the current point; reload")
            action = body.get("action")
            saw_first = bool(cur.get("peeked"))
            same_as_cued = action == "same_as_cued"
            if same_as_cued:                           # "that's what I'd do too": Cued's own move, word for word
                if not saw_first:
                    raise Conflict("look at what Cued did first")
                words = [e for e in cur["reveal"]["sent"] if e.get("sender") != "tapback"]
                action = "send" if words else "silent"
                body = {**body, "message": "\n".join(e.get("text") or "" for e in words),
                        "why": (body.get("why") or "").strip() or "same as Cued",
                        "area": body.get("area") if body.get("area") in AREAS else "coaching"}
            if action not in ACTIONS:
                raise ValueError("pick an action")
            message = (body.get("message") or "").strip()
            why = (body.get("why") or "").strip()
            if action == "send" and not message:
                raise ValueError("write the message you would send")
            if action != "skip" and not why:
                raise ValueError("say why, in one line")
            area = body.get("area") if body.get("area") in AREAS else None
            if action in ("send", "other") and area is None:
                raise ValueError("say what this is about: coaching, assistant or both")
            if action not in ("send", "other"):
                area = None
            n_prev = sum(1 for ln in self.lines(tid) if ln.get("type") == "decision")
            notes = []
            for k, n in enumerate(body.get("notes") or []):
                text = (n.get("text") or "").strip()
                if text:
                    kind = n.get("kind") if n.get("kind") in NOTE_KINDS else "other"
                    notes.append({"id": f"n{n_prev + 1:03d}-{k + 1}", "kind": kind, "text": text,
                                  "due": (n.get("due") or "").strip() or None})
            open_ids = {n["id"] for n in cur["notebook"] if not n.get("status")}
            closed = [{"id": c["id"], "status": c["status"]} for c in body.get("closed") or []
                      if c.get("id") in open_ids and c.get("status") in NOTE_STATUSES]
            thread = self.thread(tid)
            rev = tl.reveal(thread, point)
            self._append(tid, {
                "type": "decision", "thread": tid, "point_id": point["id"], "point_types": point["types"],
                "t": point["t"], "local": point["local"], "point_why": point["why"],
                "action": action, "area": area, "message": message, "why": why,
                "saw_cued_first": saw_first, "same_as_cued": same_as_cued,
                "missing": (body.get("missing") or "").strip(),
                "notes": notes, "closed": closed,
                # What Cued did, stored with the decision so the synthesis needs no second lookup.
                "cued": {"action": rev["action"],
                         "sent": [{"text": e.get("text"), "sender": e.get("sender"),
                                   "sender_label": e.get("sender_label")} for e in rev["sent"]],
                         "team_sent": [e.get("text") for e in rev["team_sent"]],
                         "silent_reasons": [x["reason"] for x in rev["silent_looks"]],
                         "followed": next((e.get("followed") for e in tl.events(thread)
                                           if rev["sent"] and e.get("id") == rev["sent"][0].get("id")), None)},
            })
            if action == "skip":
                self._append(tid, {"type": "tag", "point_id": point["id"], "tag": "skipped"})
            elif same_as_cued:                         # nothing to compare: it is Cued's move
                self._append(tid, {"type": "tag", "point_id": point["id"], "tag": "same"})
        return self.current(tid)

    def submit_tag(self, tid: str, body: dict) -> dict:
        with self.lock:
            cur = self.current(tid)
            if cur["phase"] != "reveal" or body.get("point_id") != cur["point"]["id"]:
                raise Conflict("nothing to tag; reload")
            if body.get("tag") not in TAGS[:3]:
                raise ValueError("pick same, different or cued_better")
            self._append(tid, {"type": "tag", "point_id": cur["point"]["id"], "tag": body["tag"]})
        return self.current(tid)


# ---------------------------------------------------------------------------- http

def make_handler(store: Store, client=None):
    from sim import practice as pr
    from sim.chat import Chat
    chat = Chat(store.data)
    practice = pr.Practice(store.data, client=client)

    class Handler(BaseHTTPRequestHandler):
        server_version = "cued-sim"

        def log_message(self, fmt, *args):   # quiet: thread text must not land in a terminal log
            pass

        def _local_only(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            origin = self.headers.get("Origin")
            ok_origin = origin is None or origin.split("//")[-1].split(":")[0] in ("127.0.0.1", "localhost")
            return self.client_address[0] in ("127.0.0.1", "::1") and host in ("127.0.0.1", "localhost") and ok_origin

        def _send(self, code: int, obj=None, *, html: bytes | None = None):
            body = html if html is not None else json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8" if html is not None
                             else "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _route(self, method: str):
            if not self._local_only():
                return self._send(403, {"error": "local requests only"})
            parts = [p for p in self.path.split("?")[0].split("/") if p]
            try:
                if method == "GET" and not parts:
                    return self._send(200, html=PAGE.read_bytes())
                if method == "GET" and parts == ["review"]:
                    return self._send(200, html=REVIEW_PAGE.read_bytes())
                if parts[:2] == ["api", "chat"]:
                    return self._chat(method, parts[2:])
                if parts[:2] == ["api", "persona"]:
                    return self._persona(method, parts[2:])
                if method == "GET" and parts == ["api", "index"]:
                    return self._send(200, store.index())
                if len(parts) >= 3 and parts[:2] == ["api", "review"]:
                    return self._review(method, parts[2], parts[3:])
                if len(parts) == 4 and parts[:2] == ["api", "thread"]:
                    tid, verb = parts[2], parts[3]
                    if method == "GET" and verb == "current":
                        return self._send(200, store.current(tid))
                    if method == "POST":
                        if "application/json" not in (self.headers.get("Content-Type") or ""):
                            return self._send(415, {"error": "json only"})
                        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                        body = json.loads(raw or b"{}")
                        fn = {"commitments": store.review_commitments, "decision": store.submit_decision,
                              "tag": store.submit_tag, "peek": store.peek}.get(verb)
                        if fn:
                            return self._send(200, fn(tid, body))
                return self._send(404, {"error": "not found"})
            except (KeyError, FileNotFoundError):
                return self._send(404, {"error": "no such thread or point"})
            except (Conflict, pr.Conflict) as e:
                return self._send(409, {"error": str(e)})
            except ValueError as e:
                return self._send(400, {"error": str(e)})

        def _chat(self, method: str, rest: list[str]):
            """Coaching a whole conversation: /api/chat/index, /api/chat/<thread>[/reply|peek|note]"""
            if method == "GET" and rest == ["index"]:
                return self._send(200, chat.index())
            if method == "GET" and len(rest) == 1:
                return self._send(200, chat.state(rest[0]))
            if method == "POST" and len(rest) == 2:
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._send(415, {"error": "json only"})
                fn = {"reply": chat.reply, "peek": chat.peek, "note": chat.note}.get(rest[1])
                if fn:
                    raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                    return self._send(200, fn(rest[0], json.loads(raw or b"{}")))
            return self._send(404, {"error": "not found"})

        def _persona(self, method: str, rest: list[str]):
            """Practice with a simulated user: /api/persona/index, /card/<name>, /start, /session/<id>[/<action>]"""
            if method == "GET" and rest == ["index"]:
                return self._send(200, practice.index())
            if method == "GET" and len(rest) == 2 and rest[0] == "card":
                return self._send(200, practice.persona(rest[1]))
            if method == "GET" and len(rest) == 2 and rest[0] == "session":
                return self._send(200, practice.state(rest[1]))
            if method == "POST":
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._send(415, {"error": "json only"})
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if rest == ["start"]:
                    return self._send(200, practice.start(body))
                if len(rest) == 3 and rest[0] == "session":
                    fn = {"send": practice.send, "wait": practice.wait, "followup": practice.followup, "note": practice.note,
                          "card": practice.card, "end": practice.end, "answers": practice.answers, "approve": practice.approve}.get(rest[2])
                    if fn:
                        return self._send(200, fn(rest[1], body))
            return self._send(404, {"error": "not found"})

        def _review(self, method: str, run: str, rest: list[str]):
            """Review mode: Edwin grades the model coach's decisions. /api/review/<run>/..."""
            from sim import coach, review
            if run not in coach.RUNS:
                return self._send(404, {"error": "no such run"})
            data = store.data
            if method == "GET" and rest == ["status"]:
                return self._send(200, review.status(data, run))
            if method == "GET" and len(rest) == 2 and rest[0] == "thread":
                return self._send(200, {"points": review.thread_points(rest[1], data, run)})
            if method == "GET" and len(rest) == 3 and rest[0] == "point":
                return self._send(200, review.payload(rest[1], rest[2], data, run))
            if method == "POST" and rest == ["grade"]:
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._send(415, {"error": "json only"})
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                return self._send(200, review.grade(json.loads(raw or b"{}"), data, run))
            return self._send(404, {"error": "not found"})

        def do_GET(self):  # noqa: N802
            self._route("GET")

        def do_POST(self):  # noqa: N802
            self._route("POST")

    return Handler


def serve(data=None, port: int = 8765, client=None) -> ThreadingHTTPServer:
    """Bound to the loopback interface only. `client` stands in for the model in tests."""
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(Store(data), client))


def fixture_data_dir() -> Path:
    """A throwaway data folder holding only the synthetic thread."""
    root = Path(tempfile.mkdtemp(prefix="cued-sim-fixture-"))
    (root / "threads").mkdir()
    shutil.copy(tl.FIXTURE, root / "threads" / "synthetic.json")
    tl.save_json(root / "threads" / "index.json", {"order": ["synthetic"]})
    return root


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Serve the capture page on 127.0.0.1.")
    ap.add_argument("--data", default=None, help="data root (default: sim/)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--fixture", action="store_true", help="use the synthetic thread in a temp folder")
    args = ap.parse_args(argv)
    data = fixture_data_dir() if args.fixture else args.data
    httpd = serve(data, args.port)
    print(f"capture page: http://127.0.0.1:{httpd.server_address[1]}  (data: {tl.data_dir(data)})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
