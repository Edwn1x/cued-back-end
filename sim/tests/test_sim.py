"""Tests for the offline simulation. Pure files, no database, no network.

    python -m pytest sim/tests -q

Each test maps to a line of the spec's "done when".
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path

import pytest

from sim import capture, decision_points as dp, llm, synthesize, timeline as tl
from sim.fixtures.build_synthetic import build as build_synthetic

SIM = Path(tl.SIM_DIR)


@pytest.fixture(autouse=True)
def no_network(monkeypatch, tmp_path):
    """Tests never reach the API, even on a machine that has a key in the environment or
    in the local key file. A model call from a test fails loudly instead of going out."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(llm, "KEY_FILE", tmp_path / "no-key-here")

    def refuse(*a, **kw):
        raise AssertionError("a test tried to construct a real Anthropic client")

    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", refuse)


@pytest.fixture()
def data(tmp_path):
    (tmp_path / "threads").mkdir()
    shutil.copy(tl.FIXTURE, tmp_path / "threads" / "synthetic.json")
    tl.save_json(tmp_path / "threads" / "index.json", {"order": ["synthetic"]})
    return tmp_path


def confirm_all(store: capture.Store, tid="synthetic"):
    cur = store.current(tid)
    assert cur["phase"] == "commitments"
    items = [{"id": c["id"], "keep": bool(c["due_local"]), "due_local": c["due_local"] or ""}
             for c in cur["commitments"]]
    return store.review_commitments(tid, {"items": items})


def test_tests_cannot_see_a_key():
    assert llm.available() is False
    assert dp.detect_commitments(tl.load_json(tl.FIXTURE))["source"] == "rule"


# ---- fixture and export shape

def test_committed_fixture_matches_its_builder():
    assert json.loads(tl.FIXTURE.read_text()) == json.loads(json.dumps(build_synthetic()))


def test_fixture_tags_senders_and_keeps_silent_looks():
    t = tl.load_json(tl.FIXTURE)
    outs = [e for e in t["events"] if e["kind"] == "outbound"]
    assert all(e.get("sender") and e.get("sender_label") for e in outs)
    assert {"reply", "heartbeat", "water", "reminder", "human", "onboarding"} <= {e["sender"] for e in outs}
    assert any(e["kind"] == "tick_silent" and e.get("reason") for e in t["events"])
    assert all("followed" in e for e in outs)


# ---- decision points

def test_rule_detection_finds_the_commitment_with_a_due_time():
    t = tl.load_json(tl.FIXTURE)
    found = dp.detect_commitments_rule(t)
    hit = [c for c in found if "tomorrow at 6" in c["quote"]]
    assert hit and hit[0]["due_local"] == "2026-03-04T18:00"


def test_points_cover_commitment_silence_and_sunday(data):
    store = capture.Store(data)
    confirm_all(store)
    pts = store.points("synthetic")
    kinds = {t for p in pts for t in p["types"]}
    assert {"signup", "inbound", "commitment_due", "commitment_followup", "sunday"} <= kinds
    assert {"silence_24h_lapse", "silence_3d", "silence_7d"} <= kinds
    due = [p for p in pts if "commitment_due" in p["types"]][0]
    assert due["local"].endswith("5:45 pm")                      # 15 minutes before 6
    follow = [p for p in pts if "commitment_followup" in p["types"]][0]
    assert "Thu" in follow["local"]                              # the next morning
    assert len(pts) <= dp.HARD_MAX
    assert [p["t"] for p in pts] == sorted(p["t"] for p in pts)


def test_many_commitments_do_not_crowd_out_silence_or_sundays():
    t = tl.load_json(tl.FIXTURE)
    said = next(e for e in t["events"] if e["kind"] == "inbound" and "tomorrow at 6" in e["text"])
    many = [{"id": f"c{i:02d}", "msg_id": said["msg_id"], "said_at": said["t"], "quote": f"plan {i}",
             "due_local": f"2026-03-{4 + i // 3:02d}T{9 + (i % 3) * 4:02d}:00", "state": "confirmed"}
            for i in range(24)]
    pts = dp.generate(t, many)["points"]
    kinds = [x for p in pts for x in p["types"]]
    assert kinds.count("commitment_followup") >= 8
    assert sum(k.startswith("silence") or k == "sunday" for k in kinds) >= 4
    assert "inbound" in kinds


def test_two_texts_about_one_due_time_are_one_commitment():
    t = tl.load_json(tl.FIXTURE)
    a = next(e for e in t["events"] if e["kind"] == "inbound" and "tomorrow at 6" in e["text"])
    twice = [{"id": "c01", "msg_id": a["msg_id"], "said_at": a["t"], "quote": "first", "due_local": "2026-03-04T18:00", "state": "confirmed"},
             {"id": "c02", "msg_id": a["msg_id"], "said_at": a["t"], "quote": "second", "due_local": "2026-03-04T18:00", "state": "confirmed"}]
    due = [p for p in dp.generate(t, twice)["points"] if "commitment_due" in p["types"]]
    assert len(due) == 1 and "second" in due[0]["why"] and "first" not in due[0]["why"]


def test_unconfirmed_commitments_make_no_points():
    t = tl.load_json(tl.FIXTURE)
    cands = dp.detect_commitments_rule(t)                        # all still 'candidate'
    kinds = {x for p in dp.generate(t, cands)["points"] for x in p["types"]}
    assert not {"commitment_due", "commitment_followup"} & kinds


def test_model_pass_drops_ids_that_are_not_user_messages():
    t = tl.load_json(tl.FIXTURE)
    real = next(e for e in t["events"] if e["kind"] == "inbound" and "tomorrow at 6" in e["text"])

    class Block:
        type = "text"
        text = json.dumps({"commitments": [
            {"msg_id": real["msg_id"], "quote": "i'll go tomorrow at 6", "what": "gym session",
             "due_local": "2026-03-04T18:00", "due_basis": "tomorrow at 6", "confidence": 0.9},
            {"msg_id": 424242, "quote": "made up", "what": "x", "due_local": "", "due_basis": "", "confidence": 0.9}]})

    class Resp:
        stop_reason, content = "end_turn", [Block()]

    class Client:
        class beta:  # noqa: N801
            class messages:  # noqa: N801
                @staticmethod
                def create(**kw):
                    assert "Sam" not in kw["messages"][0]["content"]      # the name is redacted
                    return Resp()

    got = dp.detect_commitments_model(t, client=Client())
    assert [c["msg_id"] for c in got] == [real["msg_id"]]
    assert got[0]["quote"] == real["text"]                                 # the real text, not the model's


# ---- the two guarantees of the capture tool

