"""
Tier-1 harness wiring.

Order that matters: env vars (dummy keys + the disposable-Postgres DATABASE_URL)
must be set BEFORE any project module is imported, because config.py reads them
at import and models.py binds its engine at import. So the cluster comes up in
pytest_configure, before test collection imports app.
"""

from __future__ import annotations

import os
import sys

import pytest

# Make the repo root importable (conftest lives in tests/).
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tests._pgcluster import PgCluster  # stdlib-only, safe to import early
from tests import _sync
from tests import live_provider
from tests._fake_anthropic import FakeAnthropicController, make_create

_CLUSTER: PgCluster | None = None
_SPEND = live_provider.Spend()          # who answered this run's live calls, and what each side cost
_NO_KEY: str | None = None              # a live run that OpenAI should answer, with no OpenAI key on this machine


# ─── session / collection hooks ──────────────────────────────────────────────

def pytest_addoption(parser):
    parser.addoption(
        "--run-tier2", action="store_true", default=False,
        help="Run tier-2 (live-model, metered) tests too.",
    )


def pytest_configure(config):
    global _CLUSTER, _NO_KEY
    # dummy secrets so import-time client constructors (Anthropic, Twilio) succeed.
    # Under --run-tier2 we do NOT set a dummy Anthropic key: config.load_dotenv()
    # then supplies the real key from .env for the live-graded tests. Tier-1 stays
    # mocked regardless (the Messages.create stub is autouse for non-tier2 tests).
    if not config.getoption("--run-tier2"):
        os.environ.setdefault("ANTHROPIC_API_KEY", "sk-ant-dummy-tier1")
        # No OpenAI key in a stubbed run, whatever .env holds: set (to nothing) before config reads .env.
        os.environ["OPENAI_API_KEY"] = ""
    else:
        # A live run is answered by OpenAI and paid from the credits key unless CUED_LIVE_PROVIDER=claude asks for
        # Claude by name (tests/live_provider.py). The key, production's reply effort and a patient retry count go
        # into the environment here, before config.py reads it.
        _NO_KEY = live_provider.prepare(os.environ)
    os.environ.setdefault("TWILIO_ACCOUNT_SID", "ACdummy")
    os.environ.setdefault("TWILIO_AUTH_TOKEN", "dummytoken")
    os.environ.setdefault("TWILIO_PHONE_NUMBER", "+15550000000")
    os.environ.setdefault("USER_PROFILE_MEMORY_ENABLED", "true")
    # Standing overnight quiet-hours gate off by default in tests — existing heartbeat
    # tests don't control the wall clock, so a night run would otherwise flake them.
    # The dedicated test_heartbeat_quiet_and_waitlist tests enable it + inject a clock.
    os.environ.setdefault("HEARTBEAT_STANDING_QUIET_ENABLED", "false")
    # Same for the night rule (no check-in decision midnight-6am their time) and the cheap-model shadow
    # (one extra model call before every decision): off here, switched on by their own tests
    # (test_night_rule_and_screen_shadow), which inject the clock and tell the two calls apart.
    os.environ.setdefault("HEARTBEAT_NIGHT_GUARD_ENABLED", "false")
    os.environ.setdefault("HEARTBEAT_SCREEN_SHADOW", "false")

    # CI provides a Postgres 18 service container via CUED_TEST_DATABASE_URL
    # (GitHub runners don't ship the PG18 server binaries). Locally we spin up a
    # disposable native cluster. Either way DATABASE_URL is a throwaway test DB,
    # never prod.
    external = os.environ.get("CUED_TEST_DATABASE_URL")
    if external:
        os.environ["DATABASE_URL"] = external
    else:
        _CLUSTER = PgCluster()
        _CLUSTER.start()
        os.environ["DATABASE_URL"] = _CLUSTER.dsn()


def pytest_unconfigure(config):
    global _CLUSTER
    if _CLUSTER is not None:
        _CLUSTER.stop()
        _CLUSTER = None


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-tier2"):
        if _NO_KEY and any("tier2" in item.keywords for item in items):
            pytest.exit(_NO_KEY, returncode=4)       # never answered by Claude just because a key was missing
        return
    skip = pytest.mark.skip(reason="tier-2 (live model); pass --run-tier2 to run")
    for item in items:
        if "tier2" in item.keywords:
            item.add_marker(skip)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if config.getoption("--run-tier2") and _SPEND.any():
        terminalreporter.section("live run")
        for line in _SPEND.lines(live_provider.name()):
            terminalreporter.write_line(line)


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("CUED_LIVE_SPEND")         # scripts/release_check.py adds up its several pytest runs from this
    if path and _SPEND.any():
        import json
        with open(path, "a") as f:
            f.write(json.dumps(_SPEND.as_dict()) + "\n")


