"""Named test doubles. Production code does not import this module."""

from waitwise.publishing import Publisher


class PlacesClientMock:
    """Records place fetches and returns a scripted response or failure."""

    def __init__(self, elements=None, *, error=None, endpoint="mock://places"):
        self.elements = {} if elements is None else elements
        self.error = error
        self.endpoint = endpoint
        self.calls = []

    def fetch_elements(self, places):
        provider_ids = tuple(place.provider_id for place in places)
        self.calls.append(provider_ids)
        if self.error is not None:
            raise self.error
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


class InMemoryBrokerFake(Publisher):
    """Stores published events in order. It does not connect to RabbitMQ."""

    def __init__(self):
        self.published = []

    def publish(self, event_name: str, payload: dict) -> None:
        self.published.append({"event": event_name, "payload": dict(payload)})
