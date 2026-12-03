"""Server-rendered place directory, place pages, and wait-report form."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, redirect, render_template, request, url_for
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
        return {"available": False, "sample_count": 0}

    waits = [report.wait_minutes for report in reports]
    latest = max(_as_utc(report.observed_at) for report in reports)
    count = len(reports)
    noun = "report" if count == 1 else "reports"
    return {
        "available": True,
        "median_label": format_minutes(median_minutes(waits)),
        "sample_count": count,
        "summary": f"Median of {count} {noun} observed in the last hour.",
        "latest_label": format_local(latest, place.time_zone),
    }


def recent_report_rows(place: Place) -> list[dict]:
    reports = db.session.scalars(
        select(WaitReport)
        .where(WaitReport.place_id == place.id)
        .order_by(WaitReport.observed_at.desc(), WaitReport.id.desc())
        .limit(RECENT_REPORT_LIMIT)
    ).all()
    rows = []
    for report in reports:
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
    now = _utcnow()
    body = render_template(
        "place.html",
        place=place,
        estimate=current_estimate(place, now),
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


@bp.get("/")
def index():
    term = request.args.get("q", "").strip()
    statement = select(Place).order_by(Place.name.asc())
    if term:
        statement = statement.where(Place.name.ilike(contains_pattern(term), escape="\\"))
    places = db.session.scalars(statement).all()
    return render_template("index.html", places=places, q=term)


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

    now = _utcnow()
    db.session.add(
        WaitReport(
            place_id=place.id,
            wait_minutes=parsed.minutes,
            observed_at=now,
            received_at=now,
            source="crowd",
        )
    )
    db.session.commit()
    return redirect(url_for("web.place_detail", place_id=place.id))


@bp.app_errorhandler(404)
def page_not_found(_error):
    return render_template("404.html"), 404