# ─── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture(scope="session", autouse=True)
def _appmod():
    """Import the app once the cluster is up; disable the rate limiter for tests."""
    import app  # runs init_db() against the test cluster
    import models
    app.app.config["RATELIMIT_ENABLED"] = False
    app.limiter.enabled = False  # RATELIMIT_ENABLED is read at init; this is the live switch
    app.app.config["TESTING"] = True
    return app


@pytest.fixture(autouse=True)
def _truncate(_appmod):
    """Reset every table (and identity sequences) before each test."""
    import models
    from sqlalchemy import text
    tables = ", ".join(t.name for t in reversed(models.Base.metadata.sorted_tables))
    # A background thread left over from the previous test (memory extraction, a digest) can still
    # hold a row lock when this runs, and Postgres resolves the lock cycle by killing one side:
    # "deadlock detected" as a fixture ERROR on whichever test happened to be next (three red CI
    # runs on 2026-12-04, always passing on rerun). The thread finishes in milliseconds, so retry.
    import time
    from sqlalchemy.exc import OperationalError
    for attempt in range(6):
        try:
            with models.engine.begin() as conn:
                conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
            break
        except OperationalError as e:
            if "deadlock detected" not in str(e).lower() or attempt == 5:
                raise
            time.sleep(0.2 * (attempt + 1))
    # User ids restart at 1 with the tables, so a turn a test left open (a tool handler called on its own) would
    # read as "this person is mid-reply" to the next test's user 1, and hold back anything that waits for a quiet moment.
    import agent_tools
    agent_tools._TURN_STATE.clear()
    yield


@pytest.fixture
def db():
    """A session for test setup and assertions. Call db.expire_all() before a
    read that follows app-side commits, or use a fresh get_session()."""
    import models
    s = models.get_session()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture(autouse=True)
def sms_capture(_appmod, monkeypatch):
    """Capture outbound SMS instead of hitting Twilio; kill inter-part sleeps.

    Patching sms._send_single centrally catches every caller (app + scheduler),
    while send_sms still runs its real splitting + outbound-Message logging."""
    import sms
    captured: list = []

    def _fake_send_single(phone, body):
        captured.append((phone, body))
        return f"SMfake{len(captured):028d}"

    monkeypatch.setattr(sms, "_send_single", _fake_send_single)
    monkeypatch.setattr(sms.time, "sleep", lambda *_a, **_k: None)
    return captured


@pytest.fixture(autouse=True)
def sync_exec(_appmod, monkeypatch):
    """Make post-reply daemon threads synchronous and the buffer timer deterministic."""
    import app
    import message_buffer
    import sms
    _sync.clear_pending()
    sms.reset_outbound_dedup()  # module-level cache; reused user ids would cross-contaminate
    message_buffer._last_flush.clear()
    monkeypatch.setattr(app, "threading", _sync.make_threading_shim(Thread=_sync.SyncThread))
    monkeypatch.setattr(message_buffer, "threading",
                        _sync.make_threading_shim(Timer=_sync.FakeTimer))
    yield
    _sync.clear_pending()
    sms.reset_outbound_dedup()
    message_buffer._last_flush.clear()


@pytest.fixture(autouse=True)
def anthropic_stub(_appmod, request, monkeypatch):
    """Patch anthropic Messages.create centrally. Disabled for tier-2 (live)."""
    import anthropic
    try:
        target = anthropic.resources.messages.Messages
    except AttributeError:  # older/newer layout fallback
        target = anthropic.resources.Messages
    if "tier2" in request.keywords:
        # Live: the real call, counted. Inside an OpenAI-answered run these are the calls Claude is still paid for
        # (memory, summaries, a test's own grader), and the end of the run says how many and what they cost.
        real = target.create

        def counted(self, *args, **kwargs):
            resp = real(self, *args, **kwargs)
            try:
                _SPEND.claude_call(kwargs.get("model"), resp, live_provider._caller())
            except Exception:  # noqa: BLE001 — counting never costs the run
                pass
            return resp
        monkeypatch.setattr(target, "create", counted)
        yield None
        return
    controller = FakeAnthropicController()
    monkeypatch.setattr(target, "create", make_create(controller))
    yield controller


@pytest.fixture
def client(_appmod):
    return _appmod.app.test_client()


@pytest.fixture
def driver(client, sms_capture):
    from tests.driver import Driver
    return Driver(client, sms_capture)


