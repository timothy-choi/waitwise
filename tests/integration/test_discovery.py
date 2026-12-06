"""Location search against PostgreSQL with deterministic provider doubles.

Nominatim and Overpass are not contacted. The doubles supply Berlin, Kyoto,
an ambiguous name, an empty area, and a provider failure.
"""

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, func, select, text

from tests.doubles import GeocoderMock, InMemoryBrokerFake, TimeZoneMock, VenueSourceMock
from tests.integration.fixtures import curated_elements, weather_reading
from tests.doubles import PlacesClientMock, WeatherClientMock
from waitwise.collector import discovery_refresh_targets, run_collection
from waitwise.models import Place, WaitReport, db
from waitwise.providers.geocoding import GeocodeHit
from waitwise.providers.http import ProviderError
from waitwise.providers.places import CURATED_PLACES

BERLIN = GeocodeHit("1001", "Berlin, Germany", "Berlin", "Germany", 52.52, 13.405)
KYOTO = GeocodeHit("2002", "Kyoto, Japan", "Kyoto Prefecture", "Japan", 35.0116, 135.7681)
SPRINGFIELD_IL = GeocodeHit(
    "301",
    "Springfield, Illinois, United States",
    "Illinois",
    "United States",
    39.78,
    -89.65,
)
SPRINGFIELD_MA = GeocodeHit(
    "302",
    "Springfield, Massachusetts, United States",
    "Massachusetts",
    "United States",
    42.10,
    -72.59,
)
NOW = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
def discovery(app):
    geocoder = GeocoderMock()
    venues = VenueSourceMock()
    zones = TimeZoneMock()
    app.extensions["geocoder"] = geocoder
    app.extensions["venue_source"] = venues
    app.extensions["time_zone_resolver"] = zones
    yield geocoder, venues, zones
    for key in ("geocoder", "venue_source", "time_zone_resolver"):
        app.extensions.pop(key, None)


def venue_element(osm_id, name, *, amenity="cafe", hours=None, latitude=52.52, longitude=13.405):
    tags = {"name": name, "amenity": amenity}
    if hours is not None:
        tags["opening_hours"] = hours
    return {
        "type": "node",
        "id": osm_id,
        "lat": latitude,
        "lon": longitude,
        "tags": tags,
    }


def test_homepage_waits_for_a_submitted_search_and_links_to_the_demo(client, discovery):
    geocoder, venues, _zones = discovery
    page = client.get("/")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "City, neighborhood, or postal code" in body
    assert 'id="use-location"' in body
    assert "Use my location" in body
    assert "getCurrentPosition" not in body
    assert 'href="/demo"' in body
    assert "Try the demo" in body
    assert geocoder.calls == []
    assert venues.calls == []

    demo = client.get("/demo")
    assert demo.status_code == 200
    assert geocoder.calls == []
    assert venues.calls == []


def test_two_countries_save_real_venues_with_local_time_zones(app, client, discovery):
    geocoder, venues, zones = discovery
    geocoder.results = {"Berlin": [BERLIN], "Kyoto": [KYOTO]}
    venues.venues = {
        (BERLIN.latitude, BERLIN.longitude): [
            venue_element(42, "Café Einstein", hours="Mo-Fr 09:00-17:00"),
        ],
        (KYOTO.latitude, KYOTO.longitude): [
            venue_element(
                77,
                "Gion Cafe",
                amenity="restaurant",
                latitude=KYOTO.latitude,
                longitude=KYOTO.longitude,
            ),
        ],
    }
    zones.zones = {
        (BERLIN.latitude, BERLIN.longitude): "Europe/Berlin",
        (KYOTO.latitude, KYOTO.longitude): "Asia/Tokyo",
    }

    berlin = client.get("/?location=Berlin")
    assert berlin.status_code == 200
    assert "Venues near Berlin, Germany" in berlin.get_data(as_text=True)
    kyoto = client.get("/?location=Kyoto")
    assert "Venues near Kyoto, Japan" in kyoto.get_data(as_text=True)

    with app.app_context():
        einstein = db.session.scalar(select(Place).where(Place.provider_id == "node/42"))
        gion = db.session.scalar(select(Place).where(Place.provider_id == "node/77"))
        assert einstein.time_zone == "Europe/Berlin"
        assert einstein.is_demo is False
        assert einstein.opening_hours["monday"] == [["09:00", "17:00"]]
        assert gion.time_zone == "Asia/Tokyo"
        assert gion.opening_hours is None
        einstein_id = einstein.id
        gion_id = gion.id

    detail = client.get(f"/places/{einstein_id}")
    text = detail.get_data(as_text=True)
    assert "generated for this demo" not in text
    assert ">Fictional demo<" not in text
    assert "Unavailable" in text
    assert "Europe/Berlin" in text
    gion_page = client.get(f"/places/{gion_id}")
    assert "Asia/Tokyo" in gion_page.get_data(as_text=True)
    assert "Unavailable" in gion_page.get_data(as_text=True)


