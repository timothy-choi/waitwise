"""Arrival forecasts from historical waits and opening hours.

The next 24 hours are split into 30-minute arrival slots. Slot boundaries use
the place's IANA time zone and are stored in UTC. A slot is eligible only when
it starts after now, ends by 24 hours from now, and every minute of it falls
inside known opening hours.
An empty day is closed. Unknown hours produce no recommendation.

Each eligible slot uses the median wait of historical observations in the same
local weekday and half-hour. Half-hours are [HH:00, HH:30) and [HH:30, HH+1:00).
MIN_SAMPLE_COUNT is 2. A bucket with fewer observations falls back to that
same half-hour across weekdays (Monday–Friday) or weekend days (Saturday and
Sunday). If neither bucket has two observations, the slot is skipped.

The recommendation is the earliest supported slot among those tied for the
lowest median. Seed observations are ignored for real places. Weather is not
an input.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from waitwise.web import format_minutes, median_minutes

MIN_SAMPLE_COUNT = 2
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_NAMES = set(WEEKDAYS[:5])
WEEKEND_NAMES = set(WEEKDAYS[5:])

REASON_TEXT = {
    "unknown_hours": "Opening hours are unknown, so a recommended arrival window is unavailable.",
    "no_open_slot": "No upcoming arrival window falls entirely within opening hours.",
    "insufficient_history": "Not enough past waits match an open arrival window.",
    "window_started": "The recommended arrival window has already started.",
    "not_computed": "A recommended arrival window has not been calculated yet.",
}


@dataclass(frozen=True)
class ObservedWait:
    observed_at: datetime
    wait_minutes: int
    source: str


@dataclass(frozen=True)
class SlotEstimate:
    start: datetime
    end: datetime
    minutes: float
    sample_count: int
    bucket: str


@dataclass(frozen=True)
class ForecastResult:
    available: bool
    reason: str | None
    slots: tuple[SlotEstimate, ...]
    recommended: SlotEstimate | None
    uses_demo_data: bool


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def numeric_minutes(value: float | None) -> int | float | None:
    if value is None:
        return None
    number = float(value)
    if number.is_integer():
        return int(number)
    return number


def build_forecast(
    *,
    opening_hours: dict | None,
    observations: list[ObservedWait],
    now: datetime,
    time_zone: str,
    is_demo: bool,
) -> ForecastResult:
    """Return the current recommendation, or an explicit unavailable reason."""
    uses_demo_data = bool(is_demo)
    if not isinstance(opening_hours, dict):
        return _unavailable("unknown_hours", uses_demo_data)

    now_utc = as_utc(now)
    zone = ZoneInfo(time_zone)
    groups = _grouped_waits(observations, now_utc, zone, include_seed=is_demo)
    open_slots = 0
    supported: list[SlotEstimate] = []
    for start, end in future_slots(now_utc, zone):
        if not slot_is_open(start, end, opening_hours, zone):
            continue
        open_slots += 1
        estimate = _estimate_slot(start, groups, zone)
        if estimate is None:
            continue
        minutes, sample_count, bucket = estimate
        supported.append(
            SlotEstimate(
                start=start,
                end=end,
                minutes=minutes,
                sample_count=sample_count,
                bucket=bucket,
            )
        )

    if not supported:
        reason = "no_open_slot" if open_slots == 0 else "insufficient_history"
        return _unavailable(reason, uses_demo_data)

    recommended = min(supported, key=lambda slot: (slot.minutes, slot.start))
    return ForecastResult(
        available=True,
        reason=None,
        slots=tuple(sorted(supported, key=lambda slot: slot.start)),
        recommended=recommended,
        uses_demo_data=uses_demo_data,
    )


def future_slots(now: datetime, zone: ZoneInfo) -> list[tuple[datetime, datetime]]:
    """UTC bounds of 30-minute slots that lie entirely inside the next 24 hours.

    The start is strictly after now and the end is at or before now + 24 hours.
    Each slot lasts 30 minutes of elapsed time. Wall times that do not exist,
    such as a spring-forward gap, are omitted. Both UTC instants are kept when
    a fall-back hour repeats.
    """
    now_utc = as_utc(now)
    horizon = now_utc + timedelta(hours=24)
    local_now = now_utc.astimezone(zone)
    first_day = local_now.date() - timedelta(days=1)
    last_day = local_now.date() + timedelta(days=2)
    slots: list[tuple[datetime, datetime]] = []
    day = first_day
    while day <= last_day:
        for hour in range(24):
            for minute in (0, 30):
                for fold in (0, 1):
                    instant = local_half_hour(day, hour, minute, zone, fold)
                    if instant is None:
                        continue
                    start = as_utc(instant)
                    end = start + timedelta(minutes=30)
                    if now_utc < start and end <= horizon:
                        slots.append((start, end))
        day += timedelta(days=1)
    return sorted(set(slots))


def local_half_hour(day: date, hour: int, minute: int, zone: ZoneInfo, fold: int) -> datetime | None:
    """Return one real local time, or None when that wall clock does not exist.

    Converting through UTC drops a spring-forward gap. A fall-back hour is
    kept once for each fold because those folds are different UTC instants.
    """
    wall = datetime(day.year, day.month, day.day, hour, minute)
    aware = wall.replace(tzinfo=zone, fold=fold)
    local = aware.astimezone(timezone.utc).astimezone(zone)
    if (local.date(), local.hour, local.minute, local.fold) != (day, hour, minute, fold):
        return None
    return local


def slot_is_open(start: datetime, end: datetime, opening_hours: dict, zone: ZoneInfo) -> bool:
    """True when every minute of [start, end) is inside that local day's open spans."""
    probe = as_utc(start)
    stop = as_utc(end)
    while probe < stop:
        if not _minute_is_open(probe, opening_hours, zone):
            return False
        probe += timedelta(minutes=1)
    return True


