"""Guard the integration suite so it cannot use the development or Heroku database."""

import os

from sqlalchemy.engine.url import make_url

from waitwise.db_url import normalize_database_url


class DatabaseGuardError(RuntimeError):
    """The integration suite was started without a safe test database URL."""


def require_test_database_url(environ: dict[str, str] | None = None) -> str:
    """Return the normalized test URL, or raise DatabaseGuardError.

    TEST_DATABASE_URL is required. DATABASE_URL is never used as a fallback.
    """
    values = os.environ if environ is None else environ
    test_url = values.get("TEST_DATABASE_URL", "").strip()
    if not test_url:
        raise DatabaseGuardError(
            "Refusing to run integration tests: TEST_DATABASE_URL is not set. "
            "Start the postgres-test database and export its URL. "
            "The suite will not fall back to DATABASE_URL."
        )

    normalized = normalize_database_url(test_url)
    development_url = values.get("DATABASE_URL", "").strip()
    if development_url and normalize_database_url(development_url) == normalized:
        raise DatabaseGuardError(
            "Refusing to run integration tests: TEST_DATABASE_URL is the same as "
            "DATABASE_URL. Use the test database, not the development or Heroku database."
        )

    lowered = normalized.lower()
    if "heroku" in lowered or "amazonaws.com" in lowered:
        raise DatabaseGuardError(
            "Refusing to run integration tests against a Heroku database."
        )

    database_name = make_url(normalized).database or ""
    if "test" not in database_name.lower():
        raise DatabaseGuardError(
            "Refusing to run integration tests: the TEST_DATABASE_URL database "
            f"name {database_name!r} must include 'test'."
        )
    return normalized
