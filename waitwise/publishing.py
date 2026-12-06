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
EVENT_WAIT_REPORTED = "wait.reported"
REQUEST_SOCKET_TIMEOUT = 1
REQUEST_CONNECTION_ATTEMPTS = 1


class PublishError(RuntimeError):
    """A configured publish failed. The message does not include the broker URL."""


class UnusableEvent(ValueError):
    """The delivery cannot be processed and must not be requeued."""


class Publisher(Protocol):
    def publish(self, event_name: str, payload: dict) -> None:
        """Publish one named event. payload is a JSON-ready mapping."""


class RabbitMQPublisher:
    """Publish persistent messages to a durable queue and wait for confirms."""

    def __init__(
        self,
        url: str,
        queue_name: str = DEFAULT_QUEUE,
        *,
        socket_timeout: float = 10,
        blocked_connection_timeout: float = 10,
        connection_attempts: int = 3,
        retry_delay: float = 0.5,
    ):
        self._url = url
        self._queue = queue_name or DEFAULT_QUEUE
        self._socket_timeout = socket_timeout
        self._blocked_connection_timeout = blocked_connection_timeout
        self._connection_attempts = connection_attempts
        self._retry_delay = retry_delay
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
        self._connection = open_connection(
            self._url,
            socket_timeout=self._socket_timeout,
            blocked_connection_timeout=self._blocked_connection_timeout,
            connection_attempts=self._connection_attempts,
            retry_delay=self._retry_delay,
        )
        self._channel = self._connection.channel()
        self._channel.queue_declare(queue=self._queue, durable=True)
        self._channel.confirm_delivery()
        return self._channel


def publisher_from_environment(environ: dict[str, str] | None = None) -> RabbitMQPublisher | None:
    """Return a publisher when RABBITMQ_URL is set, otherwise None."""
    source = os.environ if environ is None else environ
    url = source.get("RABBITMQ_URL", "").strip()
    if not url:
        return None
    queue_name = source.get("RABBITMQ_QUEUE", "").strip() or DEFAULT_QUEUE
    return RabbitMQPublisher(url, queue_name)


def publisher_for_request(environ: dict[str, str] | None = None) -> RabbitMQPublisher | None:
    """Return a publisher that fails fast when the broker does not answer.

    A visitor has already received a saved report. One short attempt keeps
    that response from waiting through the collector's longer retry.
    """
    source = os.environ if environ is None else environ
    url = source.get("RABBITMQ_URL", "").strip()
    if not url:
        return None
    queue_name = source.get("RABBITMQ_QUEUE", "").strip() or DEFAULT_QUEUE
    return RabbitMQPublisher(
        url,
        queue_name,
        socket_timeout=REQUEST_SOCKET_TIMEOUT,
        blocked_connection_timeout=REQUEST_SOCKET_TIMEOUT,
        connection_attempts=REQUEST_CONNECTION_ATTEMPTS,
        retry_delay=0,
    )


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


def parse_wait_reported(body: bytes) -> dict:
    """Return a usable wait.reported event, or raise UnusableEvent."""
    payload = _object_payload(body)
    if payload.get("event") != EVENT_WAIT_REPORTED:
        raise UnusableEvent("unexpected event")
    event_id = _event_id(payload)
    place_id = _place_id(payload)
    reported_at = _timestamp(payload.get("reported_at"), "reported_at")
    return {
        "event": EVENT_WAIT_REPORTED,
        "event_id": event_id,
        "place_id": place_id,
        "reported_at": reported_at,
    }


def parse_forecast_event(body: bytes) -> dict:
    """Return a place refresh or a wait report that should recompute a forecast."""
    payload = _object_payload(body)
    event = payload.get("event")
    if event == EVENT_PLACE_INPUTS_REFRESHED:
        return parse_place_inputs_refreshed(body)
    if event == EVENT_WAIT_REPORTED:
        return parse_wait_reported(body)
    raise UnusableEvent("unexpected event")


def _object_payload(body: bytes) -> dict:
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UnusableEvent("malformed JSON") from exc
    if not isinstance(payload, dict):
        raise UnusableEvent("payload is not an object")
    return payload


def _event_id(payload: dict) -> str:
    event_id = payload.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise UnusableEvent("event_id is missing")
    return event_id


def _place_id(payload: dict) -> int:
    place_id = payload.get("place_id")
    if type(place_id) is not int or place_id < 1:
        raise UnusableEvent("place_id is missing")
    return place_id


def _timestamp(value, field: str) -> str:
    if not isinstance(value, str):
        raise UnusableEvent(f"{field} is missing")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise UnusableEvent(f"{field} is not a timestamp") from exc
    if parsed.tzinfo is None:
        raise UnusableEvent(f"{field} is not timezone-aware")
    return parsed.astimezone(timezone.utc).isoformat()


def open_connection(
    url: str,
    *,
    socket_timeout: float = 10,
    blocked_connection_timeout: float = 10,
    connection_attempts: int = 3,
    retry_delay: float = 0.5,
):
    """Open one AMQP connection. The broker URL is not logged."""
    warnings.filterwarnings(
        "ignore",
        message=r"BlockingConnection is deprecated",
        category=DeprecationWarning,
    )
    params = pika.URLParameters(url)
    params.socket_timeout = socket_timeout
    params.blocked_connection_timeout = blocked_connection_timeout
    params.connection_attempts = connection_attempts
    params.retry_delay = retry_delay
    params.heartbeat = 60
    return pika.BlockingConnection(params)
