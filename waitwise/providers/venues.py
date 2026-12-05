"""Nearby OpenStreetMap venues through a bounded Overpass query.

The public overpass-api.de instance asks interactive websites to keep use
small, and its policy can change. WAITWISE_OVERPASS_URLS switches interpreters
without a code change. Each search is one cached query: 1500 meters, at most
20 venues, a 25-second query timeout, and the collector's 1 MB response cap.
Venue facts stay © OpenStreetMap contributors, ODbL.
"""

import os

from waitwise.providers.cache import TtlCache
from waitwise.providers.http import ProviderError, request_json
from waitwise.providers.places import (
    ATTRIBUTION,
    OSM_TYPES,
    PROVIDER,
    NormalizedPlace,
    OpeningHoursParse,
    _coordinates,
    category_from_tags,
    overpass_urls,
    parse_opening_hours,
    valid_time_zone,
)

SEARCH_RADIUS_METERS = 1500
MAX_RADIUS_METERS = 1500
MAX_NEARBY_VENUES = 20
CACHE_TTL_SECONDS = 600
NEARBY_AMENITIES = (
    "cafe",
    "restaurant",
    "fast_food",
    "clinic",
    "doctors",
    "pharmacy",
    "bank",
    "library",
)


def configured_radius() -> int:
    return _bounded_setting("WAITWISE_SEARCH_RADIUS_METERS", SEARCH_RADIUS_METERS, MAX_RADIUS_METERS)


def configured_venue_limit() -> int:
    return _bounded_setting("WAITWISE_NEARBY_VENUE_LIMIT", MAX_NEARBY_VENUES, MAX_NEARBY_VENUES)


class OverpassVenueSource:
    """Fetch nearby venue elements. Repeated coordinates use the cache."""

    def __init__(self, *, urls=None, fetch=None, cache=None, radius=None, limit=None):
        self.urls = overpass_urls() if urls is None else tuple(urls)
        self.fetch = fetch
        self.cache = cache or TtlCache(CACHE_TTL_SECONDS)
        self.radius = configured_radius() if radius is None else _clamp(radius, MAX_RADIUS_METERS, "radius")
        self.limit = configured_venue_limit() if limit is None else _clamp(limit, MAX_NEARBY_VENUES, "limit")

    def nearby(self, latitude: float, longitude: float) -> list[dict]:
        key = (round(float(latitude), 3), round(float(longitude), 3), self.radius, self.limit)
        cached = self.cache.get(key)
        if cached is not None:
            return [dict(element) for element in cached]
        query = build_nearby_query(latitude, longitude, self.radius, self.limit)
        payload = self._load(query)
        elements = elements_from_payload(payload, self.limit)
        self.cache.set(key, elements)
        return [dict(element) for element in elements]

    def _load(self, query: str) -> dict:
        if self.fetch is not None:
            payload = self.fetch(query)
            if not isinstance(payload, dict):
                raise ProviderError("Overpass", "response was not a JSON object")
            return payload
        failures = []
        for url in self.urls:
            try:
                return request_json("POST", url, provider="Overpass", data={"data": query})
            except ProviderError as exc:
                failures.append(f"{url} ({exc})")
        raise ProviderError("Overpass", "every endpoint failed: " + "; ".join(failures))


def build_nearby_query(latitude: float, longitude: float, radius: int, limit: int) -> str:
    """Build one around() query. The radius and the result count are capped."""
    latitude_value = _coordinate(latitude, -90, 90, "latitude")
    longitude_value = _coordinate(longitude, -180, 180, "longitude")
    radius_value = _clamp(radius, MAX_RADIUS_METERS, "radius")
    limit_value = _clamp(limit, MAX_NEARBY_VENUES, "limit")
    amenities = "|".join(NEARBY_AMENITIES)
    return (
        "[out:json][timeout:25];\n"
        "(\n"
        f'  node["amenity"~"^({amenities})$"](around:{radius_value},{latitude_value},{longitude_value});\n'
        f'  way["amenity"~"^({amenities})$"](around:{radius_value},{latitude_value},{longitude_value});\n'
        ");\n"
        f"out tags center {limit_value};"
    )


def elements_from_payload(payload: dict, limit: int) -> list[dict]:
    if not isinstance(payload, dict):
        raise ProviderError("Overpass", "response was not a JSON object")
    elements = payload.get("elements")
    if not isinstance(elements, list):
        remark = payload.get("remark")
        message = remark.strip() if isinstance(remark, str) and remark.strip() else "response did not include elements"
        raise ProviderError("Overpass", message)
    found = []
    cap = _clamp(limit, MAX_NEARBY_VENUES, "limit")
    for element in elements:
        if isinstance(element, dict):
            found.append(element)
        if len(found) >= cap:
            break
    return found


def normalize_discovered(element: dict, time_zone: str) -> NormalizedPlace:
    """Validate one nearby element. Raises ValueError when it should not be saved."""
    kind = element.get("type")
    osm_id = element.get("id")
    if kind not in OSM_TYPES or not isinstance(osm_id, int) or isinstance(osm_id, bool) or osm_id <= 0:
        raise ValueError("nearby element has no usable id")
    provider_id = f"{kind}/{osm_id}"
    tags = element.get("tags")
    if not isinstance(tags, dict):
        raise ValueError(f"{provider_id} has no tags")

    name = _clean_text(tags.get("name"))
    if not name or len(name) > 200:
        raise ValueError(f"{provider_id} has no usable name")
    category = category_from_tags(tags)
    if not category or len(category) > 80:
        raise ValueError(f"{provider_id} has no usable category")
    if not valid_time_zone(time_zone) or len(time_zone) > 64:
        raise ValueError(f"{provider_id} has no usable time zone")

    latitude, longitude = _coordinates(element)
    if latitude is None or longitude is None:
        raise ValueError(f"{provider_id} has no coordinates")

    raw_hours = tags.get("opening_hours")
    if raw_hours is None:
        hours_parse = OpeningHoursParse("unknown")
        raw_text = None
    elif isinstance(raw_hours, str):
        hours_parse = parse_opening_hours(raw_hours)
        raw_text = raw_hours.strip() or None
    else:
        hours_parse = OpeningHoursParse("unsupported")
        raw_text = None

    return NormalizedPlace(
        provider=PROVIDER,
        provider_id=provider_id,
        slug=f"osm-{kind}-{osm_id}",
        name=name,
        category=category,
        time_zone=time_zone,
        latitude=latitude,
        longitude=longitude,
        hours_status=hours_parse.status,
        opening_hours=hours_parse.hours,
        metadata={
            "provider": PROVIDER,
            "osm_type": kind,
            "osm_id": osm_id,
            "attribution": ATTRIBUTION,
            "source_url": f"https://www.openstreetmap.org/{kind}/{osm_id}",
            "opening_hours_raw": raw_text,
            "opening_hours_status": hours_parse.status,
        },
    )


def _bounded_setting(name: str, default: int, maximum: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    if value < 1:
        return default
    return min(value, maximum)


def _clamp(value, maximum: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be a whole number")
    if value < 1 or value > maximum:
        raise ValueError(f"{label} is outside the allowed range")
    return value


def _coordinate(value, low: float, high: float, label: str) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} is not a coordinate") from exc
    if number != number or not (low <= number <= high):
        raise ValueError(f"{label} is outside the allowed range")
    return f"{number:.6f}"


def _clean_text(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())
