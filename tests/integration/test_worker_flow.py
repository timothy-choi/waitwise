"""Collector, PostgreSQL, analyzer, and the API share one test database."""

from datetime import datetime, timezone

from sqlalchemy import select

from tests.doubles import PlacesClientMock, WeatherClientMock
from tests.integration.fixtures import curated_elements, weather_reading
from waitwise.analyzer import run_analyzer
from waitwise.collector import run_collection
from waitwise.models import Forecast, Place, WaitReport, WeatherObservation, db
from waitwise.providers.places import CURATED_PLACES

# Wednesday 2026-12-02 16:00 PST. The 17:30 slot median of 10 and 30 is 20.
NOW = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
BLUE_BOTTLE = "node/1246390510"


def test_collector_analyzer_and_api_share_the_saved_forecast(app, client, monkeypatch):
    monkeypatch.setattr("waitwise.api._utcnow", lambda: NOW)
    places = PlacesClientMock(curated_elements())
    weather = WeatherClientMock(reading=weather_reading())

    assert run_collection(places_client=places, weather_client=weather) == 0
    assert places.calls == [tuple(place.provider_id for place in CURATED_PLACES)]
    assert len(weather.calls) == len(CURATED_PLACES)

    with app.app_context():
        place = db.session.scalar(select(Place).where(Place.provider_id == BLUE_BOTTLE))
        assert place.is_demo is False
        assert place.opening_hours["wednesday"] == [["17:00", "22:00"]]
        assert place.opening_hours["monday"] == [["17:00", "22:00"]]
        observation = db.session.scalar(
            select(WeatherObservation).where(WeatherObservation.place_id == place.id)
        )
        assert observation.provider == "open-meteo"
        assert observation.temperature_c == 11.5
        assert observation.observed_at == datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)

        for observed_at, minutes in (
            (datetime(2026, 11, 26, 1, 40, tzinfo=timezone.utc), 10),
            (datetime(2026, 11, 19, 1, 50, tzinfo=timezone.utc), 30),
        ):
            db.session.add(
                WaitReport(
                    place_id=place.id,
                    wait_minutes=minutes,
                    observed_at=observed_at,
                    received_at=observed_at,
                    source="crowd",
                )
            )
        db.session.commit()
        place_id = place.id

        assert run_analyzer(now=NOW) == 0
        forecast = db.session.scalar(select(Forecast).where(Forecast.place_id == place_id))
        assert forecast.available is True
        assert forecast.uses_demo_data is False
        assert forecast.predicted_minutes == 20
        assert forecast.sample_count == 2
        assert forecast.bucket == "same_weekday"
        assert forecast.recommended_start == datetime(2026, 12, 3, 1, 30, tzinfo=timezone.utc)
        assert forecast.recommended_end == datetime(2026, 12, 3, 2, 0, tzinfo=timezone.utc)
        db.session.remove()

    detail = client.get(f"/api/v1/places/{place_id}")
    assert detail.status_code == 200
    body = detail.json["forecast"]
    assert body["available"] is True
    assert body["minutes"] == 20
    assert body["sample_count"] == 2
    assert body["bucket"] == "same_weekday"
    assert body["uses_demo_data"] is False
    assert body["recommended_start"] == "2026-12-03T01:30:00+00:00"
    assert body["recommended_end"] == "2026-12-03T02:00:00+00:00"
    assert body["generated_at"] == "2026-12-03T00:00:00+00:00"