def slot_records(result: ForecastResult) -> list[dict]:
    """JSON-ready predictions. Timestamps are timezone-aware UTC."""
    return [
        {
            "start": as_utc(slot.start).isoformat(),
            "end": as_utc(slot.end).isoformat(),
            "minutes": numeric_minutes(slot.minutes),
            "sample_count": slot.sample_count,
            "bucket": slot.bucket,
        }
        for slot in result.slots
    ]


def forecast_view(place, now: datetime) -> dict:
    """Read the saved forecast and hide a window that has already started."""
    from sqlalchemy import select

    from waitwise.models import Forecast, db

    row = db.session.scalar(select(Forecast).where(Forecast.place_id == place.id))
    return present_forecast(row, now, place.time_zone)


def present_forecast(row, now: datetime, time_zone: str) -> dict:
    """Shape one saved row for the place page and the JSON API."""
    if row is None:
        return _view(available=False, reason="not_computed", time_zone=time_zone)

    generated_at = as_utc(row.generated_at)
    uses_demo_data = bool(row.uses_demo_data)
    if not row.available or row.recommended_start is None:
        return _view(
            available=False,
            reason=row.unavailable_reason or "not_computed",
            generated_at=generated_at,
            uses_demo_data=uses_demo_data,
            time_zone=time_zone,
        )

    start = as_utc(row.recommended_start)
    if start <= as_utc(now):
        return _view(
            available=False,
            reason="window_started",
            generated_at=generated_at,
            uses_demo_data=uses_demo_data,
            time_zone=time_zone,
        )

    end = as_utc(row.recommended_end)
    minutes = float(row.predicted_minutes)
    return _view(
        available=True,
        reason=None,
        generated_at=generated_at,
        start=start,
        end=end,
        minutes=minutes,
        sample_count=row.sample_count,
        bucket=row.bucket,
        uses_demo_data=uses_demo_data,
        time_zone=time_zone,
        slots=list(row.slots or []),
    )


def _view(
    *,
    available: bool,
    reason: str | None,
    time_zone: str,
    generated_at: datetime | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    minutes: float | None = None,
    sample_count: int | None = None,
    bucket: str | None = None,
    uses_demo_data: bool = False,
    slots: list | None = None,
) -> dict:
    shown = available and start is not None and end is not None and minutes is not None
    return {
        "available": shown,
        "reason": None if shown else reason,
        "reason_text": None if shown else REASON_TEXT.get(reason or "", REASON_TEXT["not_computed"]),
        "generated_at": generated_at,
        "recommended_start": start if shown else None,
        "recommended_end": end if shown else None,
        "minutes": numeric_minutes(minutes) if shown else None,
        "minutes_label": format_minutes(minutes) if shown else None,
        "sample_count": sample_count if shown else None,
        "bucket": bucket if shown else None,
        "bucket_text": _bucket_text(bucket, start, time_zone) if shown else None,
        "uses_demo_data": bool(uses_demo_data),
        "window_label": format_window(start, end, time_zone) if shown else None,
        "slots": (slots or []) if shown else [],
    }


