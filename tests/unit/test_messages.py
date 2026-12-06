"""Place-refresh messages stay usable without a broker."""

import json

import pytest

from waitwise.analyzer_consumer import main
from waitwise.publishing import (
    PublishError,
    RabbitMQPublisher,
    UnusableEvent,
    parse_forecast_event,
    parse_place_inputs_refreshed,
    parse_wait_reported,
    publisher_for_request,
    publisher_from_environment,
)


def test_publisher_is_absent_when_the_broker_is_unset(monkeypatch):
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    assert publisher_from_environment() is None


def test_consumer_command_reports_a_missing_broker(monkeypatch, capsys):
    monkeypatch.delenv("RABBITMQ_URL", raising=False)

    assert main() == 1

    captured = capsys.readouterr()
    assert "RABBITMQ_URL is not set" in captured.out
    assert "amqp://" not in captured.out
    assert captured.err == ""


def test_request_publisher_is_absent_when_the_broker_is_unset(monkeypatch):
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    assert publisher_for_request() is None


def test_request_publisher_uses_one_short_attempt():
    publisher = publisher_for_request(
        {"RABBITMQ_URL": "amqp://waitwise:waitwise@127.0.0.1:5672/%2F"}
    )
    assert publisher is not None
    assert publisher._connection_attempts == 1
    assert publisher._socket_timeout == 1
    assert publisher._retry_delay == 0


def test_wait_reported_event_parses():
    body = json.dumps(
        {
            "event": "wait.reported",
            "event_id": "report-1",
            "place_id": 4,
            "reported_at": "2026-12-03T00:00:00+00:00",
        }
    ).encode()

    assert parse_wait_reported(body) == {
        "event": "wait.reported",
        "event_id": "report-1",
        "place_id": 4,
        "reported_at": "2026-12-03T00:00:00+00:00",
    }
    assert parse_forecast_event(body)["event"] == "wait.reported"


def test_wait_reported_rejects_a_naive_timestamp():
    body = json.dumps(
        {
            "event": "wait.reported",
            "event_id": "report-1",
            "place_id": 4,
            "reported_at": "2026-12-03T00:00:00",
        }
    ).encode()

    with pytest.raises(UnusableEvent, match="timezone-aware"):
        parse_wait_reported(body)


def test_place_refresh_parser_rejects_a_wait_report():
    body = json.dumps(
        {
            "event": "wait.reported",
            "event_id": "report-1",
            "place_id": 4,
            "reported_at": "2026-12-03T00:00:00+00:00",
        }
    ).encode()

    with pytest.raises(UnusableEvent, match="unexpected event"):
        parse_place_inputs_refreshed(body)


def test_place_refresh_event_parses():
    body = json.dumps(
        {
            "event": "place_inputs_refreshed",
            "event_id": "event-1",
            "place_id": 4,
            "refreshed_at": "2026-12-03T00:00:00+00:00",
        }
    ).encode()

    assert parse_place_inputs_refreshed(body) == {
        "event": "place_inputs_refreshed",
        "event_id": "event-1",
        "place_id": 4,
        "refreshed_at": "2026-12-03T00:00:00+00:00",
    }


def test_channel_setup_failure_closes_the_connection(monkeypatch):
    connection = _Connection()
    monkeypatch.setattr(
        "waitwise.publishing.open_connection",
        lambda url, **_kwargs: connection,
    )
    publisher = RabbitMQPublisher("amqp://waitwise:super-secret-password@127.0.0.1:5672/%2F")

    with pytest.raises(PublishError, match="^RuntimeError$"):
        publisher.publish(
            "place_inputs_refreshed",
            {
                "event_id": "setup-failed",
                "place_id": 1,
                "refreshed_at": "2026-12-03T00:00:00+00:00",
            },
        )

    assert connection.closed is True
    assert publisher._connection is None


class _Connection:
    def __init__(self):
        self.closed = False
        self.is_open = True

    def channel(self):
        raise RuntimeError("amqp://waitwise:super-secret-password@broker.internal:5672/vhost")

    def close(self):
        self.closed = True
        self.is_open = False


def test_malformed_events_are_unusable():
    samples = [
        b"not-json",
        json.dumps(["place_inputs_refreshed"]).encode(),
        json.dumps(
            {
                "event": "other",
                "event_id": "x",
                "place_id": 1,
                "refreshed_at": "2026-12-03T00:00:00+00:00",
            }
        ).encode(),
        json.dumps(
            {
                "event": "place_inputs_refreshed",
                "event_id": "",
                "place_id": 1,
                "refreshed_at": "2026-12-03T00:00:00+00:00",
            }
        ).encode(),
        json.dumps(
            {
                "event": "place_inputs_refreshed",
                "event_id": "x",
                "place_id": True,
                "refreshed_at": "2026-12-03T00:00:00+00:00",
            }
        ).encode(),
        json.dumps(
            {
                "event": "place_inputs_refreshed",
                "event_id": "x",
                "place_id": 1,
                "refreshed_at": "2026-12-03T00:00:00",
            }
        ).encode(),
    ]

    for body in samples:
        with pytest.raises(UnusableEvent):
            parse_place_inputs_refreshed(body)
        with pytest.raises(UnusableEvent):
            parse_forecast_event(body)
