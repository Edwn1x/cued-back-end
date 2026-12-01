"""Practice sessions: Edwin coaches a simulated user through 14 simulated days.

A model plays the user from a persona card (persona_cards.py); code decides whether and when
they reply (persona_user.py); time only moves when something happens (clock.py). One file per
session in the git-ignored sim/sessions/persona/, with a plain-text transcript beside it.

What the page gets is built in `_view` and nowhere else. Until a session has ended it holds
only what Cued's coach could see: the texts, what the person logged, their sign-up answers,
calendar items if the real person had a calendar connected, and Edwin's own notes. The hidden
life, the queue of what is about to happen, and the reason a drop-off is drifting are left out.

Nothing here sends a message or touches the app or the database.
"""

from __future__ import annotations

import random
import re
import threading
from datetime import datetime, time, timedelta, timezone

from sim import clock as ck
from sim import llm
from sim import persona_cards as pc
from sim import persona_user as pu
from sim import timeline as tl

NOTE_KINDS = ("goal", "this week's plan", "a commitment", "about the person")
SOON = timedelta(minutes=10)              # a reply due this soon arrives without pressing Wait
SAME_TURN = timedelta(minutes=10)         # the coach's texts this close together are one turn, with one roll of the dice
BUDGET_STEP = 5.0                         # dollars; the session stops to ask before passing each step
QUESTIONS = (("goal", "What was your goal for this person this week?"),
             ("differently", "What would you do differently?"),
             ("couldnt_see", "What did you need to know and couldn't see?"))
PROMPT_TEXT = {"morning": "They're usually up about now", "gym": "Half an hour before their usual gym time ({gym})",
               "morning_gym": "They're usually up about now, and their usual gym time is {gym}", "sunday": "Sunday evening"}
KIND_WORDS = {"question": "A question, right after their text", "statement": "A statement, right after their text",
              "proactive": "A text out of the blue"}
_SID = re.compile(r"^[a-z]+-\d{2,3}$")


class Conflict(Exception):
    pass


class _Pause(Exception):
    """The session cannot move on right now (the budget needs an OK, or the model call failed)."""


