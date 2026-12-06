"""Save nearby venues for one submitted location.

Geocoding and the venue search run only after a location is submitted.
The same OpenStreetMap provider and provider id keep one place row, so a
later search leaves that place id and its wait reports in place. Fictional
demo rows are not updated. A provider failure returns a status the page can
show, and does not remove saved places.
"""

import math
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from waitwise.collector import upsert_place
from waitwise.models import Place
from waitwise.providers.geocoding import GeocodeHit, GeocoderNotConfigured
from waitwise.providers.http import ProviderError
from waitwise.providers.venues import normalize_discovered

LOCATION_LIMIT = 120


@dataclass
class AreaSearch:
    """The homepage state after reading the query string."""

    status: str
    location: str
    area_label: str | None
    choice_id: str
    choices: list[GeocodeHit]
    places: list
    name_query: str
    venue_count: int
    attribution_label: str | None = None
    attribution_url: str | None = None


def services_for(app):
    """Return the geocoder, venue source, and time-zone resolver for this app.

    Tests replace any of the three on app.extensions before a request. The
    first real request builds the configured geocoder, Overpass, and
    timezonefinder adapters and keeps them for later requests.
    """
    geocoder = app.extensions.get("geocoder")
    if geocoder is None:
        from waitwise.providers.geocoding import geocoder_from_environment

        geocoder = app.extensions["geocoder"] = geocoder_from_environment()
    venues = app.extensions.get("venue_source")
    if venues is None:
        from waitwise.providers.venues import OverpassVenueSource

        venues = app.extensions["venue_source"] = OverpassVenueSource()
    zones = app.extensions.get("time_zone_resolver")
    if zones is None:
        from waitwise.providers.timezones import TimeZoneResolver

        zones = app.extensions["time_zone_resolver"] = TimeZoneResolver()
    return geocoder, venues, zones


def search_area(session, *, location: str, choice_id: str, name_query: str, geocoder, venues, time_zones) -> AreaSearch:
    """Geocode a submitted location and upsert the nearby venues."""
    location_text = clean_text(location, LOCATION_LIMIT)
    name_text = clean_text(name_query, LOCATION_LIMIT)
    choice_text = _choice_id(choice_id)
    if not location_text:
        return AreaSearch("form", "", None, "", [], [], "", 0)

    try:
        hits = list(geocoder.geocode(location_text))
    except GeocoderNotConfigured:
        return AreaSearch("unconfigured", location_text, None, "", [], [], name_text, 0)
    except ProviderError:
        return AreaSearch("unavailable", location_text, None, "", [], [], name_text, 0)
    if not hits:
        return _credit(AreaSearch("unknown", location_text, None, "", [], [], name_text, 0), geocoder)

    selected = _selected_hit(hits, choice_text)
    if selected is None:
        return _credit(AreaSearch("choices", location_text, None, "", hits, [], name_text, 0), geocoder)

    try:
        elements = list(venues.nearby(selected.latitude, selected.longitude))
    except ProviderError:
        return _credit(
            AreaSearch(
                "unavailable",
                location_text,
                selected.label,
                selected.place_id,
                [],
                [],
                name_text,
                0,
            ),
            geocoder,
        )

    records = _records_from_elements(elements, time_zones)
    saved_ids = _save_records(session, records)
    places = _places_for_ids(session, saved_ids, name_text)
    if not saved_ids:
        status = "empty"
    elif not places:
        status = "filtered"
    else:
        status = "results"
    return _credit(
        AreaSearch(
            status,
            location_text,
            selected.label,
            selected.place_id,
            [],
            places,
            name_text,
            len(saved_ids),
        ),
        geocoder,
    )


def search_coordinates(session, *, latitude, longitude, venues, time_zones) -> AreaSearch:
    """Discover venues around a visitor point without geocoding or storing that point."""
    parsed = parse_visitor_coordinates(latitude, longitude)
    if parsed is None:
        return AreaSearch("invalid", "", None, "", [], [], "", 0)
    latitude_value, longitude_value = parsed
    try:
        elements = list(venues.nearby(latitude_value, longitude_value))
    except ProviderError:
        return AreaSearch("unavailable", "", "your location", "", [], [], "", 0)
    records = _records_from_elements(elements, time_zones)
    saved_ids = _save_records(session, records)
    places = _places_for_ids(session, saved_ids, "")
    status = "results" if places else "empty"
    return AreaSearch(status, "", "your location", "", [], places, "", len(saved_ids))


def parse_visitor_coordinates(latitude, longitude):
    """Return a finite latitude and longitude, or None when the input cannot be used."""
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        return None
    if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
        return None
    if not math.isfinite(latitude) or not math.isfinite(longitude):
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    return float(latitude), float(longitude)


def _credit(result: AreaSearch, geocoder) -> AreaSearch:
    """Attach a provider attribution link when that geocoder supplied the result."""
    label = getattr(geocoder, "attribution_label", None)
    url = getattr(geocoder, "attribution_url", None)
    if isinstance(label, str) and isinstance(url, str) and label and url.startswith("https://"):
        result.attribution_label = label
        result.attribution_url = url
    return result


def clean_text(value: str, limit: int) -> str:
    text = "".join(ch for ch in str(value) if ch.isprintable())
    return " ".join(text.split())[:limit]


def _choice_id(value: str) -> str:
    text = str(value).strip()
    if text.isdigit() and len(text) <= 20:
        return str(int(text))
    return ""


def _selected_hit(hits: list[GeocodeHit], choice_id: str) -> GeocodeHit | None:
    if choice_id:
        for hit in hits:
            if hit.place_id == choice_id:
                return hit
    if len(hits) == 1:
        return hits[0]
    return None


def _records_from_elements(elements, time_zones) -> list:
    from waitwise.providers.places import _coordinates

    records = []
    seen = set()
    for element in elements:
        if not isinstance(element, dict):
            continue
        latitude, longitude = _coordinates(element)
        if latitude is None or longitude is None:
            continue
        zone = time_zones.zone_name(latitude, longitude)
        if not zone:
            continue
        try:
            record = normalize_discovered(element, zone)
        except ValueError:
            continue
        if record.provider_id in seen:
            continue
        seen.add(record.provider_id)
        records.append(record)
    return records


def _save_records(session, records) -> list[str]:
    saved = []
    for record in records:
        try:
            upsert_place(session, record)
            session.commit()
        except IntegrityError:
            session.rollback()
            existing = session.scalar(
                select(Place.id).where(
                    Place.provider == record.provider,
                    Place.provider_id == record.provider_id,
                    Place.is_demo.is_(False),
                )
            )
            if existing is None:
                continue
        except (ValueError, SQLAlchemyError):
            session.rollback()
            continue
        saved.append(record.provider_id)
    return saved


def _places_for_ids(session, provider_ids: list[str], name_query: str) -> list:
    if not provider_ids:
        return []
    from waitwise.web import contains_pattern

    statement = (
        select(Place)
        .where(
            Place.provider == "openstreetmap",
            Place.provider_id.in_(provider_ids),
            Place.is_demo.is_(False),
        )
        .order_by(Place.name.asc(), Place.id.asc())
    )
    if name_query:
        statement = statement.where(Place.name.ilike(contains_pattern(name_query), escape="\\"))
    return session.scalars(statement).all()
