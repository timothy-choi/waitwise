"""One-shot collector for place hours and current weather.

Run it as its own process, with Flask stopped:

    python -m waitwise.collector

It reads DATABASE_URL, refreshes a curated set of OpenStreetMap places, and
stores one current Open-Meteo observation per place. Fictional seed places
are not updated. After the curated places, it refreshes a bounded batch of
venues saved by location search. A selected venue records a refresh
attempt even when the provider omits it or the row cannot be saved. The
success time is stored only when that venue's refresh commits, and the
event is published only after that commit. An attempt update publishes
nothing. A failure of that batch leaves the saved rows in place.

A place refresh is committed when that place row, including its opening hours,
is saved. Weather is stored afterward and is not a forecast input. When
RABBITMQ_URL is set, the command publishes place_inputs_refreshed after that
commit, including when the later weather step fails. A failed place save
publishes nothing. If publishing fails, the committed rows stay and the
command exits nonzero. The next collector run saves the place again and
publishes a new event. When RABBITMQ_URL is unset and no publisher is passed
in, the command does not publish and its exit status depends only on the
place and weather steps.
"""

import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from waitwise.models import Place, WeatherObservation, db
from waitwise.providers.http import ProviderError
from waitwise.providers.places import (
    ATTRIBUTION as PLACE_ATTRIBUTION,
    CURATED_PLACES,
    OSM_TYPES,
    PROVIDER as PLACE_PROVIDER,
    CuratedPlace,
    normalize_element,
    valid_time_zone,
)
from waitwise.providers.places import NormalizedPlace
from waitwise.providers.clients import PlacesClient, WeatherClient
from waitwise.providers.weather import ATTRIBUTION as WEATHER_ATTRIBUTION
from waitwise.providers.weather import NormalizedWeather
from waitwise.publishing import EVENT_PLACE_INPUTS_REFRESHED, PublishError
from waitwise.worker_log import log_worker_run


def assign_opening_hours(place: Place, *, status: str, hours: dict | None) -> str:
    """Store a parsed week, or keep the last valid value.

    An empty list means that day is closed. Null opening_hours means unknown.
    Unsupported and unknown refreshes do not replace a previously parsed week.
    """
    if status == "ok" and isinstance(hours, dict):
        place.opening_hours = hours
        return "hours parsed"
    if place.opening_hours is not None:
        return f"hours {status}; kept the last valid opening hours"
    return f"hours {status}; opening hours left unknown"


REFRESH_ATTEMPTED_AT = "refresh_attempted_at"
REFRESH_SUCCEEDED_AT = "refresh_succeeded_at"


def upsert_place(session, record: NormalizedPlace) -> tuple[int, str]:
    """Insert or update one provider place. Does not commit."""
    place = session.scalar(
        select(Place).where(
            Place.provider == record.provider,
            Place.provider_id == record.provider_id,
        )
    )
    created = place is None
    previous = {}
    if place is not None and isinstance(place.provider_metadata, dict):
        previous = dict(place.provider_metadata)
    if place is None:
        place = Place(slug=record.slug, created_at=_utcnow(), is_demo=False)
        session.add(place)
    if place.is_demo:
        raise ValueError(f"{record.provider_id} matches a fictional demo place")

    place.slug = record.slug
    place.name = record.name
    place.category = record.category
    place.time_zone = record.time_zone
    place.latitude = record.latitude
    place.longitude = record.longitude
    place.provider = record.provider
    place.provider_id = record.provider_id
    place.is_demo = False
    hours_note = assign_opening_hours(
        place,
        status=record.hours_status,
        hours=record.opening_hours,
    )
    metadata = dict(record.metadata)
    for key in (REFRESH_ATTEMPTED_AT, REFRESH_SUCCEEDED_AT):
        if key in previous:
            metadata[key] = previous[key]
    metadata["opening_hours_applied"] = record.hours_status == "ok"
    place.provider_metadata = metadata
    session.flush()
    verb = "inserted" if created else "updated"
    return place.id, f"{verb}, {hours_note}"


