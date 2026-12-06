"""tools/demo.py writes files the page server accepts: one live machine per [[machines]] entry, and nas stale."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_demo_writes_every_machine(tmp_path):
    env = {**os.environ, "RAVEN_CONFIG": str(ROOT / "raven.demo.toml")}
    subprocess.run([sys.executable, str(ROOT / "tools/demo.py"), str(tmp_path)], env=env, check=True, capture_output=True)
    now = time.time()
    for m in ("workstation", "gpu-box", "homelab", "nas", "cloud-vps"):
        full = json.loads((tmp_path / f"{m}.json").read_text())
        part = json.loads((tmp_path / f"{m}.now.json").read_text())
        assert full["machine"] == m == part["machine"] and full["host"] == m
        assert len(full["hist"]["t"]) == 360 and "processes" in part
        assert full["cpu"]["cores"] == len(full["cpu"]["threads_pct"])
        age = now - full["received"]
        assert (1150 < age < 1300) if m == "nas" else age < 30
