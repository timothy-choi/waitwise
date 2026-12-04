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
