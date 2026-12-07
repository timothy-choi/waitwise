"""Collector events, the RabbitMQ consumer, and one forecast per place."""

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from tests.doubles import InMemoryBrokerFake, PlacesClientMock, WeatherClientMock
from tests.integration.fixtures import curated_elements, weather_reading
from waitwise.analyzer import recompute_place, run_analyzer
from waitwise.analyzer_consumer import serve
from waitwise.collector import run_collection
from waitwise.models import Forecast, OutboxEvent, Place, WaitReport, db
from waitwise.outbox import relay_pending
from waitwise.providers.http import ProviderError
from waitwise.providers.places import CURATED_PLACES
from waitwise.publishing import RabbitMQPublisher, open_connection

NOW = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
OLDER = NOW - timedelta(hours=1)
BLUE_BOTTLE = "node/1246390510"
TEST_QUEUE = "waitwise_test.place_inputs_refreshed"
HOURS = {day: [["17:00", "22:00"]] for day in (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)}
CROWD = (
    (datetime(2026, 11, 26, 1, 40, tzinfo=timezone.utc), 10),
    (datetime(2026, 11, 19, 1, 50, tzinfo=timezone.utc), 30),
)


def test_collector_publishes_committed_refreshes_only(app):
    elements = curated_elements()
    failed_provider_id = CURATED_PLACES[0].provider_id
    elements[failed_provider_id] = {"type": "node", "id": 1, "tags": {}}
    broker = InMemoryBrokerFake()

    code = run_collection(
        places_client=PlacesClientMock(elements),
        weather_client=WeatherClientMock(reading=weather_reading()),
        publisher=broker,
    )

    assert code == 1
    with app.app_context():
        saved_ids = set(db.session.scalars(select(Place.id)).all())
        failed = db.session.scalar(select(Place).where(Place.provider_id == failed_provider_id))
        db.session.remove()
    assert failed is None
    assert len(broker.published) == len(saved_ids) == len(CURATED_PLACES) - 1
    published_ids = set()
    for event in broker.published:
        assert event["event"] == "place_inputs_refreshed"
        payload = event["payload"]
        assert payload["event"] == "place_inputs_refreshed"
        assert payload["event_id"]
        datetime.fromisoformat(payload["refreshed_at"])
        published_ids.add(payload["place_id"])
    assert published_ids == saved_ids


def test_weather_failure_still_publishes_the_committed_place(app):
    broker = InMemoryBrokerFake()

    code = run_collection(
        places_client=PlacesClientMock(curated_elements()),
        weather_client=WeatherClientMock(error=ProviderError("Open-Meteo", "offline")),
        publisher=broker,
    )

    assert code == 1
    assert len(broker.published) == len(CURATED_PLACES)
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Place)) == len(CURATED_PLACES)
        db.session.remove()


def test_collector_publishes_nothing_when_no_place_is_committed():
    broker = InMemoryBrokerFake()

    code = run_collection(
        places_client=PlacesClientMock(error=ProviderError("Overpass", "every endpoint failed: mock")),
        weather_client=WeatherClientMock(reading=weather_reading()),
        publisher=broker,
    )

    assert code == 1
    assert broker.published == []


def test_publish_failure_keeps_the_committed_place_and_exits_nonzero(app, capsys):
    code = run_collection(
        places_client=PlacesClientMock(curated_elements()),
        weather_client=WeatherClientMock(reading=weather_reading()),
        publisher=_SecretFailingPublisher(),
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "status: partial" in captured.out
    assert "The place refresh stayed committed" in captured.out
    assert "super-secret-password" not in captured.out
    assert "broker.internal" not in captured.out
    assert "super-secret-password" not in captured.err
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Place)) == len(CURATED_PLACES)
        db.session.remove()


