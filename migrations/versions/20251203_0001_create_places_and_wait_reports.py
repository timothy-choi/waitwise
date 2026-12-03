"""Create places and wait reports.

Revision ID: 20251203_0001
Revises:
Create Date: 2026-12-03
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20251203_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "places",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("category", sa.String(length=80), nullable=False),
        sa.Column("time_zone", sa.String(length=64), nullable=False),
        sa.Column("opening_hours", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("provider_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("is_demo", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug", name="uq_places_slug"),
    )
    op.create_table(
        "wait_reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("place_id", sa.Integer(), nullable=False),
        sa.Column("wait_minutes", sa.Integer(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("seed_key", sa.String(length=160), nullable=True),
        sa.CheckConstraint(
            "wait_minutes >= 0 AND wait_minutes <= 240",
            name="ck_wait_reports_wait_minutes_bounds",
        ),
        sa.CheckConstraint(
            "source IN ('seed', 'crowd')",
            name="ck_wait_reports_source",
        ),
        sa.ForeignKeyConstraint(
            ["place_id"],
            ["places.id"],
            name="fk_wait_reports_place_id_places",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("seed_key", name="uq_wait_reports_seed_key"),
    )
    op.create_index(
        "ix_wait_reports_place_id_observed_at",
        "wait_reports",
        ["place_id", "observed_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_wait_reports_place_id_observed_at", table_name="wait_reports")
    op.drop_table("wait_reports")
    op.drop_table("places")
