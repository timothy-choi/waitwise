"""One-shot forecast analyzer.

Run with `python -m waitwise.analyzer` while Flask is stopped. The command
uses DATABASE_URL, replaces the current forecast for every place, and saves
an unavailable result when a place has no eligible arrival window.
"""

from datetime import datetime, timezone

from sqlalchemy import func, select
from zoneinfo import ZoneInfoNotFoundError

from waitwise.forecast import ObservedWait, build_forecast, slot_records
from waitwise.models import Forecast, Place, WaitReport, db


def main() -> int:
    from waitwise import create_app

    try:
        app = create_app()
    except RuntimeError as exc:
        print(f"FAIL setup: {exc}")
        print("status: failed")
        return 1

    with app.app_context():
        return run_analyzer()


def run_analyzer(now: datetime | None = None) -> int:
    """Replace each place's forecast. The clock defaults to the current UTC time."""
    generated_at = now or datetime.now(timezone.utc)
    print("WaitWise analyzer")
    print(f"generated_at: {generated_at.isoformat()}")
    places = db.session.scalars(select(Place).order_by(Place.id.asc())).all()
    failures = 0
    for place in places:
        try:
            result = _forecast_place(place, generated_at)
            _save_forecast(place, generated_at, result)
            db.session.commit()
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            db.session.rollback()
            failures += 1
            print(f"FAIL place {place.id} {place.name}: {exc}")
            continue
        _print_place(place, result)
    forecast_count = db.session.scalar(select(func.count()).select_from(Forecast))
    print(f"forecasts: {forecast_count}")
    if failures:
        print("status: failed")
        return 1
    print("status: ok")
    return 0


def _forecast_place(place: Place, now: datetime):
    reports = db.session.scalars(select(WaitReport).where(WaitReport.place_id == place.id)).all()
    observations = [
        ObservedWait(
            observed_at=report.observed_at,
            wait_minutes=report.wait_minutes,
            source=report.source,
        )
        for report in reports
    ]
    return build_forecast(
        opening_hours=place.opening_hours,
        observations=observations,
        now=now,
        time_zone=place.time_zone,
        is_demo=bool(place.is_demo),
    )


def _save_forecast(place: Place, generated_at: datetime, result) -> None:
    row = db.session.scalar(select(Forecast).where(Forecast.place_id == place.id))
    if row is None:
        row = Forecast(place_id=place.id)
        db.session.add(row)
    row.generated_at = generated_at
    row.uses_demo_data = result.uses_demo_data
    row.slots = slot_records(result)
    if result.available and result.recommended is not None:
        row.available = True
        row.unavailable_reason = None
        row.recommended_start = result.recommended.start
        row.recommended_end = result.recommended.end
        row.predicted_minutes = result.recommended.minutes
        row.sample_count = result.recommended.sample_count
        row.bucket = result.recommended.bucket
        return
    row.available = False
    row.unavailable_reason = result.reason
    row.recommended_start = None
    row.recommended_end = None
    row.predicted_minutes = None
    row.sample_count = None
    row.bucket = None


def _print_place(place: Place, result) -> None:
    if not result.available or result.recommended is None:
        print(f"place {place.id} {place.name}: unavailable {result.reason}")
        return
    slot = result.recommended
    window = f"{slot.start.isoformat()}–{slot.end.isoformat()}"
    demo = " demo_data" if result.uses_demo_data else ""
    print(
        f"place {place.id} {place.name}: recommended {window} "
        f"wait {slot.minutes:g} minutes samples {slot.sample_count} "
        f"bucket {slot.bucket}{demo}"
    )


if __name__ == "__main__":
    raise SystemExit(main())