def test_collector_event_is_consumed_into_the_place_forecast(app, client, monkeypatch, capsys):
    url = _broker_url()
    _purge(url)
    monkeypatch.setattr("waitwise.api._utcnow", lambda: NOW)
    code = run_collection(
        places_client=PlacesClientMock(curated_elements()),
        weather_client=WeatherClientMock(reading=weather_reading()),
        publisher=RabbitMQPublisher(url, TEST_QUEUE),
    )
    assert code == 0
    peeked = _requeue_one_persistent_message(url)
    assert peeked["event"] == "place_inputs_refreshed"
    assert int(peeked["delivery_mode"]) == 2

    with app.app_context():
        place = db.session.scalar(select(Place).where(Place.provider_id == BLUE_BOTTLE))
        place_id = place.id
        _add_crowd(place_id)
        db.session.commit()
        db.session.remove()

    assert serve(
        url=url,
        queue=TEST_QUEUE,
        now=NOW,
        stop_after=len(CURATED_PLACES),
        idle_seconds=2,
        requeue_delay_seconds=0.05,
    ) == 0
    output = capsys.readouterr().out
    published = {
        int(place_text): event_id
        for event_id, place_text in re.findall(
            r"published place_inputs_refreshed event_id=(\S+) place_id=(\d+)",
            output,
        )
    }
    consumed = re.findall(
        r"consumed place_inputs_refreshed event_id=(\S+) place_id=(\d+) "
        r"outcome=(\S+) generated_at=(\S+)",
        output,
    )
    assert set(published) == {int(row[1]) for row in consumed}
    for event_id, place_text, outcome, generated_at in consumed:
        assert published[int(place_text)] == event_id
        assert generated_at == NOW.isoformat()
        if int(place_text) == place_id:
            assert outcome == "recommended"
        else:
            assert outcome == "insufficient_history"

    with app.app_context():
        forecast = db.session.scalar(select(Forecast).where(Forecast.place_id == place_id))
        assert forecast.available is True
        assert forecast.predicted_minutes == 20
        assert forecast.sample_count == 2
        assert forecast.bucket == "same_weekday"
        assert forecast.recommended_start == datetime(2026, 12, 3, 1, 30, tzinfo=timezone.utc)
        assert forecast.recommended_end == datetime(2026, 12, 3, 2, 0, tzinfo=timezone.utc)
        assert forecast.generated_at == NOW
        assert db.session.scalar(select(func.count()).select_from(Forecast)) == len(CURATED_PLACES)
        db.session.remove()

    detail = client.get(f"/api/v1/places/{place_id}")
    assert detail.status_code == 200
    body = detail.json["forecast"]
    assert body["available"] is True
    assert body["minutes"] == 20
    assert body["sample_count"] == 2
    assert body["bucket"] == "same_weekday"
    assert body["recommended_start"] == "2026-12-03T01:30:00+00:00"
    assert body["recommended_end"] == "2026-12-03T02:00:00+00:00"
    assert body["generated_at"] == "2026-12-03T00:00:00+00:00"
    assert _queue_depth(url) == 0


