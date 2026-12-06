"""Raven's collector. Uses raven.test.toml's privacy lists (conftest.py sets RAVEN_CONFIG)."""
import importlib.util
import json
import os
import threading
import time
from collections import namedtuple
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("raven_collect", Path(__file__).parents[1] / "raven-collect.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)

St = namedtuple("St", "f_blocks f_frsize f_bfree f_bavail")
Temp = namedtuple("Temp", "label current high critical")


# ---- privacy ----

def test_matching_command_lines_send_only_the_program_name():
    assert rc.command(["/usr/bin/rsync", "-i", "/data/vault/x.tar"], "rsync") == ("rsync", True)
    assert rc.command(["cp", "a.pdf", "/tmp"], "cp", cwd="/data/Secret Project/plans") == ("cp", True)   # the folder counts
    assert rc.command(["python3", "fit.py"], "python3") == ("python3 fit.py", False)
    assert rc.command(["python3", "x" * 600], "python3")[0] == ("python3 " + "x" * 600)[:rc.CMD_MAX]
    assert rc.command([], "kworker/0:1") == ("[kworker/0:1]", False)
    assert rc.command(["/opt/app/server --serve /secret"], "server", hide=True) == ("server", True)   # argv[0] holding it all
    # the name sent is the kernel's program name, never a piece of the matched path
    assert rc.command(["/home/u/secret project/plans/run", "x"], "run") == ("run", True)
    assert rc.command(["/home/u/secret project/plans/run", "x"], None) == ("run", True)
    assert rc.command(["/opt/vault-app", "--x"], "vault-app") == ("vault-app", True)   # a service's name stays, as on the hub


def test_private_containers_come_from_the_config(tmp_path, monkeypatch):
    assert rc.PRIVATE_CONTAINERS == ("vault-box",)
    cid = "a" * 64
    out = f"{cid} my-vault-box-1\n{'b' * 64} web\n"
    calls = []
    c = rc.Containers(run=lambda *a, **k: calls.append(1) or type("R", (), {"stdout": out})())
    (tmp_path / "41").mkdir()
    (tmp_path / "41" / "cgroup").write_text(f"0::/system.slice/docker-{cid}.scope\n")
    (tmp_path / "42").mkdir()
    (tmp_path / "42" / "cgroup").write_text("0::/user.slice\n")
    monkeypatch.setattr(rc, "PROC", str(tmp_path))
    assert c.holds(41) and not c.holds(42) and not c.holds(43)
    assert len(calls) == 1                                    # docker ps once per 5 minutes, not per process
    assert rc.Containers(words=(), run=lambda *a, **k: 1 / 0).current() == frozenset()


def test_a_failed_docker_ps_keeps_the_known_containers(tmp_path, monkeypatch):
    cid = "c" * 64
    state = {"fail": False}

    def run(*a, **k):
        if state["fail"]:
            raise OSError("docker is restarting")
        return type("R", (), {"stdout": f"{cid} vault-box\n", "returncode": 0})()
    c = rc.Containers(run=run)
    assert c.current() == {cid}
    state["fail"] = True
    c.at -= 400                                               # due for a refresh, which fails
    assert c.current() == {cid} and not c.ok
    assert c.current() == {cid}                               # kept until a refresh works


def test_a_container_started_since_the_last_list_is_looked_up(tmp_path, monkeypatch):
    old, new = "a" * 64, "d" * 64
    lists = [f"{old} web\n", f"{old} web\n{new} vault-box-2\n"]
    calls = []
    c = rc.Containers(run=lambda *a, **k: calls.append(1) or type("R", (), {"stdout": lists[min(len(calls) - 1, 1)], "returncode": 0})())
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "cgroup").write_text(f"0::/system.slice/docker-{new}.scope\n")
    monkeypatch.setattr(rc, "PROC", str(tmp_path))
    c.current()
    c.at -= rc.Containers.NEW_ID_GAP + 1
    assert c.holds(7) and len(calls) == 2                     # an unknown container id forced a new docker ps


def test_an_unlisted_docker_container_is_hidden_until_listed(tmp_path, monkeypatch):
    known, new = "a" * 64, "e" * 64
    c = rc.Containers(run=lambda *a, **k: type("R", (), {"stdout": f"{known} web\n", "returncode": 0})())
    for pid, cg in ((8, f"0::/system.slice/docker-{new}.scope"), (9, f"0::/system.slice/docker-{known}.scope"),
                    (10, f"0::/machine.slice/libpod-{new}.scope")):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "cgroup").write_text(cg + "\n")
    monkeypatch.setattr(rc, "PROC", str(tmp_path))
    c.current()
    assert c.holds(8)                    # within NEW_ID_GAP of the last list: hidden, not shown
    assert not c.holds(9) and not c.holds(10)   # a listed public container; another runtime is not looked up


