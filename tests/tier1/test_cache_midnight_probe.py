"""
What causes the daily re-store just after 00:00 UTC? (founder, 2026-12-17, low priority)

Every tool-bearing cached prompt is stored again once a day right after midnight UTC, at twice the input
price. Two things could do that, and they need different fixes:

  OUR BYTES CHANGE   something in the tools or the stable system text is different after midnight.
  THE ENTRY IS GONE  the bytes are identical and the cached copy is simply not there any more.

Two instruments, both in cache_keepalive, both written to `cache_events` so a deploy does not lose them:

  1. Every real call already registers the exact prefix it sends. When a site sends a prefix that differs
     from the one it sent before, a `prefix_changed` event says which part moved (tools, system, settings).
  2. A forced look at every held prefix at 23:58, 00:02 and 00:10 UTC: the stored bytes re-sent with
     max_tokens=0 and the API's cache diagnostics switched on. Identical bytes four minutes apart that read
     at 23:58 and not at 00:02 is the second cause, proven; and each event says whether that prefix carries
     a server tool (web search), which is the leading suspect.

Neither touches a reply: the first is bookkeeping on a call that is already happening, the second is the
keep-alive's own ping.
"""
from __future__ import annotations

import types

import pytest

import config

T0 = 1_800_000_000.0
VOICE = {"type": "text", "text": "VOICE " * 400, "cache_control": {"type": "ephemeral", "ttl": "1h"}}
CTX = {"type": "text", "text": "their context"}
SEND = {"name": "send_text", "description": "d", "input_schema": {"type": "object"}}
SEARCH = {"type": "web_search_20260209", "name": "web_search", "max_uses": 2}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    import cache_keepalive
    cache_keepalive._reset_for_tests()
    monkeypatch.setattr(config, "CACHE_KEEPALIVE_ENABLED", True)
    monkeypatch.setattr(config, "CACHE_MIDNIGHT_PROBE_ENABLED", True)
    monkeypatch.setattr("cost_tracking.track", lambda *a, **k: None)
    yield
    cache_keepalive._reset_for_tests()


def _resp(read=30_000, wrote=0, diagnostics=None, mid="msg_1"):
    return types.SimpleNamespace(
        id=mid, stop_reason="max_tokens", content=[], diagnostics=diagnostics,
        usage=types.SimpleNamespace(input_tokens=5, output_tokens=0,
                                    cache_creation_input_tokens=wrote, cache_read_input_tokens=read))


def _events(db, kind=None):
    from models import CacheEvent
    db.expire_all()
    q = db.query(CacheEvent).order_by(CacheEvent.id)
    return [e for e in q if kind is None or e.kind == kind]


def _note(site="agent_loop.run", tools=(SEND,), voice=VOICE, now=T0, effort="low"):
    import cache_keepalive
    cache_keepalive.note(site, model="claude-opus-5-5", system=[voice, CTX], tools=list(tools),
                         thinking={"type": "adaptive"}, output_config={"effort": effort}, now=now)


# ── 1. did our bytes change? ─────────────────────────────────────────────────

def test_the_first_prefix_a_site_sends_is_not_a_change(db):
    _note()
    _note(now=T0 + 60)
    assert _events(db) == []


def test_a_site_that_sends_different_tools_is_recorded_with_the_part_that_moved(db):
    _note()
    _note(tools=(SEND, SEARCH), now=T0 + 60)
    (e,) = _events(db, "prefix_changed")
    assert e.site == "agent_loop.run" and e.detail.startswith("tools ") and "system" not in e.detail
    assert e.server_tools is True, "the new prefix carries a server tool"


def test_a_changed_system_text_and_a_changed_setting_are_told_apart(db):
    _note()
    _note(voice=dict(VOICE, text=VOICE["text"] + " (edited)"), now=T0 + 60)
    _note(voice=dict(VOICE, text=VOICE["text"] + " (edited)"), effort="medium", now=T0 + 120)
    first, second = _events(db, "prefix_changed")
    assert first.detail.startswith("system ") and second.detail.startswith("settings ")


def test_going_back_to_a_prefix_already_held_is_not_a_new_change(db):
    _note()
    _note(tools=(SEND, SEARCH), now=T0 + 60)
    _note(now=T0 + 120)                      # the two variants alternate all day
    _note(tools=(SEND, SEARCH), now=T0 + 180)
    assert len(_events(db, "prefix_changed")) == 1


def test_one_site_changing_says_nothing_about_another(db):
    _note(site="agent_loop.run")
    _note(site="heartbeat.decide", tools=(SEND, SEARCH), now=T0 + 60)
    assert _events(db) == []


# ── 2. is the entry gone with identical bytes? ───────────────────────────────

@pytest.fixture
def api(monkeypatch):
    """What the probe sends, and what comes back."""
    import cache_keepalive

    class _Api(list):
        reply = _resp()
    sent = _Api()

    def fake(entry, previous_id):
        sent.append({"site": entry["site"], "previous_id": previous_id})
        r = sent.reply(len(sent)) if callable(sent.reply) else sent.reply
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(cache_keepalive, "_ping_diagnosed", fake)
    return sent


