"""Place and role profiles are data, and the code's Berkeley defaults follow the person's place
(coach rework, handoff update 6, changes 1 and 6; plan steps 1.2 and 1.4).

Before: the web search was localized to Berkeley for everyone, the weather defaulted to Berkeley
for everyone (a morning line could read "54° in Berkeley" to someone in New York), and the
Berkeley-only tools (dining halls, the RSF line, the library grid, the RSF card) answered anyone.

Now a person whose row carries a declared place that is not Berkeley gets none of that: no
Berkeley search location, no weather until a city is on file, and a plain "not available here"
from a Berkeley-only tool that names the next real option. A Berkeley student is unchanged, and
so is every row from before the declared fields existed.
"""
from __future__ import annotations

import json

import pytest

import config
from tests.factories import make_user


def _cal(db, **kw):
    return make_user(db, occupation="student at uc berkeley", occupation_kind="student", school="uc berkeley",
                     place_id="berkeley", age=20, **kw)


def _ucsb(db, **kw):
    return make_user(db, occupation="student at ucsb", occupation_kind="student", school="ucsb", place_id="other", age=20, **kw)


# ─── the files ───────────────────────────────────────────────────────────────

def test_the_profile_files_validate_and_hold_data_only():
    import place_profiles as pp
    places, roles = pp.all_places(), pp.all_roles()
    assert {"berkeley", "blank"} <= set(places) and {"student", "working"} <= set(roles)
    for p in places.values():
        assert set(p) <= pp.PLACE_KEYS and pp.validate_place(p) == []
    for r in roles.values():
        assert set(r) <= pp.ROLE_KEYS and pp.validate_role(r) == []
    b = places["berkeley"]
    assert b["lms"]["name"] == "bCourses" and "Crossroads" in b["dining"]["venues"] and b["gyms"][0]["name"] == "RSF"
    assert places["blank"]["gyms"] == [] and places["blank"]["dining"]["venues"] == []


def test_a_profile_cannot_carry_a_rule_of_behaviour():
    import place_profiles as pp
    bad = {**pp.all_places()["blank"], "id": "x", "name": "X", "when_busy": "tell them to skip the gym"}
    assert any("when_busy" in e for e in pp.validate_place(bad))
    assert pp.validate_place({**pp.all_places()["blank"], "id": "x", "name": "X", "glossary": {"gym": ["always push them to go"]}})


def test_a_new_place_is_a_new_file_and_nothing_else(db, tmp_path, monkeypatch):
    import place_profiles as pp
    (tmp_path / "places").mkdir()
    (tmp_path / "roles").mkdir()
    stub = {**pp.all_places()["blank"], "id": "merced", "name": "UC Merced", "short_name": "merced",
            "gyms": [{"id": "ecrc", "name": "the ECRC"}], "lms": {"type": "canvas", "name": "CatCourses"}}
    for name, body in (("berkeley", pp.all_places()["berkeley"]), ("blank", pp.all_places()["blank"]), ("merced", stub)):
        (tmp_path / "places" / f"{name}.json").write_text(json.dumps(body))
    monkeypatch.setattr(pp, "PROFILES_DIR", tmp_path)
    pp.reload()
    u = make_user(db, occupation="student at uc merced", occupation_kind="student", school="UC Merced", place_id="merced", age=19)
    p = pp.place_for(u)
    assert p["name"] == "UC Merced" and p["gyms"][0]["name"] == "the ECRC" and p["lms"]["name"] == "CatCourses"
    monkeypatch.undo()
    pp.reload()


def test_place_for_a_user(db):
    import place_profiles as pp
    assert pp.place_for(_cal(db))["id"] == "berkeley"
    other = pp.place_for(_ucsb(db))
    assert other["id"] == "blank" and other["name"] == "ucsb"                 # the blank place, their school's name kept
    nurse = make_user(db, occupation="nurse", occupation_kind="working", place_id="none", age=28)
    assert pp.place_for(nurse)["id"] == "blank" and pp.place_for(nurse)["name"] is None
    old = make_user(db, occupation="student")                                 # nothing declared: as before
    assert pp.place_for(old)["id"] == "berkeley"
    assert [r["id"] for r in pp.roles_for(_cal(db))] == ["student"]


# ─── the code's Berkeley defaults ────────────────────────────────────────────

def test_the_web_search_is_localized_to_berkeley_only_for_berkeley(db):
    import place_profiles as pp
    from agent_tools import WEB_SEARCH_TOOL
    assert pp.web_search_tool(_cal(db)) == WEB_SEARCH_TOOL
    assert pp.web_search_tool(make_user(db, occupation="student")) == WEB_SEARCH_TOOL      # an old row: unchanged
    assert pp.web_search_tool(None) == WEB_SEARCH_TOOL
    t = pp.web_search_tool(_ucsb(db))
    assert "user_location" not in t and {k: v for k, v in WEB_SEARCH_TOOL.items() if k != "user_location"} == t


