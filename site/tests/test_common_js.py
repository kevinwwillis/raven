"""The page engine (static/common.js) run under node with fake replies: values and the live edge of each plot."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ravenconf  # noqa: E402

CONFIG = ravenconf.load()
HARNESS = Path(__file__).with_name("common_harness.js")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
NOW = 100_003.0   # 3 s past a 10 s boundary: a 10 s period and a 1 s period give different delays


def full(machine, ts, received, cpu=10.0):
    t = [ts - 20, ts - 10, ts]
    return {"machine": machine, "state": "live", "age_s": NOW - received, "data": {
        "machine": machine, "ts": ts, "received": received, "uptime_s": 500, "cpu": {"pct": cpu, "cores": 4, "threads_pct": {"0": 1.0}},
        "mem": {"total": 1000, "used": 100}, "swap": {"total": 0, "used": 0}, "load": [1, 1, 1],
        "gpus": [{"index": 0, "name": "GPU", "util": 5.0}], "disks": [{"mount": "/", "dev": "sda", "busy_pct": 1.0}],
        "net": [{"iface": "eth0", "rx_Bps": 100.0, "tx_Bps": 1.0}],
        "hist": {"t": t, "cpu": [cpu] * 3, "mem": [100] * 3, "swap": [0] * 3, "cpu_temp": [None] * 3,
                 "cpu_threads": {"0": [1.0] * 3}, "gpu": {"0": [5.0] * 3}, "gpu_temp": {}, "gpu_power": {}, "gpu_mem": {},
                 "net": {"eth0": {"rx": [100.0] * 3, "tx": [1.0] * 3}}, "disk": {"/": {"r": [0] * 3, "w": [0] * 3, "b": [1.0] * 3}}}}}


def now(machine, ts, received, cpu=77.0, state="live", running=2):
    return {"machine": machine, "state": state, "age_s": NOW - received, "set_s": running, "running_s": running, "data": {
        "machine": machine, "kind": "now", "ts": ts, "received": received, "uptime_s": 503.5, "interval_s": running,
        "cpu": {"pct": cpu, "cores": 4, "threads_pct": {"0": 99.0}}, "mem": {"total": 1000, "used": 300}, "swap": {"total": 0, "used": 0},
        "gpus": [{"index": 0, "name": "GPU", "util": 80.0}], "disks": [{"mount": "/", "dev": "sda", "busy_pct": 50.0}],
        "net": [{"iface": "eth0", "rx_Bps": 900.0, "tx_Bps": 2.0}]}}


def never(machine):
    return {"machine": machine, "state": "never", "age_s": None, "data": None}


def run(tmp_path, machines, nows):
    ids = [m["id"] for m in CONFIG["machines"]]
    rep = {"config": {"hub": CONFIG["hub"]["name"], "machines": CONFIG["machines"]},
           "machines": {"now": NOW, "live_s": 30, "machines": [machines.get(i, never(i)) for i in ids]},
           "now": {"now": NOW, "live_s": 30, "machines": [nows.get(i, never(i)) for i in ids]}}
    f = tmp_path / "replies.json"
    f.write_text(json.dumps(rep))
    out = subprocess.run(["node", str(HARNESS), str(f)], capture_output=True, text=True, timeout=30, check=True).stdout
    return json.loads(out)


def test_newer_now_values_replace_the_current_values_and_add_one_live_point(tmp_path):
    r = run(tmp_path, {"server2": full("server2", 99_990, 99_991)}, {"server2": now("server2", 99_996.0, 99_996.6)})
    m = r["machines"]["server2"]
    assert m["liveEdge"] and m["cpu"] == 77.0 and m["memUsed"] == 300 and m["uptime"] == 503.5 and m["gpuNow"] == [80.0]
    assert m["diskBusy"] == [50.0]
    assert m["xLen"] == 4 and m["cpuHist"] == [10.0, 10.0, 10.0, 77.0] and m["memHist"][-1] == 300
    assert m["thread0"][-1] == 99.0 and m["gpuUtil"] == [[5.0, 5.0, 5.0, 80.0]] and m["rxHist"][-1] == 900.0
    assert m["diskB"] == [[1.0, 1.0, 1.0, 50.0]]
    assert 358 < m["lastX"] <= 359.1                   # the live point sits at the right end, at its own time


def test_machine_without_a_now_file_is_drawn_as_before(tmp_path):
    r = run(tmp_path, {"server1": full("server1", 99_990, 99_991)}, {})
    m = r["machines"]["server1"]
    assert not m["liveEdge"] and m["cpu"] == 10.0 and m["xLen"] == 3 and m["cpuHist"] == [10.0] * 3
    assert all(d >= 1000 for d in r["delays"])          # no machine with a live now file: /api/now only every 10 s
    # /api/machines 1.5 s after the next 10 s boundary (100 010 + 1.5); the 8 s timers are the fetch time limits
    assert abs([d for d in r["delays"] if d != 8000][0] - 8500) < 50


def test_a_live_now_reading_older_than_the_full_file_still_gives_the_numbers(tmp_path):
    # an interval that does not divide 10 s, or is longer: the full file of the 10 s boundary is newer, but the numbers
    # must move at the set interval, so they stay the now file's; no point is added behind the last 10 s point
    r = run(tmp_path, {"server1": full("server1", 99_990, 99_991)}, {"server1": now("server1", 99_985.0, 99_985.5)})
    m = r["machines"]["server1"]
    assert m["liveEdge"] and m["cpu"] != 10.0 and m["xLen"] == 3


def test_now_at_the_same_moment_as_the_last_point_gives_values_but_no_extra_point(tmp_path):
    r = run(tmp_path, {"server1": full("server1", 99_990, 99_991)}, {"server1": now("server1", 99_990.002, 99_991.2)})
    m = r["machines"]["server1"]
    assert m["liveEdge"] and m["cpu"] == 77.0 and m["xLen"] == 3


def test_now_poll_follows_the_fastest_live_machine(tmp_path):
    r = run(tmp_path, {"server1": full("server1", 99_990, 99_991), "server2": full("server2", 99_990, 99_991)},
            {"server1": now("server1", 99_996.0, 99_996.6, running=5), "server2": now("server2", 99_996.0, 99_996.6, running=1)})
    assert min(r["delays"]) <= 1000 and r["delays"][-1] <= 1000
    r = run(tmp_path, {"server1": full("server1", 99_990, 99_991)}, {"server1": now("server1", 99_996.0, 99_996.6, running=1, state="stale")})
    assert r["delays"][-1] > 1000                       # a stale now file does not set the pace


def test_a_stalled_history_shows_the_machine_stale_even_with_live_now_values(tmp_path):
    r = run(tmp_path, {"server1": full("server1", 99_900, 99_901)}, {"server1": now("server1", 99_999.0, 99_999.5)})
    m = r["machines"]["server1"]
    assert m["liveEdge"] and m["state"] == "stale"
