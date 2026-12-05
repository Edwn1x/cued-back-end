"""
Simulate a build: the app's own code, offline, with a persona as the user.

    SIMB_PERSONA=jordan SIMB_DAYS=2 ANTHROPIC_API_KEY=... \\
        pytest tests/simulation/test_run_build_sim.py --run-tier2 -q -s

The practice page (sim/) puts Edwin in the coach's seat. This puts the BUILD there: the real
sign-up route, the real inbound pipeline, the real agent loop and the real scheduled jobs, run
against the disposable test database, with every send captured instead of sent. A persona card
(sim/persona_cards.py) plays the user exactly as it does on the practice page: code decides
whether and when they reply from the real person's rates, a model writes the words, and a
hidden life the coach cannot see is drawn before the first text.

Time is controlled. The process clock is frozen at simulated time and moves only when the
harness moves it: to the user's next text, or to the next tick, when the scheduled jobs run.

Safety, enforced here and tested in test_harness_safety.py:
  - the database must be the local throwaway cluster, or nothing runs;
  - every sender is replaced, and every other outbound HTTP call is refused;
  - every transcript is labelled "Simulated user. Not evidence of how a real user would respond."

Lives on the planning branch only. Nothing here is imported by the app.
"""
from __future__ import annotations

import json
import os
import logging
import random
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import time_machine

from sim import clock as ck
from sim import persona_cards as pc
from sim import persona_user as pu
from sim import timeline as tl

logger = logging.getLogger("cued.simulation")

TZ = ZoneInfo("America/Los_Angeles")
SECRET = "simulation-secret"
SIDECAR_HOST = "sidecar.simulation.invalid"       # a name that cannot resolve; the guard answers for it
TICK_MINUTES = 45                               # the heartbeat's own interval
BERKELEY_WORDS = re.compile(r"\b(rsf|crossroads|bcourses|berkeley|moffitt|cafe 3|foothill|clark kerr|tang center|tang)\b", re.I)
NOT_A_TEXT = {"reaction"}                        # outbound rows nobody answers
STICKER_TYPES = {"water_reminder"}               # a sticker ping is not a coach turn (same rule as the real counts)
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "")
# Prod's plain on/off switches (true / false only, never a secret), pulled by hand into a file
# outside the repo. Code defaults differ from prod (the agent loop and the heartbeat are off by
# default in code), so a run without this file is not the build users get.
PROD_FLAGS_FILE = Path("~/.cache/cued/prod_flags.json").expanduser()
FLAG_NAME = re.compile(r"^[A-Z0-9_]+_(ENABLED|MODE)$")
NEVER_FROM_PROD = {"PHOTON_PROVISIONING_ENABLED", "IMESSAGE_CHANNEL_ENABLED"}     # the harness sets these itself
DECISION_LINE = re.compile(r"^(ONBOARDING_|INTAKE_|SET_CHECKIN_LEVEL|COMMITMENT|LOOKBACK_|CONFIRM_REFUSED|REMEMBER_TOOL|CURRENT_PLACE_|ROLE_SET|CONFIRM_|SETUP_|WEEK_ONE_|GOAL_|NIGHTLY_|SUNDAY_|STAT_CARD_|PROGRAM_|CARD_SETUP_|REPLY_|AGENT_LOOP_TOOL|TOOL_CALL|SILENT|REACTION_ONLY|BUFFER_|CODE_REPLY)")
OVERRIDE_NAME = re.compile(r"^[A-Z0-9_]+_(ENABLED|MODE|USER_IDS|SINCE)$")
# "logged. back to setup", "ok back to it": the seam between two agents, said out loud.
BACK_TO_SETUP = re.compile(r"\b(back to (the )?(setup|it|where we were|business)|anyway,? (back|where were we)|finish(ing)? (the )?setup|"
                           r"once (we're|were|ur|you're) (set up|done with setup)|after (the )?setup)\b", re.I)
REPLY_SECONDS = 14                               # what a reply turn takes on a phone: the model, then the bubbles


class Blocked(RuntimeError):
    """An outbound call the simulation refuses."""


def assert_throwaway_database() -> str:
    """Refuse to run against anything but a local database."""
    import models
    url = models.engine.url
    host = url.host or ""
    if host not in LOCAL_HOSTS and not host.startswith("/"):
        raise Blocked(f"the simulation only runs against a local throwaway database, not {host!r}")
    return host or "local socket"


def apply_prod_flags(monkeypatch, path: Path | None = None) -> dict:
    """Set the app's on/off switches to prod's. Returns what was applied ({} when there is no file)."""
    import config
    path = Path(path) if path else PROD_FLAGS_FILE
    if not path.exists():
        return {}
    applied = {}
    for name, raw in sorted(json.loads(path.read_text()).items()):
        value = str(raw).strip().lower()
        if not FLAG_NAME.match(name) or name in NEVER_FROM_PROD or value not in ("true", "false") or not hasattr(config, name):
            continue
        if isinstance(getattr(config, name), bool):
            monkeypatch.setattr(config, name, value == "true")
            applied[name] = value == "true"
    # The suite turns the overnight quiet-hours gate off because it cannot control the clock. Here the
    # clock is controlled, so the gate is on, as in prod.
    if hasattr(config, "HEARTBEAT_STANDING_QUIET_ENABLED"):
        monkeypatch.setattr(config, "HEARTBEAT_STANDING_QUIET_ENABLED", True)
    return applied


