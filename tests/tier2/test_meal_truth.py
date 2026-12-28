"""Tier-2 (live): the coach, as it replies today, over a set of meals whose true numbers are known.

This module measures; it does not judge. Each case is one text (with or without a photo) from a person who has just
eaten. The real reply loop answers it against the local test database, and what it logged is written down beside
the truth. Nothing is asserted about accuracy: a case where no meal was logged is recorded as `logged: false`. The
scoring is meal_truth_score.py and the runner is scripts/meal_truth.py, which is how this is meant to be run:

    python scripts/meal_truth.py --set tests/meal_truth/stated.jsonl --build off

Skipped unless MEAL_TRUTH_SET names a set file (so a plain `pytest --run-tier2 tests/tier2` never pays for it).

    MEAL_TRUTH_SET     the set (several, separated by the path separator ':', run as one): one JSON object per line
                       {"id", "kind", "text", "image"?, "then"?, "truth": {"calories", "protein_g", "carbs_g"?,
                        "fat_g"?}, "source", "note"?}; an image path is relative to the set file unless absolute;
                       "then" is a list of texts the person sends afterwards (a correction), and the truth is
                       what should be on the day once they have all been answered
    MEAL_TRUTH_OUT     where each case's result is appended, one JSON line (required with MEAL_TRUTH_SET)
    MEAL_TRUTH_BUILD   off (default) or on: the four meal-estimate switches, for everyone in the run; or the
                       names of the ones to turn on, separated by commas
    MEAL_TRUTH_CUE     a sentence added to the text of every case that has a photo: what the person says about
                       its scale ("the plate is 10 inches across"), to see what such a cue is worth
    MEAL_TRUTH_ONLY    run only the cases whose id contains this
    MEAL_TRUTH_LIMIT   at most this many cases

The person is a fixture user on iMessage with setup done. Switches are production's when the saved list is on this
machine (CUED_PROD_FLAGS_JSON, default ~/.cache/cued/prod_flags.json), then the meal ones production has on are
set on outright. No text reaches anyone: sends are captured and the sidecar is a stub.
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

# The build measured: each is off by default and on for the founder's list (trial.py). conftest turns every listed
# switch on for the suite, so "off" has to say so.
BUILD_SWITCHES = ("MEAL_AMOUNTS_ENABLED", "FOOD_REFERENCE_ENABLED", "MEAL_PORTIONS_ENABLED",
                  "MEAL_PHOTO_KEPT_ENABLED")
# What production has on for a meal turn (Railway, 2026-12-26).
MEAL_FLAGS = ("SINGLE_AGENT_LOOP_ENABLED", "READ_IMAGE_ENABLED", "MEAL_ESTIMATION_PROMPT_ENABLED",
              "MEAL_ROUTING_PROMPT_ENABLED", "LOG_MEAL_TOOL_ENABLED", "MANAGE_LOG_TOOL_ENABLED",
              "REMEMBER_TOOL_ENABLED", "MEAL_HISTORY_TOOL_ENABLED")
SIDECAR = "http://sidecar.test:8080"
_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def _load_cases() -> list[dict]:
    paths = os.environ.get("MEAL_TRUTH_SET")
    if not paths:
        return []
    cases, seen = [], set()
    for path in paths.split(os.pathsep):
        if not path.strip():
            continue
        p = Path(path.strip()).expanduser()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            case = json.loads(line)
            for key in ("id", "text", "truth"):
                if key not in case:
                    raise ValueError(f"{p}:{n}: a case needs '{key}'")
            if case["id"] in seen:
                raise ValueError(f"{p}:{n}: the id '{case['id']}' is used twice")
            seen.add(case["id"])
            if case.get("image"):
                img = Path(case["image"]).expanduser()
                case["image"] = str(img if img.is_absolute() else (p.parent / img))
            cases.append(case)
    only = os.environ.get("MEAL_TRUTH_ONLY")
    if only:
        cases = [c for c in cases if only in str(c["id"])]
    limit = os.environ.get("MEAL_TRUTH_LIMIT")
    if limit:
        cases = cases[: int(limit)]
    return cases


CASES = _load_cases()


def _image_block(path: str) -> dict:
    """The photo as the reply loop takes it. The media type is read from the bytes (image_normalize), as inbound
    pictures are; the file's extension is only the fallback."""
    data = Path(path).read_bytes()
    media = None
    try:
        import image_normalize
        media = image_normalize.sniff(data)
    except Exception:  # noqa: BLE001
        media = None
    if media not in set(_MEDIA.values()):
        media = _MEDIA.get(Path(path).suffix.lower(), "image/jpeg")
    return {"type": "image", "source": {"type": "base64", "media_type": media,
                                        "data": base64.b64encode(data).decode("ascii")}}