def test_ambiguous_choice_no_results_and_name_filter(client, discovery):
    geocoder, venues, zones = discovery
    geocoder.results = {
        "Springfield": [SPRINGFIELD_IL, SPRINGFIELD_MA],
        "Berlin": [BERLIN],
        "Nowhere": [],
    }
    venues.venues = {
        (SPRINGFIELD_IL.latitude, SPRINGFIELD_IL.longitude): [
            venue_element(
                11,
                "Capitol Cafe",
                latitude=SPRINGFIELD_IL.latitude,
                longitude=SPRINGFIELD_IL.longitude,
            ),
        ],
        (BERLIN.latitude, BERLIN.longitude): [
            venue_element(42, "Café Einstein"),
            venue_element(43, "Museum Cafe", latitude=52.521, longitude=13.406),
        ],
    }
    zones.zones = {
        (SPRINGFIELD_IL.latitude, SPRINGFIELD_IL.longitude): "America/Chicago",
        (52.52, 13.405): "Europe/Berlin",
        (52.521, 13.406): "Europe/Berlin",
    }

    ambiguous = client.get("/?location=Springfield")
    body = ambiguous.get_data(as_text=True)
    assert "Choose a location" in body
    assert "Region: Illinois" in body
    assert "Region: Massachusetts" in body
    assert "Country: United States" in body
    assert venues.calls == []

    chosen = client.get("/?location=Springfield&choice=301")
    assert "Capitol Cafe" in chosen.get_data(as_text=True)
    assert venues.calls == [(SPRINGFIELD_IL.latitude, SPRINGFIELD_IL.longitude)]

    unknown = client.get("/?location=Nowhere")
    unknown_body = unknown.get_data(as_text=True)
    assert "Unknown location" in unknown_body
    assert "No location matched" in unknown_body
    assert "temporarily unavailable" not in unknown_body

    client.get("/?location=Berlin")
    geocoder.results["Empty"] = [
        GeocodeHit("404", "Empty Bay, Canada", "Ontario", "Canada", 48.0, -88.0),
    ]
    zones.zones[(48.0, -88.0)] = "America/Toronto"
    empty = client.get("/?location=Empty")
    empty_body = empty.get_data(as_text=True)
    assert "No matching venues near Empty Bay, Canada." in empty_body
    assert "Unknown location" not in empty_body

    filtered = client.get("/?location=Berlin&q=Einstein")
    filtered_body = filtered.get_data(as_text=True)
    assert "Café Einstein" in filtered_body
    assert "Museum Cafe" not in filtered_body
    missing = client.get("/?location=Berlin&choice=1001&q=missing")
    assert 'No venues near Berlin, Germany match “missing”.' in missing.get_data(as_text=True)


