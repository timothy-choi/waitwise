"""Server-rendered place directory, place pages, and wait-report form."""

import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from sqlalchemy import select

from waitwise.models import Place, WaitReport, db
from waitwise.validation import parse_wait_minutes

bp = Blueprint("web", __name__)

ESTIMATE_WINDOW = timedelta(hours=1)
RECENT_REPORT_LIMIT = 20
DAY_LABELS = (
    ("monday", "Monday"),
    ("tuesday", "Tuesday"),
    ("wednesday", "Wednesday"),
    ("thursday", "Thursday"),
    ("friday", "Friday"),
    ("saturday", "Saturday"),
    ("sunday", "Sunday"),
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def median_minutes(values: list[int]) -> float:
    """Statistical median. An even count averages the two middle values."""
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2


def format_minutes(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return f"{value:.1f}"


def format_local(value: datetime, time_zone: str) -> str:
    local = _as_utc(value).astimezone(ZoneInfo(time_zone))
    return local.strftime("%b %d, %Y, %I:%M %p %Z")


def contains_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def places_matching(term: str) -> list[Place]:
    """Case-insensitive literal name search. An empty term returns every place."""
    statement = select(Place).order_by(Place.name.asc())
    if term:
        statement = statement.where(Place.name.ilike(contains_pattern(term), escape="\\"))
    return db.session.scalars(statement).all()


def opening_hour_lines(opening_hours: dict | None) -> list[str]:
    if not opening_hours:
        return []
    lines = []
    for key, label in DAY_LABELS:
        spans = opening_hours.get(key) or []
        if not spans:
            lines.append(f"{label}: Closed")
            continue
        rendered = ", ".join(f"{start}–{end}" for start, end in spans)
        lines.append(f"{label}: {rendered}")
    return lines


def current_estimate(place: Place, now: datetime) -> dict:
    """Median wait among reports observed during the last hour."""
    cutoff = now - ESTIMATE_WINDOW
    reports = db.session.scalars(
        select(WaitReport).where(
            WaitReport.place_id == place.id,
            WaitReport.observed_at >= cutoff,
            WaitReport.observed_at <= now,
        )
    ).all()
    if not reports:
        return {
            "available": False,
            "minutes": None,
            "sample_count": 0,
            "latest_observed_at": None,
        }

    waits = [report.wait_minutes for report in reports]
    latest = max(_as_utc(report.observed_at) for report in reports)
    count = len(reports)
    median = median_minutes(waits)
    noun = "report" if count == 1 else "reports"
    return {
        "available": True,
        "minutes": int(median) if median.is_integer() else median,
        "median_label": format_minutes(median),
        "sample_count": count,
        "summary": f"Median of {count} {noun} observed in the last hour.",
        "latest_observed_at": latest,
        "latest_label": format_local(latest, place.time_zone),
    }


def recent_reports(place: Place) -> list[WaitReport]:
    return db.session.scalars(
        select(WaitReport)
        .where(WaitReport.place_id == place.id)
        .order_by(WaitReport.observed_at.desc(), WaitReport.id.desc())
        .limit(RECENT_REPORT_LIMIT)
    ).all()


def recent_report_rows(place: Place) -> list[dict]:
    rows = []
    for report in recent_reports(place):
        rows.append(
            {
                "wait_minutes": report.wait_minutes,
                "observed_label": format_local(report.observed_at, place.time_zone),
                "source": report.source,
                "source_label": "Crowd report" if report.source == "crowd" else "Seed data",
            }
        )
    return rows


def render_place(place: Place, *, error: str | None = None, entered: str = "", status: int = 200):
    from waitwise.forecast import forecast_view

    now = _utcnow()
    body = render_template(
        "place.html",
        place=place,
        estimate=current_estimate(place, now),
        forecast=forecast_view(place, now),
        reports=recent_report_rows(place),
        hour_lines=opening_hour_lines(place.opening_hours),
        error=error,
        entered=entered,
    )
    return body, status


def find_place(place_id: int) -> Place:
    place = db.session.get(Place, place_id)
    if place is None:
        abort(404)
    return place


def save_crowd_report(place: Place, minutes: int, now: datetime) -> WaitReport:
    """Store one crowd report with server-generated UTC timestamps."""
    report = WaitReport(
        place_id=place.id,
        wait_minutes=minutes,
        observed_at=now,
        received_at=now,
        source="crowd",
    )
    db.session.add(report)
    db.session.commit()
    _publish_wait_reported(place.id, now)
    return report


def _publish_wait_reported(place_id: int, reported_at: datetime) -> None:
    """Publish after the report commit. A broker failure leaves the report saved."""
    from waitwise.publishing import EVENT_WAIT_REPORTED, publisher_for_request

    publisher = publisher_for_request()
    if publisher is None:
        return
    event_id = str(uuid.uuid4())
    payload = {
        "event_id": event_id,
        "place_id": place_id,
        "reported_at": _as_utc(reported_at).isoformat(),
    }
    try:
        publisher.publish(EVENT_WAIT_REPORTED, payload)
    except Exception:
        print(
            "FAIL publish wait.reported "
            f"event_id={event_id} place_id={place_id} outcome=broker_unavailable"
        )
        return
    finally:
        close = getattr(publisher, "close", None)
        if close is not None:
            close()
    print(
        "published wait.reported "
        f"event_id={event_id} place_id={place_id} reported_at={payload['reported_at']}"
    )


@bp.get("/")
def index():
    from waitwise.discovery import search_area, services_for

    geocoder, venues, zones = services_for(current_app)
    result = search_area(
        db.session,
        location=request.args.get("location", ""),
        choice_id=request.args.get("choice", ""),
        name_query=request.args.get("q", ""),
        geocoder=geocoder,
        venues=venues,
        time_zones=zones,
    )
    return render_template("index.html", result=result)


@bp.post("/nearby")
def nearby():
    """Find venues around coordinates posted by the browser. Nothing is stored for the visitor."""
    from waitwise.discovery import search_coordinates, services_for

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}

    _geocoder, venues, zones = services_for(current_app)
    result = search_coordinates(
        db.session,
        latitude=payload.get("latitude"),
        longitude=payload.get("longitude"),
        venues=venues,
        time_zones=zones,
    )
    status = 200
    if result.status == "invalid":
        status = 400
    elif result.status == "unavailable":
        status = 503
    return render_template("nearby_results.html", result=result), status


@bp.get("/demo")
def demo():
    term = request.args.get("q", "").strip()
    statement = select(Place).where(Place.is_demo.is_(True)).order_by(Place.name.asc(), Place.id.asc())
    if term:
        statement = statement.where(Place.name.ilike(contains_pattern(term), escape="\\"))
    places = db.session.scalars(statement).all()
    return render_template("demo.html", places=places, q=term)


@bp.get("/places/<int:place_id>")
def place_detail(place_id: int):
    return render_place(find_place(place_id))


@bp.post("/places/<int:place_id>/reports")
def create_report(place_id: int):
    place = find_place(place_id)
    raw = request.form.get("wait_minutes")
    parsed = parse_wait_minutes(raw)
    if not parsed.ok:
        return render_place(place, error=parsed.error, entered="" if raw is None else str(raw), status=400)

    save_crowd_report(place, parsed.minutes, _utcnow())
    return redirect(url_for("web.place_detail", place_id=place.id))


@bp.app_errorhandler(404)
def page_not_found(_error):
    return render_template("404.html"), 404
