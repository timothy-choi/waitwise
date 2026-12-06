"""Outbox retry delays stay capped without building an oversized power of two."""

import pytest

from waitwise.outbox import MAX_BACKOFF_SECONDS, _backoff_seconds


@pytest.mark.parametrize(
    ("attempts", "delay"),
    [
        (0, 1.0),
        (1, 2.0),
        (2, 4.0),
        (3, 8.0),
        (4, 16.0),
        (5, 32.0),
        (6, MAX_BACKOFF_SECONDS),
        (1024, MAX_BACKOFF_SECONDS),
    ],
)
def test_backoff_seconds_caps_before_exponentiation(attempts, delay):
    assert MAX_BACKOFF_SECONDS == 60.0
    assert _backoff_seconds(attempts) == delay