def _usda_key() -> str:
    key = os.environ.get("USDA_API_KEY") or ""
    if not key:
        saved = Path("~/.cache/cued/.usda_key").expanduser()
        if saved.exists():
            key = saved.read_text().strip()
    return key


@pytest.fixture
def live(monkeypatch):
    """Production's switches, the meal ones on, the build on or off, and nothing that leaves this machine except
    the model call and the look-ups the coach makes."""
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for name in MEAL_FLAGS:
        monkeypatch.setattr(config, name, True)
    key = _usda_key()
    monkeypatch.setattr(config, "USDA_LOOKUP_TOOL_ENABLED", bool(key))     # the tool only when there is a key for it
    monkeypatch.setattr(config, "USDA_API_KEY", key)
    asked = (os.environ.get("MEAL_TRUTH_BUILD") or "off").strip()
    build = asked.lower() == "on"
    # "on", "off", or the switches to turn on by name, to see what one of them costs or buys alone
    named = {n.strip().upper() for n in asked.split(",")} & set(BUILD_SWITCHES)
    for name in BUILD_SWITCHES:
        monkeypatch.setattr(config, name, build or name in named, raising=False)

    if os.environ.get("MEAL_TRUTH_OTHER_PREFIX"):
        # A control for timing: the same coach with one unused tool added, so the request's stored prefix is a
        # new one. What that alone costs in seconds is not a cost of any build measured against the usual prefix.
        import agent_loop
        real_tools = agent_loop.reply_tools
        monkeypatch.setattr(agent_loop, "reply_tools", lambda user=None, *a, **kw: list(real_tools(user, *a, **kw)) + [
            {"name": "unused_marker", "description": "Not a tool to call. It marks a test run.",
             "input_schema": {"type": "object", "properties": {}}}])

    usage_log = os.environ.get("MEAL_TRUTH_USAGE_LOG")
    if usage_log:
        # Each reply call as the API reports it: how long it took, its whole usage record, and what kinds of
        # block came back. For asking where a turn's seconds go when the token counts do not say.
        import agent_loop as _al
        real_create = _al.client.messages.create

        def create(**kw):
            t0 = time.perf_counter()
            resp = real_create(**kw)
            try:
                row = {"ms": round((time.perf_counter() - t0) * 1000), "build": asked,
                       "usage": resp.usage.model_dump() if hasattr(resp.usage, "model_dump") else str(resp.usage),
                       "blocks": [[b.type, len(getattr(b, "thinking", None) or getattr(b, "text", None)
                                                  or json.dumps(getattr(b, "input", None) or {}))]
                                  for b in resp.content],
                       "tools": len(kw.get("tools") or []), "stop": resp.stop_reason}
                with open(usage_log, "a") as f:
                    f.write(json.dumps(row, default=str) + "\n")
            except Exception:  # noqa: BLE001 — a probe never costs the run
                pass
            return resp

        monkeypatch.setattr(_al.client.messages, "create", create)

    # iMessage, as nearly everyone is; the sidecar is a stub and every send is captured.
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", SIDECAR)
    monkeypatch.setattr(config, "TYPING_INDICATOR_ENABLED", False, raising=False)
    sent: list = []
    import requests
    real_post = requests.post

    class _Ok:
        status_code, text = 200, "ok"

        def json(self):
            return {"ok": True, "provider_message_id": f"spc-{len(sent)}"}

        def raise_for_status(self):
            return None

    def post(url, *a, **kw):
        if str(url).startswith(SIDECAR):
            sent.append((str(url).rsplit("/", 1)[-1], kw.get("json")))
            return _Ok()
        return real_post(url, *a, **kw)                       # USDA's look-up is a POST and stays real

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None, effect=None: (
        sent.append(("send", body)), f"PH{len(sent)}")[1])
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return {"build": "on" if build else (",".join(sorted(named)) or "off"), "usda": bool(key), "sent": sent}


def _rows(user_id: int) -> list[dict]:
    from models import Meal, active, get_session
    s = get_session()
    try:
        return [{"id": m.id, "description": m.description, "calories": m.calories, "protein_g": m.protein_g,
                 "carbs_g": m.carbs_g, "fat_g": m.fat_g, "source": m.source, "confidence": m.confidence,
                 "notes": m.notes, "edits": m.edits}
                for m in active(s, Meal, user_id=user_id).order_by(Meal.id).all()]
    finally:
        s.close()


