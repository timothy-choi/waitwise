"""Small in-process cache for repeated provider lookups."""

import time


class TtlCache:
    """Remember values until a time-to-live passes, with a fixed entry cap."""

    def __init__(self, ttl_seconds: float, max_entries: int = 128, clock=None):
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._clock = clock or time.monotonic
        self._items: dict = {}

    def get(self, key):
        item = self._items.get(key)
        if item is None:
            return None
        expires, value = item
        if expires <= self._clock():
            self._items.pop(key, None)
            return None
        return value

    def set(self, key, value) -> None:
        if key not in self._items and len(self._items) >= self.max_entries:
            oldest = next(iter(self._items))
            self._items.pop(oldest, None)
        self._items[key] = (self._clock() + self.ttl_seconds, value)
