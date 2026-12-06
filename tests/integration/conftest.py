"""Apply the real migrations to the local test database and reset it between tests."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]


def _upgrade_test_database() -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def migrated_database():
    """Validate the test URL, point Alembic and Flask at it, then migrate.

    DATABASE_URL is restored when the fixture exits, including when migration fails.
    """
    from tests.integration.database import require_test_database_url

    url = require_test_database_url()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATABASE_URL", url)
        _upgrade_test_database()
        yield url


@pytest.fixture(scope="session")
def app(migrated_database):
    from waitwise import create_app

    application = create_app()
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
                "TRUNCATE TABLE forecasts, weather_observations, wait_reports, outbox_events, places "
                "RESTART IDENTITY"
            )
        )
        db.session.commit()
        db.session.remove()
    yield
    with app.app_context():
        db.session.remove()