class Practice:
    def __init__(self, data=None, client=None):
        self.data = tl.data_dir(data)
        self.client = client
        self.lock = threading.Lock()

    # ---- files
    def _dir(self):
        return tl.sessions_dir(self.data) / "persona"

    def _path(self, sid: str):
        if not _SID.match(sid or ""):
            raise KeyError(sid)
        return self._dir() / f"{sid}.json"

    def _load(self, sid: str) -> dict:
        s = tl.load_json(self._path(sid))
        if s is None:
            raise KeyError(sid)
        return s

    def _save(self, s: dict) -> None:
        tl.save_json(self._path(s["id"]), s)
        if s["ended"]:
            self._dir().joinpath(f"{s['id']}.md").write_text(self.transcript_md(s), encoding="utf-8")

    def _sessions(self, name: str) -> list[dict]:
        out = []
        for p in sorted(self._dir().glob(f"{name}-*.json")):
            s = tl.load_json(p)
            if s and _SID.match(s.get("id", "")):
                out.append(s)
        return out

    # ---- small helpers
    @staticmethod
    def _rng(s: dict) -> random.Random:
        s["draws"] += 1
        return random.Random(f"{s['seed']}:{s['draws']}")

    @staticmethod
    def _item(s: dict, t: datetime, **fields) -> dict:
        start = ck.parse(s["start"])
        it = {"t": ck.fmt(t), "local": ck.label(t), "day": ck.day_label(start, t), **fields}
        s["items"].append(it)
        return it

    @staticmethod
    def _today(s: dict, t: datetime) -> dict:
        d = ck.day_index(ck.parse(s["start"]), t)
        return s["hidden"]["days"][min(ck.DAYS - 1, max(0, d))]

    # ---- reads
    def index(self) -> dict:
        people = []
        for p in pc.available(self.data):
            runs = [{"id": s["id"], "mode": pu.MODES[s["mode"]], "ended": s["ended"],
                     "day": min(ck.DAYS, ck.day_index(ck.parse(s["start"]), ck.parse(s["now"])) + 1)} for s in self._sessions(p["name"])]
            people.append({**p, "label": p["name"].capitalize(), "sessions": runs})
        return {"personas": people, "modes": [{"id": k, "label": v, "help": pu.MODE_HELP[k]} for k, v in pu.MODES.items()],
                "label": pu.LABEL, "days": ck.DAYS, "note_kinds": NOTE_KINDS, "model": llm.MODEL, "ready": llm.available() or self.client is not None}

    def persona(self, name: str) -> dict:
        """The start screen for one persona: only what a coach has on hand at sign-up."""
        card = pc.load(name, self.data)
        return {"name": name, "label": name.capitalize(), "kind": card["kind"], "blurb": card["blurb"], "facts": card["facts"],
                "connected": card["numbers"]["connected"], "sessions": next(p["sessions"] for p in self.index()["personas"] if p["name"] == name)}

    def state(self, sid: str) -> dict:
        return self._view(self._load(sid))

    def _view(self, s: dict) -> dict:
        card = pc.load(s["persona"], self.data)
        start, now = ck.parse(s["start"]), ck.parse(s["now"])
        d = ck.day_index(start, now)
        calendar = []
        if card["numbers"]["connected"]:                 # the real person had a calendar connected, so the coach sees what is on it
            calendar = [{"when": "today" if e["day"] == d else (start + timedelta(days=e["day"])).strftime("%a %b ") + str((start + timedelta(days=e["day"])).day),
                         "what": e["what"]} for e in s["hidden"]["events"] if e.get("on_calendar") and d <= e["day"] <= d + 7]
        out = {
            "session": {"id": s["id"], "persona": s["persona"], "name": s["persona"].capitalize(), "kind": card["kind"],
                        "mode": s["mode"], "mode_label": pu.MODES[s["mode"]], "mode_help": pu.MODE_HELP[s["mode"]], "label": pu.LABEL,
                        "ended": s["ended"], "now": s["now"], "now_local": ck.label(now), "day": min(ck.DAYS, d + 1), "days": ck.DAYS,
                        "cost": round(s["cost"], 2)},
            "items": s["items"],
            "about": {"facts": card["facts"], "connected": card["numbers"]["connected"], "calendar": calendar,
                      "notebook": s["notebook"], "followups": [f for f in s["followups"] if not f["done"]]},
            "budget": {"limit": s["limit"], "needs_ok": bool(s.get("needs_ok"))},
            "hiccup": s.get("hiccup"),
            "note_kinds": NOTE_KINDS,
            "questions": [{"id": k, "text": q} for k, q in QUESTIONS],
        }
        if s["ended"]:
            out["end"] = self._reveal(s, card)
        return out

    def _reveal(self, s: dict, card: dict) -> dict:
        """Everything that was hidden. Only ever called for a session that has ended."""
        start, n = ck.parse(s["start"]), card["numbers"]
        last = min(ck.DAYS - 1, ck.day_index(start, ck.parse(s["now"])))
        days = []
        for x in s["hidden"]["days"][:last + 1]:
            date = start + timedelta(days=x["day"])
            if x["planned"]:
                training = "trained" if x["makes_it"] else "skipped the session"
            else:
                training = "no session planned" + (" (would have gone if one were set)" if x["makes_it"] else "")
            days.append({"day": x["day"] + 1, "date": f"{date.strftime('%a %b')} {date.day}", "busy": x["busy"], "going_on": x["going_on"],
                         "training": training, "you_knew": x["told"]})
        rates = []
        for kind, words in KIND_WORDS.items():
            turns = [t for t in s["turns"] if t["kind"] == kind]
            rates.append({"kind": kind, "words": words, "sent": len(turns), "replied": sum(1 for t in turns if t["replied"]),
                          "real": n["reply"][kind]["real"], "used": n["reply"][kind]["p"]})
        return {"reason": s["hidden"]["reason"], "days": days, "rates": rates, "invented": pu.INVENTED,
                "texts_first": sum(1 for it in s["items"] if it["type"] == "them" and it.get("first")),
                "real_texts_first": n["texts_first"]["real"], "answers": s.get("answers") or {}, "cost": round(s["cost"], 2),
                "model": llm.MODEL, "transcript": f"sim/sessions/persona/{s['id']}.md"}

    # ---- start
    def start(self, body: dict) -> dict:
        name, mode = body.get("persona"), body.get("mode") or "realistic"
        if mode not in pu.MODES:
            raise ValueError("pick realistic or responsive")
        with self.lock:
            card = pc.load(name, self.data)
            if not (llm.available() or self.client is not None):
                raise Conflict("no API key on this machine, so nobody can play the user")
            n = 1 + max((int(s["id"].split("-")[1]) for s in self._sessions(name)), default=0)
            seed = body.get("seed") or random.SystemRandom().randrange(10 ** 9)
            start = ck.start_time(card["numbers"]["first_text_local"])
            s = {"label": pu.LABEL, "mode": mode, "id": f"{name}-{n:02d}", "persona": name, "source_kind": card["kind"], "seed": seed, "draws": 0,
                 "started_at": tl.iso(datetime.now(timezone.utc)), "model": llm.MODEL,
                 "start": ck.fmt(start), "now": ck.fmt(start), "ended": False, "ended_by": None,
                 "items": [], "notebook": [], "followups": [], "turns": [], "turn": None,
                 "queue": [], "cost": 0.0, "calls": 0, "limit": BUDGET_STEP, "needs_ok": False, "hiccup": None, "answers": {}}
            s["hidden"] = pu.hidden_life(card, start, self._rng(s))
            tr = card["numbers"]["training"]
            for ev in ck.prompts(start, card["numbers"]["awake"], tr["days"], tr["usual_time"]):
                ck.push(s["queue"], ev)
            for t in s["hidden"]["texts_first"]:
                ck.push(s["queue"], {"kind": "text_first", "t": t})
            ck.push(s["queue"], {"kind": "end", "t": ck.fmt(ck.end_time(start))})
            for line in [x.strip() for x in card["opening_text"].split("\n") if x.strip()] or ["hey"]:
                self._item(s, start, type="them", text=line, first=True)     # their real first text; no model call
            self._save(s)
            return self._view(s)

    # ---- the engine
    def _open(self, sid: str) -> dict:
        s = self._load(sid)
        if s["ended"]:
            raise Conflict("this session has ended")
        s["hiccup"] = None
        return s

    def _voice(self, s: dict, card: dict, now: datetime, topic: str) -> list[str]:
        per_call = max(0.05, 1.5 * s["cost"] / s["calls"]) if s["calls"] else 0.05
        if s["cost"] + per_call > s["limit"]:
            s["needs_ok"] = True
            raise _Pause()
        llm._LAST.cost = None                           # so a failed call is not charged the last one's cost
        msgs = pu.write(card, s["hidden"], ck.parse(s["start"]), now, s["items"], topic, client=self.client)
        s["cost"] += llm.last_call_cost() or 0.0
        s["calls"] += 1
        if not msgs:
            s["hiccup"] = "Their text couldn't be written just now (the model call failed). Press Wait to try again."
            raise _Pause()
        return msgs

    def _apply(self, s: dict, card: dict, ev: dict) -> bool:
        """Make one queued event happen. Returns whether it put something on the page."""
        t = max(ck.parse(ev["t"]), ck.parse(s["now"]))
        kind = ev["kind"]
        if kind in PROMPT_TEXT:
            gh, gm = ck.hhmm(card["numbers"]["training"]["usual_time"])
            self._item(s, t, type="marker", text=PROMPT_TEXT[kind].format(gym=ck.clock_label(datetime.combine(t.date(), time(gh, gm)))))
        elif kind == "followup":
            f = next(x for x in s["followups"] if x["id"] == ev["id"])
            f["done"] = True
            self._item(s, t, type="marker", text="Your follow-up is due" + (f": {f['note']}" if f["note"] else ""))
        elif kind in ("reply", "text_first"):
            today = self._today(s, t)
            topic = "reply" if kind == "reply" else pu.topic_for(card, today, t, self._rng(s))
            for m in self._voice(s, card, t, topic):
                self._item(s, t, type="them", text=m, first=kind == "text_first")
            if topic == "trained":
                today["told"] = True
            if s["turn"]:
                s["turn"]["open"] = False
        elif kind == "card":
            today = s["hidden"]["days"][ev["day"]]
            if not (today["makes_it"] and self._rng(s).random() < pu.CARD_OPEN[bool(card["numbers"]["real"]["opened_a_card"])]):
                return False                           # the card sat unopened; nothing for the coach to see
            today["told"] = True
            self._item(s, t, type="record", text="They opened the workout card and finished the session on it")
        elif kind == "end":
            s["ended"], s["ended_by"] = True, "day 14"
        s["now"] = ck.fmt(t)
        return True

    def _run(self, s: dict, card: dict, *, until: datetime | None = None) -> None:
        """Let queued events happen in order. With `until`, everything due by then; without, up to
        and including the next one that shows on the page."""
        try:
            while s["queue"] and not s["ended"]:
                ev = s["queue"][0]
                if until is not None and ck.parse(ev["t"]) > until:
                    break
                shown = self._apply(s, card, ev)       # raises _Pause before anything is consumed
                s["queue"].pop(0)
                if until is None and shown:
                    break
        except _Pause:
            pass

    def _coach_text(self, s: dict, card: dict, messages: list[str], why: str, *, card_label: str | None = None) -> None:
        now = ck.parse(s["now"]) + timedelta(minutes=1)            # a minute to type it
        s["now"] = ck.fmt(now)
        last_them = max((ck.parse(it["t"]) for it in s["items"] if it["type"] == "them"), default=None)
        kind = pu.classify(last_them, now, messages)
        self._item(s, now, type="you", messages=messages, why=why, kind=kind, card=card_label)
        turn, horizon = s["turn"], now
        pending = next((e for e in s["queue"] if e["kind"] == "reply"), None)
        if pending or (turn and turn["open"] and now - ck.parse(turn["t"]) <= SAME_TURN):
            if turn:
                turn["t"] = ck.fmt(now)                              # one turn, one roll: more texts do not buy another
        else:
            delay = pu.draw_reply(card, kind, s["mode"], self._rng(s))
            turn = {"kind": kind, "t": ck.fmt(now), "open": True, "replied": delay is not None}
            s["turn"] = turn
            s["turns"].append(turn)
            if delay is not None:
                at = ck.next_awake(card["numbers"]["awake"], now + timedelta(minutes=delay), self._rng(s))
                pending = {"kind": "reply", "t": ck.fmt(at)}
                ck.push(s["queue"], pending)
        if pending and ck.parse(pending["t"]) - now <= SOON:
            horizon = ck.parse(pending["t"])
        self._run(s, card, until=horizon)

    # ---- Edwin's actions
    def send(self, sid: str, body: dict) -> dict:
        msgs = [m.strip() for m in (body.get("text") or "").split("\n") if m.strip()]
        if not msgs:
            raise ValueError("write a text first")
        with self.lock:
            s = self._open(sid)
            self._coach_text(s, pc.load(s["persona"], self.data), msgs, (body.get("why") or "").strip())
            self._save(s)
            return self._view(s)

    def card(self, sid: str, body: dict) -> dict:
        label = " ".join((body.get("label") or "").split())
        if not label:
            raise ValueError("say what's on the card")
        with self.lock:
            s = self._open(sid)
            card = pc.load(s["persona"], self.data)
            now = ck.parse(s["now"])
            gh, gm = ck.hhmm(card["numbers"]["training"]["usual_time"])
            done_by = max(now + timedelta(minutes=75), datetime.combine(now.date(), time(gh, gm)) + timedelta(minutes=75))
            day = min(ck.DAYS - 1, ck.day_index(ck.parse(s["start"]), now))
            if done_by < ck.end_time(ck.parse(s["start"])):
                ck.push(s["queue"], {"kind": "card", "t": ck.fmt(done_by), "day": day})
            self._coach_text(s, card, [f"[workout card: {label}]"], (body.get("why") or "").strip(), card_label=label)
            self._save(s)
            return self._view(s)

    def wait(self, sid: str, body: dict | None = None) -> dict:
        with self.lock:
            s = self._open(sid)
            self._run(s, pc.load(s["persona"], self.data))
            self._save(s)
            return self._view(s)

    def followup(self, sid: str, body: dict) -> dict:
        with self.lock:
            s = self._open(sid)
            try:
                at = ck.parse(body.get("at") or "")
            except ValueError as e:
                raise ValueError("pick a time for the follow-up") from e
            now = ck.parse(s["now"])
            if at <= now:
                raise ValueError(f"pick a time after {ck.label(now)}")
            if at >= ck.end_time(ck.parse(s["start"])):
                raise ValueError("that's after the 14 days end")
            f = {"id": f"f{len(s['followups']) + 1}", "at": ck.fmt(at), "at_local": ck.label(at), "note": (body.get("note") or "").strip(), "done": False}
            s["followups"].append(f)
            ck.push(s["queue"], {"kind": "followup", "t": f["at"], "id": f["id"]})
            self._item(s, now, type="action", text=f"You set a follow-up for {f['at_local']}" + (f": {f['note']}" if f["note"] else ""))
            self._save(s)
            return self._view(s)

    def note(self, sid: str, body: dict) -> dict:
        text = (body.get("text") or "").strip()
        if not text:
            raise ValueError("write the note first")
        kind = body.get("kind") if body.get("kind") in NOTE_KINDS else NOTE_KINDS[-1]
        with self.lock:
            s = self._open(sid)
            now = ck.parse(s["now"])
            s["notebook"].append({"id": f"n{len(s['notebook']) + 1}", "kind": kind, "text": text, "t": s["now"], "local": ck.label(now)})
            self._item(s, now, type="action", text=f"You wrote in your notebook ({kind}): {text}")
            self._save(s)
            return self._view(s)

    def approve(self, sid: str, body: dict | None = None) -> dict:
        """Edwin says yes to spending past the current step."""
        with self.lock:
            s = self._open(sid)
            if s.get("needs_ok"):
                s["limit"] += BUDGET_STEP
                s["needs_ok"] = False
            self._save(s)
            return self._view(s)

    def end(self, sid: str, body: dict | None = None) -> dict:
        with self.lock:
            s = self._load(sid)
            if not s["ended"]:
                s["ended"], s["ended_by"] = True, "Edwin"
                self._save(s)
            return self._view(s)

    def answers(self, sid: str, body: dict) -> dict:
        with self.lock:
            s = self._load(sid)
            if not s["ended"]:
                raise Conflict("end the session first")
            s["answers"] = {k: (body.get(k) or "").strip() for k, _ in QUESTIONS}
            self._save(s)
            return self._view(s)

    # ---- the transcript
    def transcript_md(self, s: dict) -> str:
        card = pc.load(s["persona"], self.data)
        name = s["persona"].capitalize()
        end = self._reveal(s, card) if s["ended"] else None
        out = [f"# Practice session {s['id']}: {name}", "", f"> {pu.LABEL}", f"> Mode: {pu.MODES[s['mode']]}. {pu.MODE_HELP[s['mode']]}",
               f"> Persona: {name} ({card['kind']}; {card['blurb']}). The user's texts were written by {s['model']}; whether and when they "
               "replied was decided by code from the real person's rates.", ""]
        day = None
        for it in s["items"]:
            if it["day"] != day:
                day = it["day"]
                out += ["", f"## {day}", ""]
            when = ck.clock_label(ck.parse(it["t"]))
            if it["type"] == "them":
                out.append(f"- {when} **{name}:** {it['text']}")
            elif it["type"] == "you":
                out += [f"- {when} **Edwin:** {m}" for m in it["messages"]]
                if it.get("why"):
                    out.append(f"  - why: {it['why']}")
            else:
                out.append(f"- {when} _{it['text']}_")
        out += ["", "## Notebook", ""] + ([f"- ({n['kind']}, {n['local']}) {n['text']}" for n in s["notebook"]] or ["- nothing written"])
        if end:
            out += ["", "## What was hidden", ""]
            if end["reason"]:
                out.append(f"- Why they were drifting (invented, drawn at the start): {end['reason']}")
            out += [f"- Day {d['day']} ({d['date']}): {'heavy day' if d['busy'] else 'ordinary day'}; {d['training']}"
                    + (f"; {'; '.join(d['going_on'])}" if d["going_on"] else "") for d in end["days"]]
            out += ["", "## Replies", ""] + [f"- {r['words']}: {r['replied']} of {r['sent']} answered (real person: {r['real']}; the dice used {r['used']})"
                                             for r in end["rates"]]
            out += ["", "## Edwin's answers", ""] + [f"- {q} {end['answers'].get(k) or '(not answered)'}" for k, q in QUESTIONS]
            out += ["", f"Ended by {s['ended_by']}. Cost about ${s['cost']:.2f}."]
        return "\n".join(out) + "\n"
