"""Production provider clients used by the collector.

Tests can pass another object with the same methods. The command-line
collector constructs these clients, so it still calls Overpass and Open-Meteo.
"""

from waitwise.providers.places import fetch_elements
from waitwise.providers.weather import fetch_current_weather


class PlacesClient:
    """Fetch curated OpenStreetMap elements."""

    def fetch_elements(self, places):
        return fetch_elements(places)


class WeatherClient:
    """Fetch one current Open-Meteo observation."""

    def fetch_current_weather(self, latitude: float, longitude: float):
        return fetch_current_weather(latitude, longitude)