def test_repeated_discovery_keeps_the_place_id_and_its_wait_report(app, client, discovery):
    geocoder, venues, zones = discovery
    geocoder.results = {"Berlin": [BERLIN]}
    venues.venues = {
        (BERLIN.latitude, BERLIN.longitude): [
            venue_element(42, "Café Einstein", hours="Mo-Fr 09:00-17:00"),
        ],
    }
    zones.zones = {(BERLIN.latitude, BERLIN.longitude): "Europe/Berlin"}

    first = client.get("/?location=Berlin")
    assert "Café Einstein" in first.get_data(as_text=True)
    attempted_at = "2026-02-02T02:02:02+00:00"
    succeeded_at = "2026-01-01T01:01:01+00:00"
    with app.app_context():
        place = db.session.scalar(select(Place).where(Place.provider_id == "node/42"))
        place_id = place.id
        assert place.opening_hours["friday"] == [["09:00", "17:00"]]
        place.provider_metadata = {
            **dict(place.provider_metadata or {}),
            "refresh_attempted_at": attempted_at,
            "refresh_succeeded_at": succeeded_at,
        }
        db.session.commit()

    posted = client.post(f"/places/{place_id}/reports", data={"wait_minutes": "15"})
    assert posted.status_code == 302
    assert posted.headers["Location"].endswith(f"/places/{place_id}")
    with app.app_context():
        report_id = db.session.scalar(
            select(WaitReport.id).where(WaitReport.place_id == place_id)
        )

    venues.venues[(BERLIN.latitude, BERLIN.longitude)] = [
        venue_element(42, "Café Einstein", hours="sunrise-sunset"),
        venue_element(99, "Late Cafe"),
    ]
    zones.zones[(52.52, 13.405)] = "Europe/Berlin"
    second = client.get("/?location=Berlin")
    assert second.status_code == 200
    with app.app_context():
        again = db.session.scalar(select(Place).where(Place.provider_id == "node/42"))
        assert again.id == place_id
        assert again.opening_hours["friday"] == [["09:00", "17:00"]]
        assert again.provider_metadata["refresh_attempted_at"] == attempted_at
        assert again.provider_metadata["refresh_succeeded_at"] == succeeded_at
        reports = db.session.scalars(select(WaitReport).where(WaitReport.place_id == place_id)).all()
        assert len(reports) == 1
        assert reports[0].id == report_id
        assert reports[0].wait_minutes == 15
        assert reports[0].source == "crowd"
        count = db.session.scalar(
            select(func.count()).select_from(Place).where(Place.provider_id == "node/42")
        )
        assert count == 1

    page = client.get(f"/places/{place_id}")
    assert "15" in page.get_data(as_text=True)
    assert "Crowd report" in page.get_data(as_text=True)


def test_provider_failure_leaves_saved_places_and_reports_usable(app, client, discovery):
    geocoder, venues, zones = discovery
    geocoder.results = {"Berlin": [BERLIN]}
    venues.venues = {
        (BERLIN.latitude, BERLIN.longitude): [venue_element(42, "Café Einstein")],
    }
    zones.zones = {(BERLIN.latitude, BERLIN.longitude): "Europe/Berlin"}
    client.get("/?location=Berlin")
    with app.app_context():
        place_id = db.session.scalar(select(Place.id).where(Place.provider_id == "node/42"))

    venues.error = ProviderError("Overpass", "every endpoint failed")
    failed_venues = client.get("/?location=Berlin")
    failed_body = failed_venues.get_data(as_text=True)
    assert "temporarily unavailable" in failed_body
    assert "No matching venues" not in failed_body
    assert "Unknown location" not in failed_body

    geocoder.error = ProviderError("Nominatim", "request timed out")
    venues.error = None
    failed_geocode = client.get("/?location=Kyoto")
    assert "temporarily unavailable" in failed_geocode.get_data(as_text=True)

    detail = client.get(f"/places/{place_id}")
    assert detail.status_code == 200
    posted = client.post(f"/places/{place_id}/reports", data={"wait_minutes": "8"})
    assert posted.status_code == 302
    with app.app_context():
        report = db.session.scalar(select(WaitReport).where(WaitReport.place_id == place_id))
        assert report.wait_minutes == 8


