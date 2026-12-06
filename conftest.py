import os
from pathlib import Path

# Tests read the test config, never a real raven.toml (also inherited by receivers the tests start as subprocesses).
os.environ["RAVEN_CONFIG"] = str(Path(__file__).parent / "raven.test.toml")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _now_files_in_tmp(monkeypatch, tmp_path):
    """The receiver and the page server put now files in /run/machine-monitor-page when that folder exists (a live hub):
    tests always point them at the test's own folder, so running the tests on a hub never touches live readings."""
    monkeypatch.setenv("MM_NOW_DIR", str(tmp_path))