def upsert_weather_observation(session, place_id: int, reading: NormalizedWeather) -> str:
    """Insert a new observation or refresh the existing timestamp. Does not commit.

    Returns "inserted" or "existing". The unique key is place, provider, and
    observation time, so the same reading cannot create a second row.
    """
    existing = session.scalar(
        select(WeatherObservation).where(
            WeatherObservation.place_id == place_id,
            WeatherObservation.provider == reading.provider,
            WeatherObservation.observed_at == reading.observed_at,
        )
    )
    if existing is None:
        session.add(
            WeatherObservation(
                place_id=place_id,
                provider=reading.provider,
                observed_at=reading.observed_at,
                received_at=_utcnow(),
                temperature_c=reading.temperature_c,
                precipitation_mm=reading.precipitation_mm,
                weather_code=reading.weather_code,
                wind_speed_kmh=reading.wind_speed_kmh,
            )
        )
        session.flush()
        return "inserted"

    existing.temperature_c = reading.temperature_c
    existing.precipitation_mm = reading.precipitation_mm
    existing.weather_code = reading.weather_code
    existing.wind_speed_kmh = reading.wind_speed_kmh
    session.flush()
    return "existing"


DISCOVERY_REFRESH_BATCH = 10


def discovery_refresh_targets(session) -> list[CuratedPlace]:
    """The oldest discovered venues, capped at one collector batch.

    Curated places and fictional demo rows are left to their own paths.
    A venue with no refresh attempt sorts first, then the oldest attempt,
    then the place id.
    """
    curated_ids = [place.provider_id for place in CURATED_PLACES]
    attempted = Place.provider_metadata[REFRESH_ATTEMPTED_AT].astext
    rows = session.scalars(
        select(Place)
        .where(
            Place.provider == PLACE_PROVIDER,
            Place.is_demo.is_(False),
            Place.provider_id.is_not(None),
            Place.provider_id.not_in(curated_ids),
        )
        .order_by(attempted.asc().nulls_first(), Place.id.asc())
        .limit(DISCOVERY_REFRESH_BATCH)
    ).all()
    targets = []
    for row in rows:
        curated = curated_from_saved_place(row)
        if curated is not None:
            targets.append(curated)
    return targets


def curated_from_saved_place(place: Place) -> CuratedPlace | None:
    """Rebuild a collector target from a venue saved by location search."""
    provider_id = place.provider_id or ""
    if "/" not in provider_id:
        return None
    kind, raw_id = provider_id.split("/", 1)
    if kind not in OSM_TYPES or not raw_id.isdigit():
        return None
    if not valid_time_zone(place.time_zone):
        return None
    return CuratedPlace(kind, int(raw_id), place.time_zone, place.name, place.category)


def run_collection(places_client=None, weather_client=None, publisher=None) -> int:
    """Refresh curated places, a batch of discovered venues, and weather.

    The clients default to the live Overpass and Open-Meteo clients. Tests pass
    substitutes here; the command-line entry point does not. publisher is used
    only when the caller passes one. The command-line entry point passes a
    RabbitMQ publisher when RABBITMQ_URL is set.
    """
    from waitwise import create_app

    started = time.perf_counter()
    try:
        try:
            app = create_app()
        except RuntimeError as exc:
            print(f"FAIL setup: {_public_error(exc)}")
            print("status: failed")
            _log_collector(started, "failed", _collector_counts())
            return 1

        with app.app_context():
            return _collect(
                places_client or PlacesClient(),
                weather_client or WeatherClient(),
                started,
                publisher,
            )
    finally:
        _close_publisher(publisher)


def main() -> int:
    from waitwise.publishing import publisher_from_environment

    return run_collection(publisher=publisher_from_environment())