def test_no_berkeley_weather_for_someone_who_is_not_there(db, monkeypatch):
    import weather
    monkeypatch.setattr(config, "WEATHER_ENABLED", True)
    monkeypatch.setattr(weather, "get_forecast", lambda lat, lng: {"temp_f": 54, "description": "partly cloudy", "high_f": 60, "low_f": 48})
    u = _ucsb(db)
    assert weather.weather_line(u) is None                                    # nothing unprompted until a city is saved
    # asked directly: they are most likely at the campus they named, and the weather is low stakes, so
    # the coach is told to go for it and check, not to ask first (founder, 2026-12-04)
    s = weather.weather_summary(u)
    assert "ucsb" in s and "set_weather_location" in s and "Do not ask first" in s and "ur at ucsb rn right?" in s
    assert "54" not in s and "Berkeley" not in s
    nowhere = make_user(db, occupation="student", occupation_kind="student", place_id=None, age=20)
    assert weather.weather_line(nowhere) is None and "ask which city" in weather.weather_summary(nowhere)
    theirs = _ucsb(db, weather_lat=34.41, weather_lng=-119.85, weather_place="Santa Barbara")
    assert "Santa Barbara" in weather.weather_line(theirs)
    assert "Berkeley" in weather.weather_line(_cal(db))
    assert "Berkeley" in weather.weather_line(make_user(db, occupation="student"))        # an old row: unchanged


@pytest.mark.parametrize("tool,args,word", [
    ("get_dining_menu", {"hall": "crossroads"}, "dining"),
    ("match_dining_item", {"query": "chicken"}, "dining"),
    ("find_study_space", {}, "librar"),
    ("send_study_room_link", {"room": "moffitt 401"}, "librar"),
    ("send_gym_line_link", {}, "gym"),
    ("send_stat_card", {"kind": "rsf"}, "gym"),
])
def test_a_berkeley_only_tool_says_what_is_missing_and_what_to_do_instead(db, monkeypatch, tool, args, word):
    import agent_tools
    monkeypatch.setitem(agent_tools._HANDLERS, tool, lambda *a, **k: (_ for _ in ()).throw(AssertionError("the Berkeley tool ran")))
    out = agent_tools.dispatch_tool(tool, args, _ucsb(db).id)
    assert out.startswith("not available here") and "ucsb" in out and word in out.lower()
    assert "instead" in out and "in this same turn" in out                    # the next real option, done now: not a dead end
    assert "not a reason to say you can't" in out
    assert "Berkeley" in out


def test_the_same_tools_run_for_a_berkeley_student_and_for_an_old_row(db, monkeypatch):
    import agent_tools
    monkeypatch.setitem(agent_tools._HANDLERS, "get_dining_menu", lambda *a, **k: "ok: menu")
    monkeypatch.setitem(agent_tools._HANDLERS, "send_stat_card", lambda *a, **k: "ok: card")
    assert agent_tools.dispatch_tool("get_dining_menu", {"hall": "crossroads"}, _cal(db).id) == "ok: menu"
    assert agent_tools.dispatch_tool("get_dining_menu", {"hall": "crossroads"}, make_user(db, occupation="student").id) == "ok: menu"
    # the food and week cards are not Berkeley's: they run for everyone
    assert agent_tools.dispatch_tool("send_stat_card", {"kind": "macros"}, _ucsb(db).id) == "ok: card"


def test_flag_off_is_the_old_behaviour_everywhere(db, monkeypatch):
    import agent_tools
    import place_profiles as pp
    from agent_tools import WEB_SEARCH_TOOL
    monkeypatch.setattr(config, "ROLE_PLACE_FIELDS_ENABLED", False)
    monkeypatch.setitem(agent_tools._HANDLERS, "get_dining_menu", lambda *a, **k: "ok: menu")
    u = _ucsb(db)
    assert pp.web_search_tool(u) == WEB_SEARCH_TOOL
    assert agent_tools.dispatch_tool("get_dining_menu", {"hall": "crossroads"}, u.id) == "ok: menu"


def test_saving_a_guessed_city_tells_the_coach_to_check_it(db, monkeypatch):
    import agent_tools
    import weather
    from models import Message
    monkeypatch.setattr(config, "WEATHER_ENABLED", True)
    monkeypatch.setattr(weather, "set_weather_location_for_user", lambda uid, city: city.title())
    u = _ucsb(db)
    db.add(Message(user_id=u.id, direction="in", body="do i need a jacket today", message_type="freeform", channel="imessage"))
    db.commit()
    out = agent_tools.dispatch_tool("set_weather_location", {"city": "santa barbara"}, u.id)
    assert out.startswith("ok:") and "your guess from their school" in out and "ur at ucsb rn right?" in out
    # they said the city themselves: nothing to check
    db.add(Message(user_id=u.id, direction="in", body="im in santa barbara this week", message_type="freeform", channel="imessage"))
    db.commit()
    assert "guess" not in agent_tools.dispatch_tool("set_weather_location", {"city": "Santa Barbara"}, u.id)
    # a Berkeley student or an old row: unchanged wording
    assert "guess" not in agent_tools.dispatch_tool("set_weather_location", {"city": "oakland"}, _cal(db).id)


def test_the_weather_tools_no_longer_tell_everyone_they_default_to_berkeley():
    from agent_tools import GET_WEATHER_TOOL, SET_WEATHER_LOCATION_TOOL
    assert "Everyone defaults to Berkeley" not in SET_WEATHER_LOCATION_TOOL["description"]
    assert "else the Berkeley default" not in GET_WEATHER_TOOL["description"]
