"""Publish place-refresh events.

The collector calls Publisher.publish. Tests pass InMemoryBrokerFake.
RabbitMQPublisher is used when RABBITMQ_URL is set. The URL is never written
to a log line.
"""

import json
import logging
import os
import warnings
from datetime import datetime, timezone
from typing import Protocol

import pika

# pika can include the broker URL in its own log records.
logging.getLogger("pika").setLevel(logging.CRITICAL)

DEFAULT_QUEUE = "waitwise.place_inputs_refreshed"
EVENT_PLACE_INPUTS_REFRESHED = "place_inputs_refreshed"


class PublishError(RuntimeError):
    """A configured publish failed. The message does not include the broker URL."""


class UnusableEvent(ValueError):
    """The delivery cannot be processed and must not be requeued."""


class Publisher(Protocol):
    def publish(self, event_name: str, payload: dict) -> None:
        """Publish one named event. payload is a JSON-ready mapping."""


class RabbitMQPublisher:
    """Publish persistent messages to a durable queue and wait for confirms."""

    def __init__(self, url: str, queue_name: str = DEFAULT_QUEUE):
        self._url = url
        self._queue = queue_name or DEFAULT_QUEUE
        self._connection = None
        self._channel = None

    def publish(self, event_name: str, payload: dict) -> None:
        message = dict(payload)
        message["event"] = event_name
        body = json.dumps(message, separators=(",", ":"), sort_keys=True).encode()
        properties = pika.BasicProperties(
            content_type="application/json",
            delivery_mode=pika.DeliveryMode.Persistent,
            message_id=message["event_id"] if isinstance(message.get("event_id"), str) else None,
        )
        try:
            channel = self._ensure_channel()
            channel.basic_publish(
                exchange="",
                routing_key=self._queue,
                body=body,
                properties=properties,
                mandatory=True,
            )
        except Exception as exc:
            self.close()
            raise PublishError(exc.__class__.__name__) from None

    def close(self) -> None:
        connection = self._connection
        self._connection = None
        self._channel = None
        if connection is None or not connection.is_open:
            return
        try:
            connection.close()
        except Exception:
            return

    def _ensure_channel(self):
        if self._channel is not None and self._channel.is_open:
            return self._channel
        self.close()
        connection = open_connection(self._url)
        channel = connection.channel()
        channel.queue_declare(queue=self._queue, durable=True)
        channel.confirm_delivery()
        self._connection = connection
        self._channel = channel
        return channel


def publisher_from_environment(environ: dict[str, str] | None = None) -> RabbitMQPublisher | None:
    """Return a publisher when RABBITMQ_URL is set, otherwise None."""
    source = os.environ if environ is None else environ
    url = source.get("RABBITMQ_URL", "").strip()
    if not url:
        return None
    queue_name = source.get("RABBITMQ_QUEUE", "").strip() or DEFAULT_QUEUE
    return RabbitMQPublisher(url, queue_name)


def parse_place_inputs_refreshed(body: bytes) -> dict:
    """Return a usable place_inputs_refreshed event, or raise UnusableEvent."""
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UnusableEvent("malformed JSON") from exc
    if not isinstance(payload, dict):
        raise UnusableEvent("payload is not an object")
    if payload.get("event") != EVENT_PLACE_INPUTS_REFRESHED:
        raise UnusableEvent("unexpected event")
    event_id = payload.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise UnusableEvent("event_id is missing")
    place_id = payload.get("place_id")
    if type(place_id) is not int or place_id < 1:
        raise UnusableEvent("place_id is missing")
    refreshed_at = payload.get("refreshed_at")
    if not isinstance(refreshed_at, str):
        raise UnusableEvent("refreshed_at is missing")
    try:
        parsed = datetime.fromisoformat(refreshed_at)
    except ValueError as exc:
        raise UnusableEvent("refreshed_at is not a timestamp") from exc
    if parsed.tzinfo is None:
        raise UnusableEvent("refreshed_at is not timezone-aware")
    return {
        "event": EVENT_PLACE_INPUTS_REFRESHED,
        "event_id": event_id,
        "place_id": place_id,
        "refreshed_at": parsed.astimezone(timezone.utc).isoformat(),
    }


def open_connection(url: str):
    """Open one AMQP connection. The broker URL is not logged."""
    warnings.filterwarnings(
        "ignore",
        message=r"BlockingConnection is deprecated",
        category=DeprecationWarning,
    )
    return pika.BlockingConnection(_connection_parameters(url))


def _connection_parameters(url: str) -> pika.URLParameters:
    params = pika.URLParameters(url)
    params.socket_timeout = 10
    params.blocked_connection_timeout = 10
    params.connection_attempts = 3
    params.retry_delay = 0.5
    params.heartbeat = 60
    return params
