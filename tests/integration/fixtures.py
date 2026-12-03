"""Deterministic provider payloads for one curated place and its neighbors."""

from datetime import datetime, timezone

from waitwise.providers.places import CURATED_PLACES
from waitwise.providers.weather import NormalizedWeather

OPENING_HOURS = "Mo-Su 17:00-22:00"
AMENITY = {
    "Coffee shop": "cafe",
    "Restaurant": "restaurant",
    "Government office": "townhall",
    "Clinic": "clinic",
}


def curated_elements():
    elements = {}
    for place in CURATED_PLACES:
        element = {
            "type": place.osm_type,
            "id": place.osm_id,
            "lat": 37.78,
            "lon": -122.41,
            "tags": {
                "name": place.fallback_name,
                "amenity": AMENITY[place.fallback_category],
                "opening_hours": OPENING_HOURS,
            },
        }
        if place.osm_type == "way":
            element["center"] = {"lat": 37.78, "lon": -122.41}
        elements[place.provider_id] = element
    return elements


def weather_reading():
    return NormalizedWeather(
        provider="open-meteo",
        observed_at=datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc),
        temperature_c=11.5,
        precipitation_mm=0.0,
        weather_code=1,
        wind_speed_kmh=8.0,
    )
