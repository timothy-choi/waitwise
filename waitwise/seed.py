"""Idempotent fictional places and wait reports for the local demo.

Running the command again updates the same seed rows instead of inserting new
ones. Reports with source "crowd" are never changed. Two weeks of history give
each weekday half-hour two observations, which is the forecast minimum.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from waitwise.models import Place, WaitReport, db

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
HISTORY_DAYS = 14


def weekly_hours(span, *, closed=(), replacements=None):
    closed_days = set(closed)
    hours = {day: [] if day in closed_days else [list(span)] for day in DAYS}
    for day, spans in (replacements or {}).items():
        hours[day] = [list(item) for item in spans]
    return hours


def demo_provider(slug: str) -> dict:
    return {"provider": "demo", "external_id": slug, "fictional": True}


def patterned_wait(base: int, days_ago: int, slot: int) -> int:
    shift = ((days_ago * 3 + slot * 5) % 9) - 4
    return max(0, min(240, base + shift))


def historical_timestamp(now: datetime, time_zone: str, days_ago: int, hour: int, minute: int) -> datetime:
    tz = ZoneInfo(time_zone)
    target_day = now.astimezone(tz).date() - timedelta(days=days_ago)
    local = datetime(target_day.year, target_day.month, target_day.day, hour, minute, tzinfo=tz)
    observed = local.astimezone(timezone.utc)
    for _ in range(3):
        if observed <= now - timedelta(hours=2):
            break
        observed -= timedelta(days=1)
    return observed


def build_report_specs(spec: dict, now: datetime) -> list[dict]:
    reports = []
    for index, (minutes_ago, wait_minutes) in enumerate(spec["recent"]):
        if not 1 <= minutes_ago <= 59:
            raise ValueError(f"Recent report for {spec['slug']} must fall inside the last hour.")
        observed = now - timedelta(minutes=minutes_ago)
        reports.append(
            {
                "seed_key": f"{spec['slug']}:recent:{index}",
                "wait_minutes": wait_minutes,
                "observed_at": observed,
                "received_at": observed,
            }
        )

    for days_ago in range(1, HISTORY_DAYS + 1):
        for slot, (hour, minute, base) in enumerate(spec["history"]):
            observed = historical_timestamp(now, spec["time_zone"], days_ago, hour, minute)
            reports.append(
                {
                    "seed_key": f"{spec['slug']}:history:{days_ago}:{slot}",
                    "wait_minutes": patterned_wait(base, days_ago, slot),
                    "observed_at": observed,
                    "received_at": observed,
                }
            )
    return reports


# Recent waits are fixed so each place has a current estimate immediately after seeding.
# History rows vary a little by day but stay in a realistic band for that place.
PLACES = [
    {
        "slug": "harbor-and-rye",
        "name": "Harbor & Rye",
        "category": "Restaurant",
        "time_zone": "America/Los_Angeles",
        "opening_hours": weekly_hours(
            ("17:00", "22:00"),
            closed=("monday",),
            replacements={
                "friday": [("17:00", "23:00")],
                "saturday": [("17:00", "23:00")],
                "sunday": [("17:00", "21:00")],
            },
        ),
        "history": [(17, 30, 24), (18, 45, 36), (20, 10, 29)],
        "recent": [(6, 35), (15, 32), (27, 30), (39, 40), (52, 28)],
    },
    {
        "slug": "blue-finch-bistro",
        "name": "Blue Finch Bistro",
        "category": "Restaurant",
        "time_zone": "America/Los_Angeles",
        "opening_hours": weekly_hours(("11:30", "21:30"), closed=("monday",)),
        "history": [(12, 15, 18), (18, 30, 26), (19, 45, 22)],
        "recent": [(5, 22), (16, 19), (24, 16), (33, 20), (48, 18)],
    },
    {
        "slug": "cedar-street-clinic",
        "name": "Cedar Street Clinic",
        "category": "Clinic",
        "time_zone": "America/Los_Angeles",
        "opening_hours": weekly_hours(
            ("08:00", "17:00"),
            closed=("sunday",),
            replacements={"saturday": [("09:00", "13:00")]},
        ),
        "history": [(8, 40, 28), (11, 15, 24), (15, 5, 14)],
        "recent": [(9, 30), (18, 28), (29, 22), (41, 34), (55, 26)],
    },
    {
        "slug": "westlake-family-clinic",
        "name": "Westlake Family Clinic",
        "category": "Clinic",
        "time_zone": "America/Chicago",
        "opening_hours": weekly_hours(("07:30", "18:00"), closed=("saturday", "sunday")),
        "history": [(8, 20, 20), (10, 45, 16), (14, 30, 12)],
        "recent": [(7, 16), (19, 15), (28, 11), (36, 18), (47, 14)],
    },
    {
        "slug": "north-county-records-office",
        "name": "North County Records Office",
        "category": "Government office",
        "time_zone": "America/Los_Angeles",
        "opening_hours": weekly_hours(("08:30", "16:30"), closed=("saturday", "sunday")),
        "history": [(9, 15, 34), (11, 40, 46), (14, 20, 27)],
        "recent": [(11, 44), (21, 42), (32, 36), (44, 48), (58, 40)],
    },
    {
        "slug": "city-hall-permits-counter",
        "name": "City Hall Permits Counter",
        "category": "Government office",
        "time_zone": "America/New_York",
        "opening_hours": weekly_hours(("09:00", "16:00"), closed=("saturday", "sunday")),
        "history": [(9, 45, 22), (11, 30, 30), (15, 10, 18)],
        "recent": [(8, 24), (17, 22), (25, 16), (40, 28), (53, 20)],
    },
    {
        "slug": "lampblack-coffee",
        "name": "Lampblack Coffee",
        "category": "Coffee shop",
        "time_zone": "America/Los_Angeles",
        "opening_hours": weekly_hours(("06:30", "18:00")),
        "history": [(7, 50, 12), (8, 35, 9), (12, 20, 5)],
        "recent": [(4, 8), (13, 7), (22, 5), (34, 9), (49, 6)],
    },
    {
        "slug": "moss-and-milk",
        "name": "Moss & Milk",
        "category": "Coffee shop",
        "time_zone": "America/Denver",
        "opening_hours": weekly_hours(("07:00", "17:00")),
        "history": [(7, 40, 8), (9, 10, 6), (13, 15, 4)],
        "recent": [(10, 5), (20, 4), (31, 3), (43, 6), (56, 4)],
    },
]


def seed_database() -> str:
    now = datetime.now(timezone.utc)
    existing_places = {place.slug: place for place in db.session.scalars(select(Place)).all()}
    existing_reports = {
        report.seed_key: report
        for report in db.session.scalars(select(WaitReport).where(WaitReport.seed_key.is_not(None))).all()
    }

    inserted = 0
    updated = 0
    for spec in PLACES:
        place = existing_places.get(spec["slug"])
        if place is None:
            place = Place(slug=spec["slug"], created_at=now)
            db.session.add(place)
            existing_places[spec["slug"]] = place

        place.name = spec["name"]
        place.category = spec["category"]
        place.time_zone = spec["time_zone"]
        place.opening_hours = spec["opening_hours"]
        place.provider_metadata = demo_provider(spec["slug"])
        place.is_demo = True
        db.session.flush()

        for report_spec in build_report_specs(spec, now):
            row = existing_reports.get(report_spec["seed_key"])
            if row is None:
                row = WaitReport(place_id=place.id, source="seed", **report_spec)
                db.session.add(row)
                existing_reports[report_spec["seed_key"]] = row
                inserted += 1
                continue
            if row.source != "seed":
                continue
            row.place_id = place.id
            row.wait_minutes = report_spec["wait_minutes"]
            row.observed_at = report_spec["observed_at"]
            row.received_at = report_spec["received_at"]
            updated += 1

    db.session.commit()

    place_count = db.session.scalar(select(func.count()).select_from(Place))
    seed_count = db.session.scalar(
        select(func.count()).select_from(WaitReport).where(WaitReport.source == "seed")
    )
    crowd_count = db.session.scalar(
        select(func.count()).select_from(WaitReport).where(WaitReport.source == "crowd")
    )
    return (
        f"Places: {place_count}. "
        f"Seed reports: {seed_count} ({inserted} new, {updated} updated). "
        f"Crowd reports left unchanged: {crowd_count}."
    )