def test_demo_places_stay_on_their_own_directory(app, client, discovery):
    geocoder, venues, zones = discovery
    geocoder.results = {"Berlin": [BERLIN]}
    venues.venues = {
        (BERLIN.latitude, BERLIN.longitude): [venue_element(42, "Café Einstein")],
    }
    zones.zones = {(BERLIN.latitude, BERLIN.longitude): "Europe/Berlin"}
    with app.app_context():
        db.session.add(
            Place(
                slug="harbor-and-rye",
                name="Harbor & Rye",
                category="Restaurant",
                time_zone="America/Los_Angeles",
                is_demo=True,
                created_at=NOW,
            )
        )
        db.session.commit()
    client.get("/?location=Berlin")
    home = client.get("/")
    assert "Harbor &amp; Rye" not in home.get_data(as_text=True)
    assert "Café Einstein" not in home.get_data(as_text=True)
    demo = client.get("/demo")
    demo_body = demo.get_data(as_text=True)
    assert "Harbor &amp; Rye" in demo_body
    assert "Fictional demo" in demo_body
    assert "Café Einstein" not in demo_body
    results = client.get("/?location=Berlin")
    assert "Café Einstein" in results.get_data(as_text=True)
    assert ">Fictional demo<" not in results.get_data(as_text=True)


def test_slug_lookup_does_not_assume_database_id_one(app, client):
    with app.app_context():
        db.session.add(
            Place(
                slug="other-demo",
                name="Other Demo",
                category="Clinic",
                time_zone="Europe/Berlin",
                is_demo=True,
                created_at=NOW,
            )
        )
        db.session.add(
            Place(
                slug="harbor-and-rye",
                name="Harbor & Rye",
                category="Restaurant",
                time_zone="America/Los_Angeles",
                is_demo=True,
                created_at=NOW,
            )
        )
        db.session.commit()
        harbor_id = db.session.scalar(select(Place.id).where(Place.slug == "harbor-and-rye"))
    assert harbor_id != 1

    listed = client.get("/api/v1/places?slug=harbor-and-rye")
    assert listed.status_code == 200
    assert len(listed.json) == 1
    assert listed.json[0]["id"] == harbor_id
    assert listed.json[0]["slug"] == "harbor-and-rye"
    assert listed.json[0]["name"] == "Harbor & Rye"
    assert listed.json[0]["is_demo"] is True

    detail = client.get(f"/api/v1/places/{harbor_id}")
    assert detail.status_code == 200
    body = detail.json
    assert body["id"] == harbor_id
    assert body["slug"] == "harbor-and-rye"
    assert isinstance(body["estimate"], dict)
    forecast = body["forecast"]
    for key in (
        "available",
        "generated_at",
        "recommended_start",
        "recommended_end",
        "minutes",
        "sample_count",
        "bucket",
        "uses_demo_data",
        "reason",
        "slots",
    ):
        assert key in forecast
    numeric = client.get("/api/v1/places/1")
    assert numeric.status_code == 200
    assert numeric.json["slug"] == "other-demo"