def format_window(start: datetime, end: datetime, time_zone: str) -> str:
    """Local arrival window.

    An ordinary window puts the time-zone abbreviation on the end. Both ends
    show their abbreviation when those abbreviations differ, such as a
    fall-back hour. A window that crosses midnight shows the date on both ends.
    """
    zone = ZoneInfo(time_zone)
    local_start = as_utc(start).astimezone(zone)
    local_end = as_utc(end).astimezone(zone)
    same_day = local_start.date() == local_end.date()
    same_zone = local_start.strftime("%Z") == local_end.strftime("%Z")
    if same_day and same_zone:
        start_text = local_start.strftime("%a, %b %d, %I:%M %p")
        end_text = local_end.strftime("%I:%M %p %Z")
    elif same_day:
        start_text = local_start.strftime("%a, %b %d, %I:%M %p %Z")
        end_text = local_end.strftime("%I:%M %p %Z")
    elif same_zone:
        start_text = local_start.strftime("%a, %b %d, %I:%M %p")
        end_text = local_end.strftime("%a, %b %d, %I:%M %p %Z")
    else:
        start_text = local_start.strftime("%a, %b %d, %I:%M %p %Z")
        end_text = local_end.strftime("%a, %b %d, %I:%M %p %Z")
    return f"{start_text}–{end_text}"


def _unavailable(reason: str, uses_demo_data: bool) -> ForecastResult:
    return ForecastResult(
        available=False,
        reason=reason,
        slots=(),
        recommended=None,
        uses_demo_data=uses_demo_data,
    )


def _grouped_waits(
    observations: list[ObservedWait],
    now_utc: datetime,
    zone: ZoneInfo,
    *,
    include_seed: bool,
) -> dict[tuple[str, int, int], list[int]]:
    groups: dict[tuple[str, int, int], list[int]] = {}
    for observation in observations:
        if observation.source == "seed" and not include_seed:
            continue
        observed = as_utc(observation.observed_at)
        if observed > now_utc:
            continue
        local = observed.astimezone(zone)
        half = 0 if local.minute < 30 else 30
        key = (WEEKDAYS[local.weekday()], local.hour, half)
        groups.setdefault(key, []).append(observation.wait_minutes)
    return groups


def _estimate_slot(
    start: datetime,
    groups: dict[tuple[str, int, int], list[int]],
    zone: ZoneInfo,
) -> tuple[float, int, str] | None:
    local = as_utc(start).astimezone(zone)
    half = 0 if local.minute < 30 else 30
    day = WEEKDAYS[local.weekday()]
    same = groups.get((day, local.hour, half), [])
    if len(same) >= MIN_SAMPLE_COUNT:
        return median_minutes(same), len(same), "same_weekday"
    names = WEEKEND_NAMES if day in WEEKEND_NAMES else WEEKDAY_NAMES
    pooled: list[int] = []
    for name in WEEKDAYS:
        if name in names:
            pooled.extend(groups.get((name, local.hour, half), []))
    if len(pooled) >= MIN_SAMPLE_COUNT:
        return median_minutes(pooled), len(pooled), "fallback"
    return None


def _minute_is_open(instant: datetime, opening_hours: dict, zone: ZoneInfo) -> bool:
    local = as_utc(instant).astimezone(zone)
    spans = opening_hours.get(WEEKDAYS[local.weekday()]) or []
    minute = local.hour * 60 + local.minute
    if not isinstance(spans, list):
        return False
    for span in spans:
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            continue
        opened = _clock_minutes(span[0])
        closed = _clock_minutes(span[1])
        if opened is None or closed is None or closed <= opened:
            continue
        if opened <= minute < closed:
            return True
    return False


def _clock_minutes(value: object) -> int | None:
    """Parse HH:MM. 24:00 is the end of the local day."""
    if not isinstance(value, str):
        return None
    pieces = value.split(":")
    if len(pieces) != 2 or not pieces[0].isdigit() or not pieces[1].isdigit():
        return None
    hour = int(pieces[0])
    minute = int(pieces[1])
    if hour == 24 and minute == 0:
        return 24 * 60
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour * 60 + minute
    return None


def _bucket_text(bucket: str | None, start: datetime | None, time_zone: str) -> str | None:
    if bucket == "same_weekday":
        return "The prediction uses past waits from this weekday and half-hour."
    if bucket == "fallback" and start is not None:
        local = as_utc(start).astimezone(ZoneInfo(time_zone))
        if WEEKDAYS[local.weekday()] in WEEKEND_NAMES:
            return "The prediction uses past waits from this half-hour on weekend days."
        return "The prediction uses past waits from this half-hour on weekdays."
    return None