def test_nothing_after_the_point_and_no_cued_action_before_a_decision(data):
    store = capture.Store(data)
    confirm_all(store)
    thread = store.thread("synthetic")
    seen = 0
    while True:
        cur = store.current("synthetic")
        if cur["phase"] == "done":
            break
        point = next(p for p in store.points("synthetic") if p["id"] == cur["point"]["id"])
        cut = tl.parse_t(point["t"])
        assert cur["phase"] == "decide"
        assert "reveal" not in cur and "decision" not in cur
        assert all(tl.parse_t(e["t"]) <= cut for e in cur["events"])
        assert all("followed" not in e for e in cur["events"])              # outcomes are future
        assert all(e["kind"] not in ("tick_silent", "memory_fact") for e in cur["events"])
        blob = json.dumps(cur)
        later = [e for e in thread["events"] if tl.parse_t(e["t"]) > cut and e["kind"] in tl.MESSAGE_KINDS
                 and len(e.get("text") or "") > 25]
        assert not any(e["text"] in blob for e in later)
        rev = store.submit_decision("synthetic", {"point_id": point["id"], "action": "silent", "why": "test"})
        assert rev["phase"] == "reveal"
        until = tl.parse_t(point["reveal_until"])
        assert all(cut < tl.parse_t(e["t"]) <= until for e in rev["reveal"]["sent"])
        store.submit_tag("synthetic", {"point_id": point["id"], "tag": "different"})
        seen += 1
    assert seen == len(store.points("synthetic"))


def test_reveal_shows_the_ping_and_the_heartbeats_reason(data):
    store = capture.Store(data)
    confirm_all(store)
    target = next(p for p in store.points("synthetic") if "commitment_due" in p["types"])
    while store.current("synthetic")["point"]["id"] != target["id"]:
        pid = store.current("synthetic")["point"]["id"]
        store.submit_decision("synthetic", {"point_id": pid, "action": "silent", "why": "advance"})
        store.submit_tag("synthetic", {"point_id": pid, "tag": "same"})
    cur = store.current("synthetic")
    assert any("tomorrow at 6" in c["quote"] for c in cur["state"]["they_said_they_would"])
    rev = store.submit_decision("synthetic", {"point_id": target["id"], "action": "send", "area": "coaching",
                                              "message": "walking over? 30 min and ur done", "why": "own the hour"})
    r = rev["reveal"]
    assert r["action"] == "sent" and r["sent"][0]["text"] == "gym time sam"
    assert "program gym ping" in r["sent"][0]["sender_label"]
    assert any("unanswered proactive" in look["reason"] for look in r["silent_looks"])


def test_wrong_point_or_empty_why_is_refused(data):
    store = capture.Store(data)
    confirm_all(store)
    pid = store.current("synthetic")["point"]["id"]
    with pytest.raises(capture.Conflict):
        store.submit_decision("synthetic", {"point_id": "p99", "action": "silent", "why": "x"})
    with pytest.raises(ValueError):
        store.submit_decision("synthetic", {"point_id": pid, "action": "send", "message": "", "why": "x"})
    with pytest.raises(ValueError):
        store.submit_decision("synthetic", {"point_id": pid, "action": "silent", "why": " "})
    with pytest.raises(capture.Conflict):
        store.submit_tag("synthetic", {"point_id": pid, "tag": "same"})    # no decision yet


def test_an_action_must_say_coaching_or_assistant_and_silence_carries_none(data):
    store = capture.Store(data)
    confirm_all(store)
    pid = store.current("synthetic")["point"]["id"]
    with pytest.raises(ValueError, match="coaching, assistant or both"):
        store.submit_decision("synthetic", {"point_id": pid, "action": "send", "message": "hi", "why": "x"})
    store.submit_decision("synthetic", {"point_id": pid, "action": "silent", "area": "assistant", "why": "x"})
    assert store.lines("synthetic")[-1]["area"] is None           # nothing was done, so nothing to label


def test_decisions_recorded_before_the_tag_still_load(data):
    store = capture.Store(data)
    confirm_all(store)
    pid = store.current("synthetic")["point"]["id"]
    store.session_path("synthetic").parent.mkdir(parents=True, exist_ok=True)
    store.session_path("synthetic").write_text(json.dumps({          # the shape written before the tag existed
        "type": "decision", "thread": "synthetic", "point_id": pid, "point_types": ["signup"], "t": "2026-03-03T02:00:00Z",
        "local": "Mon Mar 2, 6:00 pm", "action": "send", "message": "hey", "why": "say hi", "notes": [], "closed": [],
        "cued": {"action": "sent", "sent": []}}) + "\n" + json.dumps({"type": "tag", "point_id": pid, "tag": "same"}) + "\n")
    assert capture.Store(data).current("synthetic")["point"]["id"] != pid      # it counts as done
    assert "untagged 1" in synthesize.build(data, use_model=False)


def test_points_freeze_once_a_decision_exists(data):
    store = capture.Store(data)
    confirm_all(store)
    pid = store.current("synthetic")["point"]["id"]
    store.submit_decision("synthetic", {"point_id": pid, "action": "silent", "why": "x"})
    with pytest.raises(capture.Conflict):
        store.review_commitments("synthetic", {"items": []})


# ---- notebook

def test_notebook_persists_across_points_and_a_restart(data):
    store = capture.Store(data)
    confirm_all(store)
    pid = store.current("synthetic")["point"]["id"]
    store.submit_decision("synthetic", {"point_id": pid, "action": "other", "area": "coaching", "message": "set the goal",
                                        "why": "need a number", "missing": "what he weighs now",
                                        "notes": [{"kind": "goal", "text": "182 -> 170 by june"},
                                                  {"kind": "commitment", "text": "first session wed 6pm"}]})
    store.submit_tag("synthetic", {"point_id": pid, "tag": "different"})

    again = capture.Store(data)                                   # a new sitting
    cur = again.current("synthetic")
    assert [n["text"] for n in cur["notebook"]] == ["182 -> 170 by june", "first session wed 6pm"]
    note = cur["notebook"][1]
    again.submit_decision("synthetic", {"point_id": cur["point"]["id"], "action": "silent", "why": "wait",
                                        "closed": [{"id": note["id"], "status": "missed"}]})
    assert capture.Store(data).notebook("synthetic")[1]["status"] == "missed"


# ---- synthesis

