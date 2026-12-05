"""OpenStreetMap place references and a small weekly opening-hours subset.

Place facts are fetched from the public Overpass API. They belong to
OpenStreetMap contributors and are used here under the Open Database License.
https://www.openstreetmap.org/copyright
https://overpass-api.de/

Supported opening hours, stored like the seed data as a day-to-spans object:
- 24/7
- Rules separated by semicolons
- Days Mo, Tu, We, Th, Fr, Sa, Su, including lists (Fr,Sa) and ranges (Mo-Fr).
  A range may wrap the week (Fr-Mo).
- Clock times HH:MM-HH:MM. 24:00 is allowed only as an end time.
- Several same-day spans separated by commas
- off, which closes the named days
- Days not named by a successful parse are closed (an empty list)

Anything else is unsupported. Examples: public holidays, months, weeks,
sunrise or sunset, comments, and a range that crosses midnight. A missing or
blank opening_hours tag is unknown, which is different from a closed day.
The collector keeps the last parsed week when a refresh is unsupported.
"""

from dataclasses import dataclass
import os
import re
from collections.abc import Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from waitwise.providers.http import ProviderError, request_json

# Public Overpass interpreters. The collector tries the next one when an
# earlier instance times out, rate-limits, or returns an invalid response.
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
)


def overpass_urls() -> tuple[str, ...]:
    """Interpreters for this process. WAITWISE_OVERPASS_URLS overrides the default.

    A comma-separated list switches the provider without a code change. Blank
    entries are ignored. An empty override keeps the two public interpreters.
    """
    raw = os.environ.get("WAITWISE_OVERPASS_URLS", "")
    urls = tuple(part.strip() for part in raw.split(",") if part.strip())
    return urls or OVERPASS_URLS
PROVIDER = "openstreetmap"
ATTRIBUTION = "© OpenStreetMap contributors, ODbL"
OSM_TYPES = ("node", "way", "relation")
DAY_TOKENS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
DAY_NAMES = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
TOKEN_INDEX = {token: index for index, token in enumerate(DAY_TOKENS)}
AMENITY_CATEGORIES = {
    "cafe": "Coffee shop",
    "restaurant": "Restaurant",
    "fast_food": "Restaurant",
    "clinic": "Clinic",
    "doctors": "Clinic",
    "pharmacy": "Pharmacy",
    "bank": "Bank",
    "library": "Library",
    "townhall": "Government office",
    "courthouse": "Government office",
    "post_office": "Government office",
}
_RULE_RE = re.compile(r"^([A-Za-z,\-]+) (off|[0-9:,\-]+)$")
_CLOCK_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


@dataclass(frozen=True)
class CuratedPlace:
    """One real OSM object the collector is allowed to refresh."""

    osm_type: str
    osm_id: int
    time_zone: str
    fallback_name: str
    fallback_category: str

    @property
    def provider_id(self) -> str:
        return f"{self.osm_type}/{self.osm_id}"


@dataclass(frozen=True)
class OpeningHoursParse:
    """status is unknown, unsupported, or ok. hours is set only when status is ok."""

    status: str
    hours: dict | None = None


@dataclass(frozen=True)
class NormalizedPlace:
    provider: str
    provider_id: str
    slug: str
    name: str
    category: str
    time_zone: str
    latitude: float
    longitude: float
    hours_status: str
    opening_hours: dict | None
    metadata: dict


# Chosen because each object has weekly hours in the supported subset.
# The time zone is used only when the OSM element does not carry a valid one.
CURATED_PLACES = (
    CuratedPlace("node", 1246390510, "America/Los_Angeles", "Blue Bottle Coffee", "Coffee shop"),
    CuratedPlace("node", 4354834795, "America/Los_Angeles", "Pike Place Chowder", "Restaurant"),
    CuratedPlace("way", 111557287, "America/Los_Angeles", "Seattle City Hall", "Government office"),
    CuratedPlace("node", 13520265801, "America/Los_Angeles", "One Medical", "Clinic"),
)


def valid_time_zone(name: str) -> bool:
    if not name:
        return False
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return False
    return True


