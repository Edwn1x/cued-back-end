"""The coach does not stop at "i can't" (founder, 2026-12-04).

From the first build simulations: asked "whats the weather looking like tmrw morning", the coach
said it couldn't find a forecast. The weather tool only ever fetched today (forecast_days=1), so
tomorrow sent it to a web search that returned old pages. And asked "is the gym packed rn" at a
school Cued has no meter for, it said "i can't see how full it is" and stopped.

Founder: "why is it that the coach cant tell tmr's weather?" and, on the proposed prompt line,
"i agree on the coach prompt thing."

Two changes: get_weather carries the next two days; and the coach's own prompt says to find it
another way before saying it can't, and to act on a likely, cheap-to-be-wrong guess and check it
in the same breath.
"""
from __future__ import annotations

import pytest

import config
import weather
from tests.factories import make_user
from tests.tier1.test_weather import _FakeResp


@pytest.fixture(autouse=True)
def _clear_cache():
    weather._CACHE.clear()
    yield
    weather._CACHE.clear()


def _payload(**over):
    p = {"current": {"temperature_2m": 54, "weather_code": 0, "precipitation": 0},
         "daily": {"time": ["2026-12-04", "2026-12-05", "2026-12-06"],
                   "temperature_2m_max": [63, 66, 58], "temperature_2m_min": [49, 47, 51],
                   "weather_code": [0, 2, 61], "precipitation_probability_max": [0, 10, 80]}}
    p.update(over)
    return p


def _patch(monkeypatch, payload, seen=None):
    def fake_get(url, params=None, timeout=None):
        if seen is not None:
            seen.append(dict(params or {}))
        return _FakeResp(payload)
    monkeypatch.setattr(weather.requests, "get", fake_get)


def test_the_forecast_asks_for_the_coming_days_and_keeps_today_as_it_was(monkeypatch):
    seen = []
    _patch(monkeypatch, _payload(), seen)
    f = weather.get_forecast(37.87, -122.27)
    assert seen[0]["forecast_days"] >= 3 and "weather_code" in seen[0]["daily"]
    assert (f["temp_f"], f["high_f"], f["low_f"], f["description"]) == (54, 63, 49, "clear")     # today: unchanged
    assert [d["label"] for d in f["days"]] == ["tomorrow", "sunday"]
    assert f["days"][0] == {"label": "tomorrow", "date": "2026-12-05", "high_f": 66, "low_f": 47,
                            "description": "partly cloudy", "is_rain": False, "rain_chance": 10}
    assert f["days"][1]["is_rain"] is True and f["days"][1]["rain_chance"] == 80


def test_get_weather_answers_for_tomorrow(db, monkeypatch):
    import agent_tools
    monkeypatch.setattr(config, "WEATHER_ENABLED", True)
    _patch(monkeypatch, _payload())
    out = agent_tools.handle_get_weather(make_user(db).id, {})
    assert out.startswith("ok:") and "54°" in out and "high 63°" in out                           # today first, as before
    assert "tomorrow: low 47° / high 66°, partly cloudy" in out
    assert "sunday: low 51° / high 58°, rain (80% chance)" in out
    assert "mornings start near the low" in out                                                    # how to read it for "tmrw morning"


def test_a_payload_with_only_today_still_works(db, monkeypatch):
    """open-meteo answering with one day (or an older cached shape) is not an error."""
    monkeypatch.setattr(config, "WEATHER_ENABLED", True)
    _patch(monkeypatch, {"current": {"temperature_2m": 46, "weather_code": 61, "precipitation": 0.4},
                         "daily": {"temperature_2m_max": [52], "temperature_2m_min": [44]}})
    f = weather.get_forecast(1.0, 2.0)
    assert f["days"] == [] and f["high_f"] == 52
    assert "tomorrow" not in weather.weather_summary(make_user(db))


def test_the_morning_line_is_still_one_clause_about_today(db, monkeypatch):
    monkeypatch.setattr(config, "WEATHER_ENABLED", True)
    _patch(monkeypatch, _payload())
    line = weather.weather_line(make_user(db))
    assert line.startswith("54° & clear in Berkeley") and "tomorrow" not in line


def test_the_weather_tool_says_it_covers_the_coming_days():
    from agent_tools import GET_WEATHER_TOOL
    d = GET_WEATHER_TOOL["description"]
    assert "next two days" in d and "tomorrow" in d


# ─── the prompt ──────────────────────────────────────────────────────────────

def test_the_coach_is_told_not_to_stop_at_i_cant():
    from agent_loop import _voice_prompt
    p = _voice_prompt()
    assert "**Don't stop at \"i can't\".**" in p
    assert "find it another way before you answer" in p
    assert "say what you tried" in p
    assert "go with it and check in the same breath" in p and "instead of asking first" in p
    # it sits with the other looking-up rules, before the examples
    assert p.index("## Look things up") < p.index("**Don't stop at \"i can't\".**") < p.index("## Examples")
