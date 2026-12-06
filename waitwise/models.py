"""PostgreSQL tables for places, wait reports, weather, forecasts, and the outbox."""

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import CheckConstraint, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB

db = SQLAlchemy()


class Place(db.Model):
    """A visitable place.

    Demo rows are fictional and labeled in the interface. Collector rows set
    provider and provider_id (for example openstreetmap and node/123) and leave
    is_demo false. opening_hours is null when the hours are unknown. A parsed
    week uses an empty list for a closed day.
    """

    __tablename__ = "places"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_places_slug"),
        UniqueConstraint("provider", "provider_id", name="uq_places_provider_provider_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    slug = db.Column(db.String(120), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(80), nullable=False)
    time_zone = db.Column(db.String(64), nullable=False)
    opening_hours = db.Column(JSONB, nullable=True)
    provider_metadata = db.Column(JSONB, nullable=True)
    is_demo = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    provider = db.Column(db.String(40), nullable=True)
    provider_id = db.Column(db.String(80), nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)

    reports = db.relationship("WaitReport", back_populates="place")
    weather_observations = db.relationship("WeatherObservation", back_populates="place")
    forecast = db.relationship("Forecast", back_populates="place", uselist=False)


class WaitReport(db.Model):
    """One observed wait.

    source is "seed" for generated demo rows and "crowd" for form submissions.
    seed_key is set only on seed rows so the seed command can refresh them
    without inserting duplicates. Crowd reports leave seed_key empty.
    observed_at is when the wait was seen. received_at is when this app stored it.
    Both are timezone-aware UTC timestamps.
    """

    __tablename__ = "wait_reports"
    __table_args__ = (
        CheckConstraint(
            "wait_minutes >= 0 AND wait_minutes <= 240",
            name="ck_wait_reports_wait_minutes_bounds",
        ),
        CheckConstraint(
            "source IN ('seed', 'crowd')",
            name="ck_wait_reports_source",
        ),
        UniqueConstraint("seed_key", name="uq_wait_reports_seed_key"),
        Index("ix_wait_reports_place_id_observed_at", "place_id", "observed_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    place_id = db.Column(
        db.Integer,
        db.ForeignKey("places.id", name="fk_wait_reports_place_id_places"),
        nullable=False,
    )
    wait_minutes = db.Column(db.Integer, nullable=False)
    observed_at = db.Column(db.DateTime(timezone=True), nullable=False)
    received_at = db.Column(db.DateTime(timezone=True), nullable=False)
    source = db.Column(db.String(16), nullable=False)
    seed_key = db.Column(db.String(160), nullable=True)

    place = db.relationship("Place", back_populates="reports")


class WeatherObservation(db.Model):
    """One weather reading stored for later inspection.

    provider is a stable name such as open-meteo. observed_at is the provider's
    observation time. received_at is when this app stored the row. Both are
    timezone-aware. The same place, provider, and observation time is one row.
    """

    __tablename__ = "weather_observations"
    __table_args__ = (
        UniqueConstraint(
            "place_id",
            "provider",
            "observed_at",
            name="uq_weather_observations_place_provider_observed_at",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    place_id = db.Column(
        db.Integer,
        db.ForeignKey("places.id", name="fk_weather_observations_place_id_places"),
        nullable=False,
    )
    provider = db.Column(db.String(40), nullable=False)
    observed_at = db.Column(db.DateTime(timezone=True), nullable=False)
    received_at = db.Column(db.DateTime(timezone=True), nullable=False)
    temperature_c = db.Column(db.Float, nullable=False)
    precipitation_mm = db.Column(db.Float, nullable=False)
    weather_code = db.Column(db.Integer, nullable=False)
    wind_speed_kmh = db.Column(db.Float, nullable=False)

    place = db.relationship("Place", back_populates="weather_observations")


class Forecast(db.Model):
    """The current forecast for one place.

    The analyzer keeps one row per place and replaces it on each run. An
    unavailable result clears the recommendation so an older window cannot
    stay visible. Slot timestamps and the recommended window are timezone-aware
    UTC. uses_demo_data is true when the place's fictional history was eligible.
    """

    __tablename__ = "forecasts"
    __table_args__ = (
        UniqueConstraint("place_id", name="uq_forecasts_place_id"),
        CheckConstraint(
            "bucket IS NULL OR bucket IN ('same_weekday', 'fallback')",
            name="ck_forecasts_bucket",
        ),
        CheckConstraint(
            "unavailable_reason IS NULL OR unavailable_reason IN "
            "('unknown_hours', 'no_open_slot', 'insufficient_history')",
            name="ck_forecasts_unavailable_reason",
        ),
        CheckConstraint(
            "predicted_minutes IS NULL OR (predicted_minutes >= 0 AND predicted_minutes <= 240)",
            name="ck_forecasts_predicted_minutes",
        ),
        CheckConstraint(
            "sample_count IS NULL OR sample_count >= 2",
            name="ck_forecasts_sample_count",
        ),
        CheckConstraint(
            "(available AND recommended_start IS NOT NULL AND recommended_end IS NOT NULL "
            "AND predicted_minutes IS NOT NULL AND sample_count IS NOT NULL "
            "AND bucket IS NOT NULL AND unavailable_reason IS NULL) "
            "OR (NOT available AND recommended_start IS NULL AND recommended_end IS NULL "
            "AND predicted_minutes IS NULL AND sample_count IS NULL "
            "AND bucket IS NULL AND unavailable_reason IS NOT NULL)",
            name="ck_forecasts_availability",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    place_id = db.Column(
        db.Integer,
        db.ForeignKey("places.id", name="fk_forecasts_place_id_places"),
        nullable=False,
    )
    generated_at = db.Column(db.DateTime(timezone=True), nullable=False)
    available = db.Column(db.Boolean, nullable=False)
    unavailable_reason = db.Column(db.String(40), nullable=True)
    recommended_start = db.Column(db.DateTime(timezone=True), nullable=True)
    recommended_end = db.Column(db.DateTime(timezone=True), nullable=True)
    predicted_minutes = db.Column(db.Float, nullable=True)
    sample_count = db.Column(db.Integer, nullable=True)
    bucket = db.Column(db.String(20), nullable=True)
    slots = db.Column(JSONB, nullable=False)
    uses_demo_data = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    place = db.relationship("Place", back_populates="forecast")


class OutboxEvent(db.Model):
    """One wait.reported event waiting for a broker confirm.

    The report transaction inserts this row. The worker relay publishes it and
    sets sent_at only after RabbitMQ confirms. event_id stays the same across
    retries. next_attempt_at holds the next time the relay may try.
    """

    __tablename__ = "outbox_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_outbox_events_event_id"),
        CheckConstraint(
            "event_name = 'wait.reported'",
            name="ck_outbox_events_event_name",
        ),
        CheckConstraint("attempts >= 0", name="ck_outbox_events_attempts"),
        Index(
            "ix_outbox_events_pending",
            "next_attempt_at",
            "id",
            postgresql_where=text("sent_at IS NULL"),
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.String(64), nullable=False)
    event_name = db.Column(db.String(40), nullable=False)
    place_id = db.Column(db.Integer, nullable=False)
    reported_at = db.Column(db.DateTime(timezone=True), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    next_attempt_at = db.Column(db.DateTime(timezone=True), nullable=False)
    sent_at = db.Column(db.DateTime(timezone=True), nullable=True)
    attempts = db.Column(db.Integer, nullable=False, default=0, server_default="0")