def test_threads_keep_their_cpu_numbers(tmp_path, monkeypatch):
    (tmp_path / "stat").write_text("cpu  10 0 10 80 0 0 0 0 0 0\ncpu0 5 0 5 40 0 0 0 0 0 0\ncpu2 5 0 5 40 0 0 0 0 0 0\nintr 1\n")
    monkeypatch.setattr(rc, "PROC", str(tmp_path))
    tick = os.sysconf("SC_CLK_TCK")
    assert rc.threadtimes() == {"0": [round(50 / tick, 2), round(40 / tick, 2)], "2": [round(50 / tick, 2), round(40 / tick, 2)]}


def test_containers_without_docker_hide_nothing():
    def missing(*a, **k):
        raise FileNotFoundError("docker")
    assert rc.Containers(run=missing).current() == frozenset()


# ---- disks ----

def test_a_hung_mount_never_holds_up_a_sample():
    release = threading.Event()

    def statvfs(path):
        if path == "/hung":
            release.wait(10)
        return St(100, 4096, 40, 30)

    sp = rc.Space(timeout=0.3, statvfs=statvfs)
    ms = [{"mount": "/"}, {"mount": "/hung"}]
    t = time.monotonic()
    assert sp.read(ms) == {"/": (409600, 245760, 122880), "/hung": (None, None, None)}
    assert time.monotonic() - t < 1.0
    stuck = sp.stuck["/hung"]
    t = time.monotonic()
    assert sp.read(ms)["/hung"] == (None, None, None) and time.monotonic() - t < 0.2   # not read again while stuck
    assert sp.stuck["/hung"] is stuck and threading.active_count() < 20
    release.set()
    stuck.join(2)
    assert sp.read(ms)["/hung"] == (409600, 245760, 122880) and "/hung" not in sp.stuck


def test_an_unreadable_mount_is_null():
    def statvfs(path):
        raise PermissionError(path)
    assert rc.Space(statvfs=statvfs).read([{"mount": "/x"}]) == {"/x": (None, None, None)}


def test_mounts_and_swaps_from_proc(tmp_path, monkeypatch):
    (tmp_path / "1").mkdir()
    (tmp_path / "1" / "mounts").write_text(
        "/dev/sda1 / ext4 rw,relatime 0 0\n/dev/sdb1 /mnt/my\\040disk ext4 ro 0 0\ntmpfs /run tmpfs rw 0 0\n"
        "/dev/sda1 / ext4 rw 0 0\n/dev/loop0 /snap/x squashfs ro 0 0\n")
    (tmp_path / "swaps").write_text("Filename Type Size Used Priority\n/swap.img file 1024 512 -2\n/dev/zram0 partition 10 0 100\n")
    monkeypatch.setattr(rc, "PROC", str(tmp_path))
    assert rc.mounts() == [{"mount": "/", "dev": "sda1", "fstype": "ext4", "ro": False},
                           {"mount": "/mnt/my disk", "dev": "sdb1", "fstype": "ext4", "ro": True}]
    assert rc.swaps() == [{"name": "/swap.img", "kind": "file", "size": 1048576, "used": 524288},
                          {"name": "/dev/zram0", "kind": "zram", "size": 10240, "used": 0}]


# ---- sensors ----

def test_cpu_temperature_sources():
    assert rc.cpu_temp({"coretemp": [Temp("Core 0", 50, None, None), Temp("Package id 0", 61.04, None, None)]}) == 61.0
    assert rc.cpu_temp({"k10temp": [Temp("", 55.5, None, None)]}) == 55.5            # unlabeled k10temp is Tctl
    assert rc.cpu_temp({"k10temp": [Temp("Tdie", 40, None, None), Temp("Tctl", 50, None, None)]}) == 50
    assert rc.cpu_temp({"k10temp": [Temp("Tctl", 255, None, None)]}) is None          # a broken sensor
    assert rc.cpu_temp({"acpitz": [Temp("", 30, None, None)]}) is None and rc.cpu_temp({}) is None


# ---- GPUs ----

