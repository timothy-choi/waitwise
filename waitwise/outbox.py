"""PostgreSQL outbox for wait.reported events.

A crowd report and its event commit in one transaction. The analyzer worker
relays pending rows with the existing RabbitMQ publisher. sent_at changes
only after the broker confirms. The event id stored on the row is the id
published on every attempt.
"""

import os
import threading
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from waitwise.models import OutboxEvent, db
from waitwise.publishing import EVENT_WAIT_REPORTED

MAX_BACKOFF_SECONDS = 60.0
RELAY_POLL_SECONDS = 1.0
RELAY_BATCH = 20


def enqueue_wait_reported(place_id: int, reported_at: datetime) -> None:
    """Add one outbox row to the caller's transaction.

    When RABBITMQ_URL is unset, nothing is queued. The hourly analyzer remains
    the forecast refresh for that report.
    """
    if not os.environ.get("RABBITMQ_URL", "").strip():
        return
    moment = _as_utc(reported_at)
    event_id = str(uuid.uuid4())
    db.session.add(
        OutboxEvent(
            event_id=event_id,
            event_name=EVENT_WAIT_REPORTED,
            place_id=place_id,
            reported_at=moment,
            created_at=moment,
            next_attempt_at=moment,
            attempts=0,
        )
    )


def relay_pending(*, publisher=None, now: datetime | None = None, limit: int = RELAY_BATCH) -> int:
    """Publish due outbox rows. Return how many the broker confirmed.

    A passed publisher is closed before this returns. Confirmation failure
    leaves sent_at empty, keeps the original event id, and waits out the
    backoff before the next attempt.
    """
    moment = _as_utc(now or datetime.now(timezone.utc))
    if not _due(moment):
        return 0
    if publisher is None:
        from waitwise.publishing import publisher_from_environment

        publisher = publisher_from_environment()
    if publisher is None:
        return 0

    claimed = _claim(moment, limit)
    if not claimed:
        _close(publisher)
        return 0
    confirmed = 0
    try:
        for row in claimed:
            payload = {
                "event_id": row["event_id"],
                "place_id": row["place_id"],
                "reported_at": _as_utc(row["reported_at"]).isoformat(),
            }
            try:
                publisher.publish(row["event_name"], payload)
            except Exception:
                print(
                    "FAIL publish wait.reported "
                    f"event_id={row['event_id']} place_id={row['place_id']} "
                    "outcome=broker_unavailable"
                )
                continue
            _mark_sent(row["event_id"], moment)
            confirmed += 1
            print(
                "published wait.reported "
                f"event_id={row['event_id']} place_id={row['place_id']} "
                f"reported_at={payload['reported_at']}"
            )
    finally:
        _close(publisher)
    return confirmed


def run_outbox_relay(app, stop: threading.Event, *, poll_seconds: float = RELAY_POLL_SECONDS) -> None:
    """Relay due rows until stop is set. One caller owns this loop."""
    while not stop.is_set():
        try:
            with app.app_context():
                try:
                    relay_pending()
                finally:
                    db.session.remove()
        except Exception:
            print("FAIL outbox relay outcome=unavailable")
            stop.wait(min(30.0, poll_seconds * 5))
            continue
        stop.wait(poll_seconds)


def _due(moment: datetime) -> bool:
    pending = db.session.scalar(
        select(OutboxEvent.id)
        .where(OutboxEvent.sent_at.is_(None), OutboxEvent.next_attempt_at <= moment)
        .limit(1)
    )
    return pending is not None


def _claim(moment: datetime, limit: int) -> list[dict]:
    rows = db.session.scalars(
        select(OutboxEvent)
        .where(OutboxEvent.sent_at.is_(None), OutboxEvent.next_attempt_at <= moment)
        .order_by(OutboxEvent.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    claimed = []
    for row in rows:
        row.attempts += 1
        row.next_attempt_at = moment + timedelta(seconds=_backoff_seconds(row.attempts))
        claimed.append(
            {
                "event_id": row.event_id,
                "event_name": row.event_name,
                "place_id": row.place_id,
                "reported_at": row.reported_at,
            }
        )
    db.session.commit()
    return claimed


def _mark_sent(event_id: str, moment: datetime) -> None:
    row = db.session.scalar(select(OutboxEvent).where(OutboxEvent.event_id == event_id))
    if row is None or row.sent_at is not None:
        db.session.rollback()
        return
    row.sent_at = moment
    db.session.commit()


def _backoff_seconds(attempts: int) -> float:
    if attempts < 1:
        return 1.0
    # Stop at the exponent whose power already reaches the cap. float(2**attempts)
    # raises OverflowError once attempts is large, and that would roll back the claim.
    cap = int(MAX_BACKOFF_SECONDS)
    exponent_cap = 0 if cap <= 1 else (cap - 1).bit_length()
    exponent = min(attempts, exponent_cap)
    return min(MAX_BACKOFF_SECONDS, float(2**exponent))


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _close(publisher) -> None:
    close = getattr(publisher, "close", None)
    if close is None:
        return
    close()