def test_collector_refreshes_discovered_venues_after_commit(app, discovery):
    geocoder, venues, zones = discovery
    geocoder.results = {"Berlin": [BERLIN]}
    venues.venues = {
        (BERLIN.latitude, BERLIN.longitude): [
            venue_element(42, "Café Einstein", hours="Mo-Fr 09:00-17:00"),
        ],
    }
    zones.zones = {(BERLIN.latitude, BERLIN.longitude): "Europe/Berlin"}
    from waitwise.discovery import search_area

    with app.app_context():
        search_area(
            db.session,
            location="Berlin",
            choice_id="",
            name_query="",
            geocoder=geocoder,
            venues=venues,
            time_zones=zones,
        )
        place_id = db.session.scalar(select(Place.id).where(Place.provider_id == "node/42"))

    elements = curated_elements()
    elements["node/42"] = venue_element(42, "Café Einstein", hours="Mo-Fr 10:00-18:00")
    places = PlacesClientMock(elements)
    weather = WeatherClientMock(reading=weather_reading())
    published = []

    class ReadBackPublisher:
        def publish(self, event_name, payload):
            engine = create_engine(app.config["SQLALCHEMY_DATABASE_URI"])
            with engine.connect() as connection:
                row = connection.execute(
                    text("SELECT id, provider_metadata FROM places WHERE id = :id"),
                    {"id": payload["place_id"]},
                ).one()
            engine.dispose()
            metadata = row.provider_metadata
            if isinstance(metadata, str):
                metadata = json.loads(metadata)
            assert row.id == payload["place_id"]
            if payload["place_id"] == place_id:
                assert metadata["refresh_attempted_at"]
                assert metadata["refresh_succeeded_at"]
            published.append(payload)

        def close(self):
            return None

    assert run_collection(places_client=places, weather_client=weather, publisher=ReadBackPublisher()) == 0
    assert places.calls[0] == tuple(place.provider_id for place in CURATED_PLACES)
    assert places.calls[1] == ("node/42",)
    assert len(weather.calls) == len(CURATED_PLACES) + 1
    assert place_id in [payload["place_id"] for payload in published]
    with app.app_context():
        saved = db.session.get(Place, place_id)
        assert saved.opening_hours["monday"] == [["10:00", "18:00"]]
        assert saved.provider_metadata["refresh_attempted_at"]
        assert saved.provider_metadata["refresh_succeeded_at"]


def test_discovery_refresh_is_bounded_and_a_batch_failure_keeps_saved_rows(app, client):
    with app.app_context():
        for offset in range(12):
            osm_id = 900000 + offset
            metadata = {"attribution": "© OpenStreetMap contributors, ODbL"}
            if offset < 3:
                metadata["refresh_attempted_at"] = f"2026-01-{offset + 1:02d}T00:00:00+00:00"
            db.session.add(
                Place(
                    slug=f"osm-node-{osm_id}",
                    name=f"Venue {osm_id}",
                    category="Coffee shop",
                    time_zone="Europe/Berlin",
                    is_demo=False,
                    provider="openstreetmap",
                    provider_id=f"node/{osm_id}",
                    latitude=52.5,
                    longitude=13.4,
                    provider_metadata=metadata,
                    created_at=NOW,
                )
            )
        db.session.commit()
        targets = discovery_refresh_targets(db.session)
        target_ids = [place.provider_id for place in targets]
    assert len(target_ids) == 10
    assert target_ids[0] == "node/900003"
    assert "node/900000" not in target_ids[:9]
    assert target_ids[-1] == "node/900000"

    elements = curated_elements()
    places = PlacesClientMock(elements, fail_on_call=2)
    weather = WeatherClientMock(reading=weather_reading())
    broker = InMemoryBrokerFake()
    assert run_collection(places_client=places, weather_client=weather, publisher=broker) == 1
    assert len(places.calls) == 2
    published_ids = [item["payload"]["place_id"] for item in broker.published]
    with app.app_context():
        kept = db.session.scalar(select(func.count()).select_from(Place).where(Place.provider_id == "node/900003"))
        assert kept == 1
        for provider_id in target_ids:
            row = db.session.scalar(select(Place).where(Place.provider_id == provider_id))
            assert row.provider_metadata["refresh_attempted_at"]
            assert "refresh_succeeded_at" not in row.provider_metadata
            assert row.id not in published_ids
        untouched = db.session.scalar(select(Place).where(Place.provider_id == "node/900001"))
        assert untouched.provider_metadata["refresh_attempted_at"] == "2026-01-02T00:00:00+00:00"
        assert "refresh_succeeded_at" not in untouched.provider_metadata
        curated = db.session.scalar(select(Place).where(Place.provider_id == CURATED_PLACES[0].provider_id))
        curated_id = curated.id
    page = client.get(f"/places/{curated_id}")
    assert page.status_code == 200
    posted = client.post(f"/places/{curated_id}/reports", data={"wait_minutes": "4"})
    assert posted.status_code == 302


