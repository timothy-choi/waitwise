"""One-shot forecast analyzer.

Run with `python -m waitwise.analyzer` while Flask is stopped. The command
uses DATABASE_URL, replaces the current forecast for every place, and saves
an unavailable result when a place has no eligible arrival window.

A stored forecast is replaced only when this run's generated_at is at least
as new as the row already there. An older in-flight result does not overwrite
a newer forecast. The RabbitMQ consumer uses the same write.
"""

import time
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from zoneinfo import ZoneInfoNotFoundError

from waitwise.forecast import ObservedWait, build_forecast, slot_records
from waitwise.models import Forecast, Place, WaitReport, db
from waitwise.worker_log import log_worker_run


def main() -> int:
    from waitwise import create_app

    started = time.perf_counter()
    try:
        app = create_app()
    except RuntimeError as exc:
        print(f"FAIL setup: {exc}")
        print("status: failed")
        _log_analyzer(started, "failed", _analyzer_counts())
        return 1

    with app.app_context():
        return run_analyzer(started_perf=started)


def run_analyzer(now: datetime | None = None, started_perf: float | None = None) -> int:
    """Replace each place's forecast. The clock defaults to the current UTC time."""
    started = time.perf_counter() if started_perf is None else started_perf
    generated_at = now or datetime.now(timezone.utc)
    print("WaitWise analyzer")
    print(f"generated_at: {generated_at.isoformat()}")
    counts = _analyzer_counts()
    try:
        places = db.session.scalars(select(Place).order_by(Place.id.asc())).all()
    except SQLAlchemyError as exc:
        return _database_failure(started, counts, exc)
    # Commit and rollback expire ORM attributes. Keep the log fields as plain
    # values so a later database outage cannot reload them.
    labels = [(place.id, place.name) for place in places]
    counts["places"] = len(places)
    for place, (place_id, place_name) in zip(places, labels, strict=True):
        try:
            result = _forecast_place(place, generated_at)
            action = _save_forecast(place_id, generated_at, result)
            db.session.commit()
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            _rollback()
            counts["failures"] += 1
            print(f"FAIL place {place_id} {place_name}: {exc}")
            continue
        except SQLAlchemyError as exc:
            counts["failures"] += 1
            return _database_failure(started, counts, exc, place_id, place_name)
        if action == "kept_newer":
            print(f"place {place_id} {place_name}: kept newer forecast")
            continue
        counts["forecasts_stored"] += 1
        if result.available and result.recommended is not None:
            counts["available"] += 1
        else:
            counts["unavailable"] += 1
            if result.reason == "insufficient_history":
                counts["insufficient_history"] += 1
        _print_place(place_id, place_name, result)
    try:
        forecast_count = db.session.scalar(select(func.count()).select_from(Forecast))
    except SQLAlchemyError as exc:
        return _database_failure(started, counts, exc)
    print(f"forecasts: {forecast_count}")
    if counts["failures"] and counts["forecasts_stored"]:
        print("status: failed")
        _log_analyzer(started, "partial", counts)
        return 1
    if counts["failures"]:
        print("status: failed")
        _log_analyzer(started, "failed", counts)
        return 1
    print("status: ok")
    _log_analyzer(started, "ok", counts)
    return 0


def _database_failure(
    started: float,
    counts: dict[str, int],
    exc: SQLAlchemyError,
    place_id: int | None = None,
    place_name: str | None = None,
) -> int:
    """Stop after a database error. One completion line, and no connection details."""
    _rollback()
    outcome = "partial" if counts["forecasts_stored"] else "failed"
    if place_id is None:
        print(f"FAIL database: {_safe_db_error(exc)}")
    else:
        print(f"FAIL place {place_id} {place_name}: {_safe_db_error(exc)}")
    print("status: failed")
    _log_analyzer(started, outcome, counts)
    return 1


def _rollback() -> None:
    try:
        db.session.rollback()
    except SQLAlchemyError:
        return


def _safe_db_error(exc: SQLAlchemyError) -> str:
    return exc.__class__.__name__


def _analyzer_counts() -> dict[str, int]:
    return {
        "places": 0,
        "forecasts_stored": 0,
        "available": 0,
        "unavailable": 0,
        "insufficient_history": 0,
        "failures": 0,
    }


def _log_analyzer(started: float, outcome: str, counts: dict[str, int]) -> None:
    log_worker_run(worker="analyzer", outcome=outcome, started_perf=started, counts=counts)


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


class UnknownPlace(LookupError):
    """The event names a place that is not in the database."""


def recompute_place(place_id: int, generated_at: datetime) -> str:
    """Recompute one place, commit, and return the forecast outcome.

    insufficient_history is a successful stored result. kept_newer means a
    newer forecast was left in place. The caller acknowledges a delivery only
    after this commit returns.
    """
    place = db.session.get(Place, place_id)
    if place is None:
        raise UnknownPlace(place_id)
    place_name = place.name
    result = _forecast_place(place, generated_at)
    action = _save_forecast(place_id, generated_at, result)
    db.session.commit()
    if action == "kept_newer":
        print(f"place {place_id} {place_name}: kept newer forecast")
        return "kept_newer"
    _print_place(place_id, place_name, result)
    if result.available and result.recommended is not None:
        return "recommended"
    return result.reason


def _save_forecast(place_id: int, generated_at: datetime, result) -> str:
    """Insert or replace one forecast. Return stored or kept_newer."""
    last_error: IntegrityError | None = None
    for _attempt in range(2):
        try:
            return _write_forecast(place_id, generated_at, result)
        except IntegrityError as exc:
            _rollback()
            last_error = exc
    assert last_error is not None
    raise last_error


def _write_forecast(place_id: int, generated_at: datetime, result) -> str:
    row = db.session.scalar(
        select(Forecast).where(Forecast.place_id == place_id).with_for_update()
    )
    if row is not None and _as_utc(row.generated_at) > _as_utc(generated_at):
        return "kept_newer"
    if row is None:
        row = Forecast(place_id=place_id)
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
    else:
        row.available = False
        row.unavailable_reason = result.reason
        row.recommended_start = None
        row.recommended_end = None
        row.predicted_minutes = None
        row.sample_count = None
        row.bucket = None
    db.session.flush()
    return "stored"


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _print_place(place_id: int, place_name: str, result) -> None:
    if not result.available or result.recommended is None:
        print(f"place {place_id} {place_name}: unavailable {result.reason}")
        return
    slot = result.recommended
    window = f"{slot.start.isoformat()}–{slot.end.isoformat()}"
    demo = " demo_data" if result.uses_demo_data else ""
    print(
        f"place {place_id} {place_name}: recommended {window} "
        f"wait {slot.minutes:g} minutes samples {slot.sample_count} "
        f"bucket {slot.bucket}{demo}"
    )


if __name__ == "__main__":
    raise SystemExit(main())
