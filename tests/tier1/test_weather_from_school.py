"""The weather follows the school on file when no city is (build plan step 1.4, "weather follows the person").

Production, 2026-12-05: Grace is at NYU with no city saved, so there was no forecast for her. Her morning text
got its weather from a web search ("New York City weather today"), every morning, and it missed that day's rain.

With WEATHER_FROM_SCHOOL_ENABLED a school on file that is in the table gives the forecast its city, said to the
coach as a guess from their school. A saved city always wins. An unknown school, or no school, is as before.
"""
from __future__ import annotations

import json
import os

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    import weather
    monkeypatch.setattr(config, "WEATHER_FROM_SCHOOL_ENABLED", True)
    monkeypatch.setattr(config, "WEATHER_ENABLED", True)
    seen = []
    monkeypatch.setattr(weather, "get_forecast", lambda lat, lng: (seen.append((lat, lng)) or
                        {"temp_f": 56, "high_f": 65, "low_f": 45, "code": 61, "precip": 0.1, "is_rain": True, "is_snow": False,
                         "description": "light rain", "days": []}))
    return seen


def _student(db, school, **over):
    kw = dict(onboarding_step=3, occupation_kind=None, place_id=None, school=school, occupation=f"student at {school}")
    kw.update(over)
    return make_user(db, **kw)


@pytest.mark.parametrize("text,city", [
    ("nyu", "New York"), ("NYU", "New York"), ("New York University", "New York"),
    ("UCSD", "San Diego"), ("ucsb", "Santa Barbara"), ("harvey mudd college", "Claremont"),
    ("UC Merced", "Merced"), ("student at ucla", "Los Angeles"), ("mit", "Cambridge"),
])
def test_a_school_in_the_table_gives_its_city(text, city):
    import place_profiles
    assert place_profiles.school_city(text)["city"] == city


@pytest.mark.parametrize("text", ["SECA", "", None, "community college", "permit school", "summit high",
                                  "commit", "price school"])                       # "mit" and "rice" only as the whole text
def test_an_unknown_school_gives_nothing(text):
    import place_profiles
    assert place_profiles.school_city(text) is None


def test_the_morning_line_and_the_answer_use_the_schools_city_and_say_it_is_a_guess(db, _on):
    import weather
    u = _student(db, "nyu")
    assert weather.has_location(u) is True
    line = weather.weather_line(u)
    assert "56°" in line and "New York" in line
    assert _on[-1] == (40.73, -74.0)
    said = weather.weather_summary(u)
    assert "New York" in said and "guess from their school" in said and "set_weather_location" in said


def test_a_saved_city_always_wins(db, _on):
    import weather
    u = _student(db, "nyu", weather_lat=34.05, weather_lng=-118.24, weather_place="Los Angeles, California")
    assert "Los Angeles" in weather.weather_line(u) and _on[-1] == (34.05, -118.24)


def test_berkeley_and_unknown_schools_are_as_before(db, _on):
    import weather
    here = _student(db, "uc berkeley")
    assert "Berkeley" in weather.weather_line(here)
    unknown = _student(db, "SECA", phone="+15550012002")
    assert weather.has_location(unknown) is False and weather.weather_line(unknown) is None


def test_switched_off_there_is_no_forecast_for_them(db, monkeypatch):
    import weather
    monkeypatch.setattr(config, "WEATHER_FROM_SCHOOL_ENABLED", False)
    u = _student(db, "nyu")
    assert weather.has_location(u) is False and weather.weather_line(u) is None


def test_the_table_is_data_only_and_well_formed():
    import place_profiles
    path = os.path.join(os.path.dirname(place_profiles.__file__), "profiles", "schools.json")
    rows = json.load(open(path))["schools"]
    assert len(rows) >= 40
    seen = set()
    for r in rows:
        assert set(r) == {"name", "city", "lat", "lng", "aliases", "exact"}, r
        assert 24 < r["lat"] < 50 and -125 < r["lng"] < -66, r
        for a in r["aliases"] + r["exact"]:
            assert a == a.lower() and a not in seen, a
            seen.add(a)
        assert all(len(a) >= 4 or a in ("nyu", "ucm", "ucd", "uci", "ucr") for a in r["aliases"]), r["aliases"]   # short ones are exact-only


@pytest.mark.parametrize("text", [
    "Cornell College", "Northeastern Illinois University", "Texas A&M Corpus Christi", "Penn State Harrisburg",
    "Northwestern State", "University of North Carolina at Charlotte", "University of Washington Tacoma",
    "Emory & Henry College", "Georgetown College", "Duke Kunshan", "University of Michigan Dearborn",
    "Princeton Theological Seminary", "Stanford Online High School",
])
def test_a_different_school_with_a_known_name_in_it_gives_nothing(text):
    """Independent review, 2026-12-05: one-word aliases matched other schools, and a wrong city's forecast is worse
    than none."""
    import place_profiles
    assert place_profiles.school_city(text) is None


@pytest.mark.parametrize("text,city", [
    ("Cornell University", "Ithaca"), ("student at Cornell", "Ithaca"), ("Harvard College", "Cambridge"),
    ("The Ohio State University", "Columbus"), ("University of North Carolina at Chapel Hill", "Chapel Hill"),
    ("University of Illinois Urbana-Champaign", "Champaign"), ("Texas A&M University", "College Station"),
    ("Pomona College", "Claremont"), ("junior at Northeastern University", "Boston"), ("Duke 2028", "Durham"),
])
def test_the_usual_ways_of_writing_a_school_still_work(text, city):
    import place_profiles
    row = place_profiles.school_city(text)
    assert row is not None and row["city"] == city


def test_away_from_school_there_is_no_guess(db, monkeypatch):
    import person
    import weather
    u = _student(db, "NYU")
    assert weather._school_guess(u)["city"] == "New York"
    monkeypatch.setattr(person, "away", lambda user: True)
    assert weather._school_guess(u) is None and weather.has_location(u) is False

