"""WaitWise application factory."""

from pathlib import Path

from dotenv import load_dotenv
from flask import Flask

from waitwise.db_url import database_url_from_environment

ROOT = Path(__file__).resolve().parent.parent


def create_app() -> Flask:
    load_dotenv(ROOT / ".env")

    app = Flask(
        __name__,
        template_folder=str(ROOT / "templates"),
        static_folder=str(ROOT / "static"),
    )
    app.config["SQLALCHEMY_DATABASE_URI"] = database_url_from_environment()
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}

    from waitwise.api import api
    from waitwise.health import health
    from waitwise.metrics import register_metrics
    from waitwise.models import db
    from waitwise.web import bp

    db.init_app(app)
    register_metrics(app)
    app.register_blueprint(health)
    app.register_blueprint(bp)
    app.register_blueprint(api)
    _register_commands(app)
    return app


def _register_commands(app: Flask) -> None:
    @app.cli.command("seed")
    def seed_command() -> None:
        """Load fictional demo places and wait reports without duplicating seed rows."""
        from waitwise.seed import seed_database

        print(seed_database())