def test_failed_forecast_write_is_redelivered_once(app, monkeypatch, capsys):
    url = _broker_url()
    _purge(url)
    place_id = _insert_place(app)
    with app.app_context():
        _add_crowd(place_id)
        db.session.commit()
        db.session.remove()
    event_id = "redelivery-event"
    publisher = RabbitMQPublisher(url, TEST_QUEUE)
    publisher.publish(
        "place_inputs_refreshed",
        {
            "event": "place_inputs_refreshed",
            "event_id": event_id,
            "place_id": place_id,
            "refreshed_at": NOW.isoformat(),
        },
    )
    publisher.close()

    original_commit = Session.commit
    calls = {"count": 0}

    def commit(self, *args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OperationalError(
                "COMMIT",
                {},
                Exception("amqp://waitwise:super-secret-password@broker.internal:5672/vhost"),
            )
        return original_commit(self, *args, **kwargs)

    monkeypatch.setattr(Session, "commit", commit)
    assert serve(
        url=url,
        queue=TEST_QUEUE,
        now=NOW,
        stop_after=1,
        idle_seconds=2,
        requeue_delay_seconds=0.05,
    ) == 0
    failed = capsys.readouterr()
    assert f"FAIL forecast event_id={event_id} place_id={place_id}: OperationalError" in failed.out
    assert "super-secret-password" not in failed.out
    assert "broker.internal" not in failed.out
    assert _queue_depth(url) == 1
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Forecast)) == 0
        db.session.remove()

    assert serve(
        url=url,
        queue=TEST_QUEUE,
        now=NOW,
        stop_after=1,
        idle_seconds=2,
        requeue_delay_seconds=0.05,
    ) == 0
    saved = capsys.readouterr().out
    assert (
        f"consumed place_inputs_refreshed event_id={event_id} place_id={place_id} "
        f"outcome=recommended generated_at={NOW.isoformat()}"
    ) in saved
    with app.app_context():
        rows = db.session.scalars(select(Forecast).where(Forecast.place_id == place_id)).all()
        assert len(rows) == 1
        assert rows[0].generated_at == NOW
        assert rows[0].predicted_minutes == 20
        db.session.remove()
    assert calls["count"] == 2
    assert _queue_depth(url) == 0


def test_retry_exhaustion_drops_the_failing_event_and_acks_the_next(app, monkeypatch, capsys):
    url = _broker_url()
    _purge(url)
    failing_place_id = _insert_place(app, slug="retry-exhausted", name="Retry Exhausted")
    valid_place_id = _insert_place(app, slug="retry-valid", name="Retry Valid")
    with app.app_context():
        _add_crowd(valid_place_id)
        db.session.commit()
        db.session.remove()
    failing_event = "permanent-failure"
    valid_event = "valid-after-failure"
    publisher = RabbitMQPublisher(url, TEST_QUEUE)
    for event_id, place_id in (
        (failing_event, failing_place_id),
        (valid_event, valid_place_id),
    ):
        publisher.publish(
            "place_inputs_refreshed",
            {
                "event": "place_inputs_refreshed",
                "event_id": event_id,
                "place_id": place_id,
                "refreshed_at": NOW.isoformat(),
            },
        )
    publisher.close()

    original_recompute = recompute_place
    attempts = {"count": 0}

    def recompute(place_id, generated_at):
        if place_id == failing_place_id:
            attempts["count"] += 1
            raise OperationalError(
                "COMMIT",
                {},
                Exception("postgresql://waitwise:super-secret-password@db.internal:5432/waitwise"),
            )
        return original_recompute(place_id, generated_at)

    monkeypatch.setattr("waitwise.analyzer_consumer.recompute_place", recompute)
    assert (
        serve(
            url=url,
            queue=TEST_QUEUE,
            now=NOW,
            stop_after=3,
            idle_seconds=2,
            requeue_delay_seconds=0.05,
        )
        == 0
    )
    output = capsys.readouterr().out
    assert (
        output.count(
            f"FAIL forecast event_id={failing_event} place_id={failing_place_id}: OperationalError"
        )
        == 1
    )
    assert (
        output.count(
            "discarded place_inputs_refreshed "
            f"event_id={failing_event} place_id={failing_place_id} outcome=retry_exhausted"
        )
        == 1
    )
    assert "super-secret-password" not in output
    assert "db.internal" not in output
    assert (
        f"consumed place_inputs_refreshed event_id={valid_event} place_id={valid_place_id} "
        f"outcome=recommended generated_at={NOW.isoformat()}"
    ) in output
    assert attempts["count"] == 2
    assert _queue_depth(url) == 0
    with app.app_context():
        failed_rows = db.session.scalars(
            select(Forecast).where(Forecast.place_id == failing_place_id)
        ).all()
        saved = db.session.scalar(select(Forecast).where(Forecast.place_id == valid_place_id))
        assert failed_rows == []
        assert saved.generated_at == NOW
        assert saved.predicted_minutes == 20
        db.session.remove()


