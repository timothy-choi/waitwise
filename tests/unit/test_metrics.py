"""Request metrics use bounded labels and the scrape endpoint requires its credential."""

import pytest

TOKEN = "scrape-token"
UNIT_DATABASE_URL = "postgresql+psycopg://unit:unit@127.0.0.1:1/waitwise_unit"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", UNIT_DATABASE_URL)
    monkeypatch.setenv("WAITWISE_METRICS_TOKEN", TOKEN)
    from waitwise import create_app

    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def _metrics(client):
    response = client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_requests_use_the_route_template_and_status_class(client, monkeypatch):
    monkeypatch.setattr("waitwise.api.db_get_place", lambda place_id: None)
    response = client.get("/api/v1/places/4242")
    assert response.status_code == 404

    body = _metrics(client)
    assert 'route="/api/v1/places/<int:place_id>"' in body
    assert 'status_class="4xx"' in body
    assert "places/4242" not in body
    assert 'route="/metrics"' not in body
    assert (
        'waitwise_http_request_errors_total{method="GET",route="/api/v1/places/<int:place_id>",status_class="4xx"}'
        not in body
    )


def test_server_errors_and_duration_are_recorded(client):
    response = client.get("/healthz")
    assert response.status_code == 503

    body = _metrics(client)
    assert 'waitwise_http_requests_total{method="GET",route="/healthz",status_class="5xx"}' in body
    assert 'waitwise_http_request_errors_total{method="GET",route="/healthz",status_class="5xx"}' in body
    assert "waitwise_http_request_duration_seconds_bucket" in body
    assert 'route="/healthz"' in body
    assert 'route="/metrics"' not in body


def test_metrics_without_the_scrape_credential_are_rejected(client, monkeypatch):
    denied = client.get("/metrics")
    assert denied.status_code == 401
    assert denied.get_data(as_text=True) == "Unauthorized\n"

    query = client.get(f"/metrics?token={TOKEN}")
    assert query.status_code == 401

    wrong = client.get("/metrics", headers={"Authorization": "Bearer wrong-token"})
    assert wrong.status_code == 401

    monkeypatch.delenv("WAITWISE_METRICS_TOKEN", raising=False)
    unset = client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert unset.status_code == 401
    assert TOKEN not in unset.get_data(as_text=True)


def test_unmatched_paths_do_not_become_labels(client):
    response = client.get("/no-such-page")
    assert response.status_code == 404

    body = _metrics(client)
    assert 'route="unmatched"' in body
    assert "no-such-page" not in body