@pytest.fixture(autouse=True)
def _merged_builds_on(monkeypatch):
    """The builds of the 2026-12-23 merge are off by default and on for the founder's account (trial.py). The suite
    was written against them, so it runs with them on; tests/tier1/test_founder_first.py checks them off. The
    builds the suite predates (trial.SUITE_PREDATES) stay off here, as production has them for everyone: the tests
    written for them switch them on."""
    import config
    import trial
    for name in trial.SWITCHES:
        monkeypatch.setattr(config, name, name not in trial.SUITE_PREDATES, raising=False)
    # The words around a workout card are the coach's in production (CARD_WORDS_FROM_COACH_ENABLED, 2026-12-28): no
    # plan text with a card, no summary or review when one is finished. Dozens of tests send or finish a card and pin
    # those texts, their order and the stay-silent result; they keep the switch off, as the first-card switch is kept
    # off for them. Its own tests (tests/tier1/test_card_words_from_coach.py) switch it on.
    monkeypatch.setattr(config, "CARD_WORDS_FROM_COACH_ENABLED", False, raising=False)
    # A first card with nothing known goes with 0 on the lifts in production (FIRST_CARD_ZEROS_ENABLED, 2026-12-28); the
    # older tests pin the lift question it replaced. tests/tier1/test_first_card_zeros.py covers it on.
    monkeypatch.setattr(config, "FIRST_CARD_ZEROS_ENABLED", False, raising=False)


@pytest.fixture(autouse=True)
def _nobody_on_openai(request, monkeypatch):
    """OPENAI_USER_IDS defaults to the founder's account id; a fixture user must never be on it by accident, and a
    stubbed test must never reach OpenAI (tests of openai_bridge put their own `_post` in).

    A live run is answered by OpenAI whole (founder, 2026-12-28: all testing on the OpenAI credits, Claude's for the
    people texting): with --run-tier2 every test person's replies and check-in decisions go through openai_bridge,
    as the founder's own number's do, unless CUED_LIVE_PROVIDER=claude asks for Claude by name."""
    import config
    import openai_bridge
    monkeypatch.setattr(config, "OPENAI_USER_IDS", frozenset(), raising=False)
    monkeypatch.setattr(openai_bridge, "_cool_until", 0.0)
    if "tier2" not in request.keywords:
        def _never(body):
            raise AssertionError("a stubbed test reached OpenAI")
        monkeypatch.setattr(openai_bridge, "_post", _never)
    elif live_provider.name() == "openai":
        if _SPEND.stop:
            pytest.exit(_SPEND.stop, returncode=4)
        monkeypatch.setattr(openai_bridge, "listed", lambda user_id: True)
        import json
        tally = os.environ.get("CUED_OPENAI_TALLY")      # a file: one line per call and per hand-over to Claude
        real_post, real_fallback, the_key = openai_bridge._post, openai_bridge.fallback, config.OPENAI_API_KEY

        def note(row):
            if tally:
                with open(tally, "a") as f:
                    f.write(json.dumps({"test": request.node.nodeid, **row}) + "\n")

        def post(body):
            status, data, headers = real_post(body)
            if status == 200:
                _SPEND.openai_call(data)
            wrote = []                           # per tool call: the fields it wrote, and which of them came empty
            for item in (data.get("output") or []) if isinstance(data, dict) else []:
                if item.get("type") == "function_call":
                    try:
                        args = json.loads(item.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    wrote.append([item.get("name"), len(args), sorted(k for k, v in args.items() if v in ("", [], {}, None))])
            note({"t": "call", "status": status, "usage": (data or {}).get("usage") if isinstance(data, dict) else None,
                  "tools": wrote,
                  **({} if status == 200 else {"said": {h: headers.get(h) for h in (
                      "retry-after", "retry-after-ms", "x-ratelimit-remaining-tokens", "x-ratelimit-reset-tokens") if headers.get(h)}})})
            return status, data, headers

        def fallback(user_id, site, err):
            status, code = getattr(err, "status_code", None), getattr(err, "code", None)
            note({"t": "fallback", "site": site, "status": status, "code": code})
            # A test that hands OpenAI a made-up key is asking for the hand-over; the real key refused is the
            # credits gone or the key withdrawn, and every test after it would be paid for by Claude.
            _SPEND.hand_over(request.node.nodeid, site, status, code, real_key=config.OPENAI_API_KEY == the_key)
            return real_fallback(user_id, site, err)
        monkeypatch.setattr(openai_bridge, "_post", post)
        monkeypatch.setattr(openai_bridge, "fallback", fallback)
        monkeypatch.setattr(openai_bridge, "_wait", live_provider.patient_wait)     # a test waits; a person is not


@pytest.fixture(autouse=True)
def _no_person_first_trial(monkeypatch):
    """The trial list defaults to the founder's account id; a fixture user must never be on it by accident."""
    import config
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset(), raising=False)
    import agent_loop
    monkeypatch.setattr(agent_loop, "_voice_cache_cut", None, raising=False)
