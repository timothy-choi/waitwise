"""Event publisher boundary.

The RabbitMQ publisher, consumer, and production wiring belong to a later
milestone. Callers depend on this method so a test double can stand in.
"""

from typing import Protocol


class Publisher(Protocol):
    def publish(self, event_name: str, payload: dict) -> None:
        """Publish one named event. payload is a JSON-ready mapping."""