def _collect(places_client, weather_client, started: float, publisher=None) -> int:
    print("WaitWise collector")
    print(f"Started at {_utcnow().isoformat()}")
    print(f"Places: {PLACE_ATTRIBUTION} via {PLACE_PROVIDER}")
    print(f"Weather: {WEATHER_ATTRIBUTION}")

    counts = _collector_counts()
    try:
        db.session.execute(select(1))
    except Exception as exc:
        db.session.rollback()
        print(f"FAIL database: {_public_error(exc)}")
        print("Previously saved places and weather were left unchanged.")
        print("status: failed")
        _log_collector(started, "failed", counts)
        return 1

    try:
        elements, endpoint, endpoint_failures = places_client.fetch_elements(CURATED_PLACES)
    except ProviderError as exc:
        print(f"FAIL places: {exc}")
        print("Previously saved places and weather were left unchanged.")
        print("status: failed")
        _log_collector(started, "failed", counts)
        return 1
    except ValueError as exc:
        print(f"FAIL places: {exc}")
        print("status: failed")
        _log_collector(started, "failed", counts)
        return 1

    for failure in endpoint_failures:
        print(f"WARN Overpass endpoint failed: {failure}")
    print(f"Overpass {endpoint} returned {len(elements)} curated element(s).")
    failures = []
    saved = []
    for curated in CURATED_PLACES:
        element = elements.get(curated.provider_id)
        if element is None:
            message = f"FAIL place {curated.provider_id}: not in the Overpass response"
            failures.append(message)
            print(message)
            continue
        try:
            record = normalize_element(curated, element)
            place_id, note = upsert_place(db.session, record)
            db.session.commit()
        except ValueError as exc:
            db.session.rollback()
            message = f"FAIL place {curated.provider_id}: {exc}"
            failures.append(message)
            print(message)
            continue
        except Exception as exc:
            db.session.rollback()
            message = f"FAIL place {curated.provider_id}: could not save ({_public_error(exc)})"
            failures.append(message)
            print(message)
            continue
        saved.append((place_id, record))
        print(f"OK place {record.provider_id} {record.name} ({note})")
        _publish_refresh(publisher, place_id, record.provider_id, failures)

    _refresh_discovered_places(places_client, publisher, saved, failures)

    weather_inserted = 0
    weather_existing = 0
    for place_id, record in saved:
        try:
            reading = weather_client.fetch_current_weather(record.latitude, record.longitude)
            try:
                outcome = upsert_weather_observation(db.session, place_id, reading)
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                existing = db.session.scalar(
                    select(WeatherObservation.id).where(
                        WeatherObservation.place_id == place_id,
                        WeatherObservation.provider == reading.provider,
                        WeatherObservation.observed_at == reading.observed_at,
                    )
                )
                if existing is None:
                    raise
                outcome = "existing"
        except ProviderError as exc:
            db.session.rollback()
            message = f"FAIL weather {record.provider_id}: {exc}"
            failures.append(message)
            print(message)
            continue
        except Exception as exc:
            db.session.rollback()
            message = f"FAIL weather {record.provider_id}: could not save ({_public_error(exc)})"
            failures.append(message)
            print(message)
            continue
        if outcome == "inserted":
            weather_inserted += 1
        else:
            weather_existing += 1
        print(
            "OK weather "
            f"{record.provider_id} observed_at={reading.observed_at.isoformat()} "
            f"temperature_c={reading.temperature_c} ({outcome})"
        )

    counts["places_saved"] = len(saved)
    counts["weather_inserted"] = weather_inserted
    counts["weather_existing"] = weather_existing
    counts["failures"] = len(failures)
    print(
        "Summary: "
        f"{len(saved)} places saved, "
        f"{weather_inserted} weather observations inserted, "
        f"{weather_existing} already stored, "
        f"{len(failures)} failed."
    )
    if failures:
        outcome = "failed" if not saved else "partial"
        print("status: failed" if outcome == "failed" else "status: partial")
        _log_collector(started, outcome, counts)
        return 1
    print("status: ok")
    _log_collector(started, "ok", counts)
    return 0


