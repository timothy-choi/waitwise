"""PostgreSQL tables for places and the wait reports people submit."""

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB

db = SQLAlchemy()


class Place(db.Model):
    """A visitable place. Demo rows are fictional and labeled in the interface."""

    __tablename__ = "places"
    __table_args__ = (UniqueConstraint("slug", name="uq_places_slug"),)

    id = db.Column(db.Integer, primary_key=True)
    slug = db.Column(db.String(120), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(80), nullable=False)
    time_zone = db.Column(db.String(64), nullable=False)
    opening_hours = db.Column(JSONB, nullable=True)
    provider_metadata = db.Column(JSONB, nullable=True)
    is_demo = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)

    reports = db.relationship("WaitReport", back_populates="place")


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