def test_synthesis_builds_from_session_files_with_no_manual_steps(data):
    store = capture.Store(data)
    confirm_all(store)
    # three reasons against a two-way action cycle: the same reason lands on both actions
    whys = ["he said a time so i show up at that time", "silence after a miss, ask once then leave it",
            "one small ask, not a recap"]
    i = 0
    while store.current("synthetic")["phase"] == "decide":
        pid = store.current("synthetic")["point"]["id"]
        act = "send" if i % 2 == 0 else "silent"
        store.submit_decision("synthetic", {"point_id": pid, "action": act, "area": ("coaching", "assistant")[i % 4 == 0],
                                            "message": "u heading over?" if act == "send" else "",
                                            "why": whys[i % len(whys)], "missing": "whether he has class till 5",
                                            "notes": [{"kind": "current focus", "text": "get one session done"}]})
        store.submit_tag("synthetic", {"point_id": pid, "tag": ("same", "different", "cued_better")[i % 3]})
        i += 1
    assert synthesize.main(["--data", str(data), "--rules-only"]) == 0
    text = (data / "SYNTHESIS.md").read_text()
    for heading in ("## 1. Divergence", "## 2. Reference transcripts", "## 3. Candidate philosophy",
                    "## 4. What the coach needed", "## 5. Draft schema"):
        assert heading in text
    assert "Edwin silent, Cued sent" in text and "### commitment_due" in text
    assert f"**{i}×** whether he has class till 5" in text
    assert "Against it" in text                                  # same reason, different action is listed
    assert "### What Edwin chose to act on" in text and "Spoke about school or life admin alone: synthetic/p01" in text
    assert "**Edwin sent** [assistant]: u heading over?" in text


# ---- the page over http, bound to loopback

def test_http_roundtrip_is_local_and_json_only(data):
    httpd = capture.serve(data, port=0)
    assert httpd.server_address[0] == "127.0.0.1"
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        def get(path, headers=None):
            return urllib.request.urlopen(urllib.request.Request(base + path, headers=headers or {}), timeout=5)

        assert b"Cued coach simulation" in get("/").read()
        assert json.load(get("/api/index"))["threads"][0]["id"] == "synthetic"
        assert json.load(get("/api/thread/synthetic/current"))["phase"] == "commitments"
        with pytest.raises(urllib.error.HTTPError) as e:
            get("/api/index", {"Origin": "https://example.com"})
        assert e.value.code == 403
        req = urllib.request.Request(base + "/api/thread/synthetic/commitments", data=b"items=1",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 415
        with pytest.raises(urllib.error.HTTPError) as e:
            get("/api/thread/nope/current")
        assert e.value.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---- nothing here can send, or write to prod, and no real data is tracked

FORBIDDEN = {"sms", "app", "photon", "photon_cards", "twilio", "models", "agent_loop", "agent_tools",
             "heartbeat", "reminders", "scheduler", "onboarding_agent", "config", "llm_client", "requests",
             "sqlalchemy", "flask", "outbound_images", "water_gif", "stat_cards"}


def _imports(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module.split(".")[0])
    return out


def test_no_module_imports_the_app_or_a_send_path():
    for path in SIM.rglob("*.py"):
        bad = _imports(path) & FORBIDDEN
        assert not bad, f"{path.name} imports {bad}"


def test_only_the_exporter_opens_a_database_and_only_read_only():
    users = [p.name for p in SIM.rglob("*.py") if "psycopg" in _imports(p)]
    assert users == ["export_thread.py"]
    src = (SIM / "export_thread.py").read_text()
    assert "default_transaction_read_only=on" in src and "conn.read_only = True" in src
    assert "show transaction_read_only" in src and "conn.rollback()" in src
    assert "conn.commit" not in src
    # no SQL that could change a row; every statement is built from these verbs only
    sql_words = {w.lower() for w in ("insert", "update ", "delete ", "truncate", "alter ", "drop ", "create ")}
    statements = [n.value for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Constant)
                  and isinstance(n.value, str) and n.value.lstrip().lower().startswith(("select", "show"))]
    assert statements
    assert not any(w in s.lower() for s in statements for w in sql_words)


def test_real_data_paths_are_git_ignored():
    for rel in ("sim/threads/u1.json", "sim/threads/index.json", "sim/sessions/u1.jsonl", "sim/SYNTHESIS.md"):
        r = subprocess.run(["git", "check-ignore", "-q", rel], cwd=SIM.parent)
        assert r.returncode == 0, f"{rel} is not ignored"
    r = subprocess.run(["git", "check-ignore", "-q", "sim/fixtures/synthetic_thread.json"], cwd=SIM.parent)
    assert r.returncode == 1                                      # the synthetic fixture is tracked


def test_state_is_built_only_from_rows_before_the_moment():
    t = tl.load_json(tl.FIXTURE)
    meal = next(e for e in t["events"] if e["kind"] == "meal")
    before = tl.iso(tl.parse_t(meal["t"]) - timedelta(minutes=1))
    assert tl.state_at(t, before)["today"]["meals"] == []
    after = tl.state_at(t, tl.iso(tl.parse_t(meal["t"]) + timedelta(minutes=1)))
    assert after["today"]["calories"] == 745 and after["setup_finished"] is True
    day0 = tl.state_at(t, t["user"]["signup_at"])
    assert day0["setup_finished"] is False and "weight_lbs" not in day0["profile"]
    assert day0["profile"]["experience"] == "none"               # the form is known from day 0


# ---- the model coach and the old-versus-new page (a fake client; no network)

class _FakeCoachClient:
    """Answers like the API: silent at most points, one text on the commitment point."""

    def __init__(self):
        self.requests = []

    @property
    def beta(self):
        return self

    @property
    def messages(self):
        return self

    def create(self, **kw):
        self.requests.append(kw)
        tail = kw["messages"][0]["content"][-1]["text"]
        send = "15 minutes before" in tail
        out = {"action": "send" if send else "silent", "area": "coaching" if send else "none",
               "messages": ["walking over? 30 min and ur done"] if send else [],
               "also_do": ["pause every automated send until they text"] if "7 days" in tail else [],
               "why": "he named the hour" if send else "nothing new to add", "positions": [4] if send else [6],
               "missing": "", "notes": [{"kind": "commitment", "text": "gym wed 6pm", "due": "wed 6pm"}] if send else [],
               "close": []}

        class Block:
            type, text = "text", json.dumps(out)

        class Usage:
            input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens = 10, 5, 0, 0

        class Resp:
            stop_reason, content, usage = "end_turn", [Block()], Usage()

        return Resp()


