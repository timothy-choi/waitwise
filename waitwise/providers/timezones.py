"""Resolve an IANA time zone from coordinates.

The default lookup is timezonefinder, which reads a local dataset and does
not call a network service. Tests pass lookup so they do not load that
dataset. A missing or unrecognized zone is returned as None. The caller
skips that venue instead of inventing a zone.
"""

from waitwise.providers.places import valid_time_zone


class TimeZoneResolver:
    """Return an IANA name for a coordinate, or None when none is usable."""

    def __init__(self, lookup=None):
        self._lookup = lookup
        self._finder = None

    def zone_name(self, latitude: float, longitude: float) -> str | None:
        try:
            latitude_value = float(latitude)
            longitude_value = float(longitude)
        except (TypeError, ValueError):
            return None
        if latitude_value != latitude_value or longitude_value != longitude_value:
            return None
        if not (-90 <= latitude_value <= 90 and -180 <= longitude_value <= 180):
            return None
        try:
            if self._lookup is not None:
                name = self._lookup(latitude_value, longitude_value)
            else:
                name = self._from_library(latitude_value, longitude_value)
        except Exception:
            return None
        if not isinstance(name, str) or not valid_time_zone(name) or len(name) > 64:
            return None
        return name

    def _from_library(self, latitude: float, longitude: float):
        if self._finder is None:
            from timezonefinder import TimezoneFinder

            self._finder = TimezoneFinder()
        return self._finder.timezone_at(lat=latitude, lng=longitude)
