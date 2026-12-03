"""Forecast rules at fixed UTC instants. No database and no weather."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from waitwise.forecast import (
    ObservedWait,
    build_forecast,
    format_window,
    future_slots,
    local_half_hour,
)

UTC = timezone.utc
LA = ZoneInfo("America/Los_Angeles")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# Wednesday 2026-12-02 16:00 PST.
NOW = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)


def week(span, closed=()):
    return {day: ([] if day in closed else [list(span)]) for day in DAYS}


def obs(instant: datetime, minutes: int, source: str = "crowd") -> ObservedWait:
    return ObservedWait(instant, minutes, source)


def test_median_recommends_the_lower_same_weekday_slot():
    result = build_forecast(
        opening_hours=week(("17:00", "22:00")),
        observations=[
            obs(datetime(2026, 11, 26, 1, 40, tzinfo=UTC), 10),
            obs(datetime(2026, 11, 19, 1, 50, tzinfo=UTC), 30),
            obs(datetime(2026, 11, 26, 2, 10, tzinfo=UTC), 40),
            obs(datetime(2026, 11, 19, 2, 20, tzinfo=UTC), 40),
        ],
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert result.available
    assert result.recommended.start == datetime(2026, 12, 3, 1, 30, tzinfo=UTC)
    assert result.recommended.end == datetime(2026, 12, 3, 2, 0, tzinfo=UTC)
    assert result.recommended.minutes == 20
    assert result.recommended.sample_count == 2
    assert result.recommended.bucket == "same_weekday"
    assert result.uses_demo_data is False


def test_tie_keeps_the_earliest_slot():
    result = build_forecast(
        opening_hours=week(("17:00", "22:00")),
        observations=[
            obs(datetime(2026, 11, 26, 1, 40, tzinfo=UTC), 10),
            obs(datetime(2026, 11, 19, 1, 50, tzinfo=UTC), 30),
            obs(datetime(2026, 11, 26, 2, 10, tzinfo=UTC), 15),
            obs(datetime(2026, 11, 19, 2, 20, tzinfo=UTC), 25),
        ],
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert result.recommended.start == datetime(2026, 12, 3, 1, 30, tzinfo=UTC)
    assert result.recommended.minutes == 20
    later = next(slot for slot in result.slots if slot.start == datetime(2026, 12, 3, 2, 0, tzinfo=UTC))
    assert later.minutes == 20


def test_same_weekday_bucket_is_preferred_once_it_has_two_observations():
    result = build_forecast(
        opening_hours=week(("17:00", "22:00")),
        observations=[
            obs(datetime(2026, 11, 26, 1, 40, tzinfo=UTC), 100),
            obs(datetime(2026, 11, 19, 1, 40, tzinfo=UTC), 20),
            obs(datetime(2026, 11, 24, 1, 40, tzinfo=UTC), 10),
            obs(datetime(2026, 11, 25, 1, 40, tzinfo=UTC), 30),
        ],
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert result.recommended.bucket == "same_weekday"
    assert result.recommended.minutes == 60
    assert result.recommended.sample_count == 2


def test_fallback_uses_other_weekdays_when_the_same_weekday_is_sparse():
    result = build_forecast(
        opening_hours=week(("17:00", "22:00")),
        observations=[
            obs(datetime(2026, 11, 26, 1, 40, tzinfo=UTC), 100),
            obs(datetime(2026, 11, 24, 1, 40, tzinfo=UTC), 10),
            obs(datetime(2026, 11, 25, 1, 40, tzinfo=UTC), 30),
        ],
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert result.recommended.bucket == "fallback"
    assert result.recommended.minutes == 30
    assert result.recommended.sample_count == 3


def test_insufficient_history_when_no_bucket_has_two_observations():
    result = build_forecast(
        opening_hours=week(("17:00", "22:00")),
        observations=[obs(datetime(2026, 11, 26, 1, 40, tzinfo=UTC), 10)],
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert result.available is False
    assert result.reason == "insufficient_history"
    assert result.recommended is None


def test_closed_day_is_skipped_and_unknown_hours_are_unavailable():
    closed = build_forecast(
        opening_hours=week(("17:00", "22:00"), closed=("sunday",)),
        observations=[
            obs(datetime(2026, 11, 23, 4, 40, tzinfo=UTC), 1),
            obs(datetime(2026, 11, 16, 4, 40, tzinfo=UTC), 1),
            obs(datetime(2026, 11, 24, 1, 40, tzinfo=UTC), 10),
            obs(datetime(2026, 11, 17, 1, 40, tzinfo=UTC), 30),
        ],
        now=datetime(2026, 11, 30, 4, 0, tzinfo=UTC),
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert closed.recommended.start == datetime(2026, 12, 1, 1, 30, tzinfo=UTC)
    assert closed.recommended.minutes == 20
    assert all(slot.start.astimezone(LA).strftime("%a") != "Sun" for slot in closed.slots)

    unknown = build_forecast(
        opening_hours=None,
        observations=[obs(datetime(2026, 11, 26, 1, 40, tzinfo=UTC), 10)],
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert unknown.reason == "unknown_hours"


def test_seed_observations_are_excluded_for_real_places():
    seed_only = [
        obs(datetime(2026, 11, 26, 1, 40, tzinfo=UTC), 5, "seed"),
        obs(datetime(2026, 11, 19, 1, 40, tzinfo=UTC), 5, "seed"),
    ]
    real = build_forecast(
        opening_hours=week(("17:00", "22:00")),
        observations=seed_only,
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert real.reason == "insufficient_history"
    assert real.uses_demo_data is False

    crowd = build_forecast(
        opening_hours=week(("17:00", "22:00")),
        observations=seed_only
        + [
            obs(datetime(2026, 11, 26, 1, 40, tzinfo=UTC), 12),
            obs(datetime(2026, 11, 19, 1, 40, tzinfo=UTC), 18),
        ],
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=False,
    )
    assert crowd.recommended.minutes == 15
    assert crowd.recommended.sample_count == 2

    demo = build_forecast(
        opening_hours=week(("17:00", "22:00")),
        observations=seed_only,
        now=NOW,
        time_zone="America/Los_Angeles",
        is_demo=True,
    )
    assert demo.available
    assert demo.uses_demo_data
    assert demo.recommended.minutes == 5


def test_m3_excludes_slot_that_ends_after_the_horizon():
    now = datetime(2026, 12, 3, 18, 10, tzinfo=UTC)
    slots = future_slots(now, LA)
    tomorrow = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
    assert (tomorrow, tomorrow + timedelta(minutes=30)) not in slots
    assert all(now < start and end <= now + timedelta(hours=24) for start, end in slots)
    assert all(end - start == timedelta(minutes=30) for start, end in slots)


def test_m3_includes_slot_that_ends_on_the_horizon():
    now = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
    horizon = now + timedelta(hours=24)
    slots = future_slots(now, LA)
    assert (horizon - timedelta(minutes=30), horizon) in slots
    assert (horizon, horizon + timedelta(minutes=30)) not in slots
    assert (now, now + timedelta(minutes=30)) not in slots


def test_spring_forward_gap_is_omitted_and_fall_back_keeps_both_starts():
    assert local_half_hour(date(2026, 3, 8), 2, 0, LA, 0) is None
    assert local_half_hour(date(2026, 3, 8), 2, 30, LA, 0) is None
    spring = [
        start.astimezone(LA).strftime("%H:%M")
        for start, _end in future_slots(datetime(2026, 3, 8, 8, 30, tzinfo=UTC), LA)
        if start.astimezone(LA).date().isoformat() == "2026-03-08"
    ]
    assert "02:00" not in spring and "02:30" not in spring
    assert "01:30" in spring and "03:00" in spring

    repeats = [
        start
        for start, _end in future_slots(datetime(2026, 11, 1, 7, 30, tzinfo=UTC), LA)
        if start.astimezone(LA).strftime("%Y-%m-%d %H:%M") == "2026-11-01 01:30"
    ]
    assert repeats == [
        datetime(2026, 11, 1, 8, 30, tzinfo=UTC),
        datetime(2026, 11, 1, 9, 30, tzinfo=UTC),
    ]
    label = format_window(
        datetime(2026, 11, 1, 8, 30, tzinfo=UTC),
        datetime(2026, 11, 1, 9, 0, tzinfo=UTC),
        "America/Los_Angeles",
    )
    assert label == "Sun, Nov 01, 01:30 AM PDT–01:00 AM PST"
    assert (
        format_window(
            datetime(2026, 12, 4, 1, 30, tzinfo=UTC),
            datetime(2026, 12, 4, 2, 0, tzinfo=UTC),
            "America/Los_Angeles",
        )
        == "Thu, Dec 03, 05:30 PM–06:00 PM PST"
    )
    assert (
        format_window(
            datetime(2026, 12, 3, 7, 30, tzinfo=UTC),
            datetime(2026, 12, 3, 8, 0, tzinfo=UTC),
            "America/Los_Angeles",
        )
        == "Wed, Dec 02, 11:30 PM–Thu, Dec 03, 12:00 AM PST"
    )
