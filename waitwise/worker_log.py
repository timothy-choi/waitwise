"""One structured completion line for a one-shot worker process."""

import json
import time
from datetime import datetime, timezone


def log_worker_run(*, worker: str, outcome: str, started_perf: float, counts: dict[str, int]) -> None:
    """Print one JSON object with the UTC completion time and record counts."""
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "worker": worker,
        "outcome": outcome,
        "duration_seconds": round(max(0.0, time.perf_counter() - started_perf), 3),
        "counts": {key: int(value) for key, value in counts.items()},
    }
    print(json.dumps(record, sort_keys=True, separators=(",", ":")), flush=True)
