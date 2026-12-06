"""Browser location states, run with the Node script and no network."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tests" / "js" / "nearby.test.js"


def test_browser_location_states_do_not_call_a_provider():
    node = shutil.which("node")
    if node is None:
        pytest.fail("node is required to check the location button states")
    completed = subprocess.run(
        [node, str(SCRIPT)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "http://" not in completed.stdout
    assert "http://" not in completed.stderr