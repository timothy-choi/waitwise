"""Named test doubles. Production code does not import this module."""

from waitwise.publishing import Publisher


class PlacesClientMock:
    """Records place fetches and returns a scripted response or failure."""

    def __init__(self, elements=None, *, error=None, endpoint="mock://places", fail_on_call=None):
        self.elements = {} if elements is None else elements
        self.error = error
        self.endpoint = endpoint
        self.fail_on_call = fail_on_call
        self.calls = []

    def fetch_elements(self, places):
        from waitwise.providers.http import ProviderError

        provider_ids = tuple(place.provider_id for place in places)
        self.calls.append(provider_ids)
        if self.error is not None:
            raise self.error
        if self.fail_on_call is not None and len(self.calls) == self.fail_on_call:
            raise ProviderError("Overpass", "discovery refresh failed")
        return self.elements, self.endpoint, []


class WeatherClientMock:
    """Records weather fetches and returns a scripted reading or failure."""

    def __init__(self, reading=None, *, error=None):
        self.reading = reading
        self.error = error
        self.calls = []

    def fetch_current_weather(self, latitude, longitude):
        self.calls.append((latitude, longitude))
        if self.error is not None:
            raise self.error
        return self.reading


class GeocoderMock:
    """Returns scripted geocoding hits keyed by the submitted text."""

    def __init__(self, results=None, *, error=None):
        self.results = {} if results is None else results
        self.error = error
        self.calls = []

    def geocode(self, query: str):
        self.calls.append(query)
        if self.error is not None:
            raise self.error
        return list(self.results.get(query, []))


class VenueSourceMock:
    """Returns scripted venue elements keyed by exact coordinates."""

    def __init__(self, venues=None, *, error=None):
        self.venues = {} if venues is None else venues
        self.error = error
        self.calls = []

    def nearby(self, latitude, longitude):
        self.calls.append((latitude, longitude))
        if self.error is not None:
            raise self.error
        return list(self.venues.get((latitude, longitude), []))


class TimeZoneMock:
    """Returns a scripted IANA zone for a coordinate."""

    def __init__(self, zones=None, default="Etc/UTC"):
        self.zones = {} if zones is None else zones
        self.default = default
        self.calls = []

    def zone_name(self, latitude, longitude):
        self.calls.append((latitude, longitude))
        return self.zones.get((latitude, longitude), self.default)


class InMemoryBrokerFake(Publisher):
    """Stores published events in order. It does not connect to RabbitMQ."""

    def __init__(self):
        self.published = []

    def publish(self, event_name: str, payload: dict) -> None:
        self.published.append({"event": event_name, "payload": dict(payload)})
