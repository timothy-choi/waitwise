"""JSON API for place search, place detail, and crowd wait reports."""

from datetime import datetime

from flask import Blueprint, jsonify, request
from sqlalchemy import select
from werkzeug.exceptions import BadRequest

from waitwise.forecast import forecast_view
from waitwise.models import Place, WaitReport, db
from waitwise.validation import parse_json_wait_minutes
from waitwise.web import (
    _as_utc,
    current_estimate,
    places_matching,
    recent_reports,
    save_crowd_report,
)


def _utcnow():
    """Read the web clock at call time so tests can replace waitwise.web._utcnow."""
    from waitwise.web import _utcnow as web_now

    return web_now()

api = Blueprint("api", __name__, url_prefix="/api/v1")


def place_summary(place: Place) -> dict:
    return {
        "id": place.id,
        "slug": place.slug,
        "name": place.name,
        "category": place.category,
        "time_zone": place.time_zone,
        "is_demo": bool(place.is_demo),
        "provider": place.provider,
        "provider_id": place.provider_id,
    }


def report_payload(report: WaitReport) -> dict:
    return {
        "id": report.id,
        "place_id": report.place_id,
        "wait_minutes": report.wait_minutes,
        "observed_at": isoformat_utc(report.observed_at),
        "received_at": isoformat_utc(report.received_at),
        "source": report.source,
    }


def estimate_payload(place: Place, now: datetime) -> dict:
    estimate = current_estimate(place, now)
    return {
        "minutes": estimate["minutes"],
        "sample_count": estimate["sample_count"],
        "latest_observed_at": isoformat_utc(estimate["latest_observed_at"]),
    }


def place_detail_payload(place: Place, now: datetime) -> dict:
    payload = place_summary(place)
    payload.update(
        {
            "latitude": place.latitude,
            "longitude": place.longitude,
            "opening_hours": place.opening_hours,
            "estimate": estimate_payload(place, now),
            "reports": [report_payload(report) for report in recent_reports(place)],
            "forecast": forecast_payload(place, now),
        }
    )
    return payload


def forecast_payload(place: Place, now: datetime) -> dict:
    forecast = forecast_view(place, now)
    return {
        "available": forecast["available"],
        "generated_at": isoformat_utc(forecast["generated_at"]),
        "recommended_start": isoformat_utc(forecast["recommended_start"]),
        "recommended_end": isoformat_utc(forecast["recommended_end"]),
        "minutes": forecast["minutes"],
        "sample_count": forecast["sample_count"],
        "bucket": forecast["bucket"],
        "uses_demo_data": forecast["uses_demo_data"],
        "reason": forecast["reason"],
        "slots": forecast["slots"],
    }


def isoformat_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _as_utc(value).isoformat()


def json_error(message: str, status: int):
    return jsonify({"error": message}), status


def read_json_object():
    if not request.is_json:
        return None, json_error("Content-Type must be application/json.", 400)
    try:
        payload = request.get_json(silent=False)
    except BadRequest:
        return None, json_error("Request body is not valid JSON.", 400)
    if not isinstance(payload, dict):
        return None, json_error("Request body must be a JSON object.", 400)
    return payload, None


def place_by_slug(slug: str) -> Place | None:
    """Exact slug match. The deploy smoke check uses harbor-and-rye."""
    return db.session.scalar(select(Place).where(Place.slug == slug))


@api.get("/places")
def list_places():
    slug = request.args.get("slug", "").strip()
    if slug:
        place = place_by_slug(slug)
        return jsonify([place_summary(place)] if place is not None else [])
    term = request.args.get("q", "").strip()
    return jsonify([place_summary(place) for place in places_matching(term)])


@api.get("/places/<int:place_id>")
def get_place(place_id: int):
    place = db_get_place(place_id)
    if place is None:
        return json_error("Place not found.", 404)
    return jsonify(place_detail_payload(place, _utcnow()))


@api.post("/places/<int:place_id>/reports")
def create_report(place_id: int):
    place = db_get_place(place_id)
    if place is None:
        return json_error("Place not found.", 404)

    payload, error = read_json_object()
    if error is not None:
        return error

    parsed = parse_json_wait_minutes(payload.get("wait_minutes"))
    if not parsed.ok:
        return json_error(parsed.error, 400)

    report = save_crowd_report(place, parsed.minutes, _utcnow())
    return jsonify(report_payload(report)), 201


def db_get_place(place_id: int) -> Place | None:
    return db.session.get(Place, place_id)
