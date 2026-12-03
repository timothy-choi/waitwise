"""InMemoryBrokerFake records events without a RabbitMQ connection."""

from tests.doubles import InMemoryBrokerFake


def test_in_memory_broker_records_the_published_event():
    broker = InMemoryBrokerFake()
    payload = {"place_id": 4, "wait_minutes": 15, "source": "crowd"}

    broker.publish("wait.reported", payload)
    payload["wait_minutes"] = 99

    assert broker.published == [
        {
            "event": "wait.reported",
            "payload": {"place_id": 4, "wait_minutes": 15, "source": "crowd"},
        }
    ]