def test_venue_11_is_selected_after_the_first_ten_fail(app):
    with app.app_context():
        for offset in range(11):
            osm_id = 910001 + offset
            db.session.add(
                Place(
                    slug=f"osm-node-{osm_id}",
                    name=f"Venue {osm_id}",
                    category="Coffee shop",
                    time_zone="Europe/Berlin",
                    is_demo=False,
                    provider="openstreetmap",
                    provider_id=f"node/{osm_id}",
                    latitude=52.5,
                    longitude=13.4,
                    opening_hours={"friday": [["09:00", "17:00"]]} if offset == 0 else None,
                    provider_metadata={"attribution": "© OpenStreetMap contributors, ODbL"},
                    created_at=NOW,
                )
            )
        db.session.commit()
        first = [place.provider_id for place in discovery_refresh_targets(db.session)]
    assert first == [f"node/{910001 + offset}" for offset in range(10)]
    assert "node/910011" not in first

    elements = curated_elements()
    elements["node/910001"] = {"type": "node", "id": 910001}
    broker = InMemoryBrokerFake()
    places = PlacesClientMock(elements)
    weather = WeatherClientMock(reading=weather_reading())
    assert run_collection(places_client=places, weather_client=weather, publisher=broker) == 1
    published_ids = [item["payload"]["place_id"] for item in broker.published]
    with app.app_context():
        for offset in range(10):
            row = db.session.scalar(select(Place).where(Place.provider_id == f"node/{910001 + offset}"))
            assert row.provider_metadata["refresh_attempted_at"]
            assert "refresh_succeeded_at" not in row.provider_metadata
            assert row.id not in published_ids
        failed = db.session.scalar(select(Place).where(Place.provider_id == "node/910001"))
        assert failed.opening_hours["friday"] == [["09:00", "17:00"]]
        waiting = db.session.scalar(select(Place).where(Place.provider_id == "node/910011"))
        assert "refresh_attempted_at" not in (waiting.provider_metadata or {})
        second = [place.provider_id for place in discovery_refresh_targets(db.session)]
    assert second[0] == "node/910011"


def test_location_search_without_a_provider_url_stays_usable(app, client, monkeypatch):
    monkeypatch.delenv("NOMINATIM_URL", raising=False)
    monkeypatch.delenv("GEOCODER_PROVIDER", raising=False)
    monkeypatch.delenv("LOCATIONIQ_API_KEY", raising=False)

    def reject_network(*args, **kwargs):
        raise AssertionError("location search called a provider")

    monkeypatch.setattr("waitwise.providers.http.requests.request", reject_network)
    for key in ("geocoder", "venue_source", "time_zone_resolver"):
        app.extensions.pop(key, None)
    try:
        page = client.get("/?location=Berlin")
        assert page.status_code == 200
        body = page.get_data(as_text=True)
        assert "Location search is not configured" in body
        assert "NOMINATIM_URL" in body
        assert "temporarily unavailable" not in body
        demo = client.get("/demo")
        assert demo.status_code == 200
        with app.app_context():
            saved = Place(
                slug="saved-cafe",
                name="Saved Cafe",
                category="Coffee shop",
                time_zone="Europe/Berlin",
                is_demo=False,
                provider="openstreetmap",
                provider_id="node/880001",
                latitude=52.5,
                longitude=13.4,
                created_at=NOW,
            )
            db.session.add(saved)
            db.session.commit()
            place_id = saved.id
        detail = client.get(f"/places/{place_id}")
        assert detail.status_code == 200
        assert "Saved Cafe" in detail.get_data(as_text=True)
        posted = client.post(f"/places/{place_id}/reports", data={"wait_minutes": "6"})
        assert posted.status_code == 302
    finally:
        for key in ("geocoder", "venue_source", "time_zone_resolver"):
            app.extensions.pop(key, None)


VISITOR_LATITUDE = 47.11
VISITOR_LONGITUDE = 15.22
VENUE_LATITUDE = 48.208
VENUE_LONGITUDE = 16.373


