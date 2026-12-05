"""Provider doubles for geocoding, nearby venues, and the lookup bounds.

These tests do not call Nominatim, Overpass, or Open-Meteo.
"""

import pytest
import requests

from waitwise.providers import geocoding as geocoding_module
from waitwise.providers.cache import TtlCache
from waitwise.providers.geocoding import (
    CACHE_TTL_SECONDS,
    LOCATIONIQ_URL,
    PUBLIC_NOMINATIM_URL,
    GeocoderNotConfigured,
    LocationIQGeocoder,
    NominatimGeocoder,
    geocoder_from_environment,
    parse_locationiq_results,
    parse_nominatim_results,
)
from waitwise.providers.http import ProviderError, request_json
from waitwise.providers.places import OVERPASS_URLS, overpass_urls
from waitwise.providers.timezones import TimeZoneResolver
from waitwise.providers.venues import (
    MAX_NEARBY_VENUES,
    MAX_RADIUS_METERS,
    OverpassVenueSource,
    build_nearby_query,
    normalize_discovered,
)


BERLIN = {
    "place_id": 1001,
    "lat": "52.520008",
    "lon": "13.404954",
    "display_name": "Berlin, Germany",
    "address": {"state": "Berlin", "country": "Germany"},
}
KYOTO = {
    "place_id": 2002,
    "lat": "35.011564",
    "lon": "135.768149",
    "display_name": "Kyoto, Japan",
    "address": {"state": "Kyoto Prefecture", "country": "Japan"},
}


def test_nominatim_parse_keeps_region_and_country_for_two_countries():
    hits = parse_nominatim_results([BERLIN, KYOTO])
    assert [(hit.label, hit.region, hit.country) for hit in hits] == [
        ("Berlin, Germany", "Berlin", "Germany"),
        ("Kyoto, Japan", "Kyoto Prefecture", "Japan"),
    ]
    assert hits[0].latitude == pytest.approx(52.520008)
    assert hits[1].longitude == pytest.approx(135.768149)


def test_nominatim_parse_reports_ambiguous_and_empty_results():
    springfield = [
        {
            "place_id": 301,
            "lat": "39.78",
            "lon": "-89.65",
            "display_name": "Springfield, Illinois, United States",
            "address": {"state": "Illinois", "country": "United States"},
        },
        {
            "place_id": 302,
            "lat": "42.10",
            "lon": "-72.59",
            "display_name": "Springfield, Massachusetts, United States",
            "address": {"state": "Massachusetts", "country": "United States"},
        },
    ]
    hits = parse_nominatim_results(springfield)
    assert [hit.region for hit in hits] == ["Illinois", "Massachusetts"]
    assert [hit.country for hit in hits] == ["United States", "United States"]
    assert parse_nominatim_results([]) == []


def test_nominatim_parse_rejects_a_non_array():
    with pytest.raises(ProviderError):
        parse_nominatim_results({"error": "unable to geocode"})


def test_geocoder_caches_a_repeated_lookup():
    calls = []

    def fetch(query):
        calls.append(query)
        return [BERLIN]

    geocoder = NominatimGeocoder(fetch=fetch, min_interval=0)
    first = geocoder.geocode("Berlin")
    second = geocoder.geocode("  berlin ")
    assert calls == ["Berlin"]
    assert first[0].place_id == second[0].place_id == "1001"
    assert geocoder.cache.ttl_seconds == CACHE_TTL_SECONDS


def test_public_nominatim_is_paced_across_independent_instances(monkeypatch):
    slept = []
    monkeypatch.setattr("waitwise.providers.geocoding.time.sleep", lambda seconds: slept.append(seconds))
    monkeypatch.setattr(
        "waitwise.providers.geocoding.request_json",
        lambda *args, **kwargs: [],
    )
    geocoding_module._public_pacing["last"] = None
    now = {"t": 50.0}

    def clock():
        return now["t"]

    first = NominatimGeocoder(url=PUBLIC_NOMINATIM_URL, clock=clock)
    second = NominatimGeocoder(url="https://nominatim.openstreetmap.org/search?format=jsonv2", clock=clock)
    assert first is not second
    first.geocode("Berlin")
    now["t"] = 50.25
    second.geocode("Kyoto")
    private = NominatimGeocoder(url="https://nominatim.example/search", clock=clock)
    private.geocode("Paris")
    assert slept == [pytest.approx(0.75)]
    geocoding_module._public_pacing["last"] = None


