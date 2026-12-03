"""Read and normalize DATABASE_URL for Flask and Alembic."""

import os


def normalize_database_url(url: str) -> str:
    """Use the psycopg 3 driver, including for Heroku-style postgres:// URLs."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def database_url_from_environment() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and export DATABASE_URL."
        )
    return normalize_database_url(url)
