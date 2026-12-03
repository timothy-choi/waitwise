"""Add one current forecast per place.

Revision ID: 20251203_0003
Revises: 20251203_0002
Create Date: 2026-12-03
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20251203_0003"
down_revision = "20251203_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "forecasts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("place_id", sa.Integer(), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("unavailable_reason", sa.String(length=40), nullable=True),
        sa.Column("recommended_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recommended_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("predicted_minutes", sa.Float(), nullable=True),
        sa.Column("sample_count", sa.Integer(), nullable=True),
        sa.Column("bucket", sa.String(length=20), nullable=True),
        sa.Column("slots", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("uses_demo_data", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint(
            "bucket IS NULL OR bucket IN ('same_weekday', 'fallback')",
            name="ck_forecasts_bucket",
        ),
        sa.CheckConstraint(
            "unavailable_reason IS NULL OR unavailable_reason IN "
            "('unknown_hours', 'no_open_slot', 'insufficient_history')",
            name="ck_forecasts_unavailable_reason",
        ),
        sa.CheckConstraint(
            "predicted_minutes IS NULL OR (predicted_minutes >= 0 AND predicted_minutes <= 240)",
            name="ck_forecasts_predicted_minutes",
        ),
        sa.CheckConstraint(
            "sample_count IS NULL OR sample_count >= 2",
            name="ck_forecasts_sample_count",
        ),
        sa.CheckConstraint(
            "(available AND recommended_start IS NOT NULL AND recommended_end IS NOT NULL "
            "AND predicted_minutes IS NOT NULL AND sample_count IS NOT NULL "
            "AND bucket IS NOT NULL AND unavailable_reason IS NULL) "
            "OR (NOT available AND recommended_start IS NULL AND recommended_end IS NULL "
            "AND predicted_minutes IS NULL AND sample_count IS NULL "
            "AND bucket IS NULL AND unavailable_reason IS NOT NULL)",
            name="ck_forecasts_availability",
        ),
        sa.ForeignKeyConstraint(
            ["place_id"],
            ["places.id"],
            name="fk_forecasts_place_id_places",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("place_id", name="uq_forecasts_place_id"),
    )


def downgrade() -> None:
    op.drop_table("forecasts")