def parse_opening_hours(raw: str | None) -> OpeningHoursParse:
    """Parse the supported weekly subset. Unknown and unsupported stay distinct."""
    if raw is None:
        return OpeningHoursParse("unknown")
    text = " ".join(str(raw).split())
    if text == "":
        return OpeningHoursParse("unknown")
    if text == "24/7":
        return OpeningHoursParse("ok", {day: [["00:00", "24:00"]] for day in DAY_NAMES})
    if re.search(r"[^A-Za-z0-9:;, \-]", text):
        return OpeningHoursParse("unsupported")

    compact = re.sub(r"\s*([;,])\s*", r"\1", text)
    hours = {day: [] for day in DAY_NAMES}
    for rule in compact.split(";"):
        parsed = _parse_rule(rule)
        if parsed is None:
            return OpeningHoursParse("unsupported")
        day_names, spans = parsed
        for day in day_names:
            hours[day] = [] if spans is None else [list(span) for span in spans]
    return OpeningHoursParse("ok", hours)


def build_overpass_query(places: Sequence[CuratedPlace]) -> str:
    grouped = {kind: [] for kind in OSM_TYPES}
    seen = set()
    for place in places:
        if place.osm_type not in grouped:
            raise ValueError(f"Unsupported OSM type {place.osm_type}")
        if not isinstance(place.osm_id, int) or isinstance(place.osm_id, bool) or place.osm_id <= 0:
            raise ValueError(f"Unsupported OSM id {place.osm_id}")
        if place.provider_id in seen:
            raise ValueError(f"Duplicate curated place {place.provider_id}")
        if not valid_time_zone(place.time_zone):
            raise ValueError(f"Invalid curated time zone for {place.provider_id}")
        seen.add(place.provider_id)
        grouped[place.osm_type].append(str(place.osm_id))

    lines = [f"  {kind}(id:{','.join(ids)});" for kind in OSM_TYPES if (ids := grouped[kind])]
    body = "\n".join(lines)
    return f"[out:json][timeout:25];\n(\n{body}\n);\nout tags center;"


def fetch_elements(places: Sequence[CuratedPlace] | None = None) -> tuple[dict[str, dict], str, list[str]]:
    """Fetch the curated objects from the first Overpass instance that answers.

    Returns the elements keyed by provider id, the URL that answered, and any
    earlier endpoint failures. A missing id is left out of the dict so the
    caller can keep that place's previously saved row. If every endpoint fails,
    this raises ProviderError and the caller leaves stored rows unchanged.
    """
    curated = CURATED_PLACES if places is None else places
    query = build_overpass_query(curated)
    failures = []
    for url in overpass_urls():
        try:
            payload = request_json("POST", url, provider="Overpass", data={"data": query})
            found = _index_elements(payload, curated)
        except ProviderError as exc:
            failures.append(f"{url} ({exc})")
            continue
        if not found:
            failures.append(f"{url} (no curated elements)")
            continue
        return found, url, failures

    raise ProviderError("Overpass", "every endpoint failed: " + "; ".join(failures))


def _index_elements(payload: dict, curated: Sequence[CuratedPlace]) -> dict[str, dict]:
    remark = payload.get("remark")
    elements = payload.get("elements")
    if not isinstance(elements, list):
        message = remark.strip() if isinstance(remark, str) and remark.strip() else "response did not include elements"
        raise ProviderError("Overpass", message)
    if len(elements) > 20:
        raise ProviderError("Overpass", "response included more elements than the curated set")
    if isinstance(remark, str) and remark.strip() and not elements:
        raise ProviderError("Overpass", remark.strip())

    found = {}
    allowed = {place.provider_id for place in curated}
    for element in elements:
        if not isinstance(element, dict):
            continue
        kind = element.get("type")
        osm_id = element.get("id")
        if kind not in OSM_TYPES or not isinstance(osm_id, int) or isinstance(osm_id, bool):
            continue
        provider_id = f"{kind}/{osm_id}"
        if provider_id in allowed:
            found[provider_id] = element
    return found