def _refresh_discovered_places(places_client, publisher, saved: list, failures: list[str]) -> None:
    """Refresh one bounded batch. An empty batch does not call the provider."""
    targets = discovery_refresh_targets(db.session)
    if not targets:
        return
    print(f"Refreshing {len(targets)} discovered place(s).")
    _record_refresh_attempts(targets)
    try:
        elements, endpoint, endpoint_failures = places_client.fetch_elements(targets)
    except ProviderError as exc:
        message = f"FAIL discovered places: {exc}"
        failures.append(message)
        print(message)
        print(
            "Saved place rows were kept. The refresh attempt was recorded "
            "and nothing was published for this batch."
        )
        return
    except ValueError as exc:
        message = f"FAIL discovered places: {exc}"
        failures.append(message)
        print(message)
        print(
            "Saved place rows were kept. The refresh attempt was recorded "
            "and nothing was published for this batch."
        )
        return

    for failure in endpoint_failures:
        print(f"WARN Overpass endpoint failed: {failure}")
    print(f"Overpass {endpoint} returned {len(elements)} discovered element(s).")
    for curated in targets:
        element = elements.get(curated.provider_id)
        if element is None:
            message = f"FAIL place {curated.provider_id}: not in the Overpass response"
            failures.append(message)
            print(message)
            continue
        try:
            record = normalize_element(curated, element)
            place_id, note = upsert_place(db.session, record)
            _stamp_refresh_success(place_id)
            db.session.commit()
        except ValueError as exc:
            db.session.rollback()
            message = f"FAIL place {curated.provider_id}: {exc}"
            failures.append(message)
            print(message)
            continue
        except Exception as exc:
            db.session.rollback()
            message = f"FAIL place {curated.provider_id}: could not save ({_public_error(exc)})"
            failures.append(message)
            print(message)
            continue
        saved.append((place_id, record))
        print(f"OK place {record.provider_id} {record.name} ({note})")
        _publish_refresh(publisher, place_id, curated.provider_id, failures)


def _record_refresh_attempts(targets: list[CuratedPlace]) -> None:
    """Commit one attempt time for the selected venues. This does not publish."""
    attempted_at = _utcnow().isoformat()
    provider_ids = [place.provider_id for place in targets]
    rows = db.session.scalars(
        select(Place).where(
            Place.provider == PLACE_PROVIDER,
            Place.provider_id.in_(provider_ids),
        )
    ).all()
    for row in rows:
        metadata = dict(row.provider_metadata or {})
        metadata[REFRESH_ATTEMPTED_AT] = attempted_at
        row.provider_metadata = metadata
    db.session.commit()
    print(f"Recorded refresh attempts for {len(rows)} discovered place(s).")


def _stamp_refresh_success(place_id: int) -> None:
    """Mark a successful refresh. The caller commits this with the place row."""
    place = db.session.get(Place, place_id)
    metadata = dict(place.provider_metadata or {})
    metadata[REFRESH_SUCCEEDED_AT] = _utcnow().isoformat()
    place.provider_metadata = metadata


def _publish_refresh(publisher, place_id: int, provider_id: str, failures: list[str]) -> None:
    """Publish one committed place refresh. A failure leaves the commit in place."""
    if publisher is None:
        return
    event_id = str(uuid.uuid4())
    refreshed_at = _utcnow().isoformat()
    payload = {
        "event": EVENT_PLACE_INPUTS_REFRESHED,
        "event_id": event_id,
        "place_id": place_id,
        "refreshed_at": refreshed_at,
    }
    try:
        publisher.publish(EVENT_PLACE_INPUTS_REFRESHED, payload)
    except Exception as exc:
        detail = str(exc) if isinstance(exc, PublishError) else exc.__class__.__name__
        message = f"FAIL publish place {provider_id}: {detail}"
        failures.append(message)
        print(message)
        print(
            "The place refresh stayed committed. "
            "The next collector run publishes a new event for that place."
        )
        return
    print(
        "published place_inputs_refreshed "
        f"event_id={event_id} place_id={place_id} refreshed_at={refreshed_at}"
    )


def _close_publisher(publisher) -> None:
    close = getattr(publisher, "close", None)
    if close is None:
        return
    try:
        close()
    except Exception:
        return


def _collector_counts() -> dict[str, int]:
    return {
        "places_saved": 0,
        "weather_inserted": 0,
        "weather_existing": 0,
        "failures": 0,
    }


def _log_collector(started: float, outcome: str, counts: dict[str, int]) -> None:
    log_worker_run(
        worker="collector",
        outcome=outcome,
        started_perf=started,
        counts=counts,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _public_error(exc: Exception) -> str:
    text = str(exc)
    lowered = text.lower()
    if "postgresql" in lowered or "password" in lowered or "database_url" in lowered:
        return exc.__class__.__name__
    return f"{exc.__class__.__name__}: {text}"


if __name__ == "__main__":
    raise SystemExit(main())
