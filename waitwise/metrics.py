"""Prometheus metrics for the web process.

The Procfile starts Gunicorn with its default of one sync worker. These series
live in that process. /metrics is omitted so scrapes do not appear in the
request charts.
"""

import hmac
import os
import time

from flask import Response, g, request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

REQUESTS = Counter(
    "waitwise_http_requests_total",
    "HTTP requests handled by the web process, excluding metrics scrapes.",
    ("method", "route", "status_class"),
)
ERRORS = Counter(
    "waitwise_http_request_errors_total",
    "HTTP requests that finished with status 500 or higher, excluding metrics scrapes.",
    ("method", "route", "status_class"),
)
DURATION = Histogram(
    "waitwise_http_request_duration_seconds",
    "HTTP request duration in seconds, excluding metrics scrapes.",
    ("method", "route", "status_class"),
)

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_METRICS_PATH = "/metrics"


def register_metrics(app) -> None:
    @app.before_request
    def _start_timer():
        if request.path == _METRICS_PATH:
            return
        g._waitwise_request_started = time.perf_counter()

    @app.after_request
    def _record(response):
        started = getattr(g, "_waitwise_request_started", None)
        if started is None:
            return response
        _observe(response.status_code, time.perf_counter() - started)
        g._waitwise_request_recorded = True
        return response

    @app.teardown_request
    def _record_exception(exc):
        started = getattr(g, "_waitwise_request_started", None)
        if started is None or getattr(g, "_waitwise_request_recorded", False) or exc is None:
            return
        _observe(500, time.perf_counter() - started)

    @app.get(_METRICS_PATH)
    def metrics():
        token = os.environ.get("WAITWISE_METRICS_TOKEN", "").strip()
        if not _authorized(token, _bearer_token()):
            return Response("Unauthorized\n", status=401, mimetype="text/plain")
        return Response(generate_latest(), content_type=CONTENT_TYPE_LATEST)


def _observe(status_code: int, duration: float) -> None:
    labels = {
        "method": _method_label(),
        "route": _route_label(),
        "status_class": _status_class(status_code),
    }
    REQUESTS.labels(**labels).inc()
    if status_code >= 500:
        ERRORS.labels(**labels).inc()
    DURATION.labels(**labels).observe(duration)


def _route_label() -> str:
    rule = request.url_rule
    if rule is None:
        return "unmatched"
    return rule.rule


def _method_label() -> str:
    method = request.method.upper()
    if method in _METHODS:
        return method
    return "OTHER"


def _status_class(status_code: int) -> str:
    family = status_code // 100
    if family in {1, 2, 3, 4, 5}:
        return f"{family}xx"
    return "other"


def _bearer_token() -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return value.strip()


def _authorized(expected: str, provided: str) -> bool:
    if not expected or not provided:
        return False
    return hmac.compare_digest(provided.encode(), expected.encode())