def test_unset_nominatim_url_does_not_call_the_network(monkeypatch):
    monkeypatch.delenv("NOMINATIM_URL", raising=False)
    called = []
    monkeypatch.setattr(
        "waitwise.providers.geocoding.request_json",
        lambda *args, **kwargs: called.append(args) or [],
    )
    geocoder = NominatimGeocoder()
    assert geocoder.url == ""
    with pytest.raises(GeocoderNotConfigured):
        geocoder.geocode("Berlin")
    assert called == []


def test_request_json_accepts_an_array_only_when_asked(monkeypatch):
    class Response:
        status_code = 200

        def iter_content(self, chunk_size):
            yield b'[{"ok": true}]'

        def close(self):
            return None

    monkeypatch.setattr("waitwise.providers.http.requests.request", lambda *args, **kwargs: Response())
    with pytest.raises(ProviderError):
        request_json("GET", "https://nominatim.example/search", provider="Nominatim")
    payload = request_json(
        "GET",
        "https://nominatim.example/search",
        provider="Nominatim",
        allow_list=True,
    )
    assert payload == [{"ok": True}]


def test_overpass_urls_and_nominatim_url_are_configurable(monkeypatch):
    assert overpass_urls() == OVERPASS_URLS
    monkeypatch.setenv(
        "WAITWISE_OVERPASS_URLS",
        " https://overpass.example/interpreter , https://backup.example/interpreter ",
    )
    assert overpass_urls() == (
        "https://overpass.example/interpreter",
        "https://backup.example/interpreter",
    )
    monkeypatch.delenv("NOMINATIM_URL", raising=False)
    unset = NominatimGeocoder(fetch=lambda query: [])
    assert unset.url == ""
    monkeypatch.setenv("NOMINATIM_URL", "https://nominatim.example/search")
    geocoder = NominatimGeocoder(fetch=lambda query: [])
    assert geocoder.url == "https://nominatim.example/search"


def test_nearby_query_is_bounded():
    query = build_nearby_query(52.52, 13.405, 1500, 20)
    assert "around:1500,52.520000,13.405000" in query
    assert "out tags center 20;" in query
    assert "[timeout:25]" in query
    assert MAX_RADIUS_METERS == 1500
    assert MAX_NEARBY_VENUES == 20
    with pytest.raises(ValueError):
        build_nearby_query(52.52, 13.405, 1501, 20)
    with pytest.raises(ValueError):
        build_nearby_query(52.52, 13.405, 1500, 21)


def test_nearby_source_caches_and_rejects_an_oversized_radius(monkeypatch):
    calls = []

    def fetch(query):
        calls.append(query)
        return {"elements": [{"type": "node", "id": 1, "tags": {"name": "Cafe"}}]}

    source = OverpassVenueSource(fetch=fetch, radius=1500, limit=20)
    first = source.nearby(52.5204, 13.4051)
    second = source.nearby(52.5204, 13.4051)
    assert calls and len(calls) == 1
    assert first == second
    monkeypatch.setenv("WAITWISE_SEARCH_RADIUS_METERS", "9000")
    bounded = OverpassVenueSource(fetch=fetch)
    assert bounded.radius == 1500
    with pytest.raises(ValueError):
        OverpassVenueSource(fetch=fetch, radius=9000)


def test_discovered_venue_stores_unknown_and_unsupported_hours():
    unknown = normalize_discovered(
        {
            "type": "node",
            "id": 42,
            "lat": 52.52,
            "lon": 13.405,
            "tags": {"name": "Café Einstein", "amenity": "cafe"},
        },
        "Europe/Berlin",
    )
    assert unknown.hours_status == "unknown"
    assert unknown.opening_hours is None
    assert unknown.provider == "openstreetmap"
    assert unknown.provider_id == "node/42"
    assert unknown.time_zone == "Europe/Berlin"
    assert unknown.slug == "osm-node-42"

    unsupported = normalize_discovered(
        {
            "type": "node",
            "id": 43,
            "lat": 35.0116,
            "lon": 135.7681,
            "tags": {
                "name": "Gion Cafe",
                "amenity": "restaurant",
                "opening_hours": "sunrise-sunset",
            },
        },
        "Asia/Tokyo",
    )
    assert unsupported.hours_status == "unsupported"
    assert unsupported.opening_hours is None
    assert unsupported.time_zone == "Asia/Tokyo"


def test_time_zone_resolver_uses_an_injected_lookup_and_the_local_dataset():
    resolver = TimeZoneResolver(lookup=lambda latitude, longitude: "Europe/Berlin" if longitude < 30 else "Asia/Tokyo")
    assert resolver.zone_name(52.52, 13.405) == "Europe/Berlin"
    assert resolver.zone_name(35.0116, 135.7681) == "Asia/Tokyo"
    assert resolver.zone_name(91, 0) is None

    live = TimeZoneResolver()
    assert live.zone_name(52.52, 13.405) == "Europe/Berlin"
    assert live.zone_name(35.0116, 135.7681) == "Asia/Tokyo"


