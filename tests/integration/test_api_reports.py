"""Crowd reports travel through the API and PostgreSQL."""

from datetime import datetime, timezone

from sqlalchemy import func, select

from waitwise.models import Place, WaitReport, db


def _place_count():
    return db.session.scalar(select(func.count()).select_from(Place))


def _report_count():
    return db.session.scalar(select(func.count()).select_from(WaitReport))


def test_post_report_is_returned_by_the_following_get(app, client):
    with app.app_context():
        assert _place_count() == 0
        place = Place(
            slug="harbor-and-rye",
            name="Harbor & Rye",
            category="Restaurant",
            time_zone="America/Los_Angeles",
            is_demo=True,
            created_at=datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc),
        )
        db.session.add(place)
        db.session.commit()
        place_id = place.id
        db.session.remove()

    created = client.post(f"/api/v1/places/{place_id}/reports", json={"wait_minutes": 15})
    assert created.status_code == 201
    assert created.json["place_id"] == place_id
    assert created.json["wait_minutes"] == 15
    assert created.json["source"] == "crowd"
    report_id = created.json["id"]

    detail = client.get(f"/api/v1/places/{place_id}")
    assert detail.status_code == 200
    match = next(report for report in detail.json["reports"] if report["id"] == report_id)
    assert match["wait_minutes"] == 15
    assert match["source"] == "crowd"
    assert match["place_id"] == place_id


def test_invalid_submissions_do_not_add_a_row(app, client):
    with app.app_context():
        place = Place(
            slug="harbor-and-rye",
            name="Harbor & Rye",
            category="Restaurant",
            time_zone="America/Los_Angeles",
            is_demo=True,
            created_at=datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc),
        )
        db.session.add(place)
        db.session.commit()
        place_id = place.id
        before = _report_count()
        db.session.remove()

    for body in ({"wait_minutes": "15"}, {"wait_minutes": 241}, {"wait_minutes": True}):
        response = client.post(f"/api/v1/places/{place_id}/reports", json=body)
        assert response.status_code == 400

    with app.app_context():
        assert _report_count() == before
        db.session.remove()