def test_the_probe_looks_at_every_held_prefix_however_recently_it_was_used(db, api):
    import cache_keepalive
    _note(site="agent_loop.run", tools=(SEND, SEARCH))
    _note(site="heartbeat.decide", tools=(SEND,))
    out = cache_keepalive.probe("before", now=T0 + 30)      # 30 seconds after a real call: the sweep would skip it
    assert out["probed"] == 2 and {s["site"] for s in api} == {"agent_loop.run", "heartbeat.decide"}
    rows = {e.site: e for e in _events(db, "probe")}
    assert rows["agent_loop.run"].server_tools is True and rows["heartbeat.decide"].server_tools is False
    assert all(e.read_tokens == 30_000 and e.write_tokens == 0 and e.detail == "before warm match" for e in rows.values())


def test_identical_bytes_that_no_longer_read_are_recorded_as_gone_and_kept(db, api):
    """The finding the probe exists for. Unlike the sweep, a miss here does not drop the prefix: the ping
    has just stored it again, which is the write the next real call would have paid."""
    import cache_keepalive
    _note(tools=(SEND, SEARCH))
    cache_keepalive.probe("before", now=T0 + 30)
    api.reply = _resp(read=0, wrote=58_000, mid="msg_2")
    cache_keepalive.probe("after", now=T0 + 270)
    before, after = _events(db, "probe")
    assert after.read_tokens == 0 and after.write_tokens == 58_000 and after.detail == "after gone match"
    assert api[1]["previous_id"] == "msg_1", "the second look is compared with the first"
    api.reply = _resp(mid="msg_3")
    assert cache_keepalive.probe("later", now=T0 + 750)["probed"] == 1, "still held"


def test_what_the_api_says_about_the_miss_is_kept(db, api):
    import cache_keepalive
    _note()
    cache_keepalive.probe("before", now=T0)
    api.reply = _resp(read=0, wrote=58_000, diagnostics={"cache_miss_reason": {"type": "tools_changed", "cache_missed_input_tokens": 57_000}})
    cache_keepalive.probe("after", now=T0 + 240)
    assert _events(db, "probe")[-1].detail == "after gone tools_changed~57000"


def test_a_failed_look_costs_nothing_and_the_rest_still_run(db, api):
    import cache_keepalive
    _note(site="agent_loop.run")
    _note(site="heartbeat.decide", tools=(SEND, SEARCH))
    api.reply = lambda n: RuntimeError("api down") if n == 1 else _resp()
    out = cache_keepalive.probe("before", now=T0)
    assert out == {"probed": 1, "failed": 1} and len(_events(db, "probe")) == 1
    assert len(cache_keepalive._entries) == 2, "nothing is dropped"


def test_diagnostics_being_refused_falls_back_to_the_plain_ping_and_stops_asking(db, monkeypatch):
    import cache_keepalive
    calls = []

    class Refused(Exception):
        status_code = 400

    class _Messages:
        def create(self, **kw):
            calls.append("diagnostics" in (kw.get("extra_body") or {}))
            if kw.get("extra_body"):
                raise Refused("diagnostics: Extra inputs are not permitted")
            return _resp()
    monkeypatch.setattr("llm_client.make_client", lambda **k: types.SimpleNamespace(messages=_Messages()))
    monkeypatch.setattr(cache_keepalive, "_diagnostics_refused", False)
    _note()
    assert cache_keepalive.probe("before", now=T0)["probed"] == 1
    cache_keepalive.probe("after", now=T0 + 240)
    assert calls == [True, False, False]
    assert [e.detail for e in _events(db, "probe")] == ["before warm undiagnosed", "after warm undiagnosed"]


def test_the_switch_turns_the_probe_off(db, api, monkeypatch):
    import cache_keepalive
    monkeypatch.setattr(config, "CACHE_MIDNIGHT_PROBE_ENABLED", False)
    _note()
    _note(tools=(SEND, SEARCH), now=T0 + 60)
    assert cache_keepalive.probe("before", now=T0 + 90) == {"probed": 0, "failed": 0}
    assert api == [] and _events(db) == []


def test_the_probe_is_scheduled_around_midnight_utc(db, monkeypatch):
    import dining_scraper
    import scheduler
    monkeypatch.setattr(config, "CONSOLIDATION_ENABLED", False)
    monkeypatch.setattr(config, "EPISODIC_ENABLED", False)
    monkeypatch.setattr(dining_scraper, "scrape_all_halls", lambda *a, **k: None)
    monkeypatch.setattr(scheduler.scheduler, "start", lambda *a, **k: None)
    ids = ("cache_probe_before", "cache_probe_after", "cache_probe_later")
    try:
        scheduler.start_scheduler()
        when = {j.id: str(j.trigger) for j in scheduler.scheduler.get_jobs() if j.id in ids}
        assert set(when) == set(ids)
        assert "hour='23', minute='58'" in when["cache_probe_before"] and "hour='0', minute='2'" in when["cache_probe_after"]
    finally:
        for jid in ids + ("global_heartbeat", "daily_dining_scrape"):
            if scheduler.scheduler.get_job(jid):
                scheduler.scheduler.remove_job(jid)