def apply_overrides(monkeypatch, overrides: dict) -> dict:
    """Named config values set on top of prod's switches, for a build that ships switched off.
    true/false become booleans; anything else is parsed the way config would (ids, a time)."""
    import config
    applied = {}
    for name, raw in overrides.items():
        if not OVERRIDE_NAME.match(name) or name in NEVER_FROM_PROD or not hasattr(config, name):
            raise ValueError(f"not a switch this harness may set: {name}")
        v = str(raw).strip()
        if v.lower() in ("true", "false"):
            value = v.lower() == "true"
        elif name.endswith("_USER_IDS"):
            value = frozenset(int(x) for x in v.replace(" ", "").split(",") if x.isdigit())
        elif name.endswith("_SINCE"):
            value = config.parse_since(v)
        else:
            raise ValueError(f"{name}: only true/false, *_USER_IDS and *_SINCE can be overridden")
        monkeypatch.setattr(config, name, value)
        applied[name] = v
    return applied


# Services the app can authenticate to: never dialled, even to read.
NO_READS = ("twilio.com", "photon.codes", "railway.app", "railway.internal", "googleapis.com", "google.com",
            "instructure.com", "berkeley.edu.invalid", "cued.fit")


def install_guards(monkeypatch, sent: list, reads: list | None = None) -> None:
    """Replace every sender; let the coach read public pages; refuse everything else."""
    reads = reads if reads is not None else []
    import config
    import photon
    import requests
    import sms

    def _capture(kind):
        def _fn(phone, *args, **kwargs):
            sent.append({"kind": kind, "phone": phone})
            return f"sim-{kind}-{len(sent)}"
        return _fn

    monkeypatch.setattr(sms, "_send_imessage", _capture("imessage"))
    monkeypatch.setattr(sms, "_send_imessage_poll", _capture("poll"))
    monkeypatch.setattr(sms, "_send_imessage_attachment", _capture("attachment"))
    monkeypatch.setattr(sms, "_send_single", _capture("sms"))
    monkeypatch.setattr(sms.time, "sleep", lambda *_a, **_k: None)

    class _Delivered:
        """What the iMessage sidecar answers when a send lands. Nothing is sent: the call is recorded."""
        status_code, text = 200, "ok"

        def __init__(self, path):
            n = len(sent)
            self._data = {"ok": True, "provider_message_id": f"sim-{path.strip('/')}-{n}", "card_session": {"id": f"sim-card-{n}"}}

        def json(self):
            return self._data

        def raise_for_status(self):
            return None

    real_request = requests.sessions.Session.request

    def _guard(self, method, url, *args, **kwargs):
        # The app's own (fake) sidecar: cards, tapbacks, typing dots and read receipts "land" and are
        # recorded. READING a public page is allowed (GET / HEAD only), because the coach looks things
        # up (a dining menu, a gym's hours, the weather) and a run where it cannot is not the build.
        # Anything that could change or send something (POST, PUT, PATCH, DELETE) is refused, and so is
        # any read aimed at a service the app holds credentials for.
        from urllib.parse import urlparse
        u = urlparse(str(url))
        host = (u.hostname or "").lower()
        if host == SIDECAR_HOST:
            sent.append({"kind": "sidecar" + u.path, "phone": (kwargs.get("json") or {}).get("phone")})
            return _Delivered(u.path)
        if str(method).upper() in ("GET", "HEAD") and not any(host == h or host.endswith("." + h) for h in NO_READS):
            reads.append(f"{host}{u.path}"[:120])
            return real_request(self, method, url, *args, **kwargs)
        raise requests.exceptions.ConnectionError(f"blocked by the simulation: {method} {str(url)[:80]}")
    monkeypatch.setattr(requests.sessions.Session, "request", _guard)

    monkeypatch.setattr(photon, "add_user", lambda phone, name=None: "sim-photon-user")
    monkeypatch.setattr(config, "LIVE_SIGNUPS_ENABLED", True)
    monkeypatch.setattr(config, "PHOTON_PROVISIONING_ENABLED", True)
    monkeypatch.setattr(config, "SPECTRUM_PROJECT_ID", "sim")
    monkeypatch.setattr(config, "SPECTRUM_PROJECT_SECRET", "sim")
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", f"http://{SIDECAR_HOST}:8080")
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)
    # start_onboarding is a real daemon thread in prod; run it inline so the first text is in order.
    import app as appmod
    from onboarding_agent import send_onboarding_hook
    monkeypatch.setattr(appmod, "start_onboarding",
                        lambda user, reason="start_onboarding": send_onboarding_hook(user.id, reason=reason))


