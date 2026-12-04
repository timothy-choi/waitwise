"""Readiness responses stay small when PostgreSQL is up or unreachable."""

import pytest
from sqlalchemy.orm import Session

UNIT_DATABASE_URL = "postgresql+psycopg://unit:unit@127.0.0.1:1/waitwise_unit"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", UNIT_DATABASE_URL)
    from waitwise import create_app

    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def test_healthz_is_unavailable_without_database_details(client):
    response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json == {"status": "unavailable"}
    body = response.get_data(as_text=True)
    assert "127.0.0.1" not in body
    assert "waitwise_unit" not in body
    assert "OperationalError" not in body


def test_healthz_hides_the_database_exception(client, monkeypatch):
    def explode(self, statement, *args, **kwargs):
        raise RuntimeError("postgres://db-secret.internal/waitwise password=hidden")

    monkeypatch.setattr(Session, "execute", explode)
    response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json == {"status": "unavailable"}
    body = response.get_data(as_text=True)
    assert "db-secret.internal" not in body
    assert "password=hidden" not in body


def test_healthz_is_ready_when_the_query_succeeds(client, monkeypatch):
    monkeypatch.setattr(Session, "execute", lambda self, statement, *args, **kwargs: None)
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json == {"status": "ok"}
