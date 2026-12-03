"""Provider cleaning. These tests do not call Overpass or Open-Meteo."""

from datetime import datetime, timezone

import pytest

from waitwise.providers.http import ProviderError
from waitwise.providers.places import (
    CuratedPlace,
    category_from_tags,
    normalize_element,
    parse_opening_hours,
)
from waitwise.providers.weather import normalize_weather

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def test_weekly_hours_close_unnamed_days_and_accept_24_7():
    parsed = parse_opening_hours("Mo-Fr 09:00-17:00; Sa 10:00-14:00")
    assert parsed.status == "ok"
    assert parsed.hours["monday"] == [["09:00", "17:00"]]
    assert parsed.hours["friday"] == [["09:00", "17:00"]]
    assert parsed.hours["saturday"] == [["10:00", "14:00"]]
    assert parsed.hours["sunday"] == []

    always = parse_opening_hours("24/7")
    assert always.status == "ok"
    assert all(always.hours[day] == [["00:00", "24:00"]] for day in DAYS)


def test_closed_day_is_distinct_from_unknown_hours():
    closed = parse_opening_hours("Mo-Sa 09:00-17:00; Su off")
    assert closed.status == "ok"
    assert closed.hours["sunday"] == []
    assert closed.hours["monday"] == [["09:00", "17:00"]]

    assert parse_opening_hours(None).status == "unknown"
    assert parse_opening_hours(None).hours is None
    assert parse_opening_hours("   ").status == "unknown"


def test_unsupported_hours_stay_unsupported():
    for raw in ("Mo-Fr 09:00-17:00; PH off", "Mo sunrise-sunset", "Mo 22:00-02:00"):
        parsed = parse_opening_hours(raw)
        assert parsed.status == "unsupported"
        assert parsed.hours is None


def test_malformed_place_tags_are_rejected_or_fall_back():
    curated = CuratedPlace("node", 1246390510, "America/Los_Angeles", "Blue Bottle Coffee", "Coffee shop")
    with pytest.raises(ValueError, match="has no tags"):
        normalize_element(curated, {"type": "node", "id": 1246390510, "lat": 37.7, "lon": -122.4, "tags": []})
    with pytest.raises(ValueError, match="has no coordinates"):
        normalize_element(
            curated,
            {"type": "node", "id": 1246390510, "lat": "north", "lon": -122.4, "tags": {"name": "Cafe"}},
        )

    assert category_from_tags({"office": ["government"]}) is None
    place = normalize_element(
        curated,
        {
            "type": "node",
            "id": 1246390510,
            "lat": 37.79,
            "lon": -122.4,
            "tags": {"name": "Blue Bottle Coffee", "office": ["government"], "opening_hours": "Mo-Fr 06:30-17:30"},
        },
    )
    assert place.category == "Coffee shop"
    assert place.hours_status == "ok"
    assert place.opening_hours["sunday"] == []

    unsupported = normalize_element(
        curated,
        {
            "type": "node",
            "id": 1246390510,
            "lat": 37.79,
            "lon": -122.4,
            "tags": {"name": "Blue Bottle Coffee", "amenity": "cafe", "opening_hours": {"raw": "Mo-Fr 09:00-17:00"}},
        },
    )
    assert unsupported.category == "Coffee shop"
    assert unsupported.hours_status == "unsupported"
    assert unsupported.opening_hours is None


def _weather(**overrides):
    current = {
        "time": "2026-12-03T18:00",
        "temperature_2m": 11.8,
        "precipitation": 0,
        "weather_code": 1,
        "wind_speed_10m": 5.5,
    }
    current.update(overrides)
    return {
        "current_units": {
            "temperature_2m": "°C",
            "precipitation": "mm",
            "wind_speed_10m": "km/h",
        },
        "current": current,
    }


def test_valid_weather_observation_is_normalized():
    now = datetime(2026, 12, 3, 18, 30, tzinfo=timezone.utc)
    weather = normalize_weather(_weather(), now=now)
    assert weather.provider == "open-meteo"
    assert weather.observed_at == datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)
    assert weather.temperature_c == 11.8
    assert weather.precipitation_mm == 0
    assert weather.weather_code == 1
    assert weather.wind_speed_kmh == 5.5


def test_invalid_weather_fields_are_rejected():
    now = datetime(2026, 12, 3, 18, 30, tzinfo=timezone.utc)
    with pytest.raises(ProviderError, match="temperature was outside"):
        normalize_weather(_weather(temperature_2m=90), now=now)
    with pytest.raises(ProviderError, match="temperature_c was not a number"):
        normalize_weather(_weather(temperature_2m=True), now=now)
    with pytest.raises(ProviderError, match="weather_code was outside"):
        normalize_weather(_weather(weather_code=200), now=now)
    with pytest.raises(ProviderError, match="did not include a current observation"):
        normalize_weather({"current": []}, now=now)
    payload = _weather()
    payload["current_units"]["temperature_2m"] = "°F"
    with pytest.raises(ProviderError, match="expected °C"):
        normalize_weather(payload, now=now)
