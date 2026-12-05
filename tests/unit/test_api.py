"""REST handlers through Flask's test client.

Database lookups and saves are replaced in the test. Nothing connects to
PostgreSQL.
"""

from datetime import datetime, timezone

import pytest

from waitwise.models import Place, WaitReport

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)
UNIT_DATABASE_URL = "postgresql+psycopg://unit:unit@127.0.0.1:1/waitwise_unit"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", UNIT_DATABASE_URL)
    from waitwise import create_app

    app = create_app()
    assert app.config["SQLALCHEMY_DATABASE_URI"] == UNIT_DATABASE_URL
    app.config["TESTING"] = True
    monkeypatch.setattr("waitwise.api._utcnow", lambda: NOW)
    return app.test_client()


def place():
    return Place(
        id=1,
        slug="harbor-and-rye",
        name="Harbor & Rye",
        category="Restaurant",
        time_zone="America/Los_Angeles",
        opening_hours={"thursday": [["17:00", "22:00"]]},
        is_demo=True,
        provider=None,
        provider_id=None,
        latitude=37.8,
        longitude=-122.4,
        created_at=NOW,
    )


def report():
    row = WaitReport(
        place_id=1,
        wait_minutes=15,
        observed_at=NOW,
        received_at=NOW,
        source="crowd",
    )
    row.id = 41
    return row


def forecast_view(_place, _now):
    return {
        "available": True,
        "reason": None,
        "generated_at": NOW,
        "recommended_start": datetime(2026, 12, 4, 1, 30, tzinfo=timezone.utc),
        "recommended_end": datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc),
        "minutes": 24.5,
        "sample_count": 2,
        "bucket": "same_weekday",
        "uses_demo_data": True,
        "slots": [],
    }


def test_get_places_and_place_detail(client, monkeypatch):
    monkeypatch.setattr("waitwise.api.places_matching", lambda term: [place()] if term == "" else [])
    response = client.get("/api/v1/places")
    assert response.status_code == 200
    assert response.json == [
        {
            "id": 1,
            "slug": "harbor-and-rye",
            "name": "Harbor & Rye",
            "category": "Restaurant",
            "time_zone": "America/Los_Angeles",
            "is_demo": True,
            "provider": None,
            "provider_id": None,
        }
    ]

    monkeypatch.setattr("waitwise.api.db_get_place", lambda place_id: place() if place_id == 1 else None)
    monkeypatch.setattr(
        "waitwise.api.current_estimate",
        lambda _place, _now: {
            "minutes": 12,
            "sample_count": 2,
            "latest_observed_at": NOW,
        },
    )
    monkeypatch.setattr("waitwise.api.recent_reports", lambda _place: [report()])
    monkeypatch.setattr("waitwise.api.forecast_view", forecast_view)

    detail = client.get("/api/v1/places/1")
    assert detail.status_code == 200
    body = detail.json
    assert body["name"] == "Harbor & Rye"
    assert body["estimate"] == {
        "minutes": 12,
        "sample_count": 2,
        "latest_observed_at": "2026-12-03T20:00:00+00:00",
    }
    assert body["reports"][0]["wait_minutes"] == 15
    assert body["reports"][0]["source"] == "crowd"
    assert body["forecast"]["available"] is True
    assert body["forecast"]["minutes"] == 24.5
    assert body["forecast"]["recommended_start"] == "2026-12-04T01:30:00+00:00"


def test_post_saves_an_integer_and_rejects_invalid_bodies_without_saving(client, monkeypatch):
    saved = []

    def fake_save(selected, minutes, now):
        saved.append((selected.id, minutes, now))
        return report()

    monkeypatch.setattr("waitwise.api.db_get_place", lambda place_id: place() if place_id == 1 else None)
    monkeypatch.setattr("waitwise.api.save_crowd_report", fake_save)

    created = client.post("/api/v1/places/1/reports", json={"wait_minutes": 15})
    assert created.status_code == 201
    assert created.json["wait_minutes"] == 15
    assert created.json["source"] == "crowd"
    assert saved == [(1, 15, NOW)]

    saved.clear()
    for body in (
        {"wait_minutes": "15"},
        {"wait_minutes": True},
        {"wait_minutes": 15.5},
        {},
        {"wait_minutes": 241},
    ):
        rejected = client.post("/api/v1/places/1/reports", json=body)
        assert rejected.status_code == 400
        assert "error" in rejected.json
    malformed = client.post(
        "/api/v1/places/1/reports",
        data="{not json",
        headers={"Content-Type": "application/json"},
    )
    assert malformed.status_code == 400
    assert saved == []


def test_unknown_place_returns_json_404_without_saving(client, monkeypatch):
    saved = []
    monkeypatch.setattr("waitwise.api.db_get_place", lambda _place_id: None)
    monkeypatch.setattr(
        "waitwise.api.save_crowd_report",
        lambda *_args: saved.append("saved") or report(),
    )

    missing = client.get("/api/v1/places/999999")
    assert missing.status_code == 404
    assert missing.json == {"error": "Place not found."}
    assert missing.content_type.startswith("application/json")

    posted = client.post("/api/v1/places/999999/reports", json={"wait_minutes": 15})
    assert posted.status_code == 404
    assert posted.json == {"error": "Place not found."}
    assert saved == []


def test_slug_lookup_returns_the_labeled_demo_place(client, monkeypatch):
    monkeypatch.setattr(
        "waitwise.api.place_by_slug",
        lambda slug: place() if slug == "harbor-and-rye" else None,
    )
    found = client.get("/api/v1/places?slug=harbor-and-rye")
    assert found.status_code == 200
    assert found.json[0]["slug"] == "harbor-and-rye"
    assert found.json[0]["name"] == "Harbor & Rye"
    assert found.json[0]["is_demo"] is True

    missing = client.get("/api/v1/places?slug=missing-place")
    assert missing.status_code == 200
    assert missing.json == []