def form_from_card(card: dict, *, name: str, phone10: str, kind: str, school: str | None, job: str | None = None) -> dict:
    """The sign-up form this persona would have filled in. Role and place are the scenario's,
    since a persona card carries no school."""
    f, n = card["facts"], card["numbers"]
    age = {"18 to 22": 20, "23 to 29": 25}.get(f.get("age"), 32)
    if kind == "student":
        occupation = f"student at {school}" if school else "student"
    elif kind == "both":
        occupation = f"student{' at ' + school if school else ''}{', works as ' + job if job else ''}"
    else:
        occupation = job or kind
    body = {"name": name, "full_name": f"{name} Simulated", "phone": phone10, "email": None, "source": "simulation",
            "ts": "2027-01-04T18:00:00.000Z", "timezone": "America/Los_Angeles", "sms_consent": True,
            "age": age, "gender": f.get("gender"), "goal": [g for g in (f.get("goal") or "").split(",") if g],
            "biggest_obstacle": f.get("hard_part"), "experience": f.get("experience"), "equipment": f.get("equipment"),
            "diet": f.get("diet"), "occupation": occupation, "occupation_kind": kind, "school": school, "job": job,
            "workout_days": ",".join(n["training"]["days"]), "workout_time": n["training"]["usual_time"]}
    m = re.match(r"(\d)'(\d{1,2})", str(f.get("height") or ""))
    if m:
        body["height_ft"], body["height_in"] = int(m.group(1)), int(m.group(2))
    if f.get("weight_lb"):
        body["weight_lbs"] = float(f["weight_lb"])
    return {k: v for k, v in body.items() if v not in (None, "", [])} | {"email": None, "sms_consent": True}


