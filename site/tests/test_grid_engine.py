"""Runs the grid engine's property tests (grid_engine.js) with node; skipped where node is not installed."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_grid_engine():
    r = subprocess.run(["node", str(Path(__file__).with_name("grid_engine.js"))], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