def test_model_coach_sees_only_the_past_and_writes_beside_edwins_files(data):
    from sim import coach
    client = _FakeCoachClient()
    r = coach.run_thread("synthetic", data, client=client)
    assert r["failed"] == 0 and r["done"] == r["points"] > 5
    thread = tl.load_thread("synthetic", data)
    points = tl.load_json(coach.points_path("synthetic", data))["points"]
    for point, req in zip(points, client.requests):
        sent_text = "\n".join(b["text"] for b in req["messages"][0]["content"])
        later = [e for e in thread["events"] if tl.parse_t(e["t"]) > tl.parse_t(point["t"])
                 and e["kind"] in tl.MESSAGE_KINDS and len(e.get("text") or "") > 25]
        assert not any(e["text"] in sent_text for e in later)            # nothing after the moment
        assert "heartbeat looked and stayed silent" not in sent_text      # nor Cued's reasoning
        assert "Sam" not in sent_text                                     # the name is redacted
    # its own earlier action is carried forward, and the notebook with it
    sends = [i for i, req in enumerate(client.requests) if "walking over?" in req["messages"][0]["content"][-1]["text"]]
    assert sends and "gym wed 6pm" in client.requests[sends[0]]["messages"][0]["content"][-1]["text"]
    # Edwin's own files are untouched: no session file, his commitment review still unreviewed
    assert not (data / "sessions").exists()
    assert tl.load_json(dp.commitments_path("synthetic", data)) in (None, {**dp.detect_commitments(thread, use_model=False)})
    # resumable: a second run asks for nothing
    n = len(client.requests)
    assert coach.run_thread("synthetic", data, client=client)["made"] == 0 and len(client.requests) == n


def test_old_versus_new_page_builds_and_escapes(data):
    from sim import coach, compare
    coach.run_thread("synthetic", data, client=_FakeCoachClient())
    path = coach.session_path("synthetic", data)
    path.write_text(path.read_text().replace("walking over?", "<script>alert(1)</script> walking over?"))
    assert compare.main(["--data", str(data)]) == 0
    page = (data / "COMPARE.step1.html").read_text()
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page
    assert "Summary by thread" in page and "gym time sam" in page          # the old side
    assert "you have not coached this thread yourself yet" in page
    assert "<details class='thread'>" in page and "<details class='thread' open" not in page
    printable = compare.for_print(page)
    assert "<details class='thread'>" not in printable and "size:letter landscape" in printable


def test_model_coach_outputs_are_git_ignored():
    for rel in ("sim/ai/u1.jsonl", "sim/ai/u1.points.json", "sim/COMPARE.html", "sim/COMPARE.print.html", "sim/COMPARE.pdf"):
        assert subprocess.run(["git", "check-ignore", "-q", rel], cwd=SIM.parent).returncode == 0, rel


# ---- step 1 of the second round: what the coach may see, the sign-up point, review mode

def test_the_coach_does_not_see_sends_the_user_never_answered():
    from sim import coach
    t = tl.load_json(tl.FIXTURE)
    hidden = coach.hidden_outbound(t)
    by_text = {e["text"]: e["id"] in hidden for e in t["events"] if e["kind"] == "outbound"}
    assert by_text["gym time sam"] is True                               # a timer ping nobody answered
    assert by_text["haven't heard from u in a couple days, all good?"] is True
    assert by_text["logged the wrap and the apple, 745 cal 38g"] is False   # a direct reply
    assert by_text["did the workout actually happen yesterday?"] is False   # team-typed, answered in 11 minutes
    assert by_text["want water reminders through the day? yes / no"] is False   # an offer they said yes to
    assert all(e["id"] in hidden for e in t["events"] if e["kind"] == "outbound" and e["sender"] == "water"
               and not any(0 < (tl.parse_t(i["t"]) - tl.parse_t(e["t"])).total_seconds() <= 7200
                           for i in t["events"] if i["kind"] == "inbound"))
    # the request built for step 1 leaves them out, state included; the first run's still shows them
    point = {"t": t["exported_at"], "why": "x", "types": ["silence_7d"]}
    new = "\n".join(b["text"] for b in coach.build_request(t, point, [], [], [], "step1")[1])
    old = "\n".join(b["text"] for b in coach.build_request(t, point, [], [], [], "run1")[1])
    assert "gym time" not in new and "gym time" in old
    # Two stickers stay: he happened to text within two hours of each. The rule is loose there, and says so.
    assert new.count("[water-break gif]") == 2 and "water pings from a code timer" in old


def test_a_reply_to_a_hidden_message_is_flagged_half_blind():
    from sim import coach
    t = json.loads(json.dumps(tl.load_json(tl.FIXTURE)))
    ask = next(e for e in t["events"] if e.get("text", "").startswith("haven't heard from u"))
    late = tl.iso(tl.parse_t(ask["t"]) + timedelta(hours=5))               # they answer five hours later
    t["events"].append({"id": "e9001", "kind": "inbound", "t": late, "text": "yeah all good", "msg_id": 999999})
    t["events"].sort(key=lambda e: e["t"])
    hidden = coach.hidden_outbound(t)
    assert ask["id"] in hidden
    flag = coach.half_blind(t, {"t": late, "types": ["inbound"]}, hidden)
    assert flag and flag["hidden_text"].startswith("haven't heard")
    assert coach.half_blind(t, {"t": late, "types": ["sunday"]}, hidden) is None


def test_sign_up_point_follows_the_channel():
    t = tl.load_json(tl.FIXTURE)                                             # opens on iMessage; they text within 2 minutes
    by_channel = dp.generate(t, [], signup_rule="by_channel")["points"]
    assert by_channel[0]["types"] == ["inbound"] and "first_contact" in by_channel[0]["tags"]
    assert dp.generate(t, [])["points"][0]["types"] == ["signup"]           # the first run's rule is unchanged
    sms = json.loads(json.dumps(t))
    for e in sms["events"]:
        if e.get("channel"):
            e["channel"] = "sms"
    assert dp.generate(sms, [], signup_rule="by_channel")["points"][0]["types"] == ["signup"]
    quiet = json.loads(json.dumps(t))                                        # an iMessage sign-up who never texts
    quiet["events"] = [e for e in quiet["events"] if e["kind"] != "inbound"]
    first = dp.generate(quiet, [], signup_rule="by_channel")["points"][0]
    assert first["types"] == ["first_contact_fallback"] and "10 minutes after sign-up" in first["why"]


def test_voice_for_the_coach_has_no_tool_rules():
    from sim import coach
    text, used = coach.voice_text()
    assert "How you talk" in text and "Situational tone" in text
    assert not __import__("re").findall(r"\b[a-z]+_[a-z_]+\b", text)         # no tool names
    assert "Accountability is the job" not in text and "Engagement-aware" not in text   # decision rules stay out
    assert any("Discipline" in u for u in used)
    assert "VOICE" in coach.system_prompt("step1") and "VOICE" not in coach.system_prompt("run1")