class FakeNV:
    NVML_ERROR_NOT_SUPPORTED, NVML_ERROR_NO_PERMISSION, NVML_ERROR_NOT_FOUND = 3, 4, 6
    NVML_ERROR_LIBRARY_NOT_FOUND, NVML_ERROR_DRIVER_NOT_LOADED = 12, 9

    class NVMLError(Exception):
        def __init__(self, value):
            self.value = value

    P = namedtuple("P", "pid usedGpuMemory")
    S = namedtuple("S", "pid timeStamp smUtil memUtil")

    def __init__(self, compute, graphics):
        self.compute, self.graphics = compute, graphics

    def nvmlDeviceGetCount(self):
        return len(self.compute)

    def nvmlDeviceGetHandleByIndex(self, i):
        return i

    def nvmlDeviceGetComputeRunningProcesses(self, h):
        return self.compute[h]

    def nvmlDeviceGetGraphicsRunningProcesses(self, h):
        return self.graphics[h]

    def nvmlDeviceGetProcessUtilization(self, h, since):
        return [self.S(100, 2, 80, 30)] if h == 0 else []


def test_a_process_on_two_gpus_is_one_row_per_gpu_with_that_gpus_memory():
    P = FakeNV.P
    g = rc.GPUs.__new__(rc.GPUs)
    g.nv, g.open, g.lock = FakeNV([[P(100, 3 << 30), P(200, 1 << 30)], [P(100, 5 << 30)]], [[P(200, 2 << 30)], []]), True, threading.RLock()
    rows = g.processes(time.time(), 2, {})
    got = {(r["gpu"], r["pid"]): (r["type"], r["gpu_mem"], r["gpu_util"]) for r in rows}
    assert got == {(0, 100): ("C", 3 << 30, 80.0), (0, 200): ("C+G", 2 << 30, None), (1, 100): ("C", 5 << 30, None)}
    assert len(rows) == 3        # a process in both lists of one GPU is one row (the larger memory, never the sum)


def test_gpu_processes_need_nvml():
    g = rc.GPUs.__new__(rc.GPUs)
    g.nv, g.open, g.lock = None, False, threading.RLock()
    with pytest.raises(RuntimeError):
        g.processes(time.time(), 2, {})


def test_no_pynvml_and_no_nvidia_driver_is_a_machine_without_gpus(monkeypatch):
    import builtins
    real = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", lambda n, *a, **k: (_ for _ in ()).throw(ImportError(n)) if n == "pynvml" else real(n, *a, **k))
    monkeypatch.setattr(rc.os.path, "isdir", lambda p: False if p == "/proc/driver/nvidia/gpus" else os.path.isdir(p))
    assert rc.GPUs().read() == []
    monkeypatch.setattr(rc.os.path, "isdir", lambda p: True if p == "/proc/driver/nvidia/gpus" else os.path.isdir(p))
    assert rc.GPUs().read() is None                          # GPUs there but unreadable: null, never "no GPU"


# ---- rates and records ----

def raw(ts, boot="b1", disk=(0, 0, 0), net=(0, 0), cpu=(100.0, 50.0)):
    return {"ts": ts, "boot": boot, "disk": {"sda1": list(disk)}, "net": {"eth0": list(net)}, "cpu": list(cpu),
            "threads": {"0": list(cpu)}}


G = {"mounts": [{"mount": "/", "dev": "sda1", "fstype": "ext4", "ro": False}], "space": {"/": (10, 4, 6)}, "gpus": [],
     "mem": {"total": 8, "used": 2, "avail": 6}, "swap": {"total": 0, "used": 0, "areas": []}, "load": [1.0, 1.0, 1.0],
     "uptime": 123.456, "cpu_temp": 40.0}


def test_rates_from_two_samples_of_the_same_boot():
    c = rc.current(raw(110, disk=(10_000, 20_000, 5_000), net=(1000, 2000), cpu=(110.0, 52.5)), raw(100), G, 5, 60)
    d = c["disks"][0]
    assert (d["read_Bps"], d["write_Bps"], d["busy_pct"], d["size"]) == (1000.0, 2000.0, 50.0, 10)
    assert c["net"] == [{"iface": "eth0", "rx_Bps": 100.0, "tx_Bps": 200.0}]
    assert c["cpu"]["pct"] == 75.0 and c["cpu"]["threads_pct"] == {"0": 75.0}


