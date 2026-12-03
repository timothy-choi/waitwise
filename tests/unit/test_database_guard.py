"""The integration suite must be pointed at the local test database before it can run."""

import pytest

from tests.integration.database import (
    LOCAL_TEST_TARGET,
    DatabaseGuardError,
    require_test_database_url,
)

DEV_URL = "postgresql+psycopg://waitwise:dev-secret@127.0.0.1:5432/waitwise"
TEST_URL = "postgresql+psycopg://waitwise:waitwise@127.0.0.1:55433/waitwise_test"
SECRET = "super-secret-password"


def _refused(monkeypatch, url, match):
    monkeypatch.setenv("TEST_DATABASE_URL", url)
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    with pytest.raises(DatabaseGuardError, match=match) as caught:
        require_test_database_url()
    message = str(caught.value)
    assert SECRET not in message
    assert "dev-secret" not in message
    return message


def test_missing_test_database_url_is_refused(monkeypatch):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    with pytest.raises(DatabaseGuardError, match="will not fall back to DATABASE_URL"):
        require_test_database_url()


def test_malformed_url_is_refused_without_credentials(monkeypatch):
    _refused(
        monkeypatch,
        f"postgresql+psycopg://user:{SECRET}@127.0.0.1:nope/waitwise_test",
        "malformed",
    )


def test_development_database_url_is_refused(monkeypatch):
    message = _refused(monkeypatch, DEV_URL, "development database")
    assert LOCAL_TEST_TARGET in message


def test_wrong_host_is_refused(monkeypatch):
    message = _refused(
        monkeypatch,
        f"postgresql+psycopg://waitwise:{SECRET}@localhost:55433/waitwise_test",
        LOCAL_TEST_TARGET,
    )
    assert "localhost" in message


def test_wrong_port_is_refused(monkeypatch):
    message = _refused(
        monkeypatch,
        f"postgresql+psycopg://waitwise:{SECRET}@127.0.0.1:55432/waitwise_test",
        LOCAL_TEST_TARGET,
    )
    assert "55432" in message


def test_other_database_name_containing_test_is_refused(monkeypatch):
    message = _refused(
        monkeypatch,
        f"postgresql+psycopg://waitwise:{SECRET}@127.0.0.1:55433/another_test",
        LOCAL_TEST_TARGET,
    )
    assert "another_test" in message


@pytest.mark.parametrize(
    "option",
    ["host=10.0.0.8", "hostaddr=10.0.0.8", "port=5432", "dbname=waitwise", "service=prod"],
)
def test_query_options_that_redirect_the_connection_are_refused(monkeypatch, option):
    key = option.split("=", 1)[0]
    message = _refused(
        monkeypatch,
        f"postgresql+psycopg://waitwise:{SECRET}@127.0.0.1:55433/waitwise_test?{option}",
        "cannot override the connection target",
    )
    assert key in message


def test_documented_local_test_database_is_accepted(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", TEST_URL)
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    assert require_test_database_url() == TEST_URL
