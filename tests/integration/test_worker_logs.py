"""Collector and analyzer completion logs keep the existing exit codes."""

import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from tests.doubles import PlacesClientMock, WeatherClientMock
from tests.integration.fixtures import curated_elements, weather_reading
from waitwise.analyzer import run_analyzer
from waitwise.collector import run_collection
from waitwise.models import Forecast, Place, db
from waitwise.providers.http import ProviderError
from waitwise.providers.places import CURATED_PLACES

NOW = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
HOURS = {
    day: [["00:00", "24:00"]]
    for day in (
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    )
}


def _completion(output: str, worker: str) -> dict:
    matches = []
    for line in output.splitlines():
        if not line.startswith("{"):
            continue
        payload = json.loads(line)
        if payload.get("worker") == worker:
            matches.append(payload)
    assert len(matches) == 1
    return matches[0]


def _add_place(app, *, slug: str, name: str, time_zone: str) -> int:
    with app.app_context():
        place = Place(
            slug=slug,
            name=name,
            category="Cafe",
            time_zone=time_zone,
            opening_hours=HOURS,
            is_demo=False,
            created_at=NOW,
        )
        db.session.add(place)
        db.session.flush()
        place_id = place.id
        db.session.commit()
        db.session.remove()
        return place_id


def test_collector_success_log(capsys):
    code = run_collection(
        places_client=PlacesClientMock(curated_elements()),
        weather_client=WeatherClientMock(reading=weather_reading()),
    )

    assert code == 0
    output = capsys.readouterr().out
    assert "status: ok" in output
    record = _completion(output, "collector")
    assert record["outcome"] == "ok"
    assert record["timestamp"].endswith("+00:00")
    assert record["duration_seconds"] >= 0
    assert record["counts"]["places_saved"] == len(CURATED_PLACES)
    assert record["counts"]["weather_inserted"] == len(CURATED_PLACES)
    assert record["counts"]["failures"] == 0


def test_collector_partial_and_failed_logs(capsys):
    partial = run_collection(
        places_client=PlacesClientMock(curated_elements()),
        weather_client=WeatherClientMock(error=ProviderError("Open-Meteo", "request timed out")),
    )
    partial_output = capsys.readouterr().out
    assert partial == 1
    assert "status: partial" in partial_output
    partial_record = _completion(partial_output, "collector")
    assert partial_record["outcome"] == "partial"
    assert partial_record["counts"]["places_saved"] == len(CURATED_PLACES)
    assert partial_record["counts"]["failures"] == len(CURATED_PLACES)

    failed = run_collection(
        places_client=PlacesClientMock(error=ProviderError("Overpass", "every endpoint failed: mock")),
        weather_client=WeatherClientMock(reading=weather_reading()),
    )
    failed_output = capsys.readouterr().out
    assert failed == 1
    assert "status: failed" in failed_output
    failed_record = _completion(failed_output, "collector")
    assert failed_record["outcome"] == "failed"
    assert failed_record["counts"]["places_saved"] == 0
    assert failed_record["counts"]["failures"] == 0


def test_analyzer_insufficient_history_is_a_successful_run(app, capsys):
    _add_place(app, slug="blue-bottle", name="Blue Bottle", time_zone="America/Los_Angeles")

    with app.app_context():
        code = run_analyzer(now=NOW)

    assert code == 0
    output = capsys.readouterr().out
    assert "status: ok" in output
    record = _completion(output, "analyzer")
    assert record["outcome"] == "ok"
    assert record["counts"]["forecasts_stored"] == 1
    assert record["counts"]["insufficient_history"] == 1
    assert record["counts"]["failures"] == 0
    with app.app_context():
        forecast = db.session.scalar(select(Forecast))
        assert forecast.available is False
        assert forecast.unavailable_reason == "insufficient_history"
        db.session.remove()


def test_analyzer_partial_failure_stays_visible(app, capsys):
    _add_place(app, slug="blue-bottle", name="Blue Bottle", time_zone="America/Los_Angeles")
    _add_place(app, slug="bad-zone", name="Bad Zone", time_zone="Not/AZone")

    with app.app_context():
        code = run_analyzer(now=NOW)

    assert code == 1
    output = capsys.readouterr().out
    assert "status: failed" in output
    record = _completion(output, "analyzer")
    assert record["outcome"] == "partial"
    assert record["counts"]["forecasts_stored"] == 1
    assert record["counts"]["insufficient_history"] == 1
    assert record["counts"]["failures"] == 1


def test_analyzer_database_error_after_commit_is_partial(app, monkeypatch, capsys):
    _add_place(app, slug="blue-bottle", name="Blue Bottle", time_zone="America/Los_Angeles")
    failed_place_id = _add_place(
        app, slug="pike-place", name="Pike Place", time_zone="America/Los_Angeles"
    )
    original_commit = Session.commit
    original_execute = Session.execute
    original_rollback = Session.rollback
    database_down = False

    def commit(self, *args, **kwargs):
        commit.calls += 1
        if commit.calls > 1:
            raise OperationalError(
                "INSERT",
                {},
                Exception("postgresql://waitwise:super-secret-password@db.internal:5432/waitwise"),
            )
        return original_commit(self, *args, **kwargs)

    def rollback(self, *args, **kwargs):
        nonlocal database_down
        result = original_rollback(self, *args, **kwargs)
        if commit.calls > 1:
            database_down = True
        return result

    def execute(self, *args, **kwargs):
        if database_down:
            raise OperationalError(
                "SELECT",
                {},
                Exception("postgresql://waitwise:super-secret-password@db.internal:5432/waitwise"),
            )
        return original_execute(self, *args, **kwargs)

    commit.calls = 0
    monkeypatch.setattr(Session, "commit", commit)
    monkeypatch.setattr(Session, "rollback", rollback)
    monkeypatch.setattr(Session, "execute", execute)

    with app.app_context():
        code = run_analyzer(now=NOW)

    assert code == 1
    captured = capsys.readouterr()
    output = captured.out
    assert f"FAIL place {failed_place_id} Pike Place: OperationalError" in output
    assert "status: failed" in output
    assert "super-secret-password" not in output
    assert "super-secret-password" not in captured.err
    assert "db.internal" not in output
    record = _completion(output, "analyzer")
    assert record["outcome"] == "partial"
    assert record["counts"]["forecasts_stored"] == 1
    assert record["counts"]["failures"] == 1
    database_down = False
    with app.app_context():
        stored = db.session.scalars(select(Forecast)).all()
        assert len(stored) == 1
        db.session.remove()
