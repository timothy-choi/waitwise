"""Add provider place fields and weather observations.

Revision ID: 20251203_0002
Revises: 20251203_0001
Create Date: 2026-12-03
"""

from alembic import op
import sqlalchemy as sa

revision = "20251203_0002"
down_revision = "20251203_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("places", sa.Column("provider", sa.String(length=40), nullable=True))
    op.add_column("places", sa.Column("provider_id", sa.String(length=80), nullable=True))
    op.add_column("places", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("places", sa.Column("longitude", sa.Float(), nullable=True))
    op.create_unique_constraint(
        "uq_places_provider_provider_id",
        "places",
        ["provider", "provider_id"],
    )
    op.create_table(
        "weather_observations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("place_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("temperature_c", sa.Float(), nullable=False),
        sa.Column("precipitation_mm", sa.Float(), nullable=False),
        sa.Column("weather_code", sa.Integer(), nullable=False),
        sa.Column("wind_speed_kmh", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["place_id"],
            ["places.id"],
            name="fk_weather_observations_place_id_places",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "place_id",
            "provider",
            "observed_at",
            name="uq_weather_observations_place_provider_observed_at",
        ),
    )


def downgrade() -> None:
    op.drop_table("weather_observations")
    op.drop_constraint("uq_places_provider_provider_id", "places", type_="unique")
    op.drop_column("places", "longitude")
    op.drop_column("places", "latitude")
    op.drop_column("places", "provider_id")
    op.drop_column("places", "provider")
