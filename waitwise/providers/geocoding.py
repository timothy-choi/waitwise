"""Geocoding adapter for a submitted city, neighborhood, or postal code.

Location search stays off until a deployment selects a provider. Set
GEOCODER_PROVIDER=locationiq and LOCATIONIQ_API_KEY to use LocationIQ, or
set NOMINATIM_URL to keep the Nominatim adapter for an explicit deployment.
There is no implicit public URL. The LocationIQ key stays in the request
from this server and is not written to logs or error text. The public
Nominatim service (https://operations.osmfoundation.org/policies/nominatim/)
allows at most one request per second. When that host is selected, every
Nominatim instance in this process shares that limit. Autocomplete and bulk
lookup are forbidden, so a client runs only when a search is submitted.
Venue data remains © OpenStreetMap contributors, ODbL. LocationIQ results
are credited with a Search by LocationIQ.com link.
"""

from dataclasses import dataclass
import os
import threading
import time
from urllib.parse import urlsplit

from waitwise.providers.cache import TtlCache
from waitwise.providers.http import ProviderError, request_json

PUBLIC_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
PUBLIC_NOMINATIM_HOST = "nominatim.openstreetmap.org"
LOCATIONIQ_URL = "https://us1.locationiq.com/v1/search"
LOCATIONIQ_ATTRIBUTION_LABEL = "Search by LocationIQ.com"
LOCATIONIQ_ATTRIBUTION_URL = "https://locationiq.com"
GEOCODE_RESULT_LIMIT = 5
CACHE_TTL_SECONDS = 600
MIN_INTERVAL_SECONDS = 1.0
_public_pacing = {"last": None, "lock": threading.Lock()}


@dataclass(frozen=True)
class GeocodeHit:
    """One candidate area. place_id is the provider's stable choice id."""

    place_id: str
    label: str
    region: str | None
    country: str | None
    latitude: float
    longitude: float


class GeocoderNotConfigured(Exception):
    """No geocoder is selected, or the selected provider is missing its setting."""


def nominatim_url() -> str:
    """Return the configured search URL, or an empty string when unset."""
    return os.environ.get("NOMINATIM_URL", "").strip()


def locationiq_api_key() -> str:
    """Return the server-side LocationIQ key, or an empty string when unset."""
    return os.environ.get("LOCATIONIQ_API_KEY", "").strip()


def geocoder_from_environment():
    """Build the configured geocoder. An unset provider does not call the network."""
    provider = os.environ.get("GEOCODER_PROVIDER", "").strip().casefold()
    if provider == "locationiq":
        return LocationIQGeocoder()
    if provider in {"", "nominatim"}:
        return NominatimGeocoder()
    return NominatimGeocoder(url="")


def is_public_nominatim(url: str) -> bool:
    """True when the URL points at the public Nominatim host."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme in {"http", "https"} and host == PUBLIC_NOMINATIM_HOST


class NominatimGeocoder:
    """Look up a location string. Repeated text is served from the cache."""

    def __init__(self, *, url=None, fetch=None, cache=None, min_interval=MIN_INTERVAL_SECONDS, clock=None):
        self.url = nominatim_url() if url is None else url
        self.fetch = fetch
        self.cache = cache or TtlCache(CACHE_TTL_SECONDS)
        self.min_interval = min_interval
        self._clock = clock or time.monotonic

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
        if not self.url:
            raise GeocoderNotConfigured(
                "Location search needs NOMINATIM_URL set to a Nominatim-compatible search URL."
            )
        if is_public_nominatim(self.url):
            _pace_public_nominatim(self._clock, self.min_interval)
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


class LocationIQGeocoder:
    """Look up a location through LocationIQ. The key stays on the server."""

    attribution_label = LOCATIONIQ_ATTRIBUTION_LABEL
    attribution_url = LOCATIONIQ_ATTRIBUTION_URL

    def __init__(self, *, api_key=None, fetch=None, cache=None):
        self.api_key = locationiq_api_key() if api_key is None else api_key
        self.fetch = fetch
        self.cache = cache or TtlCache(CACHE_TTL_SECONDS)
        self.url = LOCATIONIQ_URL

    def geocode(self, query: str) -> list[GeocodeHit]:
        key = " ".join(query.split()).casefold()
        if not key:
            return []
        cached = self.cache.get(key)
        if cached is not None:
            return list(cached)
        payload = self._load(query)
        hits = parse_locationiq_results(payload)
        self.cache.set(key, hits)
        return list(hits)

    def _load(self, query: str):
        if self.fetch is not None:
            return self.fetch(query)
        if not self.api_key:
            raise GeocoderNotConfigured(
                "Location search needs LOCATIONIQ_API_KEY when GEOCODER_PROVIDER is locationiq."
            )
        return request_json(
            "GET",
            self.url,
            provider="LocationIQ",
            params={
                "key": self.api_key,
                "q": query,
                "format": "json",
                "addressdetails": "1",
                "limit": str(GEOCODE_RESULT_LIMIT),
            },
            allow_list=True,
            empty_status_codes=(404,),
            redact=(self.api_key,),
        )


def parse_locationiq_results(payload) -> list[GeocodeHit]:
    """Parse a LocationIQ search body with the Nominatim result parser."""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, str) and "unable to geocode" in error.casefold():
            return []
        raise ProviderError("LocationIQ", "response was not a JSON array")
    try:
        return parse_nominatim_results(payload)
    except ProviderError:
        raise ProviderError("LocationIQ", "response was not a JSON array") from None


def _pace_public_nominatim(clock, min_interval: float) -> None:
    """Keep public Nominatim requests at one per second for every instance.

    The lock and last-request time are shared by every NominatimGeocoder in
    this process. The Procfile runs one web worker, so that covers the app.
    """
    if min_interval <= 0:
        return
    with _public_pacing["lock"]:
        now = clock()
        last = _public_pacing["last"]
        if last is not None:
            wait = min_interval - (now - last)
            if wait > 0:
                time.sleep(wait)
                now = clock()
                if now < last + min_interval:
                    now = last + min_interval
        _public_pacing["last"] = now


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
