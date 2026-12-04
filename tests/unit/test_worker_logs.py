"""Worker completion lines carry the UTC outcome and record counts."""

import json
import time

from waitwise.worker_log import log_worker_run


def test_completion_log_is_one_json_object(capsys):
    started = time.perf_counter()
    log_worker_run(
        worker="analyzer",
        outcome="ok",
        started_perf=started,
        counts={"forecasts_stored": 2, "insufficient_history": 2, "failures": 0},
    )

    line = capsys.readouterr().out.strip()
    payload = json.loads(line)
    assert payload["worker"] == "analyzer"
    assert payload["outcome"] == "ok"
    assert payload["timestamp"].endswith("+00:00")
    assert payload["duration_seconds"] >= 0
    assert payload["counts"] == {
        "failures": 0,
        "forecasts_stored": 2,
        "insufficient_history": 2,
    }


def test_unreachable_database_emits_one_failed_completion(monkeypatch, capsys):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://unit:super-secret-password@127.0.0.1:1/waitwise_unit?connect_timeout=2",
    )
    from waitwise import create_app
    from waitwise.analyzer import run_analyzer

    app = create_app()
    with app.app_context():
        code = run_analyzer()

    assert code == 1
    captured = capsys.readouterr()
    output = captured.out
    assert "status: failed" in output
    assert "super-secret-password" not in output
    assert "super-secret-password" not in captured.err
    records = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert len(records) == 1
    assert records[0]["worker"] == "analyzer"
    assert records[0]["outcome"] == "failed"
    assert records[0]["counts"]["forecasts_stored"] == 0
    assert records[0]["counts"]["failures"] == 0