class BuildSim:
    def __init__(self, client, monkeypatch, *, persona: str, mode: str = "realistic", seed: int = 1, days: int = 14,
                 kind: str = "student", school: str | None = None, job: str | None = None, budget: float = 5.0,
                 tick_minutes: int = TICK_MINUTES, writer=None, card: dict | None = None, data=None, out_dir=None,
                 prod_flags: bool = True, flags_file=None, probes: list[str] | None = None,
                 flag_overrides: dict | None = None, mid_probes: dict | None = None, tag: str | None = None):
        if mode not in pu.MODES:
            raise ValueError("mode is realistic or responsive")
        self.db_host = assert_throwaway_database()
        self.client, self.mode, self.seed, self.days = client, mode, seed, max(1, min(days, ck.DAYS))
        self.kind, self.school, self.job, self.budget, self.tick_minutes = kind, school, job, budget, tick_minutes
        self.persona = persona
        self.card = card or pc.load(persona, data)
        self.writer = writer or (lambda *a, **k: pu.write(*a, **k))
        self.out_dir = Path(out_dir) if out_dir else tl.sessions_dir(data) / "build"
        self.sent: list = []
        self.flags = apply_prod_flags(monkeypatch, flags_file) if prod_flags else {}
        # A build under test, switched on: named switches set on top of prod's (and said so in the result).
        self.flag_overrides = apply_overrides(monkeypatch, flag_overrides or {})
        self.tag = tag
        # Scripted texts DURING setup: {n: text} sends `text` as the user's nth reply while setup is
        # still open (n counts their replies after the opening text, from 1), instead of a persona-written one.
        self.mid_probes = {int(k): v for k, v in (mid_probes or {}).items()}
        self.replies_n = 0
        self.setup_done_at: dict | None = None
        self.reads: list = []
        # The app's own decision lines (which guard dropped a question, which path answered), with the
        # simulated time, so a strange turn can be explained without rerunning it.
        self.log: list = []
        sim = self

        class _Decisions(logging.Handler):
            def emit(self, record):
                try:
                    msg = record.getMessage()
                except Exception:  # noqa: BLE001
                    return
                if DECISION_LINE.search(msg) and len(sim.log) < 4000:
                    sim.log.append(f"{ck.label(sim.now)} {msg[:300]}")
        self._log_handler = _Decisions(level=logging.INFO)
        logging.getLogger().addHandler(self._log_handler)
        for name in ("cued", "app", "__main__"):
            if logging.getLogger(name).getEffectiveLevel() > logging.INFO:
                logging.getLogger(name).setLevel(logging.INFO)
        install_guards(monkeypatch, self.sent, self.reads)
        # The persona knows where it goes to school in this scenario; the card itself carries no school.
        self.card = {**self.card, "facts": {**self.card["facts"], **({"school": school} if school else {}), **({"job": job} if job else {})}}
        self.batches: list = []
        # Scripted questions: once setup is finished, each of the user's next replies is the next probe
        # (asked as written) instead of a persona-written text. For testing one behaviour on purpose.
        self.probes = list(probes or [])
        self.probe_answers: list = []
        self.rng_n = 0
        self.start = ck.start_time(self.card["numbers"]["first_text_local"])
        self.end = min(ck.end_time(self.start), datetime.combine(self.start.date() + timedelta(days=self.days), datetime.min.time()))
        self.now = self.start
        self.name = persona.capitalize()
        self.phone10 = f"510555{7000 + (seed % 2000):04d}"
        self.phone = "+1" + self.phone10
        self.items: list = []
        self.turns: list = []
        self.errors: list = []
        self.queue: list = []
        self.pending_reply = False
        self.last_row_id = 0
        self.inbound_n = 0
        self.stopped = None
        self.user_id = None
        self.traveller = None
        self.hidden = pu.hidden_life(self.card, self.start, self._rng())
        self.moves: list = []                    # every clock move, for the "only when told" test

    # ---- small things
    def _rng(self) -> random.Random:
        self.rng_n += 1
        return random.Random(f"{self.seed}:{self.rng_n}")

    def _utc(self, local_naive: datetime) -> datetime:
        return local_naive.replace(tzinfo=TZ).astimezone(timezone.utc)

    def _goto(self, local_naive: datetime) -> None:
        if local_naive < self.now:
            local_naive = self.now                # time never runs backwards
        self.now = local_naive
        self.traveller.move_to(self._utc(local_naive), tick=False)
        self.moves.append(ck.fmt(local_naive))

    def _session(self):
        import models
        return models.get_session()

    def cost(self) -> dict:
        from sqlalchemy import text
        from sim import llm
        s = self._session()
        try:
            coach = float(s.execute(text("SELECT coalesce(sum(cost_usd), 0) FROM token_usage")).scalar() or 0)
            calls = int(s.execute(text("SELECT count(*) FROM token_usage")).scalar() or 0)
        finally:
            s.close()
        return {"coach_usd": round(coach, 3), "coach_calls": calls, "user_usd": round(llm.cost_usd(), 3)}

    def _over_budget(self) -> bool:
        c = self.cost()
        if c["coach_usd"] + c["user_usd"] > self.budget:
            self.stopped = f"budget: ${c['coach_usd'] + c['user_usd']:.2f} spent, limit ${self.budget:.2f}"
            return True
        return False

    # ---- reading what the build did
    def _collect(self) -> list[dict]:
        """New rows since the last look, as transcript items. Returns the coach's new texts."""
        from models import Message
        s = self._session()
        try:
            rows = (s.query(Message).filter(Message.user_id == self.user_id, Message.id > self.last_row_id)
                    .order_by(Message.id).all())
            out = []
            for m in rows:
                self.last_row_id = max(self.last_row_id, m.id)
                if m.direction != "out":
                    continue
                item = {"type": "coach", "t": ck.fmt(self.now), "local": ck.label(self.now),
                        "day": ck.day_label(self.start, self.now), "kind": m.message_type or "freeform",
                        "text": m.body or "", "status": m.delivery_status}
                self.items.append(item)
                out.append(item)
            if out:
                self.batches.append(sum(1 for i in out if i["kind"] not in NOT_A_TEXT))
            return out
        finally:
            s.close()

    def _coach_spoke(self, rows: list[dict]) -> None:
        """One roll of the dice per coach turn, exactly as on the practice page."""
        texts = [r["text"] for r in rows if r["kind"] not in NOT_A_TEXT and r["kind"] not in STICKER_TYPES
                 and r.get("status") != "failed"]
        if not texts or self.pending_reply:
            return
        last_them = max((ck.parse(i["t"]) for i in self.items if i["type"] == "them"), default=None)
        kind = pu.classify(last_them, self.now, texts)
        delay = pu.draw_reply(self.card, kind, self.mode, self._rng())
        self.turns.append({"kind": kind, "t": ck.fmt(self.now), "replied": delay is not None})
        if delay is not None:
            at = ck.next_awake(self.card["numbers"]["awake"], self.now + timedelta(minutes=delay), self._rng())
            ck.push(self.queue, {"kind": "reply", "t": ck.fmt(at)})
            self.pending_reply = True

    # ---- the user's side
    def _post_inbound(self, text: str) -> None:
        self.inbound_n += 1
        if os.getenv("SIMB_SERVICE", "").upper() == "SMS":
            # a plain-SMS user: the carrier webhook, not the iMessage sidecar
            r = self.client.post("/webhook", data={"From": self.phone, "Body": text, "NumMedia": "0",
                                                   "MessageSid": f"SMsim{self.seed:04d}{self.inbound_n:024d}"})
            if r.status_code != 200:
                self.errors.append(f"{ck.label(self.now)}: inbound refused ({r.status_code})")
            return
        payload = {"phone": self.phone, "text": text, "provider_message_id": f"sim-in-{self.seed}-{self.inbound_n}",
                   "chat_guid": f"any;-;{self.phone}", "service": os.getenv("SIMB_SERVICE", "iMessage"), "line_phone": "+15550000000",
                   "timestamp": self._utc(self.now).isoformat(), "attachments": []}
        r = self.client.post("/internal/inbound", data=json.dumps(payload), headers={"X-Internal-Secret": SECRET},
                             content_type="application/json")
        if r.status_code != 200:
            self.errors.append(f"{ck.label(self.now)}: inbound refused ({r.status_code})")

    def _user_texts(self, messages: list[str], *, first: bool = False) -> None:
        from tests._sync import PENDING_TIMERS
        # The buffer treats a text within 2 REAL seconds of the last reply as the tail of the previous
        # thought (and may answer it with only a reaction). Simulated minutes pass between turns here
        # while real time barely moves, so forget the last flush before each new turn.
        import message_buffer
        message_buffer._last_flush.pop(self.phone, None)
        for m in messages:
            self.items.append({"type": "them", "t": ck.fmt(self.now), "local": ck.label(self.now),
                               "day": ck.day_label(self.start, self.now), "text": m, "first": first})
            self._post_inbound(m)
            self._goto(self.now + timedelta(seconds=2))
        timer = PENDING_TIMERS.pop(self.phone, None)
        if timer is not None:
            self._goto(self.now + timedelta(seconds=10))     # the buffer's wait
            try:
                timer.fire()
            except Exception as e:  # noqa: BLE001 - a crashed turn is a finding, not a harness failure
                self.errors.append(f"{ck.label(self.now)}: the reply turn raised {type(e).__name__}: {str(e)[:160]}")
        self._goto(self.now + timedelta(seconds=REPLY_SECONDS))
        self._coach_spoke(self._collect())

    def _persona_items(self) -> list[dict]:
        """The thread as the persona's model reads it."""
        out = []
        for i in self.items:
            if i["type"] == "them":
                out.append({"type": "them", "t": i["t"], "text": i["text"]})
            elif i["kind"] not in NOT_A_TEXT:
                out.append({"type": "you", "t": i["t"], "messages": [i["text"]], "card": i["kind"] == "workout_card"})
        return out

    def _setup_done(self) -> bool:
        from models import User
        s = self._session()
        try:
            done = (s.get(User, self.user_id).onboarding_step or 0) >= 3
        finally:
            s.close()
        if done and self.setup_done_at is None:
            coach = [i for i in self.items if i["type"] == "coach" and i["kind"] not in NOT_A_TEXT]
            self.setup_done_at = {"their_texts": sum(1 for i in self.items if i["type"] == "them"), "coach_texts": len(coach),
                                  "minutes": round((self.now - self.start).total_seconds() / 60),
                                  "questions_asked": sum(i["text"].count("?") for i in coach)}
        return done

    def _next_probe(self) -> tuple[str | None, bool]:
        """The scripted text for this reply, and whether it lands during setup."""
        self.replies_n += 1
        done = self._setup_done()
        if not done and self.replies_n in self.mid_probes:
            return self.mid_probes.pop(self.replies_n), True
        if done and self.probes:
            return self.probes.pop(0), False
        return None, False

    def _write(self, topic: str) -> list[str] | None:
        msgs = self.writer(self.card, self.hidden, self.start, self.now, self._persona_items(), topic)
        if not msgs:
            self.errors.append(f"{ck.label(self.now)}: the simulated user's text could not be written")
        return msgs

    # ---- the build's own clock
    def _jobs(self) -> list:
        import config
        jobs = []

        def add(name, importer):
            try:
                jobs.append((name, importer()))
            except Exception as e:  # noqa: BLE001
                self.errors.append(f"job {name} could not be loaded: {e}")
        add("fallback_hooks", lambda: __import__("onboarding_agent").send_fallback_hooks)
        add("reminders", lambda: __import__("reminders").fire_due)
        add("tasks", lambda: __import__("agent_tasks").fire_due)
        add("commitments", lambda: __import__("commitments").fire_due)
        add("lookback", lambda: __import__("lookback").sweep)
        add("held_outbound", lambda: __import__("held_outbound").drain)
        add("setup_sequence", lambda: __import__("setup_sequence").sweep)
        add("connect_offers", lambda: __import__("connect_offers").sweep)
        add("water_offer", lambda: __import__("water_offer").sweep)
        add("onboarding_reengage", lambda: __import__("onboarding_reengage").sweep)
        add("gym_beats", lambda: __import__("gym_beats").sweep)
        add("nightly_recap", lambda: __import__("nightly_recap").sweep)
        add("sunday_review", lambda: __import__("sunday_review").sweep)
        if config.HEARTBEAT_ENABLED:
            add("heartbeat", lambda: __import__("heartbeat").heartbeat_all)
        add("said_sessions", lambda: __import__("workouts.said_sessions", fromlist=["x"]).settle_said_sessions)
        add("abandon_stale", lambda: __import__("workouts.session_ops", fromlist=["x"]).abandon_stale)
        return jobs

    def _tick(self) -> None:
        for name, fn in self.jobs:
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - recorded, and the run goes on
                self.errors.append(f"{ck.label(self.now)}: job {name} raised {type(e).__name__}: {str(e)[:160]}")
        self._coach_spoke(self._collect())

    # ---- run
    def _signup(self) -> None:
        from models import User
        form = form_from_card(self.card, name=self.name, phone10=self.phone10, kind=self.kind, school=self.school, job=self.job)
        r = self.client.post("/waitlist", data=json.dumps(form), content_type="application/json")
        if r.status_code not in (200, 201):
            raise RuntimeError(f"sign-up refused: {r.status_code} {r.get_data(as_text=True)[:200]}")
        s = self._session()
        try:
            self.user_id = s.query(User.id).filter(User.phone == self.phone).scalar()
        finally:
            s.close()
        if not self.user_id:
            raise RuntimeError("the sign-up made no row")
        if os.getenv("SIMB_SERVICE", "").upper() == "SMS":
            s = self._session()
            try:
                u = s.get(User, self.user_id)
                u.preferred_channel, u.photon_user_id = "sms", None
                s.commit()
            finally:
                s.close()

    def run(self) -> dict:
        with time_machine.travel(self._utc(self.start), tick=False) as traveller:
            self.traveller = traveller
            self._signup()
            self.jobs = self._jobs()
            t = self.start + timedelta(minutes=self.tick_minutes)
            while t < self.end:
                ck.push(self.queue, {"kind": "tick", "t": ck.fmt(t)})
                t += timedelta(minutes=self.tick_minutes)
            for at in self.hidden["texts_first"]:
                if ck.parse(at) < self.end:
                    ck.push(self.queue, {"kind": "text_first", "t": at})
            self._goto(self.start + timedelta(seconds=20))
            self._user_texts([x.strip() for x in self.card["opening_text"].split("\n") if x.strip()] or ["hey cued"], first=True)
            while self.queue and not self.stopped:
                ev = self.queue.pop(0)
                if ck.parse(ev["t"]) >= self.end:
                    break
                self._goto(ck.parse(ev["t"]))
                if ev["kind"] == "tick":
                    self._tick()
                elif ev["kind"] == "reply":
                    self.pending_reply = False
                    probe, during = self._next_probe()
                    msgs = [probe] if probe else self._write("reply")
                    if msgs:
                        mark = len(self.items)
                        self._user_texts(msgs)
                        self._setup_done()
                        if probe:
                            self.probe_answers.append({"asked": probe, "during_setup": during,
                                                       "cued": [i["text"] for i in self.items[mark:]
                                                                if i["type"] == "coach" and i["kind"] not in NOT_A_TEXT]})
                elif ev["kind"] == "text_first":
                    d = self.hidden["days"][min(ck.DAYS - 1, ck.day_index(self.start, self.now))]
                    topic = pu.topic_for(self.card, d, self.now, self._rng())
                    msgs = self._write(topic)
                    if msgs:
                        if topic == "trained":
                            d["told"] = True
                        self._user_texts(msgs, first=True)
                if self._over_budget():
                    break
            result = self.result()
        self.save(result)
        return result

    def run_probes(self, probes: list[str]) -> dict:
        """A set-up user asks scripted questions, one a few minutes after the other. The sign-up and
        first text go through the real routes; setup is then marked finished directly (stated in the
        result) so a probe run costs a few turns instead of a whole setup conversation."""
        from models import User
        with time_machine.travel(self._utc(self.start), tick=False) as traveller:
            self.traveller = traveller
            self._signup()
            self._goto(self.start + timedelta(seconds=20))
            self.pending_reply = True                     # no dice in a probe run: the script is the user
            self._user_texts(["hey cued"], first=True)
            s = self._session()
            try:
                u = s.get(User, self.user_id)
                u.onboarding_step, u.calorie_target, u.protein_target = 3, 2400, 140
                u.onboarding_completed_at = u.card_setup_at = datetime.now(timezone.utc).replace(tzinfo=None)
                u.water_offer_status = "no"
                s.commit()
            finally:
                s.close()
            if os.getenv("SIMB_SUNDAY_ASKED"):
                # A goal set nine days ago with some of its week done, and the Sunday ask already on
                # the floor: for checking how the coach takes each answer to it.
                from datetime import date as _date
                from models import Meal, WorkoutSession
                now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
                s2 = self._session()
                try:
                    u = s2.get(User, self.user_id)
                    week_by = (self.now.date() + timedelta(days=(6 - self.now.weekday()) % 7)).isoformat()
                    u.goal_record = {"destination": "bench 225 and actually look like i lift", "by": "2027-05-14",
                                     "by_label": "end of spring semester", "focus": ["training", "food"],
                                     "month": {"text": "3 sessions a week, bench 185 for 5", "by": "2027-02-04"},
                                     "week": {"text": "3 sessions, log dinner 4 days", "by": week_by, "sessions": 3, "food_days": 4},
                                     "status": "active", "history": [], "set_at": (now_utc - timedelta(days=9)).isoformat(),
                                     "reviewed_at": (now_utc - timedelta(days=9)).isoformat()}
                    f = dict(u.features_introduced or {})
                    f["sunday_review"] = {"week": week_by, "asked_at": (now_utc - timedelta(minutes=20)).replace(microsecond=0).isoformat(),
                                          "status": "asked", "later_at": None, "card_at": None}
                    u.features_introduced = f
                    for d in (1, 3):
                        s2.add(WorkoutSession(user_id=u.id, date=now_utc - timedelta(days=d), template_key="push", status="done",
                                              started_at=now_utc - timedelta(days=d), finished_at=now_utc - timedelta(days=d)))
                    for d in (1, 2):
                        s2.add(Meal(user_id=u.id, eaten_at=now_utc - timedelta(days=d), logged_at=now_utc - timedelta(days=d),
                                    description="chicken and rice", calories=700, protein_g=45))
                    s2.commit()
                finally:
                    s2.close()
            gap = int(os.getenv("SIMB_PROBE_GAP_MIN", "6"))      # minutes between scripted questions
            for probe in probes:
                self._goto(self.now + timedelta(minutes=gap))
                mark = len(self.items)
                self._user_texts([probe])
                self.probe_answers.append({"asked": probe, "cued": [i["text"] for i in self.items[mark:]
                                                                   if i["type"] == "coach" and i["kind"] not in NOT_A_TEXT]})
                if self._over_budget():
                    break
            result = self.result()
            result["setup_marked_finished_by_the_harness"] = True
        self.save(result)
        return result

    def run_moved(self, old_texts: list[str], new_texts: list[str], *, days_later: int = 2) -> dict:
        """Someone who stalled inside the OLD interview and is then moved onto the new coach
        (INTAKE_IN_LOOP_USER_IDS), as u97/u102/u103/u101 were on 2026-12-05. The old texts go through
        today's code with the one loop off for them; then they are put on the list and text again."""
        import config
        with time_machine.travel(self._utc(self.start), tick=False) as traveller:
            self.traveller = traveller
            config.INTAKE_IN_LOOP_SINCE = None                 # signed up before the cut-over
            config.INTAKE_IN_LOOP_USER_IDS = frozenset()
            self._signup()
            self._goto(self.start + timedelta(seconds=20))
            self.pending_reply = True
            self._user_texts(["hey cued"], first=True)
            for t in old_texts:
                self._goto(self.now + timedelta(minutes=1))
                self._user_texts([t])
            config.INTAKE_IN_LOOP_USER_IDS = frozenset({self.user_id})
            self.items.append({"type": "coach", "t": self.now.isoformat(), "local": ck.label(self.now), "day": ck.day_label(self.start, self.now),
                               "kind": "note", "text": "[moved onto the new coach here]", "status": "note"})
            self._goto(self.now + timedelta(days=days_later))
            for t in new_texts:
                mark = len(self.items)
                self._goto(self.now + timedelta(minutes=2))
                self._user_texts([t])
                self.probe_answers.append({"asked": t, "cued": [i["text"] for i in self.items[mark:]
                                                               if i["type"] == "coach" and i["kind"] not in NOT_A_TEXT]})
                if self._over_budget():
                    break
            result = self.result()
        self.save(result)
        return result

    # ---- what comes out
    def checks(self) -> dict:
        coach = [i for i in self.items if i["type"] == "coach" and i["kind"] not in NOT_A_TEXT]
        per_day: dict = {}
        for i in coach:
            per_day[i["day"]] = per_day.get(i["day"], 0) + 1
        burst = max(self.batches, default=0)        # the most bubbles Cued sent in one go
        first_ten = [i["text"] for i in coach[:10]]
        # Only someone who said they are at Berkeley should hear Berkeley's campus. A student who named
        # no school, a student elsewhere and a working adult should not.
        not_berkeley = not (self.school and BERKELEY_WORDS.search(self.school))
        wrong = [i["text"][:120] for i in coach if not_berkeley and BERKELEY_WORDS.search(i["text"])]
        from models import User
        s = self._session()
        try:
            u = s.get(User, self.user_id)
            setup_done = (u.onboarding_step or 0) >= 3
            targets = (u.calorie_target, u.protein_target)
            goal = getattr(u, "goal_record", None)
            place_now = getattr(u, "current_place", None)
            try:
                from models import Commitment
                ledger = [{"id": c.id, "who": c.who, "what": c.what, "status": c.status, "due": str(c.due_at), "outcome": c.outcome,
                           "follow_ups": c.follow_ups} for c in s.query(Commitment).filter(Commitment.user_id == self.user_id).order_by(Commitment.id)]
            except Exception:  # noqa: BLE001
                ledger = None
            role_now = {"kind": u.occupation_kind, "school": u.school, "job": u.job, "place_id": u.place_id}
            level_now = getattr(u, "checkin_level", None)
            channel_now = getattr(u, "preferred_channel", None)
            from models import Meal, Reminder
            meals = [m.description[:80] for m in s.query(Meal).filter(Meal.user_id == self.user_id).order_by(Meal.id)]
            reminders = [r.text[:80] for r in s.query(Reminder).filter(Reminder.user_id == self.user_id).order_by(Reminder.id)]
        finally:
            s.close()
        by_kind = {}
        for k in ("question", "statement", "proactive"):
            ts = [t for t in self.turns if t["kind"] == k]
            by_kind[k] = {"coach_turns": len(ts), "replied": sum(1 for t in ts if t["replied"]),
                          "real": self.card["numbers"]["reply"][k]["real"], "dice": self.card["numbers"]["reply"][k]["p"]}
        return {"coach_texts": len(coach), "their_texts": sum(1 for i in self.items if i["type"] == "them"),
                "coach_texts_per_day": per_day, "most_in_a_day": max(per_day.values(), default=0),
                "largest_burst": burst, "most_questions_in_one_early_text": max((t.count("?") for t in first_ten), default=0),
                "berkeley_words_to_a_non_berkeley_user": wrong, "setup_finished": setup_done, "targets": targets,
                "setup_finished_after": self.setup_done_at, "meals_stored": meals, "reminders_stored": reminders,
                "goal_on_file": goal, "current_place": place_now, "role_on_file": role_now, "checkin_level": level_now, "channel": channel_now, "commitments": ledger,
                "back_to_setup_lines": [i["text"][:140] for i in coach if BACK_TO_SETUP.search(i["text"])],
                "replies_by_kind": by_kind, "kinds_sent": sorted({i["kind"] for i in coach}), "errors": len(self.errors)}

    def result(self) -> dict:
        try:
            build = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:  # noqa: BLE001
            build = "unknown"
        return {"label": pu.LABEL, "mode": self.mode, "persona": self.persona, "kind": self.kind, "school": self.school,
                "seed": self.seed, "days": self.days, "build": build, "database": self.db_host,
                "start": ck.fmt(self.start), "ended_at": ck.fmt(self.now), "stopped": self.stopped,
                "prod_flags_applied": len(self.flags), "flags": self.flags, "flag_overrides": self.flag_overrides,
                "items": self.items, "turns": self.turns, "hidden": self.hidden, "errors": self.errors,
                "cost": self.cost(), "checks": self.checks(), "captured_sends": len(self.sent),
                "probe_answers": self.probe_answers, "pages_read": self.reads, "log": self.log}

    def save(self, result: dict) -> Path:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        where = re.sub(r"[^a-z0-9]+", "", (self.school or ("noschool" if self.kind in ("student", "both") else self.kind)).lower())
        stem = f"{result['build']}-{self.persona}-{where}-{self.mode}-s{self.seed}" + (f"-{self.tag}" if self.tag else "")
        tl.save_json(self.out_dir / f"{stem}.json", result)
        (self.out_dir / f"{stem}.md").write_text(transcript_md(result), encoding="utf-8")
        return self.out_dir / f"{stem}.md"


