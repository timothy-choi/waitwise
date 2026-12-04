"""Place-refresh messages stay usable without a broker."""

import json

import pytest

from waitwise.analyzer_consumer import main
from waitwise.publishing import parse_place_inputs_refreshed, publisher_from_environment
from waitwise.publishing import UnusableEvent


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