def test_review_mode_grades_the_fixed_sample(data):
    from sim import coach, review
    coach.run_thread("synthetic", data, client=_FakeCoachClient(), run="step1")
    sample = review.pick_sample(data, "step1")
    assert sample and review.pick_sample(data, "step1") == sample           # fixed: picking again changes nothing
    first = sample[0]
    view = review.payload(first["thread"], first["point_id"], data, "step1")
    cut = tl.parse_t(next(p for p in coach.points_for(tl.load_thread("synthetic", data), data, "step1")[0]
                          if p["id"] == first["point_id"])["t"])
    assert all(tl.parse_t(e["t"]) <= cut for e in view["events"])
    assert view["decision"]["point_id"] == first["point_id"] and "cued" in view
    with pytest.raises(ValueError):
        review.grade({"thread": first["thread"], "point_id": first["point_id"], "verdict": "disagree"}, data, "step1")
    with pytest.raises(ValueError):
        review.grade({"thread": first["thread"], "point_id": first["point_id"], "verdict": "great"}, data, "step1")
    st = review.grade({"thread": first["thread"], "point_id": first["point_id"], "verdict": "agree"}, data, "step1")
    assert st["graded"] == 1 and st["agree_rate"] == 100
    st = review.grade({"thread": first["thread"], "point_id": first["point_id"], "verdict": "cued_better",
                       "why": "the ping was enough"}, data, "step1")     # a later grade replaces the earlier one
    assert st["graded"] == 1 and st["counts"]["cued_better"] == 1 and st["agree_rate"] == 0
    assert not (data / "sessions" / "synthetic.jsonl").exists()            # his own replay file is not touched


def test_review_routes_over_http(data):
    from sim import coach, review
    coach.run_thread("synthetic", data, client=_FakeCoachClient(), run="step1")
    sample = review.pick_sample(data, "step1")
    httpd = capture.serve(data, port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/api/review/step1"
    try:
        st = json.load(urllib.request.urlopen(base + "/status", timeout=5))
        assert st["total"] == len(sample) and st["graded"] == 0 and "step1" in st["runs"]
        p = sample[0]
        view = json.load(urllib.request.urlopen(f"{base}/point/{p['thread']}/{p['point_id']}", timeout=5))
        assert view["decision"]["action"] in ("send", "silent", "other")
        req = urllib.request.Request(base + "/grade", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"thread": p["thread"], "point_id": p["point_id"], "verdict": "agree"}).encode())
        assert json.load(urllib.request.urlopen(req, timeout=5))["graded"] == 1
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{base}/point/synthetic/p999", timeout=5)
        assert e.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen("http://127.0.0.1:%d/api/review/nope/status" % port, timeout=5)
        assert e.value.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_sample_points_answering_another_message_are_labelled_and_reported_apart(data):
    from sim import coach, review
    coach.run_thread("synthetic", data, client=_FakeCoachClient(), run="step1")
    sample = review.pick_sample(data, "step1")
    ids = [(p["thread"], p["point_id"]) for p in sample]
    # make the coach say so at the first sample point
    path = coach.session_path("synthetic", data, "step1")
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    for ln in lines:
        if ln["point_id"] == sample[0]["point_id"]:
            ln["missing"] = "Unsure of his gym days. His 'yeah' answers a question that I never sent."
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    labelled = review.label_sample(data, "step1")
    assert [(p["thread"], p["point_id"]) for p in labelled] == [ids[0]]
    assert labelled[0]["coach_said"] == "His 'yeah' answers a question that I never sent."
    assert [(p["thread"], p["point_id"]) for p in tl.load_json(review.sample_path(data))["points"]] == ids   # ids fixed
    review.grade({"thread": ids[0][0], "point_id": ids[0][1], "verdict": "disagree", "why": "half blind"}, data, "step1")
    st = review.grade({"thread": ids[1][0], "point_id": ids[1][1], "verdict": "agree"}, data, "step1")
    assert st["answering_other"] == {"points": 1, "graded": 1, "agree": 0, "agree_rate": 0}
    assert st["clean"]["graded"] == 1 and st["clean"]["agree_rate"] == 100 and st["agree_rate"] == 50
    assert review.coach_said_answering_other({"missing": "Whether the 5pm card actually went out."}) is None


def test_markdown_export_is_text_only_and_git_ignored(data):
    from sim import coach, compare
    coach.run_thread("synthetic", data, client=_FakeCoachClient(), run="step1")
    assert compare.main(["--data", str(data), "--run", "step1", "--markdown", "synthetic", "--name", "engaged"]) == 0
    md = (data / "COMPARE.step1.engaged.md").read_text()
    assert "## synthetic" in md and "**New, the coach sends:**" in md and "**Old, Cued sent" in md
    assert "> " in md and "couldn't make it monday" in md           # what they texted, quoted
    assert "<" not in md.replace("<run>", "") and "![" not in md and "data:image" not in md   # no markup, no images
    assert subprocess.run(["git", "check-ignore", "-q", "sim/COMPARE.step1.engaged.md"], cwd=SIM.parent).returncode == 0


def test_budget_stops_a_run_that_is_heading_past_the_limit(data, monkeypatch):
    from sim import coach
    est = {f"t/p{i:03d}": 0.05 for i in range(200)}                      # estimated $10 in all
    b = coach.Budget(30.0, est, set())
    for i in range(49):
        b.record(f"t/p{i:03d}", 0.05)                                    # on estimate: no check before 50 calls
    assert not b.stop.is_set()
    b.record("t/p049", 0.05)                                             # the check at 50: heading for $10, fine
    assert not b.stop.is_set() and abs(b.projected() - 10.0) < 0.01
    hot = coach.Budget(30.0, est, set())
    for i in range(50):
        hot.record(f"t/p{i:03d}", 0.20)                                  # four times the estimate: heading for $40
    assert hot.stop.is_set() and "heading for about $40" in hot.message and "$30 limit" in hot.message
    assert coach.Budget(None, est, set()).projected() == 10.0           # no limit: it only projects
    # a stopped budget halts the thread before its next call, and a later run resumes
    client = _FakeCoachClient()
    stopped = coach.Budget(30.0, {}, set())
    stopped.stop.set()
    assert coach.run_thread("synthetic", data, client=client, run="step1", budget=stopped)["made"] == 0 and not client.requests
    r = coach.run_thread("synthetic", data, client=client, run="step1", budget=coach.Budget(30.0, {}, set()))
    assert r["done"] == r["points"]
    assert all("cost_usd" in ln for ln in coach._lines("synthetic", data, "step1"))   # each call's cost is kept