KIND_WORDS = {"onboarding": None, "freeform": None, "image": None, "heartbeat": "check-in", "reminder": "reminder",
              "water_reminder": "water sticker", "onboarding_nudge": "setup follow-up", "onboarding_nudge_more": "setup follow-up",
              "program_brief": "program", "connect_offer": "connect offer", "connect_link": "connect link",
              "water_offer": "water offer", "card_setup": "card setup", "workout_intro": "card intro",
              "workout_card": "workout card", "poll": "poll", "poll_question": "poll question", "gym_dead": "gym text"}


def transcript_md(r: dict) -> str:
    name = r["persona"].capitalize()
    c = r["checks"]
    out = [f"# Build simulation: {name}, build {r['build']}", "", f"> {r['label']}",
           f"> Mode: {pu.MODES[r['mode']]}. {pu.MODE_HELP[r['mode']]}",
           f"> The coach is the app's own code at build {r['build']}. Signed up as: {r['kind']}"
           + (f" at {r['school']}" if r["school"] else "") + f". Seed {r['seed']}, {r['days']} simulated days. "
           + (f"Running with prod's {r['prod_flags_applied']} on/off switches." if r["prod_flags_applied"]
              else "NOT running with prod's switches (no flags file): this is not the build users get.")
           + (" Switched on top of that for this run: " + ", ".join(f"{k}={v}" for k, v in r["flag_overrides"].items()) + "."
              if r.get("flag_overrides") else ""), ""]
    day = None
    for i in r["items"]:
        if i["day"] != day:
            day = i["day"]
            out += ["", f"## {day}", ""]
        when = ck.clock_label(ck.parse(i["t"]))
        if i["type"] == "them":
            out.append(f"- {when} **{name}:** {i['text']}")
        else:
            tag = KIND_WORDS.get(i["kind"], i["kind"])
            out.append(f"- {when} **Cued{' (' + tag + ')' if tag else ''}:** {i['text']}")
    out += ["", "## Checks", "",
            f"- Cued sent {c['coach_texts']} texts, they sent {c['their_texts']}. Most in one day: {c['most_in_a_day']}. "
            f"Most bubbles in one go: {c['largest_burst']}.",
            f"- Most questions in one of the first ten texts: {c['most_questions_in_one_early_text']}.",
            f"- Setup finished: {'yes' if c['setup_finished'] else 'no'}. Targets: {c['targets'][0]} cal, {c['targets'][1]} g protein."
            + (f" Finished after {c['setup_finished_after']['their_texts']} of their texts, {c['setup_finished_after']['coach_texts']} of Cued's "
               f"({c['setup_finished_after']['questions_asked']} question marks), {c['setup_finished_after']['minutes']} minutes in."
               if c.get("setup_finished_after") else ""),
            f"- Meals stored: {len(c.get('meals_stored') or [])}" + (": " + "; ".join(c["meals_stored"][:6]) if c.get("meals_stored") else "") + ".",
            f"- Reminders stored: {len(c.get('reminders_stored') or [])}" + (": " + "; ".join(c["reminders_stored"][:6]) if c.get("reminders_stored") else "") + ".",
            f"- Lines that drag the talk back to setup: {len(c.get('back_to_setup_lines') or [])}.",
            *[f"  - {t}" for t in (c.get("back_to_setup_lines") or [])[:6]],
            f"- Berkeley words sent to someone not at Berkeley: {len(c['berkeley_words_to_a_non_berkeley_user'])}.",
            *[f"  - {t}" for t in c["berkeley_words_to_a_non_berkeley_user"][:8]],
            *[f"- {k}: {v['replied']} of {v['coach_turns']} coach turns answered (real person: {v['real']}; dice {v['dice']})"
              for k, v in c["replies_by_kind"].items()],
            f"- Cost: coach ${r['cost']['coach_usd']:.2f} over {r['cost']['coach_calls']} calls, simulated user ${r['cost']['user_usd']:.2f}."]
    if r["stopped"]:
        out.append(f"- Stopped early: {r['stopped']}.")
    if r.get("probe_answers"):
        out += ["", "## Scripted questions", ""]
        for p in r["probe_answers"]:
            out += [f"- **Asked{' (during setup)' if p.get('during_setup') else ''}:** {p['asked']}"] + [f"  - Cued: {t}" for t in p["cued"]] + ([] if p["cued"] else ["  - Cued: (no text)"])
    if r["errors"]:
        out += ["", "## Errors", ""] + [f"- {e}" for e in r["errors"][:40]]
    out += ["", "## What the coach could not see", ""]
    if r["hidden"].get("reason"):
        out.append(f"- Why they were drifting (invented, drawn at the start): {r['hidden']['reason']}")
    for d in r["hidden"]["days"][:r["days"]]:
        out.append(f"- Day {d['day'] + 1} ({d['weekday']}): {'heavy' if d['busy'] else 'ordinary'} day; "
                   + ("planned session, " + ("went" if d["makes_it"] else "skipped") if d["planned"] else "no session planned")
                   + (f"; {'; '.join(d['going_on'])}" if d["going_on"] else ""))
    return "\n".join(out) + "\n"
