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
from tests._fake_anthropic import FakeAnthropicController, make_create

_CLUSTER: PgCluster | None = None


# ─── session / collection hooks ──────────────────────────────────────────────

def pytest_addoption(parser):
    parser.addoption(
        "--run-tier2", action="store_true", default=False,
        help="Run tier-2 (live-model, metered) tests too.",
    )


def pytest_configure(config):
    global _CLUSTER
    # dummy secrets so import-time client constructors (Anthropic, Twilio) succeed.
    # Under --run-tier2 we do NOT set a dummy Anthropic key: config.load_dotenv()
    # then supplies the real key from .env for the live-graded tests. Tier-1 stays
    # mocked regardless (the Messages.create stub is autouse for non-tier2 tests).
    if not config.getoption("--run-tier2"):
        os.environ.setdefault("ANTHROPIC_API_KEY", "sk-ant-dummy-tier1")
        # No OpenAI key in a stubbed run, whatever .env holds: set (to nothing) before config reads .env.
        os.environ["OPENAI_API_KEY"] = ""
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
        return
    skip = pytest.mark.skip(reason="tier-2 (live model); pass --run-tier2 to run")
    for item in items:
        if "tier2" in item.keywords:
            item.add_marker(skip)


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
    if "tier2" in request.keywords:
        yield None
        return
    import anthropic
    controller = FakeAnthropicController()
    try:
        target = anthropic.resources.messages.Messages
    except AttributeError:  # older/newer layout fallback
        target = anthropic.resources.Messages
    monkeypatch.setattr(target, "create", make_create(controller))
    yield controller


@pytest.fixture
def client(_appmod):
    return _appmod.app.test_client()


@pytest.fixture
def driver(client, sms_capture):
    from tests.driver import Driver
    return Driver(client, sms_capture)


# A build the suite was not written against, because it sends something new after an ordinary step: the story card
# puts five pictures and two texts after a finished workout, and dozens of tests finish one and count what went out.
# Off here; its own tests switch it on (tests/tier1/test_share_send.py).
_ON_IN_ITS_OWN_TESTS = ("SHARE_CARD_ENABLED",)


@pytest.fixture(autouse=True)
def _merged_builds_on(monkeypatch):
    """The builds of the 2026-12-23 merge are off by default and on for the founder's account (trial.py). The suite
    was written against them, so it runs with them on; tests/tier1/test_founder_first.py checks them off."""
    import config
    import trial
    for name in trial.SWITCHES:
        monkeypatch.setattr(config, name, name not in _ON_IN_ITS_OWN_TESTS, raising=False)


@pytest.fixture(autouse=True)
def _nobody_on_openai(request, monkeypatch):
    """OPENAI_USER_IDS defaults to the founder's account id; a fixture user must never be on it by accident, and a
    stubbed test must never reach OpenAI (tests of openai_bridge put their own `_post` in).

    A live run can be answered by OpenAI whole: CUED_LIVE_PROVIDER=openai with --run-tier2 sends every test
    person's replies and check-in decisions through openai_bridge (the release check on gpt-6.2-sol)."""
    import config
    import openai_bridge
    monkeypatch.setattr(config, "OPENAI_USER_IDS", frozenset(), raising=False)
    monkeypatch.setattr(openai_bridge, "_cool_until", 0.0)
    if "tier2" not in request.keywords:
        def _never(body):
            raise AssertionError("a stubbed test reached OpenAI")
        monkeypatch.setattr(openai_bridge, "_post", _never)
    elif os.environ.get("CUED_LIVE_PROVIDER") == "openai":
        monkeypatch.setattr(openai_bridge, "listed", lambda user_id: True)
        tally = os.environ.get("CUED_OPENAI_TALLY")      # a file: one line per call and per fall-back to Claude,
        if tally:                                        # so a run can show it really was answered by OpenAI
            import json
            real_post, real_fallback = openai_bridge._post, openai_bridge.fallback

            def note(row):
                with open(tally, "a") as f:
                    f.write(json.dumps({"test": request.node.nodeid, **row}) + "\n")

            def post(body):
                status, data, headers = real_post(body)
                wrote = []                           # per tool call: the fields it wrote, and which of them came empty
                for item in (data.get("output") or []) if isinstance(data, dict) else []:
                    if item.get("type") == "function_call":
                        try:
                            args = json.loads(item.get("arguments") or "{}")
                        except ValueError:
                            args = {}
                        wrote.append([item.get("name"), len(args), sorted(k for k, v in args.items() if v in ("", [], {}, None))])
                note({"t": "call", "status": status, "usage": (data or {}).get("usage") if isinstance(data, dict) else None,
                      "tools": wrote})
                return status, data, headers

            def fallback(user_id, site, err):
                note({"t": "fallback", "site": site, "status": getattr(err, "status_code", None), "code": getattr(err, "code", None)})
                return real_fallback(user_id, site, err)
            monkeypatch.setattr(openai_bridge, "_post", post)
            monkeypatch.setattr(openai_bridge, "fallback", fallback)


@pytest.fixture(autouse=True)
def _no_person_first_trial(monkeypatch):
    """The trial list defaults to the founder's account id; a fixture user must never be on it by accident."""
    import config
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset(), raising=False)
    import agent_loop
    monkeypatch.setattr(agent_loop, "_voice_cache_cut", None, raising=False)
