"""Guard the integration suite so it can open only the local test database."""

import os

from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import ArgumentError

from waitwise.db_url import normalize_database_url

LOCAL_TEST_HOST = "127.0.0.1"
LOCAL_TEST_PORT = 55433
LOCAL_TEST_DATABASE = "waitwise_test"
LOCAL_TEST_TARGET = f"{LOCAL_TEST_HOST}:{LOCAL_TEST_PORT}/{LOCAL_TEST_DATABASE}"

# libpq query parameters that select a different server or database than the URL.
REDIRECTING_QUERY_KEYS = frozenset(
    {"host", "hostaddr", "port", "dbname", "database", "service", "servicefile"}
)


class DatabaseGuardError(RuntimeError):
    """The integration suite was not pointed at the local test database."""


def require_test_database_url(environ: dict[str, str] | None = None) -> str:
    """Return the normalized local test URL, or raise DatabaseGuardError.

    TEST_DATABASE_URL is required. The host, port, and database name are checked
    before the caller opens a connection. DATABASE_URL is never used as a fallback.
    """
    values = os.environ if environ is None else environ
    test_url = values.get("TEST_DATABASE_URL", "").strip()
    if not test_url:
        raise DatabaseGuardError(
            "Refusing to run integration tests: TEST_DATABASE_URL is not set. "
            "Start the postgres-test database and export "
            f"postgresql+psycopg://127.0.0.1:{LOCAL_TEST_PORT}/{LOCAL_TEST_DATABASE}. "
            "The suite will not fall back to DATABASE_URL."
        )

    try:
        parsed = make_url(normalize_database_url(test_url))
    except (ArgumentError, ValueError):
        raise DatabaseGuardError(
            "Refusing to run integration tests: TEST_DATABASE_URL is malformed. "
            f"Use a PostgreSQL URL for {LOCAL_TEST_TARGET}."
        ) from None

    redirecting = sorted(
        key for key in parsed.query if key.lower() in REDIRECTING_QUERY_KEYS
    )
    if redirecting:
        names = ", ".join(redirecting)
        raise DatabaseGuardError(
            "Refusing to run integration tests: TEST_DATABASE_URL query options "
            f"cannot override the connection target ({names})."
        )

    if _is_local_test_target(parsed):
        return normalize_database_url(test_url)

    if _is_development_database(parsed, values.get("DATABASE_URL", "").strip()):
        raise DatabaseGuardError(
            "Refusing to run integration tests: TEST_DATABASE_URL is the development "
            f"database. Use {LOCAL_TEST_TARGET}."
        )

    raise DatabaseGuardError(
        "Refusing to run integration tests: TEST_DATABASE_URL must be "
        f"{LOCAL_TEST_TARGET}. Got host {parsed.host!r}, port {parsed.port!r}, "
        f"database {parsed.database!r}."
    )


def _is_local_test_target(parsed) -> bool:
    return (
        parsed.drivername == "postgresql+psycopg"
        and parsed.host == LOCAL_TEST_HOST
        and parsed.port == LOCAL_TEST_PORT
        and parsed.database == LOCAL_TEST_DATABASE
    )


def _is_development_database(parsed, development_url: str) -> bool:
    if (
        parsed.database == "waitwise"
        and parsed.host in {"127.0.0.1", "localhost"}
        and parsed.port in {None, 5432}
    ):
        return True
    if not development_url:
        return False
    try:
        other = make_url(normalize_database_url(development_url))
    except (ArgumentError, ValueError):
        return False
    return (
        parsed.host == other.host
        and parsed.port == other.port
        and parsed.database == other.database
    )
