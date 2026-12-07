"""Long-running forecast consumer.

Run it as its own process:

    python -m waitwise.analyzer_consumer

The command reads RABBITMQ_URL and DATABASE_URL. It recomputes only the place
named by each place_inputs_refreshed or wait.reported event. A delivery is
acknowledged after the forecast transaction commits. A malformed or unusable
event is rejected without requeue. The first failed forecast write is
requeued after a short pause. If that redelivery fails again, the consumer
rejects it without requeue and logs outcome=retry_exhausted. A later collector
refresh or the hourly analyzer still recomputes the place.

The same process relays the PostgreSQL outbox. One daemon thread publishes
pending wait.reported rows with the existing publisher. The main thread
consumes. The web request does not publish and does not start a thread.
"""

import os
import threading
import time
from datetime import datetime, timezone

import pika
from sqlalchemy.exc import SQLAlchemyError
from zoneinfo import ZoneInfoNotFoundError

from waitwise.analyzer import UnknownPlace, _rollback, _safe_db_error, recompute_place
from waitwise.publishing import (
    DEFAULT_QUEUE,
    UnusableEvent,
    open_connection,
    parse_forecast_event,
)


def main() -> int:
    if not os.environ.get("RABBITMQ_URL", "").strip():
        print("FAIL setup: RABBITMQ_URL is not set")
        return 1
    from waitwise import create_app

    try:
        app = create_app()
    except RuntimeError as exc:
        print(f"FAIL setup: {exc}")
        return 1
    stop = threading.Event()
    relay = threading.Thread(
        target=_relay,
        args=(app, stop),
        name="waitwise-outbox-relay",
        daemon=True,
    )
    relay.start()
    try:
        return serve(app=app)
    finally:
        stop.set()


def _relay(app, stop: threading.Event) -> None:
    from waitwise.outbox import run_outbox_relay

    run_outbox_relay(app, stop)


def serve(
    *,
    url: str | None = None,
    queue: str | None = None,
    now: datetime | None = None,
    stop_after: int | None = None,
    idle_seconds: float = 30.0,
    requeue_delay_seconds: float = 1.0,
    app=None,
) -> int:
    """Consume place refresh events until the process is stopped.

    stop_after bounds a test run. The Heroku worker calls main, which leaves
    stop_after unset and consumes until the process exits.
    """
    broker_url = os.environ.get("RABBITMQ_URL", "").strip() if url is None else url.strip()
    if queue is None:
        queue_name = os.environ.get("RABBITMQ_QUEUE", "").strip() or DEFAULT_QUEUE
    else:
        queue_name = queue
    if not broker_url:
        print("FAIL setup: RABBITMQ_URL is not set")
        return 1
    if not queue_name:
        print("FAIL setup: RABBITMQ_QUEUE is empty")
        return 1

    if app is None:
        from waitwise import create_app

        try:
            app = create_app()
        except RuntimeError as exc:
            print(f"FAIL setup: {exc}")
            return 1

    connection = None
    channel = None
    try:
        connection = open_connection(broker_url)
        channel = connection.channel()
        channel.queue_declare(queue=queue_name, durable=True)
        channel.basic_qos(prefetch_count=1)
        handled = 0
        with app.app_context():
            for method, _properties, body in channel.consume(
                queue_name,
                inactivity_timeout=idle_seconds,
            ):
                if method is None:
                    if stop_after is not None:
                        break
                    continue
                generated_at = now if now is not None else datetime.now(timezone.utc)
                decision = _decide(
                    body if isinstance(body, bytes) else b"",
                    generated_at,
                    redelivered=bool(method.redelivered),
                )
                if decision == "ack":
                    channel.basic_ack(method.delivery_tag)
                elif decision == "discard":
                    channel.basic_nack(method.delivery_tag, requeue=False)
                else:
                    time.sleep(requeue_delay_seconds)
                    channel.basic_nack(method.delivery_tag, requeue=True)
                handled += 1
                if stop_after is not None and handled >= stop_after:
                    break
        return 0
    except Exception as exc:
        print(f"FAIL broker: {exc.__class__.__name__}")
        return 1
    finally:
        _close_consumer(connection, channel)


def _decide(body: bytes, generated_at: datetime, *, redelivered: bool) -> str:
    try:
        event = parse_forecast_event(body)
    except UnusableEvent as exc:
        print(f"discarded delivery: {exc}")
        return "discard"
    event_name = event["event"]
    event_id = event["event_id"]
    place_id = event["place_id"]
    try:
        outcome = recompute_place(place_id, generated_at)
    except UnknownPlace:
        print(
            f"discarded {event_name} "
            f"event_id={event_id} place_id={place_id} outcome=unknown_place"
        )
        return "discard"
    except SQLAlchemyError as exc:
        _rollback()
        if redelivered:
            print(
                f"discarded {event_name} "
                f"event_id={event_id} place_id={place_id} outcome=retry_exhausted"
            )
            return "discard"
        print(f"FAIL forecast event_id={event_id} place_id={place_id}: {_safe_db_error(exc)}")
        return "requeue"
    except (ZoneInfoNotFoundError, ValueError, OSError):
        _rollback()
        print(
            f"discarded {event_name} "
            f"event_id={event_id} place_id={place_id} outcome=unusable"
        )
        return "discard"
    print(
        f"consumed {event_name} "
        f"event_id={event_id} place_id={place_id} outcome={outcome} "
        f"generated_at={generated_at.isoformat()}"
    )
    return "ack"


def _close_consumer(connection, channel) -> None:
    try:
        if channel is not None and channel.is_open:
            channel.cancel()
    except Exception:
        pass
    try:
        if connection is not None and connection.is_open:
            connection.close()
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
