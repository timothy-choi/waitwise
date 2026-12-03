"""The integration suite must be pointed at a test database before it can run."""

import pytest

from tests.integration.database import DatabaseGuardError, require_test_database_url

DEV_URL = "postgresql+psycopg://waitwise:waitwise@127.0.0.1:5432/waitwise"
TEST_URL = "postgresql+psycopg://waitwise:waitwise@127.0.0.1:55433/waitwise_test"


def test_missing_test_database_url_is_refused(monkeypatch):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    with pytest.raises(DatabaseGuardError, match="will not fall back to DATABASE_URL"):
        require_test_database_url()


def test_development_database_url_is_refused(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", DEV_URL)
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    with pytest.raises(DatabaseGuardError, match="development or Heroku"):
        require_test_database_url()


def test_database_name_without_test_is_refused(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://waitwise:waitwise@127.0.0.1:55433/waitwise")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(DatabaseGuardError, match="must include 'test'"):
        require_test_database_url()


def test_heroku_database_is_refused(monkeypatch):
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgres://user:secret@ec2-1.compute.amazonaws.com:5432/waitwise_test",
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(DatabaseGuardError, match="Heroku"):
        require_test_database_url()


def test_explicit_test_database_is_accepted(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", TEST_URL)
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    assert require_test_database_url().endswith("/waitwise_test")