def test_malformed_delivery_is_not_requeued(app, capsys):
    url = _broker_url()
    _purge(url)
    _publish_raw(url, b"not-json")
    publisher = RabbitMQPublisher(url, TEST_QUEUE)
    publisher.publish(
        "place_inputs_refreshed",
        {
            "event": "place_inputs_refreshed",
            "event_id": "missing-place",
            "place_id": 999999,
            "refreshed_at": NOW.isoformat(),
        },
    )
    publisher.close()

    assert serve(
        url=url,
        queue=TEST_QUEUE,
        now=NOW,
        stop_after=2,
        idle_seconds=2,
        requeue_delay_seconds=0.05,
    ) == 0

    output = capsys.readouterr().out
    assert "discarded delivery: malformed JSON" in output
    assert "event_id=missing-place place_id=999999 outcome=unknown_place" in output
    assert "consumed place_inputs_refreshed" not in output
    assert _queue_depth(url) == 0
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Forecast)) == 0
        db.session.remove()


def test_older_forecast_does_not_replace_a_newer_one(app):
    place_id = _insert_place(app)
    with app.app_context():
        _add_crowd(place_id)
        db.session.commit()
        assert run_analyzer(now=NOW) == 0
        db.session.execute(delete(WaitReport))
        db.session.commit()
        assert recompute_place(place_id, OLDER) == "kept_newer"
        db.session.remove()
        rows = db.session.scalars(select(Forecast).where(Forecast.place_id == place_id)).all()
        assert len(rows) == 1
        assert rows[0].generated_at == NOW
        assert rows[0].available is True
        assert rows[0].predicted_minutes == 20
        db.session.remove()


def test_committed_reports_publish_wait_reported_and_refresh_the_forecast(
    app, client, monkeypatch, capsys
):
    monkeypatch.setattr("waitwise.web._utcnow", lambda: NOW)
    monkeypatch.setenv("RABBITMQ_QUEUE", TEST_QUEUE)
    url = _broker_url()
    _purge(url)
    html_place = _insert_place(app, slug="html-report-place", name="HTML Report Cafe")
    json_place = _insert_place(app, slug="json-report-place", name="JSON Report Cafe")
    with app.app_context():
        _add_crowd(html_place)
        _add_crowd(json_place)
        db.session.commit()
        db.session.remove()

    html = client.post(f"/places/{html_place}/reports", data={"wait_minutes": "12"})
    api_response = client.post(
        f"/api/v1/places/{json_place}/reports",
        json={"wait_minutes": 18},
    )

    assert html.status_code == 302
    assert api_response.status_code == 201
    assert "published wait.reported" not in capsys.readouterr().out
    assert _queue_depth(url) == 0
    with app.app_context():
        assert relay_pending(now=NOW) == 2
        db.session.remove()
    published = capsys.readouterr().out
    assert "published wait.reported event_id=" in published
    assert f"place_id={html_place}" in published
    assert f"place_id={json_place}" in published
    assert _queue_depth(url) == 2

    assert serve(
        url=url,
        queue=TEST_QUEUE,
        now=NOW,
        stop_after=2,
        idle_seconds=2,
        requeue_delay_seconds=0.05,
    ) == 0
    consumed = capsys.readouterr().out
    assert f"consumed wait.reported" in consumed
    assert f"place_id={html_place}" in consumed
    assert f"place_id={json_place}" in consumed
    assert f"generated_at={NOW.isoformat()}" in consumed
    assert _queue_depth(url) == 0
    with app.app_context():
        for place_id in (html_place, json_place):
            row = db.session.scalar(select(Forecast).where(Forecast.place_id == place_id))
            assert row is not None
            assert row.generated_at == NOW
            assert recompute_place(place_id, OLDER) == "kept_newer"
            kept = db.session.scalar(select(Forecast).where(Forecast.place_id == place_id))
            assert kept.generated_at == NOW
        assert db.session.scalar(
            select(WaitReport).where(
                WaitReport.place_id == html_place,
                WaitReport.wait_minutes == 12,
            )
        ) is not None
        assert db.session.scalar(
            select(WaitReport).where(
                WaitReport.place_id == json_place,
                WaitReport.wait_minutes == 18,
            )
        ) is not None
        db.session.remove()


