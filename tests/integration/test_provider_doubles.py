"""PlacesClientMock and WeatherClientMock stand in for the live providers."""

from sqlalchemy import func, select

from tests.doubles import PlacesClientMock, WeatherClientMock
from tests.integration.fixtures import curated_elements, weather_reading
from waitwise.collector import run_collection
from waitwise.models import Place, WeatherObservation, db
from waitwise.providers.http import ProviderError
from waitwise.providers.places import CURATED_PLACES


def test_places_client_mock_records_the_call_and_can_fail(app):
    places = PlacesClientMock(error=ProviderError("Overpass", "every endpoint failed: mock"))
    weather = WeatherClientMock(reading=weather_reading())

    code = run_collection(places_client=places, weather_client=weather)

    assert code == 1
    assert places.calls == [tuple(place.provider_id for place in CURATED_PLACES)]
    assert weather.calls == []
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Place)) == 0
        db.session.remove()


def test_weather_client_mock_records_coordinates_and_can_fail(app):
    places = PlacesClientMock(curated_elements())
    weather = WeatherClientMock(error=ProviderError("Open-Meteo", "request timed out"))

    code = run_collection(places_client=places, weather_client=weather)

    assert code == 1
    assert places.calls == [tuple(place.provider_id for place in CURATED_PLACES)]
    assert weather.calls == [(37.78, -122.41)] * len(CURATED_PLACES)
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Place)) == len(CURATED_PLACES)
        assert db.session.scalar(select(func.count()).select_from(WeatherObservation)) == 0
        db.session.remove()