def test_locationiq_parses_a_successful_response(monkeypatch):
    seen = {}

    def fake_request(method, url, *, provider, params, allow_list, empty_status_codes, redact):
        seen.update(
            method=method,
            url=url,
            provider=provider,
            params=dict(params),
            allow_list=allow_list,
            empty_status_codes=empty_status_codes,
            redact=redact,
        )
        return [BERLIN]

    monkeypatch.setattr("waitwise.providers.geocoding.request_json", fake_request)
    geocoder = LocationIQGeocoder(api_key="test-locationiq-key")
    hits = geocoder.geocode("Berlin")
    assert [hit.label for hit in hits] == ["Berlin, Germany"]
    assert [hit.region for hit in hits] == ["Berlin"]
    assert seen["method"] == "GET"
    assert seen["url"] == LOCATIONIQ_URL
    assert seen["provider"] == "LocationIQ"
    assert seen["allow_list"] is True
    assert seen["empty_status_codes"] == (404,)
    assert seen["params"] == {
        "key": "test-locationiq-key",
        "q": "Berlin",
        "format": "json",
        "addressdetails": "1",
        "limit": "5",
    }
    assert seen["redact"] == ("test-locationiq-key",)
    assert "test-locationiq-key" not in hits[0].label


def test_locationiq_missing_key_does_not_call_the_network(monkeypatch):
    monkeypatch.setenv("GEOCODER_PROVIDER", "locationiq")
    monkeypatch.delenv("LOCATIONIQ_API_KEY", raising=False)
    called = []
    monkeypatch.setattr(
        "waitwise.providers.geocoding.request_json",
        lambda *args, **kwargs: called.append(args),
    )
    geocoder = geocoder_from_environment()
    assert isinstance(geocoder, LocationIQGeocoder)
    with pytest.raises(GeocoderNotConfigured):
        geocoder.geocode("Berlin")
    assert called == []


def test_locationiq_empty_results_rate_limit_and_provider_failure(monkeypatch):
    payloads = iter([[], {"error": "Unable to geocode"}])

    def fake_request(*args, **kwargs):
        return next(payloads)

    monkeypatch.setattr("waitwise.providers.geocoding.request_json", fake_request)
    geocoder = LocationIQGeocoder(api_key="test-locationiq-key")
    assert geocoder.geocode("Nowhere") == []
    assert geocoder.geocode("Missing") == []
    assert parse_locationiq_results({"error": "Unable to geocode"}) == []

    def rate_limit(*args, **kwargs):
        raise ProviderError("LocationIQ", "rate limited the request", status_code=429)

    monkeypatch.setattr("waitwise.providers.geocoding.request_json", rate_limit)
    with pytest.raises(ProviderError) as limited:
        geocoder.geocode("Again")
    assert limited.value.status_code == 429
    assert "test-locationiq-key" not in str(limited.value)

    def provider_down(*args, **kwargs):
        raise ProviderError("LocationIQ", "HTTP 502", status_code=502)

    monkeypatch.setattr("waitwise.providers.geocoding.request_json", provider_down)
    with pytest.raises(ProviderError) as failed:
        geocoder.geocode("Later")
    assert failed.value.status_code == 502
    assert "test-locationiq-key" not in str(failed.value)


def test_provider_errors_keep_a_locationiq_key_out_of_the_message(monkeypatch):
    secret = "test-locationiq-key"

    def timed_out(*args, **kwargs):
        raise requests.Timeout(f"timed out for {LOCATIONIQ_URL}?key={secret}&q=Berlin")

    monkeypatch.setattr("waitwise.providers.http.requests.request", timed_out)
    with pytest.raises(ProviderError) as caught:
        request_json(
            "GET",
            LOCATIONIQ_URL,
            provider="LocationIQ",
            params={"key": secret, "q": "Berlin", "format": "json"},
            allow_list=True,
            redact=(secret,),
        )
    assert str(caught.value) == "LocationIQ: request timed out"
    assert secret not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True


def test_ttl_cache_expires_and_drops_the_oldest_entry():
    now = {"t": 0.0}
    cache = TtlCache(10, max_entries=1, clock=lambda: now["t"])
    cache.set("a", 1)
    assert cache.get("a") == 1
    now["t"] = 10
    assert cache.get("a") is None
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") is None
    assert cache.get("b") == 2