def test_deidentified_export_replaces_names_and_contact_details():
    from sim import deidentify as dz
    md = ("# Old versus new\n\nBuilt 2026-11-29 21:02 UTC.\n\n> hey Sam its me, call 209-555-0142 or sam.r@example.com\n"
          "> samm says maya and Maya's roommate go to Lincoln High in Hemet. bench 3x8 @135. code SAM4821\n"
          "- [reply] ok SAM, see https://example.edu/feeds/user_abc123 and @sam_lifts\n")

    class Client:                                   # lists two names on the first pass, nothing on the second
        calls = 0

        class beta:  # noqa: N801
            class messages:  # noqa: N801
                @staticmethod
                def create(**kw):
                    Client.calls += 1
                    items = ([{"text": "maya", "kind": "person"}, {"text": "Maya", "kind": "person"},
                              {"text": "Lincoln High", "kind": "school"}, {"text": "Hemet", "kind": "town"},
                              {"text": "cued", "kind": "person"}, {"text": "not in the text", "kind": "person"}]
                             if Client.calls == 1 else [])

                    class Block:
                        type, text = "text", json.dumps({"items": items})

                    class Resp:
                        stop_reason, content, usage = "end_turn", [Block()], None

                    return Resp()

    out, report = dz.deidentify(md, "u99", ["Sam"], client=Client())
    for gone in ("Sam", "sam.r@", "209-555", "maya", "Maya", "Lincoln", "Hemet", "example.edu", "@sam_lifts", "SAM4821"):
        assert gone not in out, gone
    assert "[u99]" in out and "[phone]" in out and "[email]" in out and "[link]" in out and "[handle]" in out and "[code]" in out
    assert out.count("[person 1]") == 2 and "[school 1]" in out and "[town 1]" in out     # one person, one placeholder
    assert "2026-11-29 21:02" in out and "@135" in out                                    # a date and a weight are left alone
    assert report["left_after_last_pass"] == 0 and report["user_name_left"] == []
    assert subprocess.run(["git", "check-ignore", "-q", "sim/COMPARE.step1.deid.u99.md"], cwd=SIM.parent).returncode == 0


def test_seeing_cueds_move_first_is_allowed_and_marked(data):
    store = capture.Store(data)
    confirm_all(store)
    target = next(p for p in store.points("synthetic") if "commitment_due" in p["types"])
    while store.current("synthetic")["point"]["id"] != target["id"]:
        pid = store.current("synthetic")["point"]["id"]
        store.submit_decision("synthetic", {"point_id": pid, "action": "silent", "why": "advance"})
        store.submit_tag("synthetic", {"point_id": pid, "tag": "same"})
    assert "reveal" not in store.current("synthetic")                       # still hidden until he asks
    with pytest.raises(capture.Conflict):                                   # cannot take Cued's move unseen
        store.submit_decision("synthetic", {"point_id": target["id"], "action": "same_as_cued"})
    seen = store.peek("synthetic", {"point_id": target["id"]})
    assert seen["phase"] == "decide" and seen["peeked"] and seen["reveal"]["sent"][0]["text"] == "gym time sam"
    assert capture.Store(data).current("synthetic")["peeked"]               # it stays on record across a restart
    nxt = store.submit_decision("synthetic", {"point_id": target["id"], "action": "same_as_cued"})
    line = next(ln for ln in store.lines("synthetic") if ln.get("type") == "decision" and ln["point_id"] == target["id"])
    assert (line["action"], line["message"], line["saw_cued_first"], line["same_as_cued"]) == ("send", "gym time sam", True, True)
    assert nxt["point"]["id"] != target["id"]                               # tagged "same" and moved on
    # seeing it first and then doing something else is marked too
    pid = nxt["point"]["id"]
    store.peek("synthetic", {"point_id": pid})
    store.submit_decision("synthetic", {"point_id": pid, "action": "send", "area": "coaching", "message": "hey", "why": "mine"})
    mine = [ln for ln in store.lines("synthetic") if ln.get("type") == "decision"][-1]
    assert mine["saw_cued_first"] is True and mine["same_as_cued"] is False
    store.submit_tag("synthetic", {"point_id": pid, "tag": "different"})
    text = synthesize.build(data, use_model=False)
    assert "were made after looking at what Cued did" in text and "[took Cued's as it was]" in text and "[saw Cued's first]" in text


# ---- coaching a whole conversation, start to finish (sim/chat.py)

def test_a_full_conversation_hides_the_future_and_cueds_move(data):
    from sim import chat
    c = chat.Chat(data)
    thread = c.thread("synthetic")
    steps = c.steps("synthetic")
    assert [s["kind"] for s in steps][:2] == ["open", "turn"] and steps[-1]["kind"] == "gap"
    assert sum(len(s["them"]) for s in steps) == thread["counts"]["inbound"]      # every text of theirs is a step
    n = 0
    while True:
        st = c.state("synthetic")
        if st["done"]:
            break
        k = st["current"]["step"]
        blob = json.dumps({key: st[key] for key in ("items", "current", "about")})
        later = [e for e in thread["events"] if e["kind"] in tl.MESSAGE_KINDS and len(e.get("text") or "") > 25
                 and tl.parse_t(e["t"]) >= steps[k]["start"] and e not in steps[k]["them"]]
        assert not any(e["text"] in blob for e in later), f"step {k} shows something from later"
        assert "cued" not in st["current"]
        with pytest.raises(ValueError):
            c.reply("synthetic", {"step": k + 1, "action": "silent"})              # only the current step
        after = c.reply("synthetic", {"step": k, "action": "send", "text": "ok\n\nsee u at 6", "why": "keep it short"})
        mine, cued = [i for i in after["items"] if i["type"] == "you"][-1], [i for i in after["items"] if i["type"] == "cued"][-1]
        assert mine["messages"] == ["ok", "see u at 6"] and cued["kind"] == steps[k]["kind"]
        n += 1
    assert n == len(steps) and c.index()["threads"][0]["finished"] is True
    with pytest.raises(ValueError):
        c.reply("synthetic", {"step": n, "action": "silent"})