def test_coordinate_search_saves_the_venue_and_skips_geocoding(app, client, discovery):
    geocoder, venues, zones = discovery
    venues.venues = {
        (VISITOR_LATITUDE, VISITOR_LONGITUDE): [
            venue_element(8701, "Café am Platz", latitude=VENUE_LATITUDE, longitude=VENUE_LONGITUDE),
        ],
    }
    zones.zones = {(VENUE_LATITUDE, VENUE_LONGITUDE): "Europe/Vienna"}

    response = client.post(
        "/nearby",
        json={"latitude": VISITOR_LATITUDE, "longitude": VISITOR_LONGITUDE},
    )

    assert response.status_code == 200
    assert response.request.path == "/nearby"
    assert response.request.query_string == b""
    body = response.get_data(as_text=True)
    assert "Café am Platz" in body
    assert "your location" in body
    assert "The coordinates are not saved." in body
    assert "47.11" not in body
    assert "15.22" not in body
    assert "Search by LocationIQ.com" not in body
    assert geocoder.calls == []
    assert venues.calls == [(VISITOR_LATITUDE, VISITOR_LONGITUDE)]
    with app.app_context():
        place = db.session.scalar(select(Place).where(Place.provider_id == "node/8701"))
        assert place is not None
        assert place.latitude == VENUE_LATITUDE
        assert place.longitude == VENUE_LONGITUDE
        assert (place.latitude, place.longitude) != (VISITOR_LATITUDE, VISITOR_LONGITUDE)
        db.session.remove()


def test_coordinate_search_distinguishes_an_empty_area_from_an_outage(client, discovery):
    _geocoder, venues, _zones = discovery
    venues.venues = {}
    empty = client.post("/nearby", json={"latitude": VISITOR_LATITUDE, "longitude": VISITOR_LONGITUDE})
    assert empty.status_code == 200
    empty_body = empty.get_data(as_text=True)
    assert "No nearby venues" in empty_body
    assert "temporarily unavailable" not in empty_body

    venues.error = ProviderError("Overpass", "every endpoint failed")
    unavailable = client.post(
        "/nearby",
        json={"latitude": VISITOR_LATITUDE, "longitude": VISITOR_LONGITUDE},
    )
    assert unavailable.status_code == 503
    unavailable_body = unavailable.get_data(as_text=True)
    assert "temporarily unavailable" in unavailable_body
    assert "No nearby venues" not in unavailable_body
    assert "47.11" not in unavailable_body


@pytest.mark.parametrize(
    "payload",
    [
        {"latitude": 95, "longitude": 15.22},
        {"latitude": True, "longitude": 15.22},
        {"latitude": "47.11", "longitude": "15.22"},
        {"latitude": None, "longitude": 15.22},
        {},
    ],
)
def test_invalid_coordinates_do_not_call_providers(client, discovery, payload):
    geocoder, venues, _zones = discovery
    response = client.post("/nearby", json=payload)
    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "Those coordinates cannot be used" in body
    assert "47.11" not in body
    assert geocoder.calls == []
    assert venues.calls == []


def test_nearby_rejects_a_body_that_is_not_json(client, discovery):
    geocoder, venues, _zones = discovery
    response = client.post("/nearby", data="latitude=47.11", content_type="text/plain")
    assert response.status_code == 400
    assert geocoder.calls == []
    assert venues.calls == []


def test_locationiq_results_show_the_attribution_link(client, discovery):
    geocoder, venues, zones = discovery
    geocoder.attribution_label = "Search by LocationIQ.com"
    geocoder.attribution_url = "https://locationiq.com"
    geocoder.results = {"Berlin": [BERLIN]}
    venues.venues = {
        (BERLIN.latitude, BERLIN.longitude): [venue_element(42, "Café Einstein")],
    }
    zones.zones = {(BERLIN.latitude, BERLIN.longitude): "Europe/Berlin"}
    page = client.get("/?location=Berlin")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert 'href="https://locationiq.com"' in body
    assert "Search by LocationIQ.com" in body
    assert "© OpenStreetMap contributors, ODbL" in body
    assert "test-locationiq-key" not in body