def normalize_element(curated: CuratedPlace, element: dict) -> NormalizedPlace:
    """Validate one Overpass element. Raises ValueError when it should not be saved."""
    if element.get("type") != curated.osm_type or element.get("id") != curated.osm_id:
        raise ValueError(f"{curated.provider_id} does not match the Overpass element")

    tags = element.get("tags")
    if not isinstance(tags, dict):
        raise ValueError(f"{curated.provider_id} has no tags")

    name = _clean_text(tags.get("name")) or curated.fallback_name
    if not name or len(name) > 200:
        raise ValueError(f"{curated.provider_id} has no usable name")

    category = category_from_tags(tags) or curated.fallback_category
    if not category or len(category) > 80:
        raise ValueError(f"{curated.provider_id} has no usable category")

    zone = _clean_text(tags.get("timezone"))
    if not valid_time_zone(zone):
        zone = curated.time_zone
    if not valid_time_zone(zone) or len(zone) > 64:
        raise ValueError(f"{curated.provider_id} has no usable time zone")

    latitude, longitude = _coordinates(element)
    if latitude is None or longitude is None:
        raise ValueError(f"{curated.provider_id} has no coordinates")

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
        provider_id=curated.provider_id,
        slug=f"osm-{curated.osm_type}-{curated.osm_id}",
        name=name,
        category=category,
        time_zone=zone,
        latitude=latitude,
        longitude=longitude,
        hours_status=hours_parse.status,
        opening_hours=hours_parse.hours,
        metadata={
            "provider": PROVIDER,
            "osm_type": curated.osm_type,
            "osm_id": curated.osm_id,
            "attribution": ATTRIBUTION,
            "source_url": f"https://www.openstreetmap.org/{curated.osm_type}/{curated.osm_id}",
            "opening_hours_raw": raw_text,
            "opening_hours_status": hours_parse.status,
        },
    )


def category_from_tags(tags: dict) -> str | None:
    amenity = tags.get("amenity")
    if isinstance(amenity, str) and amenity in AMENITY_CATEGORIES:
        return AMENITY_CATEGORIES[amenity]
    office = tags.get("office")
    if isinstance(office, str) and office in {"government", "government_office"}:
        return "Government office"
    return None


def _parse_rule(rule: str):
    match = _RULE_RE.fullmatch(rule)
    if match is None:
        return None
    day_names = _parse_days(match.group(1))
    if day_names is None:
        return None
    rest = match.group(2)
    if rest == "off":
        return day_names, None
    spans = _parse_spans(rest)
    if spans is None:
        return None
    return day_names, spans


def _parse_days(spec: str) -> list[str] | None:
    names = []
    for part in spec.split(","):
        if not part:
            return None
        if "-" in part:
            start, end, *extra = part.split("-")
            if extra or start not in TOKEN_INDEX or end not in TOKEN_INDEX:
                return None
            start_index = TOKEN_INDEX[start]
            end_index = TOKEN_INDEX[end]
            if start_index <= end_index:
                tokens = DAY_TOKENS[start_index : end_index + 1]
            else:
                tokens = DAY_TOKENS[start_index:] + DAY_TOKENS[: end_index + 1]
        else:
            if part not in TOKEN_INDEX:
                return None
            tokens = (part,)
        for token in tokens:
            name = DAY_NAMES[TOKEN_INDEX[token]]
            if name not in names:
                names.append(name)
    return names or None


def _parse_spans(text: str) -> list[list[str]] | None:
    spans = []
    for part in text.split(","):
        if part.count("-") != 1:
            return None
        start, end = part.split("-")
        start_minutes = _clock_minutes(start, allow_24=False)
        end_minutes = _clock_minutes(end, allow_24=True)
        if start_minutes is None or end_minutes is None or end_minutes <= start_minutes:
            return None
        spans.append([start, end])
    ordered = sorted(spans, key=lambda span: span[0])
    for previous, following in zip(ordered, ordered[1:]):
        if following[0] < previous[1]:
            return None
    return ordered


def _clock_minutes(value: str, *, allow_24: bool) -> int | None:
    if value == "24:00":
        return 24 * 60 if allow_24 else None
    if _CLOCK_RE.fullmatch(value) is None:
        return None
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def _coordinates(element: dict) -> tuple[float | None, float | None]:
    latitude = element.get("lat")
    longitude = element.get("lon")
    if latitude is None or longitude is None:
        center = element.get("center")
        if isinstance(center, dict):
            latitude = center.get("lat")
            longitude = center.get("lon")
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


def _clean_text(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())