def test_full_conversation_reveal_peek_gap_and_notes(data):
    from sim import chat
    c = chat.Chat(data)
    steps = c.steps("synthetic")
    with pytest.raises(ValueError):
        c.reply("synthetic", {"step": 0, "action": "send", "text": "  "})          # an empty text is not a send
    with pytest.raises(ValueError):
        c.reply("synthetic", {"step": 0, "action": "same_as_cued"})                # not before looking
    seen = c.peek("synthetic", {"step": 0})
    assert seen["current"]["peeked"] and seen["current"]["cued"]["sent"][0]["text"].startswith("hey sam, it's cued")
    st = c.reply("synthetic", {"step": 0, "action": "same_as_cued"})
    you = [i for i in st["items"] if i["type"] == "you"][-1]
    assert you["same_as_cued"] and you["saw_cued_first"] and you["messages"][0].startswith("hey sam")
    gap = next(i for i, s in enumerate(steps) if s["kind"] == "gap")
    for k in range(1, gap):
        st = c.reply("synthetic", {"step": k, "action": "silent"})
    assert st["current"]["kind"] == "gap" and st["items"][-1]["text"] == "A day goes by. Nothing from them."
    assert "gym time sam" not in json.dumps(st)                                    # Cued's ping in the gap is still hidden
    st = c.reply("synthetic", {"step": gap, "action": "send", "text": "walking over?"})
    assert any(e["text"] == "gym time sam" for e in st["items"][-2]["sent"])       # shown once he has answered the gap
    assert st["items"][-1]["type"] == "them" and "no, got busy" in st["items"][-1]["text"]
    st = c.note("synthetic", {"text": "said wednesday 6pm, didn't go"})
    assert chat.Chat(data).state("synthetic")["notes"][0]["text"] == "said wednesday 6pm, didn't go"   # survives a restart
    assert not (data / "sessions" / "synthetic.jsonl").exists()                    # the older tool's file is untouched
    text = synthesize.build(data, use_model=False)
    assert "synthetic/s000" in text and "[took Cued's as it was]" in text


def test_chat_routes_and_the_review_page_over_http(data):
    httpd = capture.serve(data, port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        assert b"Coach simulation" in urllib.request.urlopen(base + "/", timeout=5).read()
        assert b"Review the AI coach" in urllib.request.urlopen(base + "/review", timeout=5).read()
        assert json.load(urllib.request.urlopen(base + "/api/chat/index", timeout=5))["threads"][0]["id"] == "synthetic"
        st = json.load(urllib.request.urlopen(base + "/api/chat/synthetic", timeout=5))
        assert st["current"]["step"] == 0 and st["done"] is False
        req = urllib.request.Request(base + "/api/chat/synthetic/reply", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"step": 0, "action": "send", "text": "hey"}).encode())
        assert json.load(urllib.request.urlopen(req, timeout=5))["answered"] == 1
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/api/chat/nope", timeout=5)
        assert e.value.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------------------- practising with a simulated user

class _FakeUserClient:
    """Stands in for the model that plays the user (and builds and scrubs a card)."""

    def __init__(self, cost_tokens=10):
        self.requests, self.cost_tokens = [], cost_tokens

    @property
    def beta(self):
        return self

    @property
    def messages(self):
        return self

    def create(self, **kw):
        self.requests.append(kw)
        system = kw["system"] if isinstance(kw["system"], str) else kw["system"][0]["text"]
        if "character sheet" in system:
            out = {"style": "short, lowercase", "examples": ["ok", "cant today, Sam has a midterm", "call me 415-555-0134"],
                   "opening_text": "hey", "engages_with": ["food"], "ignores": ["water"], "food_situation": "dining hall",
                   "schedule": "class till 5", "backstory": "They want to lose fat.",
                   "life_events": [{"day": 2, "what": "midterm", "on_calendar": True}, {"day": 40, "what": "trip", "on_calendar": False}]}
        elif "removing identities" in system:
            out = {"items": []}
        else:
            out = {"messages": ["ok"]}
        tokens = self.cost_tokens

        class Block:
            type, text = "text", json.dumps(out)

        class Usage:
            input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens = tokens, 5, 0, 0

        class Resp:
            stop_reason, content, usage = "end_turn", [Block()], Usage()

        return Resp()

    stream = None


@pytest.fixture()
def persona(data, monkeypatch):
    """One persona, 'robin', built from the synthetic thread (whose user is called Sam) with the fake model."""
    from sim import persona_cards as pc
    monkeypatch.setattr(pc, "PERSONAS", {"robin": ("synthetic", "drop-off")})
    client = _FakeUserClient()
    pc.build_card("robin", data, client=client)
    return data, client


def test_personas_are_adults_only_and_scrubbed(data, persona, monkeypatch):
    from sim import persona_cards as pc
    card = pc.load("robin", data)
    assert card["facts"]["age"] == "18 to 22"                              # a band, not the age
    text = json.dumps(card)
    assert "Sam" not in text and "Robin has a midterm" in text             # the real name became the pseudonym
    assert "415-555-0134" not in text and "[phone]" in text
    assert [e["day"] for e in card["life_events"]] == [2, 40]
    for age in (17, None):
        thread = tl.load_thread("synthetic", data)
        thread["user"]["form"]["age"] = age
        tl.save_json(tl.threads_dir(data) / "young.json", thread)
        monkeypatch.setattr(pc, "PERSONAS", {"kid": ("young", "engaged")})
        with pytest.raises(ValueError, match="adults only"):
            pc.build_card("kid", data, client=_FakeUserClient())
        assert not (pc.personas_dir(data) / "kid.json").exists()


HIDDEN_WORDS = ("makes_it", "hidden", "queue", "texts_first", '"reason"', '"seed"', "going_on")


def test_a_practice_session_never_shows_the_hidden_life_before_the_end(persona):
    from sim import practice as pr
    data, client = persona
    p = pr.Practice(data, client=client)
    view = p.start({"persona": "robin", "mode": "realistic", "seed": 7})
    sid = view["session"]["id"]
    assert view["session"]["label"] == "Simulated user. Not evidence of how a real user would respond."
    assert view["items"][0]["type"] == "them" and view["items"][0]["text"] == "hey"
    assert "end" not in view
    view = p.send(sid, {"text": "hey, what's a normal day of eating for you?\nno wrong answers", "why": "start with food"})
    view = p.note(sid, {"kind": "goal", "text": "three sessions this week"})
    for _ in range(6):
        view = p.wait(sid)
    blob = json.dumps(view)
    saved = tl.load_json(p._path(sid))
    assert saved["hidden"]["reason"] in ("busy", "nervous or lost", "lost interest", "overwhelmed by the texts")
    for word in HIDDEN_WORDS:
        assert word not in blob, word
    assert all(word in json.dumps(saved) for word in HIDDEN_WORDS)         # it is all on file, just not served
    assert saved["label"].startswith("Simulated user") and saved["mode"] == "realistic"
    assert view["about"]["notebook"][0]["text"] == "three sessions this week"
    # what the model is told includes the hidden facts; what the page is told does not
    assert "HIDDEN FACTS" in client.requests[-1]["messages"][0]["content"]
    ended = p.end(sid)
    assert ended["end"]["reason"] == saved["hidden"]["reason"] and ended["end"]["days"]
    assert ended["end"]["rates"][0]["real"]
    md = (p._dir() / f"{sid}.md").read_text()
    assert "Simulated user. Not evidence of how a real user would respond." in md and "Mode: Realistic" in md
    with pytest.raises(pr.Conflict):
        p.send(sid, {"text": "one more"})
    p.answers(sid, {"goal": "get him to the gym once"})
    assert "get him to the gym once" in (p._dir() / f"{sid}.md").read_text()


