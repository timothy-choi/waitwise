"""Current weather from Open-Meteo.

Weather data is from Open-Meteo.com and is used under the CC BY 4.0 license.
https://open-meteo.com/
Forecasting is intentionally not done here.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math

from waitwise.providers.http import ProviderError, request_json

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
PROVIDER = "open-meteo"
ATTRIBUTION = "Weather data by Open-Meteo.com, CC BY 4.0"
CURRENT_FIELDS = "temperature_2m,precipitation,weather_code,wind_speed_10m"


@dataclass(frozen=True)
class NormalizedWeather:
    provider: str
    observed_at: datetime
    temperature_c: float
    precipitation_mm: float
    weather_code: int
    wind_speed_kmh: float


def fetch_current_weather(latitude: float, longitude: float) -> NormalizedWeather:
    """Fetch and validate the current observation for one coordinate pair."""
    if not _in_range(latitude, -90, 90) or not _in_range(longitude, -180, 180):
        raise ProviderError("Open-Meteo", "coordinates are outside the valid range")

    payload = request_json(
        "GET",
        OPEN_METEO_URL,
        provider="Open-Meteo",
        params={
            "latitude": f"{latitude:.6f}",
            "longitude": f"{longitude:.6f}",
            "current": CURRENT_FIELDS,
            "timezone": "UTC",
            "wind_speed_unit": "kmh",
            "precipitation_unit": "mm",
        },
    )
    return normalize_weather(payload)


def normalize_weather(payload: dict, *, now: datetime | None = None) -> NormalizedWeather:
    """Turn an Open-Meteo payload into one observation, or raise ProviderError."""
    if not isinstance(payload, dict):
        raise ProviderError("Open-Meteo", "response was not a JSON object")

    units = payload.get("current_units")
    if isinstance(units, dict):
        _expect_unit(units, "temperature_2m", "°C")
        _expect_unit(units, "precipitation", "mm")
        _expect_unit(units, "wind_speed_10m", "km/h")

    current = payload.get("current")
    if not isinstance(current, dict):
        raise ProviderError("Open-Meteo", "response did not include a current observation")

    observed_at = _observed_at(current.get("time"), now=now or datetime.now(timezone.utc))
    temperature = _number(current.get("temperature_2m"), "temperature_c")
    precipitation = _number(current.get("precipitation"), "precipitation_mm")
    wind_speed = _number(current.get("wind_speed_10m"), "wind_speed_kmh")
    weather_code = _weather_code(current.get("weather_code"))

    if not _in_range(temperature, -80, 60):
        raise ProviderError("Open-Meteo", "temperature was outside the accepted range")
    if not _in_range(precipitation, 0, 500):
        raise ProviderError("Open-Meteo", "precipitation was outside the accepted range")
    if not _in_range(wind_speed, 0, 400):
        raise ProviderError("Open-Meteo", "wind speed was outside the accepted range")

    return NormalizedWeather(
        provider=PROVIDER,
        observed_at=observed_at,
        temperature_c=temperature,
        precipitation_mm=precipitation,
        weather_code=weather_code,
        wind_speed_kmh=wind_speed,
    )


def _expect_unit(units: dict, key: str, expected: str) -> None:
    value = units.get(key)
    if value is not None and value != expected:
        raise ProviderError("Open-Meteo", f"{key} used {value}, expected {expected}")


def _number(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProviderError("Open-Meteo", f"{name} was not a number")
    number = float(value)
    if not math.isfinite(number):
        raise ProviderError("Open-Meteo", f"{name} was not a finite number")
    return number


def _weather_code(value) -> int:
    if isinstance(value, bool) or isinstance(value, str):
        raise ProviderError("Open-Meteo", "weather_code was not an integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise ProviderError("Open-Meteo", "weather_code was not an integer")
        value = int(value)
    if not isinstance(value, int) or not 0 <= value <= 199:
        raise ProviderError("Open-Meteo", "weather_code was outside the accepted range")
    return value


def _observed_at(value, *, now: datetime) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ProviderError("Open-Meteo", "observation time was missing")
    try:
        observed = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise ProviderError("Open-Meteo", "observation time was not ISO 8601") from exc
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    else:
        observed = observed.astimezone(timezone.utc)
    if observed > now + timedelta(hours=6) or observed < now - timedelta(days=2):
        raise ProviderError("Open-Meteo", "observation time was outside the accepted window")
    return observed


def _in_range(value: float, low: float, high: float) -> bool:
    return math.isfinite(value) and low <= value <= high