@pytest.mark.parametrize("old", [raw(100, boot="b0"), raw(40), raw(108), {}, raw(100, boot=None)])
def test_no_rate_across_a_reboot_or_a_gap(old):
    c = rc.current(raw(110, disk=(10, 10, 10), net=(10, 10), cpu=(110.0, 52.0)), old, G, 5, 60)
    assert c["cpu"]["pct"] is None and c["disks"][0]["read_Bps"] is None and c["net"][0]["rx_Bps"] is None
    assert c["disks"][0]["used"] == 4                          # gauges are still there


def test_a_counter_that_went_down_or_is_missing_gives_null():
    assert rc.rate([5, None], [10, 1], 0, 10) is None and rc.rate([5, None], [1, 1], 1, 10) is None
    assert rc.busy_pct([10, 5], [20, 1]) is None and rc.busy_pct("x", [1, 1]) is None


def test_live_json_keeps_an_hour_and_the_counters():
    prev = {}
    for i in range(rc.HOUR + 5):
        prev = rc.full_record(prev, 1000 + 10 * i, raw(1000 + 10 * i, cpu=(100.0 + 10 * i, 50.0 + 5 * i)), G)
    h = prev["hist"]
    assert len(h["t"]) == rc.HOUR and h["t"][-1] == 1000 + 10 * (rc.HOUR + 4)
    assert all(len(v) == rc.HOUR for v in (h["cpu"], h["mem"], h["cpu_temp"], h["cpu_threads"]["0"], h["disk"]["/"]["r"]))
    assert h["cpu"][-1] == 50.0 and prev["raw"]["ts"] == 1000 + 10 * (rc.HOUR + 4) and prev["uptime_s"] == 123
    assert "gpu" in h and h["gpu"] == {}                       # no GPU: no GPU series


def test_now_record_shape():
    rec = rc.now_record(raw(110.1234), raw(100), G, 2, {"ok": True})
    assert rec["kind"] == "now" and rec["ts"] == 110.123 and rec["uptime_s"] == 123.46 and rec["raw"] == {"boot": "b1"}
    assert rec["interval_s"] == 2 and rec["processes"] == {"ok": True} and "hist" not in rec


def test_interval_file(tmp_path):
    f = tmp_path / "interval"
    for text, want in (("2", 2), ("0", 1), ("600", 60), ("2.6", 3), ("nan", 10), ("x", 10)):
        f.write_text(text)
        assert rc.read_interval(str(f)) == want
    f.write_text("2")
    old = time.time() - rc.INTERVAL_STALE - 5
    os.utime(f, (old, old))
    assert rc.read_interval(str(f)) == 10 and rc.read_interval(str(tmp_path / "none")) == 10


def test_fit_keeps_the_processes_under_the_limit():
    out = {"cpu": [{"cmd": "x" * 500, "redacted": False} for _ in range(400)], "gpu": [], "cmd_max": 512}
    rc.fit(out)
    assert len(json.dumps(out, separators=(",", ":"))) <= rc.PROCS_MAX_BYTES and out["cmd_max"] in (128, 0)


# ---- on this machine ----

def test_a_real_process_read():
    p = rc.Processes(rc.GPUs.__new__(rc.GPUs))
    first = p.read(8 << 30, [])
    assert first["ok"] and first["sort"] == "cpu_time" and first["gpu"] == [] and first["total"] > 0
    second = p.read(8 << 30, [])
    assert second["sort"] == "cpu_pct" and 0 < second["shown"] <= rc.PROC_TOP
    assert all(set(r) >= {"pid", "user", "name", "cmd", "redacted", "cpu_pct", "rss", "mem_pct"} for r in second["cpu"])


def test_one_tick_writes_both_files(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "OUT", str(tmp_path / "live.json"))
    monkeypatch.setattr(rc, "NOW_OUT", str(tmp_path / "live-now.json"))
    monkeypatch.setattr(rc, "INTERVAL_FILE", str(tmp_path / "none"))
    loop = rc.Loop()
    assert loop.tick(time.time(), force=True) == (True, True)
    full, now = json.loads((tmp_path / "live.json").read_text()), json.loads((tmp_path / "live-now.json").read_text())
    assert full["schema"] == 1 and len(full["hist"]["t"]) == 1 and full["raw"]["boot"]
    assert now["kind"] == "now" and now["processes"]["ok"] and now["mem"]["total"] > 0 and now["disks"]
    assert oct((tmp_path / "live.json").stat().st_mode & 0o777) == "0o600"