def test_invalid_reports_publish_nothing(app, client, monkeypatch):
    monkeypatch.setenv("RABBITMQ_QUEUE", TEST_QUEUE)
    url = _broker_url()
    _purge(url)
    place_id = _insert_place(app, slug="invalid-report-place", name="Invalid Report Cafe")
    calls = []

    def trap():
        calls.append("publisher")
        return _SecretFailingPublisher()

    monkeypatch.setattr("waitwise.publishing.publisher_for_request", trap)
    html = client.post(f"/places/{place_id}/reports", data={"wait_minutes": "nope"})
    api_response = client.post(
        f"/api/v1/places/{place_id}/reports",
        json={"wait_minutes": True},
    )

    assert html.status_code == 400
    assert api_response.status_code == 400
    assert calls == []
    assert _queue_depth(url) == 0
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(WaitReport)) == 0
        assert db.session.scalar(select(func.count()).select_from(OutboxEvent)) == 0
        db.session.remove()


def test_report_returns_while_broker_confirmation_stalls(app, client, monkeypatch, capsys):
    monkeypatch.setattr("waitwise.web._utcnow", lambda: NOW)
    html_place = _insert_place(app, slug="broker-down-place", name="Broker Down Cafe")
    json_place = _insert_place(app, slug="broker-down-api", name="Broker Down API")
    blocked = {"calls": 0}

    class _StallingPublisher:
        def publish(self, event_name: str, payload: dict) -> None:
            blocked["calls"] += 1
            time.sleep(2)

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        "waitwise.publishing.publisher_from_environment",
        lambda *args, **kwargs: _StallingPublisher(),
    )
    monkeypatch.setattr(
        "waitwise.publishing.publisher_for_request",
        lambda *args, **kwargs: _StallingPublisher(),
    )

    started = time.monotonic()
    html = client.post(f"/places/{html_place}/reports", data={"wait_minutes": "9"})
    html_elapsed = time.monotonic() - started
    started = time.monotonic()
    api_response = client.post(
        f"/api/v1/places/{json_place}/reports",
        json={"wait_minutes": 11},
    )
    api_elapsed = time.monotonic() - started

    assert html.status_code == 302
    assert api_response.status_code == 201
    assert html_elapsed < 1.0
    assert api_elapsed < 1.0
    assert blocked["calls"] == 0
    assert "super-secret-password" not in capsys.readouterr().out
    with app.app_context():
        saved = db.session.scalars(select(WaitReport.wait_minutes).order_by(WaitReport.wait_minutes)).all()
        assert saved == [9, 11]
        queued = db.session.scalars(select(OutboxEvent).order_by(OutboxEvent.place_id)).all()
        assert len(queued) == 2
        assert [row.sent_at for row in queued] == [None, None]
        event_ids = [row.event_id for row in queued]
        assert relay_pending(publisher=_SecretFailingPublisher(), now=NOW) == 0
        failed = capsys.readouterr().out
        assert failed.count("FAIL publish wait.reported") == 2
        assert "outcome=broker_unavailable" in failed
        assert "super-secret-password" not in failed
        assert "amqp://" not in failed
        assert "broker.internal" not in failed
        db.session.expire_all()
        retried = db.session.scalars(select(OutboxEvent).order_by(OutboxEvent.place_id)).all()
        assert [row.event_id for row in retried] == event_ids
        assert [row.sent_at for row in retried] == [None, None]
        assert [row.attempts for row in retried] == [1, 1]
        assert all(row.next_attempt_at > NOW for row in retried)
        early = _RecordingPublisher()
        assert relay_pending(publisher=early, now=NOW) == 0
        assert early.published == []
        ready_at = max(row.next_attempt_at for row in retried)
        recorder = _RecordingPublisher()
        assert relay_pending(publisher=recorder, now=ready_at) == 2
        assert [payload["event_id"] for _name, payload in recorder.published] == event_ids
        db.session.expire_all()
        sent = db.session.scalars(select(OutboxEvent).order_by(OutboxEvent.place_id)).all()
        assert [row.event_id for row in sent] == event_ids
        assert all(row.sent_at is not None for row in sent)
        assert db.session.scalar(select(func.count()).select_from(WaitReport)) == 2
        db.session.remove()