def test_the_clock_only_moves_forward_and_ends_on_day_14(persona):
    from sim import clock as ck, practice as pr
    data, client = persona
    p = pr.Practice(data, client=client)
    view = p.start({"persona": "robin", "mode": "realistic", "seed": 3})
    sid = view["session"]["id"]
    view = p.followup(sid, {"at": ck.fmt(ck.parse(view["session"]["now"]) + timedelta(hours=3)), "note": "did he eat"})
    assert view["about"]["followups"][0]["note"] == "did he eat"
    with pytest.raises(ValueError):
        p.followup(sid, {"at": "2026-01-01T09:00"})
    seen, times = [], [view["session"]["now"]]
    for _ in range(200):
        view = p.wait(sid)
        times.append(view["session"]["now"])
        seen += [it["text"] for it in view["items"] if it["type"] == "marker"]
        if view["session"]["ended"]:
            break
    assert view["session"]["ended"] and view["session"]["day"] == 14
    assert times == sorted(times)
    assert any("follow-up is due: did he eat" in t for t in seen)
    assert any("usually up" in t for t in seen) and any("Sunday evening" in t for t in seen) and any("gym time" in t for t in seen)
    stamps = [it["t"] for it in view["items"]]
    assert stamps == sorted(stamps)


def test_replies_come_at_the_personas_rate_and_always_in_responsive_mode(persona):
    import random
    from sim import persona_cards as pc, persona_user as pu
    data, _ = persona
    card = pc.load("robin", data)
    rng = random.Random(11)
    for kind in ("question", "statement", "proactive"):
        p = card["numbers"]["reply"][kind]["p"]
        share = sum(pu.draw_reply(card, kind, "realistic", rng) is not None for _ in range(4000)) / 4000
        assert abs(share - p) < 0.03, (kind, share, p)
        assert all(pu.draw_reply(card, kind, "responsive", rng) is not None for _ in range(200))
    from datetime import datetime
    now = datetime(2027, 1, 5, 12, 0)
    assert pu.classify(now - timedelta(minutes=3), now, ["what did you eat?"]) == "question"
    assert pu.classify(now - timedelta(minutes=3), now, ["nice"]) == "statement"
    assert pu.classify(now - timedelta(hours=3), now, ["you up?"]) == "proactive"
    assert pu.classify(None, now, ["hi"]) == "proactive"


def test_more_texts_in_one_turn_do_not_buy_another_roll(persona):
    from sim import practice as pr
    from sim import persona_cards as pc
    data, client = persona
    card = pc.load("robin", data)
    for kind in card["numbers"]["reply"].values():
        kind["p"] = 0.0                                    # nobody answers, so every roll is visible as a turn
    tl.save_json(pc.personas_dir(data) / "robin.json", card)
    p = pr.Practice(data, client=client)
    sid = p.start({"persona": "robin", "mode": "realistic", "seed": 5})["session"]["id"]
    for _ in range(4):
        p.send(sid, {"text": "you there?"})
    assert [t["kind"] for t in tl.load_json(p._path(sid))["turns"]] == ["question"]
    p.wait(sid)                                            # on to the next stop, hours later
    p.send(sid, {"text": "morning"})
    s = tl.load_json(p._path(sid))
    assert [(t["kind"], t["replied"]) for t in s["turns"]] == [("question", False), ("proactive", False)]
    assert not client.requests[2:]                         # two calls built the card; nobody was asked to write a text


def test_a_session_stops_to_ask_before_passing_five_dollars(persona):
    from sim import practice as pr
    data, _ = persona
    client = _FakeUserClient(cost_tokens=600_000)          # about $2.40 a call
    p = pr.Practice(data, client=client)
    sid = p.start({"persona": "robin", "mode": "responsive", "seed": 2})["session"]["id"]
    view = p.send(sid, {"text": "hey"})
    for _ in range(40):
        if view["budget"]["needs_ok"]:
            break
        view = p.send(sid, {"text": "and?"}) if view["items"][-1]["type"] == "them" else p.wait(sid)
    assert view["budget"]["needs_ok"] and view["session"]["cost"] < 5
    calls = len(client.requests)
    view = p.wait(sid)
    assert len(client.requests) == calls and view["budget"]["needs_ok"]      # nothing is spent until he says so
    view = p.approve(sid)
    assert not view["budget"]["needs_ok"] and view["budget"]["limit"] == 10


def test_persona_routes_over_http_and_files_are_git_ignored(persona):
    data, client = persona
    httpd = capture.serve(data, port=0, client=client)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def call(path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(),
                                     headers={} if body is None else {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    try:
        idx = call("/api/persona/index")
        assert [p["name"] for p in idx["personas"]] == ["robin"] and idx["label"].startswith("Simulated user")
        assert "numbers" not in call("/api/persona/card/robin") and "life_events" not in call("/api/persona/card/robin")
        view = call("/api/persona/start", {"persona": "robin", "mode": "responsive"})
        sid = view["session"]["id"]
        view = call(f"/api/persona/session/{sid}/send", {"text": "hey, how's the week looking?"})
        assert view["items"][-1]["type"] == "them" and view["items"][-1]["text"] == "ok"   # responsive: always a reply
        view = call(f"/api/persona/session/{sid}/card", {"label": "Push day"})
        assert any(it.get("card") == "Push day" for it in view["items"])
        with pytest.raises(urllib.error.HTTPError) as e:
            call("/api/persona/session/..%2f..%2fthreads%2fsynthetic/send", {"text": "x"})
        assert e.value.code == 404
        assert call(f"/api/persona/session/{sid}")["session"]["mode_label"] == "Responsive"
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read()
        assert b"Practice with a simulated user" in page and b"Coach simulation" in page
    finally:
        httpd.shutdown()
        httpd.server_close()
    for rel in ("sim/personas/riley.json", "sim/sessions/persona/riley-01.json", "sim/sessions/persona/riley-01.md"):
        assert subprocess.run(["git", "check-ignore", "-q", rel], cwd=SIM.parent).returncode == 0, rel
    tracked = subprocess.run(["git", "ls-files", "sim/personas", "sim/sessions", "sim/threads"], cwd=SIM.parent, capture_output=True, text=True).stdout
    assert tracked.strip() == ""