def _cost() -> tuple[float, int, dict]:
    """What the turn cost, from the rows the cost tracker wrote: dollars, model calls, tokens by kind."""
    from models import TokenUsage, get_session
    s = get_session()
    try:
        rows = s.query(TokenUsage).all()
        tokens = {"input": sum(r.input_tokens or 0 for r in rows),
                  "cache_write": sum(r.cache_creation_input_tokens or 0 for r in rows),
                  "cache_read": sum(r.cache_read_input_tokens or 0 for r in rows),
                  "output": sum(r.output_tokens or 0 for r in rows)}
        tokens["by_call"] = [[r.site, r.model, r.input_tokens or 0, r.cache_creation_input_tokens or 0,
                              r.cache_read_input_tokens or 0, r.output_tokens or 0]
                             for r in sorted(rows, key=lambda r: r.id)]
        return round(sum(r.cost_usd or 0.0 for r in rows), 5), len(rows), tokens
    finally:
        s.close()


@pytest.mark.skipif(not CASES, reason="set MEAL_TRUTH_SET to a truth set (scripts/meal_truth.py does)")
@pytest.mark.parametrize("case", CASES or [None], ids=[str(c["id"]) for c in CASES] or ["no-set"])
def test_meal_truth_case(case, db, live):
    out_path = os.environ.get("MEAL_TRUTH_OUT")
    assert out_path, "MEAL_TRUTH_OUT must name the file the results go to"
    import agent_tools
    from agent_loop import run_agent_loop
    from tests.factories import make_user

    user = make_user(db, name="Sam", onboarding_step=3, preferred_channel="imessage", goal="fat_loss",
                     gender="male", age=24, height_ft=5, height_in=10, weight_lbs=175, workout_days="4",
                     calorie_target=2300, protein_target=160)
    image = _image_block(case["image"]) if case.get("image") else None
    cue = (os.environ.get("MEAL_TRUTH_CUE") or "").strip()
    if image and cue:
        case = {**case, "text": f"{case['text']}. {cue}"}
    result = {"id": case["id"], "kind": case.get("kind") or "other", "text": case["text"], "truth": case["truth"],
              "source": case.get("source"), "build": live["build"], "usda": live["usda"]}
    t0 = time.time()
    try:
        reply = run_agent_loop(user, case["text"], "freeform", image_data=image)
        result["reply"] = reply
    except Exception as e:  # noqa: BLE001: a turn that broke is a result, written down like any other
        result["error"] = f"{type(e).__name__}: {e}"[:500]
        result["reply"] = ""
    result["seconds"] = round(time.time() - t0, 1)

    state = agent_tools.peek_turn_state(user.id)
    trace = list(state.get("trace") or [])
    result["model"] = state.get("model")
    result["timing"] = state.get("timing")       # where the first turn's time went: context, each model call, tools
    # What they send afterwards (a correction), each answered as its own turn; the truth is the day after the last.
    for follow in case.get("then") or []:
        result.setdefault("first_total", {f: sum((r[f] or 0) for r in _rows(user.id))
                                          for f in ("calories", "protein_g", "carbs_g", "fat_g")})
        try:
            user = db.merge(user)
            db.refresh(user)
            result["reply"] = (result.get("reply") or "") + "\n>>> " + follow + "\n" + (
                run_agent_loop(user, follow, "freeform") or "")
        except Exception as e:  # noqa: BLE001
            result["error"] = f"{type(e).__name__}: {e}"[:500]
        trace += list(agent_tools.peek_turn_state(user.id).get("trace") or [])
    if case.get("then"):
        result["then"] = case["then"]
        result["seconds"] = round(time.time() - t0, 1)
    result["tools"] = [c.get("name") for call in trace for c in (call or [])]
    result["calls"] = [[{"name": c.get("name"), "input": c.get("input")} for c in (call or [])] for call in trace]
    rows = _rows(user.id)
    result["rows"] = rows
    result["logged"] = bool(rows)
    result["total"] = {f: sum((r[f] or 0) for r in rows) for f in ("calories", "protein_g", "carbs_g", "fat_g")}
    result["cost_usd"], result["model_calls"], result["tokens"] = _cost()

    with open(out_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(result, default=str, ensure_ascii=False) + "\n")
    print(f"\n[{case['id']}] logged={result['logged']} total={result['total']} truth={case['truth']} "
          f"tools={result['tools']} {result['seconds']}s ${result['cost_usd']}")
