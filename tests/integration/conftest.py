"""Apply the real migrations to the explicit test database and reset it between tests."""

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]


def pytest_sessionstart(session):
    from tests.integration.database import DatabaseGuardError, require_test_database_url

    try:
        url = require_test_database_url()
    except DatabaseGuardError as exc:
        pytest.exit(str(exc), returncode=2)

    os.environ["DATABASE_URL"] = url
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def app():
    from waitwise import create_app

    application = create_app()
    database_url = application.config["SQLALCHEMY_DATABASE_URI"]
    assert database_url == os.environ["DATABASE_URL"]
    assert database_url.endswith("/waitwise_test")
    yield application


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture(autouse=True)
def clean_database(app):
    from waitwise.models import db

    with app.app_context():
        db.session.execute(
            text(
                "TRUNCATE TABLE forecasts, weather_observations, wait_reports, places "
                "RESTART IDENTITY CASCADE"
            )
        )
        db.session.commit()
        db.session.remove()
    yield
    with app.app_context():
        db.session.remove()
