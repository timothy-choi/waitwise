"""Geocoding adapter for a submitted city, neighborhood, or postal code.

The default provider is the public Nominatim search service. Its usage policy
(https://operations.osmfoundation.org/policies/nominatim/) allows at most one
request per second, requires an identifying User-Agent, requires visible
attribution, and requires cached results. Autocomplete and bulk lookup are
forbidden, so this client runs only when a search is submitted. Set
NOMINATIM_URL to point at another Nominatim service without changing code.
Results are © OpenStreetMap contributors, ODbL.
"""

from dataclasses import dataclass
import os
import threading
import time

from waitwise.providers.cache import TtlCache
from waitwise.providers.http import ProviderError, request_json

DEFAULT_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
GEOCODE_RESULT_LIMIT = 5
CACHE_TTL_SECONDS = 600
MIN_INTERVAL_SECONDS = 1.0


@dataclass(frozen=True)
class GeocodeHit:
    """One candidate area. place_id is the provider's stable choice id."""

    place_id: str
    label: str
    region: str | None
    country: str | None
    latitude: float
    longitude: float


def nominatim_url() -> str:
    configured = os.environ.get("NOMINATIM_URL", "").strip()
    return configured or DEFAULT_NOMINATIM_URL


class NominatimGeocoder:
    """Look up a location string. Repeated text is served from the cache."""

    def __init__(self, *, url=None, fetch=None, cache=None, min_interval=MIN_INTERVAL_SECONDS, clock=None):
        self.url = nominatim_url() if url is None else url
        self.fetch = fetch
        self.cache = cache or TtlCache(CACHE_TTL_SECONDS)
        self.min_interval = min_interval
        self._clock = clock or time.monotonic
        self._last_request = None
        self._lock = threading.Lock()

    def geocode(self, query: str) -> list[GeocodeHit]:
        key = " ".join(query.split()).casefold()
        if not key:
            return []
        cached = self.cache.get(key)
        if cached is not None:
            return list(cached)
        payload = self._load(query)
        hits = parse_nominatim_results(payload)
        self.cache.set(key, hits)
        return list(hits)

    def _load(self, query: str):
        if self.fetch is not None:
            return self.fetch(query)
        self._pace()
        return request_json(
            "GET",
            self.url,
            provider="Nominatim",
            params={
                "q": query,
                "format": "jsonv2",
                "addressdetails": "1",
                "limit": str(GEOCODE_RESULT_LIMIT),
            },
            allow_list=True,
        )

    def _pace(self) -> None:
        """Keep live requests at or below one per second for this process."""
        if self.min_interval <= 0:
            return
        with self._lock:
            now = self._clock()
            if self._last_request is not None:
                wait = self.min_interval - (now - self._last_request)
                if wait > 0:
                    time.sleep(wait)
                    now = self._clock()
            self._last_request = now


def parse_nominatim_results(payload) -> list[GeocodeHit]:
    """Turn a Nominatim JSON array into labeled hits. Extra rows are dropped."""
    if not isinstance(payload, list):
        raise ProviderError("Nominatim", "response was not a JSON array")
    hits = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        hit = _hit_from_item(item)
        if hit is None:
            continue
        hits.append(hit)
        if len(hits) >= GEOCODE_RESULT_LIMIT:
            break
    return hits


def _hit_from_item(item: dict) -> GeocodeHit | None:
    place_id = _place_id(item.get("place_id"))
    if place_id is None:
        return None
    latitude, longitude = _coordinates(item.get("lat"), item.get("lon"))
    if latitude is None or longitude is None:
        return None
    label = _clean_text(item.get("display_name"))
    if not label:
        return None
    address = item.get("address") if isinstance(item.get("address"), dict) else {}
    region = _first_text(address, ("state", "region", "state_district", "county"))
    country = _first_text(address, ("country",))
    return GeocodeHit(place_id, label, region, country, latitude, longitude)


def _place_id(value) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return str(value)
    if isinstance(value, str) and value.isdigit() and len(value) <= 20:
        return str(int(value))
    return None


def _coordinates(latitude, longitude) -> tuple[float | None, float | None]:
    try:
        latitude_value = float(latitude)
        longitude_value = float(longitude)
    except (TypeError, ValueError):
        return None, None
    if latitude_value != latitude_value or longitude_value != longitude_value:
        return None, None
    if not (-90 <= latitude_value <= 90 and -180 <= longitude_value <= 180):
        return None, None
    return latitude_value, longitude_value


def _first_text(address: dict, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        text = _clean_text(address.get(key))
        if text:
            return text
    return None


def _clean_text(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())
