"""Database readiness for an external uptime check."""

from flask import Blueprint, jsonify
from sqlalchemy import text

from waitwise.models import db

health = Blueprint("health", __name__)


@health.get("/healthz")
def healthz():
    """Return 200 when PostgreSQL answers a trivial query, otherwise 503."""
    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        _quiet_rollback()
        return jsonify(status="unavailable"), 503
    _quiet_rollback()
    return jsonify(status="ok"), 200


def _quiet_rollback() -> None:
    try:
        db.session.rollback()
    except Exception:
        return