def test_unset_broker_saves_the_report_without_an_outbox_row(app, client, monkeypatch):
    monkeypatch.setattr("waitwise.web._utcnow", lambda: NOW)
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    place_id = _insert_place(app, slug="no-broker-place", name="No Broker Cafe")

    response = client.post(f"/places/{place_id}/reports", data={"wait_minutes": "4"})

    assert response.status_code == 302
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(WaitReport)) == 1
        assert db.session.scalar(select(func.count()).select_from(OutboxEvent)) == 0
        db.session.remove()


class _SecretFailingPublisher:
    def publish(self, event_name: str, payload: dict) -> None:
        raise RuntimeError("amqp://waitwise:super-secret-password@broker.internal:5672/vhost")

    def close(self) -> None:
        return None


class _RecordingPublisher:
    def __init__(self):
        self.published = []

    def publish(self, event_name: str, payload: dict) -> None:
        self.published.append((event_name, dict(payload)))

    def close(self) -> None:
        return None


def _insert_place(app, *, slug="blue-bottle-message", name="Blue Bottle") -> int:
    with app.app_context():
        place = Place(
            slug=slug,
            name=name,
            category="Cafe",
            time_zone="America/Los_Angeles",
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


def _add_crowd(place_id: int) -> None:
    for observed_at, minutes in CROWD:
        db.session.add(
            WaitReport(
                place_id=place_id,
                wait_minutes=minutes,
                observed_at=observed_at,
                received_at=observed_at,
                source="crowd",
            )
        )


def _broker_url() -> str:
    raw = os.environ.get("RABBITMQ_URL", "").strip()
    parsed = urlsplit(raw)
    if parsed.scheme != "amqp" or parsed.hostname != "127.0.0.1" or parsed.port != 5672:
        pytest.fail("RABBITMQ_URL is required and must point at 127.0.0.1:5672")
    return raw


def _connection(url: str):
    return open_connection(url)


def _purge(url: str) -> None:
    connection = _connection(url)
    channel = connection.channel()
    channel.queue_declare(queue=TEST_QUEUE, durable=True)
    channel.queue_purge(TEST_QUEUE)
    connection.close()


def _queue_depth(url: str) -> int:
    connection = _connection(url)
    channel = connection.channel()
    declared = channel.queue_declare(queue=TEST_QUEUE, durable=True)
    depth = declared.method.message_count
    connection.close()
    return depth


def _publish_raw(url: str, body: bytes) -> None:
    connection = _connection(url)
    channel = connection.channel()
    channel.queue_declare(queue=TEST_QUEUE, durable=True)
    channel.basic_publish(exchange="", routing_key=TEST_QUEUE, body=body)
    connection.close()


def _requeue_one_persistent_message(url: str) -> dict:
    connection = _connection(url)
    channel = connection.channel()
    channel.queue_declare(queue=TEST_QUEUE, durable=True)
    method, properties, body = channel.basic_get(TEST_QUEUE, auto_ack=False)
    assert method is not None
    payload = json.loads(body)
    payload["delivery_mode"] = properties.delivery_mode
    channel.basic_nack(method.delivery_tag, requeue=True)
    connection.close()
    return payload
