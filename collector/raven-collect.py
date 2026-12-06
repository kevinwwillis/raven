#!/usr/bin/env python3
"""Raven's collector: reads this machine now and writes the two files the pusher sends to the hub.

- live-now.json, at the interval the page sets (1-60 s; the pusher writes it to the interval file): the values now, with
  rates since the previous write, and the running processes (the busiest PROC_TOP by CPU and every GPU process).
- live.json, on every 10 s boundary of the wall clock: the values now and the last hour at 10 s (`hist`), plus the kernel
  counters its rates come from (`raw`), so a restarted collector keeps its history and rates.

Built on psutil and NVIDIA's NVML bindings (pynvml, from the nvidia-ml-py package); the rest is the standard library.
Linux only. Runs as one long-running systemd service (raven-collect.service). Read-only toward the system: the only
files it writes are those two.

Rules that hold throughout:
- A reading that failed is null, never zero; a rate is null when the previous counters are missing, from another boot, or
  too old.
- A disk whose space cannot be read within SPACE_TIMEOUT (a hung network mount) shows null space and never holds up the
  sample; it is read again once the stuck read returns.
- A command line (and the process's folder) that matches raven.toml's [privacy] redact, or a process inside a container
  named in [privacy] containers, is sent as the program's name only, with "redacted": true.
- A process on several GPUs gets one row per GPU, each with that GPU's memory; nothing adds the rows up.

    raven-collect.py           run the loop (systemd)
    raven-collect.py --once    write both files once and exit (a check after install)
"""
import json
import math
import os
import pwd
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import ravenconf  # noqa: E402  (beside this file, or one folder up: the install folder or the repo root)

import psutil  # noqa: E402  (apt python3-psutil, or pip psutil)

SCHEMA = 1
OUT = os.environ.get("RAVEN_LIVE", "/var/lib/raven/live.json")
NOW_OUT = os.environ.get("RAVEN_LIVE_NOW", os.path.join(os.path.dirname(OUT), "live-now.json"))
INTERVAL_FILE = os.environ.get("RAVEN_INTERVAL_FILE", "/run/machine-monitor/interval")   # written by the pusher
PROC = os.environ.get("RAVEN_PROC", "/proc")   # tests point this at a fake
HOUR = 360            # 10 s samples kept in live.json
FULL_STEP = 10        # seconds between live.json writes, on the wall clock's 10 s boundaries
FULL_LATE = 5         # live.json is written only this close after a boundary, so its points stay on the boundaries
MAX_GAP = 60          # seconds; older counters give no rate in live.json
NOW_MIN_DT = 0.5      # seconds; counters closer together than this give no rate
DEFAULT_INTERVAL, MIN_INTERVAL, MAX_INTERVAL = 10, 1, 60
INTERVAL_STALE = 180  # seconds; an interval file not refreshed for longer is ignored (the pusher stopped)
SPACE_TIMEOUT = 1.0   # seconds for all disks' space together
SKIP_FS = {"tmpfs", "squashfs", "overlay", "devtmpfs"}
SKIP_IF = ("lo", "veth", "docker", "br-", "virbr")
# CPU package temperature, in order of preference: (sensor name, label). Intel: coretemp "Package id 0"; AMD: k10temp Tctl, then Tdie.
CPU_TEMP_SOURCES = (("coretemp", "Package id 0"), ("k10temp", "Tctl"), ("k10temp", "Tdie"))
TEMP_MIN, TEMP_MAX = 0.0, 150.0   # a reading outside (0, 150] degrees C is a broken sensor
PROC_TOP = 100
CMD_MAX = 512                     # characters of a command line sent
PROCS_MAX_BYTES = 160 * 1024      # the processes field stays under this (the hub takes a now file of at most 256 KB)
NVML_RETRY_S = 60

CONFIG = ravenconf.load(caller=__file__)
PRIVATE = ravenconf.redactor(CONFIG)
PRIVATE_CONTAINERS = tuple(CONFIG["privacy"].get("containers", ()))


def log(msg: str) -> None:
    print(f"raven-collect: {msg}", file=sys.stderr, flush=True)


def read(name: str) -> str:
    with open(os.path.join(PROC, name), encoding="utf-8", errors="replace") as fh:
        return fh.read()


def safe(fn, *a):
    try:
        return fn(*a)
    except (OSError, ValueError, IndexError, KeyError, AttributeError, psutil.Error):
        return None


def unescape(s: str) -> str:
    """/proc/mounts and /proc/swaps write space, tab, newline and backslash as octal escapes (\\040 ...)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def finite(v, digits=2):
    try:
        v = round(float(v), digits)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# ---- counters (rates come from two of these) ----

def boot_id() -> str | None:
    try:
        return read("sys/kernel/random/boot_id").strip()
    except OSError:
        return None


def _pair(t) -> list:
    """[total, idle + iowait] in seconds from psutil's cpu_times. guest and guest_nice are already counted in user and nice."""
    total = sum(getattr(t, f, 0.0) for f in ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"))
    return [round(total, 2), round(t.idle + getattr(t, "iowait", 0.0), 2)]


def threadtimes() -> dict:
    """{"N": [total, idle]} per logical CPU, keyed by its cpuN number in /proc/stat (an offline CPU has no line, so the others
    keep their numbers; psutil's per-CPU list is by position). In seconds, as psutil reports them."""
    tick = os.sysconf("SC_CLK_TCK")
    out = {}
    for line in read("stat").splitlines()[1:]:
        name, *rest = line.split()
        if not name.startswith("cpu") or not name[3:].isdigit():
            continue
        try:
            f = [int(x) / tick for x in rest]
        except ValueError:
            continue
        if len(f) >= 4:
            out[name[3:]] = [round(sum(f[:8]), 2), round(f[3] + (f[4] if len(f) > 4 else 0), 2)]
    return out


def diskstats() -> dict:
    """Device -> [bytes read, bytes written, ms busy]."""
    out = {}
    for name, c in (psutil.disk_io_counters(perdisk=True, nowrap=True) or {}).items():
        if not name.startswith(("loop", "ram", "zram")):
            out[name] = [c.read_bytes, c.write_bytes, getattr(c, "busy_time", None)]
    return out


def netdev() -> dict:
    return {k: [c.bytes_recv, c.bytes_sent] for k, c in (psutil.net_io_counters(pernic=True, nowrap=True) or {}).items()
            if not k.startswith(SKIP_IF)}


def read_counters(now: float) -> dict:
    return {"ts": now, "boot": boot_id(), "disk": safe(diskstats), "net": safe(netdev), "cpu": safe(lambda: _pair(psutil.cpu_times())),
            "threads": safe(threadtimes)}


# ---- gauges ----

def mounts() -> list:
    """Every mounted block-device filesystem once: mount point, device, filesystem type, read-only. Reads init's mount table
    (/proc/1/mounts), not this process's: the service's sandbox shows every mount read-only and adds its own."""
    try:
        table = read("1/mounts")
    except OSError:
        table = read("mounts")
    seen, out = set(), []
    for line in table.splitlines():
        dev, mnt, fs, opts = (line.split() + ["", "", "", ""])[:4]
        if not dev.startswith("/dev/") or fs in SKIP_FS or mnt in seen:
            continue
        seen.add(mnt)
        dev, mnt = unescape(dev), unescape(mnt)
        name = os.path.basename(os.path.realpath(dev)) if os.path.exists(dev) else os.path.basename(dev)
        out.append({"mount": mnt, "dev": name, "fstype": fs, "ro": opts.split(",")[0] == "ro"})
    return out


class Space:
    """Each mount's (size, used, available) in bytes, read on threads so a hung mount never holds up a sample: all reads
    together get SPACE_TIMEOUT; one not back by then is null, and that mount is not read again until its stuck read returns
    (so a hung mount holds at most one thread)."""

    def __init__(self, timeout: float = SPACE_TIMEOUT, statvfs=os.statvfs):
        self.timeout, self.statvfs = timeout, statvfs
        self.stuck = {}            # mount -> the thread still inside statvfs

    def read(self, mount_list: list) -> dict:
        res, threads = {}, []
        for m in mount_list:
            mnt = m["mount"]
            t = self.stuck.get(mnt)
            if t is not None:
                if t.is_alive():
                    continue
                del self.stuck[mnt]

            def one(mnt=mnt):
                try:
                    st = self.statvfs(mnt)
                    res[mnt] = (st.f_blocks * st.f_frsize, (st.f_blocks - st.f_bfree) * st.f_frsize, st.f_bavail * st.f_frsize)
                except OSError:
                    res[mnt] = (None, None, None)
            t = threading.Thread(target=one, name="space", daemon=True)
            t.start()
            threads.append((mnt, t))
        end = time.monotonic() + self.timeout
        for mnt, t in threads:
            t.join(max(0.0, end - time.monotonic()))
            if t.is_alive():
                self.stuck[mnt] = t
        return {m["mount"]: res.get(m["mount"], (None, None, None)) for m in mount_list}


def swaps() -> list:
    """Each swap area: name, kind (zram, file or partition), size and used in bytes (/proc/swaps)."""
    out = []
    for line in read("swaps").splitlines()[1:]:
        f = line.split()
        if len(f) >= 4:
            name = unescape(f[0])
            out.append({"name": name, "kind": "zram" if os.path.basename(name).startswith("zram") else f[1],
                        "size": int(f[2]) * 1024, "used": int(f[3]) * 1024})
    return out


def memory() -> tuple:
    vm = safe(psutil.virtual_memory)
    mem = None if vm is None else {"total": vm.total, "used": vm.total - vm.available, "avail": vm.available}
    sw = safe(psutil.swap_memory)
    swap = {"total": None if sw is None else sw.total, "used": None if sw is None else sw.used, "areas": safe(swaps)}
    return mem, swap


def plausible_temp(v):
    return v if v is not None and TEMP_MIN < v <= TEMP_MAX else None


def cpu_temp(sensors=None):
    """The CPU package temperature in degrees C, or None (no known sensor, or an implausible value). A k10temp sensor without
    labels (older AMD CPUs) reports Tctl unlabeled."""
    sensors = psutil.sensors_temperatures() if sensors is None else sensors
    found = {}
    for name, entries in (sensors or {}).items():
        for e in entries:
            label = e.label or ("Tctl" if name == "k10temp" else "")
            found.setdefault((name, label), finite(e.current, 1))
    for src in CPU_TEMP_SOURCES:
        if src in found:
            return plausible_temp(found[src])
    return None


def uptime() -> float:
    """Seconds since boot, from the boot clock (never steps back when the wall clock is set)."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class GPUs:
    """The NVIDIA GPUs through NVML, with the session kept open between reads (a read then costs well under a millisecond).
    read(): [] on a machine without NVIDIA GPUs, None when the read failed (tried again after NVML_RETRY_S)."""

    def __init__(self):
        self.nv, self.open, self.retry, self.absent = None, False, 0.0, False
        self.lock = threading.RLock()     # the tick and the process worker both use the one NVML session
        try:
            import pynvml
            self.nv = pynvml
        except ImportError:
            if os.path.isdir("/proc/driver/nvidia/gpus"):
                log("NVIDIA GPUs present but pynvml is missing (apt python3-pynvml, or pip nvidia-ml-py); GPUs are not read")
            else:
                self.absent = True

    def ensure(self) -> bool:
        nv = self.nv
        if nv is None or self.absent or time.monotonic() < self.retry:
            return False
        if not self.open:
            try:
                nv.nvmlInit()
            except nv.NVMLError as e:
                none = {getattr(nv, "NVML_ERROR_LIBRARY_NOT_FOUND", 12), getattr(nv, "NVML_ERROR_DRIVER_NOT_LOADED", 9)}
                if getattr(e, "value", None) in none and not os.path.isdir("/proc/driver/nvidia/gpus"):
                    self.absent = True          # no NVIDIA driver and no GPU: a machine without GPUs
                else:
                    self.failed(e)
                return False
            self.open = True
        return True

    def failed(self, e) -> None:
        if self.open:
            try:
                self.nv.nvmlShutdown()
            except Exception:   # noqa: BLE001 - the next read opens it again
                pass
        self.open, self.retry = False, time.monotonic() + NVML_RETRY_S
        log(f"NVML read failed ({type(e).__name__}: {e}); tried again in {NVML_RETRY_S} s")

    def field(self, fn, *a, scale=1.0):
        nv = self.nv
        try:
            v = fn(*a)
        except nv.NVMLError as e:
            if getattr(e, "value", None) in (nv.NVML_ERROR_NOT_SUPPORTED, nv.NVML_ERROR_NO_PERMISSION):
                return None
            raise
        return finite(float(v) / scale)

    def read(self):
        """The tick waits at most 2 s for the process worker's NVML query; past that this tick's GPUs are null."""
        if not self.lock.acquire(timeout=2.0):
            return None
        try:
            return self._read()
        finally:
            self.lock.release()

    def _read(self):
        if self.absent:
            return []
        if not self.ensure():
            return None
        nv = self.nv
        try:
            res = []
            for i in range(nv.nvmlDeviceGetCount()):
                h = nv.nvmlDeviceGetHandleByIndex(i)
                try:     # memory version 2 (reserved memory not counted as used), as nvidia-smi reports it
                    m = nv.nvmlDeviceGetMemoryInfo(h, version=nv.nvmlMemory_v2)
                except (AttributeError, TypeError):
                    m = nv.nvmlDeviceGetMemoryInfo(h)
                name = nv.nvmlDeviceGetName(h)
                name = name.decode(errors="replace") if isinstance(name, bytes) else str(name)
                res.append({"index": i, "name": name, "util": self.field(lambda: nv.nvmlDeviceGetUtilizationRates(h).gpu),
                            "mem_used_mib": float(math.ceil(m.used / 1048576)), "mem_total_mib": float(math.ceil(m.total / 1048576)),
                            "temp_c": plausible_temp(self.field(nv.nvmlDeviceGetTemperature, h, nv.NVML_TEMPERATURE_GPU)),
                            "power_w": self.field(nv.nvmlDeviceGetPowerUsage, h, scale=1000.0),
                            "power_limit_w": self.field(nv.nvmlDeviceGetPowerManagementLimit, h, scale=1000.0)})
            return res
        except Exception as e:   # noqa: BLE001 - NVMLError: GPU lost, driver reloaded
            self.failed(e)
            return None

    def processes(self, wall: float, interval: int, seen: dict) -> list:
        """(gpu index, pid, type, memory in bytes, sm %, memory-bandwidth %) for every process on every GPU. One row per
        (GPU, process): a process on two GPUs is two rows, each with that GPU's memory. Raises when NVML is not open."""
        with self.lock:
            return self._processes(wall, interval, seen)

    def _processes(self, wall, interval, seen):
        if not self.open:
            raise RuntimeError("GPUs not read through NVML")
        nv = self.nv
        absent = {nv.NVML_ERROR_NOT_SUPPORTED, nv.NVML_ERROR_NO_PERMISSION}
        not_found = getattr(nv, "NVML_ERROR_NOT_FOUND", 6)
        out = []
        for i in range(nv.nvmlDeviceGetCount()):
            h = nv.nvmlDeviceGetHandleByIndex(i)
            procs = {}
            for kind, fn in (("C", nv.nvmlDeviceGetComputeRunningProcesses), ("G", nv.nvmlDeviceGetGraphicsRunningProcesses)):
                try:
                    lst = fn(h)
                except nv.NVMLError as e:
                    if getattr(e, "value", None) in absent:
                        continue
                    raise
                for x in lst:     # a process in both lists is one row; its memory is the larger figure, never the sum
                    d = procs.setdefault(x.pid, {"type": "", "gpu_mem": None})
                    d["type"] = d["type"] + "+" + kind if d["type"] else kind
                    m = getattr(x, "usedGpuMemory", None)
                    if isinstance(m, int) and (d["gpu_mem"] is None or m > d["gpu_mem"]):
                        d["gpu_mem"] = m
            since = seen.get(i) or int((wall - interval) * 1e6)
            seen[i] = int(wall * 1e6)
            util = {}
            try:
                samples = nv.nvmlDeviceGetProcessUtilization(h, since)
            except nv.NVMLError as e:
                if getattr(e, "value", None) not in absent | {not_found}:
                    raise
                samples = []
            for s in samples or []:
                if s.pid not in util or s.timeStamp > util[s.pid].timeStamp:
                    util[s.pid] = s
            for pid in sorted(procs):
                s = util.get(pid)
                out.append({"gpu": i, "pid": pid, **procs[pid], "gpu_util": None if s is None else float(s.smUtil),
                            "gpu_mem_util": None if s is None else float(s.memUtil)})
        return out


SPACE = Space()


def read_gauges(gpus: "GPUs") -> dict:
    mount_list = safe(mounts)
    mem, swap = memory()
    return {"mounts": mount_list, "space": SPACE.read(mount_list or []), "gpus": gpus.read(), "mem": mem, "swap": swap,
            "load": safe(lambda: [round(x, 2) for x in os.getloadavg()]), "uptime": safe(uptime), "cpu_temp": safe(cpu_temp)}


# ---- processes ----

def tasks_now() -> tuple:
    """(runnable, total) threads from /proc/loadavg's fourth field, as top's thread count: "3/2345" gives (3, 2345)."""
    run, total = read("loadavg").split()[3].split("/")
    return int(run), int(total)


class Containers:
    """Ids of running containers whose names hold a [privacy] containers word, from `docker ps` every 5 minutes; empty when
    none are configured or docker is missing."""

    REFRESH, RETRY, NEW_ID_GAP = 300, 30, 10   # seconds

    def __init__(self, words=PRIVATE_CONTAINERS, run=subprocess.run):
        self.words, self.run = tuple(words), run
        self.ids, self.seen, self.at, self.ok = frozenset(), frozenset(), None, False

    def current(self, force: bool = False) -> frozenset:
        """A failed `docker ps` keeps the ids it had and is tried again after RETRY s, so a daemon restart never uncovers a
        private container."""
        if not self.words:
            return frozenset()
        t = time.monotonic()
        if not force and self.at is not None and t - self.at < (self.REFRESH if self.ok else self.RETRY):
            return self.ids
        self.at = t
        try:
            r = self.run(["docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"], capture_output=True, text=True, timeout=5)
            if getattr(r, "returncode", 0) != 0:
                raise subprocess.SubprocessError("docker ps failed")
            ids, seen = set(), set()
            for line in r.stdout.splitlines():
                cid, _, names = line.partition(" ")
                if re.fullmatch(r"[0-9a-f]{12,64}", cid):
                    seen.add(cid)
                    if any(w in names.lower() for w in self.words):
                        ids.add(cid)
            self.ids, self.seen, self.ok = frozenset(ids), frozenset(seen), True
        except (OSError, subprocess.SubprocessError):
            self.ok = False
        return self.ids

    def holds(self, pid) -> bool:
        """True when the process runs in a private container. A process in a Docker container that `docker ps` has not
        listed yet (started since the last list) is treated as private until a new list says otherwise; it makes the list
        be read again, at most every NEW_ID_GAP s. Ids of other runtimes (podman, containerd) are not looked up."""
        if not self.words or not isinstance(pid, int):
            return False
        try:
            with open(os.path.join(PROC, str(pid), "cgroup"), encoding="utf-8", errors="replace") as fh:
                cg = fh.read(4096)
        except OSError:
            return False
        ids = self.current()
        if any(i in cg for i in ids):
            return True
        found = set(re.findall(r"docker[-/]([0-9a-f]{64})", cg))
        if not found or found & self.seen:
            return False
        if self.at is None or time.monotonic() - self.at >= self.NEW_ID_GAP:
            self.current(force=True)
            if self.ok and found & self.seen:
                return any(i in cg for i in self.ids)
        return True                     # not listed yet: hidden until docker confirms which container it is


def command(argv, name, cwd=None, hide=False) -> tuple:
    """(command line to send, redacted). The whole command line, the folder and the name are checked before the line is cut
    to CMD_MAX; a match (or hide) sends the program's base name only. No command line (a kernel thread, a zombie): [name]."""
    argv = [a for a in (argv or []) if isinstance(a, str)]
    name = name if isinstance(name, str) else None
    full = " ".join(argv).strip()
    if not full:
        return (f"[{name}]" if name else None), False
    if hide or PRIVATE(full, cwd, name):
        # the kernel's name for the program, as the hub uses, else argv[0]'s last part; never a part of a matched path.
        # A program's (a service's) name stays visible on purpose; its arguments, which can hold paths, do not.
        return (name or os.path.basename(argv[0].replace("\\", "/")) or "?")[:CMD_MAX], True
    return full[:CMD_MAX], False


def _get(fn):
    try:
        return fn()
    except Exception:   # noqa: BLE001 - AccessDenied, NoSuchProcess, ZombieProcess
        return None


_users = {}


def user_of(p):
    """The user name of a process's real uid, looked up once per uid (an unknown one is tried again after 5 minutes)."""
    uid = _get(lambda: p.uids().real)
    if uid is None:
        return _get(p.username)
    hit = _users.get(uid)
    if hit is None or (hit[1] is not None and time.monotonic() > hit[1]):
        if len(_users) > 4096:
            _users.clear()
        try:
            hit = (pwd.getpwuid(uid).pw_name, None)
        except (KeyError, OSError):
            hit = (str(uid), time.monotonic() + 300)
        _users[uid] = hit
    return hit[0]


def fit(out: dict) -> None:
    """Keep the processes field under PROCS_MAX_BYTES of JSON: cut command lines to 128 characters, then drop them, then drop
    GPU rows; `cmd_max` says how long a command line may be (0: none sent)."""
    size = lambda: len(json.dumps(out, separators=(",", ":")))
    for cap in (128, 0):
        if size() <= PROCS_MAX_BYTES:
            return
        out["cmd_max"] = cap
        for r in (out.get("cpu") or []) + (out.get("gpu") or []):
            if r.get("cmd") is not None and not r.get("redacted"):
                r["cmd"] = r["cmd"][:cap] or None
    while out.get("gpu") and size() > PROCS_MAX_BYTES:
        out["gpu"].pop()
        out["gpu_cut"] = out.get("gpu_cut", 0) + 1


class Processes:
    """The busiest PROC_TOP processes by CPU since the previous read, and every GPU process. CPU % is per core, as in top
    (100 = one full core). The first read has no earlier CPU times: cpu_pct is null and the list is ranked by CPU time since
    each process started ("sort": "cpu_time"). A process that started since the previous read is charged all its CPU time."""

    def __init__(self, gpus: "GPUs", containers: "Containers | None" = None):
        self.gpus, self.containers = gpus, containers or Containers()
        self.prev, self.prev_t, self.gpu_seen = None, None, {}

    def read(self, mem_total=None, gpu_list=None, interval=DEFAULT_INTERVAL) -> dict:
        t0 = time.perf_counter()
        t, wall = time.monotonic(), time.time()
        dt = t - self.prev_t if self.prev is not None and t > self.prev_t else None
        seen, rows, total, by_pid = {}, [], 0, {}
        for p in psutil.process_iter():
            try:
                ct, start = p.cpu_times(), p.create_time()
            except Exception:   # noqa: BLE001 - exited between the listing and the read
                continue
            total += 1
            by_pid[p.pid] = p
            used = ct.user + ct.system
            seen[(p.pid, start)] = used
            pct = None
            if dt is not None:
                before = self.prev.get((p.pid, start))
                pct = round(100 * (max(0.0, used - before) / dt if before is not None else used / max(dt, wall - start)), 1)
            rows.append((-1.0 if pct is None else pct, used, p, pct, start))
        self.prev, self.prev_t = seen, t
        rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
        cpu = []
        for _, _, p, pct, start in rows:
            if len(cpu) >= PROC_TOP:
                break
            row = self.detail(p, mem_total)
            if row is not None:
                cpu.append({"pid": p.pid, **row, "cpu_pct": pct, "start": round(start, 2)})
        gpu, gerr = None, None
        if gpu_list == []:
            gpu = []
        elif gpu_list is not None:
            try:
                gpu = [self.gpu_row(r, by_pid) for r in self.gpus.processes(wall, interval, self.gpu_seen)]
            except Exception as e:   # noqa: BLE001 - the GPU list is null, the rest is kept
                gerr = f"{type(e).__name__}: {e}"[:200]
        tasks = safe(tasks_now) or (None, None)
        out = {"ok": True, "error": None, "sort": "cpu_time" if dt is None else "cpu_pct", "window_s": None if dt is None else round(dt, 3),
               "total": total, "running": tasks[0], "tasks": tasks[1], "shown": len(cpu), "cpu": cpu, "gpu": gpu, "gpu_error": gerr,
               "cmd_max": CMD_MAX}
        fit(out)
        out["read_ms"] = round(1000 * (time.perf_counter() - t0), 1)
        return out

    def detail(self, p, mem_total):
        try:
            with p.oneshot():
                name = p.name()
                mi = _get(p.memory_info)
                row = {"ppid": _get(p.ppid), "user": user_of(p), "name": name, "state": _get(p.status), "nice": _get(p.nice),
                       "threads": _get(p.num_threads), "rss": None if mi is None else mi.rss}
                argv, cwd = _get(p.cmdline), _get(p.cwd)
        except Exception:   # noqa: BLE001 - it is gone
            return None
        row["mem_pct"] = round(100 * row["rss"] / mem_total, 2) if row["rss"] is not None and mem_total else None
        row["cmd"], row["redacted"] = command(argv, name, cwd, self.containers.holds(p.pid))
        return row

    def gpu_row(self, r: dict, by_pid: dict) -> dict:
        row = {**r, "user": None, "name": None, "cmd": None, "redacted": False}
        try:
            p = by_pid.get(r["pid"]) or psutil.Process(r["pid"])
            with p.oneshot():
                row["name"] = p.name()
                row["user"] = user_of(p)
                row["cmd"], row["redacted"] = command(_get(p.cmdline), row["name"], _get(p.cwd), self.containers.holds(r["pid"]))
        except Exception:   # noqa: BLE001 - another PID namespace, or gone
            pass
        return row


class ProcWorker:
    """Reads the process list on its own thread, so a read that blocks (a process stuck in uninterruptible sleep holds its
    /proc/<pid>/cmdline) never holds up the files or the watchdog. A tick waits for a read at most half the interval (2 s at
    most); a late read is sent at the next tick if it is not older than two intervals."""
    WAIT_FRAC, WAIT_MAX = 0.5, 2.0

    def __init__(self, reader: "Processes"):
        self.reader, self.lock = reader, threading.Lock()
        self.ready, self.wake = threading.Event(), threading.Event()
        self.args, self.busy_since, self.result, self.result_t = None, None, None, None
        threading.Thread(target=self._run, name="processes", daemon=True).start()

    def _run(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            with self.lock:
                g, interval = self.args
            try:
                out = self.reader.read((g.get("mem") or {}).get("total"), g.get("gpus"), interval)
            except Exception as e:   # noqa: BLE001 - live-now.json is still written
                out = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}
            with self.lock:
                self.result, self.result_t, self.busy_since = out, time.monotonic(), None
            self.ready.set()

    def get(self, gauges: dict, interval: int) -> dict:
        t = time.monotonic()
        with self.lock:
            busy = self.busy_since is not None
            if not busy:
                self.args, self.busy_since = (gauges, interval), t
                self.ready.clear()
                self.wake.set()
        if not busy:
            self.ready.wait(min(self.WAIT_MAX, self.WAIT_FRAC * interval))
        with self.lock:
            out, at, since = self.result, self.result_t, self.busy_since
        if out is not None and at is not None and t - at <= 2 * interval + 1:
            return out
        if since is not None:
            return {"ok": False, "error": f"the process list is still being read (for {t - since:.0f} s)"}
        return {"ok": False, "error": "no process list yet"}


# ---- records ----

def rate(new, old, i, dt, scale=1.0):
    if new is None or old is None or i >= len(new) or i >= len(old) or new[i] is None or old[i] is None or new[i] < old[i]:
        return None
    return round((new[i] - old[i]) * scale / dt, 1)


def busy_pct(new, old):
    ok = lambda v: isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)
    if not ok(new) or not ok(old) or new[0] <= old[0] or new[1] < old[1]:
        return None
    return round(max(0.0, min(100.0, 100 * (1 - (new[1] - old[1]) / (new[0] - old[0])))), 1)


def current(raw: dict, old: dict, g: dict, min_dt: float, max_dt: float) -> dict:
    """The values now: gauges as read, rates from these counters and `old` when both are from the same boot and min_dt..max_dt
    seconds apart; otherwise every rate is null."""
    old = old if isinstance(old, dict) else {}
    ots = old.get("ts")
    dt = raw["ts"] - (ots if isinstance(ots, (int, float)) and not isinstance(ots, bool) else 0)
    fresh = old.get("boot") is not None and old.get("boot") == raw["boot"] and min_dt <= dt <= max_dt
    od = (old.get("disk") or {}) if fresh else {}
    on = (old.get("net") or {}) if fresh else {}
    ot = (old.get("threads") or {}) if fresh else {}
    ot = ot if isinstance(ot, dict) else {}
    cpu = busy_pct(raw["cpu"], old.get("cpu")) if fresh else None
    threads = None if raw["threads"] is None else {k: busy_pct(v, ot.get(k)) for k, v in raw["threads"].items()}
    disks = []
    for m in g["mounts"] or []:
        size, used, avail = g["space"].get(m["mount"], (None, None, None))
        d, o = (raw["disk"] or {}).get(m["dev"]), od.get(m["dev"])
        busy = rate(d, o, 2, dt, 0.1)   # ms busy per second / 10 = percent
        disks.append({**m, "size": size, "used": used, "avail": avail, "read_Bps": rate(d, o, 0, dt), "write_Bps": rate(d, o, 1, dt),
                      "busy_pct": None if busy is None else min(100.0, busy)})
    net = [{"iface": k, "rx_Bps": rate(v, on.get(k), 0, dt), "tx_Bps": rate(v, on.get(k), 1, dt)} for k, v in sorted((raw["net"] or {}).items())]
    return {"cpu": {"pct": cpu, "cores": os.cpu_count(), "temp_c": g["cpu_temp"], "threads_pct": threads}, "mem": g["mem"],
            "swap": g["swap"], "load": g["load"], "gpus": g["gpus"], "disks": disks, "net": net}


def push(arr, v, n: int) -> list:
    return ((arr if isinstance(arr, list) else []) + [v])[-n:]


def carry(old, new: dict, length: int, n: int) -> dict:
    """Series by key, each as long as the clock: this run's value appended (None for a key missing this run), a new key padded
    at the front, and a key whose whole window is None dropped."""
    old = old if isinstance(old, dict) else {}
    out = {}
    for k in list(old) + [k for k in new if k not in old]:
        arr = ([None] * length + push(old.get(k), new.get(k), n))[-length:]
        if any(v is not None for v in arr):
            out[k] = arr
    return out


def carry2(old, new: dict, subs: tuple, length: int, n: int) -> dict:
    """carry() for a key -> {sub: series} map (net: rx/tx, disk: r/w/b)."""
    old = old if isinstance(old, dict) else {}
    flat_old = {(k, s): v for k, d in old.items() if isinstance(d, dict) for s, v in d.items()}
    flat_new = {(k, s): d.get(s) for k, d in new.items() for s in subs}
    out = {}
    for (k, s), arr in carry(flat_old, flat_new, length, n).items():
        out.setdefault(k, {})[s] = arr
    for d in out.values():
        for s in subs:
            d.setdefault(s, [None] * length)
    return out


def host() -> str:
    return socket.gethostname().split(".")[0]


def full_record(prev: dict, now: float, raw: dict, g: dict) -> dict:
    """live.json: the values now (rates from the previous live.json's counters), the last hour, and the counters."""
    c = current(raw, prev.get("raw") or {}, g, 5, MAX_GAP)
    gl, threads = c["gpus"], c["cpu"]["threads_pct"]
    h = prev.get("hist") if isinstance(prev.get("hist"), dict) else {}
    t = push(h.get("t"), int(now), HOUR)
    one = lambda k, v: ([None] * len(t) + push(h.get(k), v, HOUR))[-len(t):]
    per_gpu = lambda f: {str(x["index"]): x.get(f) for x in gl or []}
    hist = {"t": t, "cpu": one("cpu", c["cpu"]["pct"]), "mem": one("mem", c["mem"] and c["mem"]["used"]),
            "swap": one("swap", c["swap"] and c["swap"]["used"]), "cpu_temp": one("cpu_temp", c["cpu"]["temp_c"]),
            "gpu": carry(h.get("gpu"), per_gpu("util"), len(t), HOUR), "gpu_temp": carry(h.get("gpu_temp"), per_gpu("temp_c"), len(t), HOUR),
            "gpu_power": carry(h.get("gpu_power"), per_gpu("power_w"), len(t), HOUR),
            "gpu_mem": carry(h.get("gpu_mem"), per_gpu("mem_used_mib"), len(t), HOUR),
            "cpu_threads": carry(h.get("cpu_threads"), threads or {}, len(t), HOUR),
            "net": carry2(h.get("net"), {n["iface"]: {"rx": n["rx_Bps"], "tx": n["tx_Bps"]} for n in c["net"]}, ("rx", "tx"), len(t), HOUR),
            "disk": carry2(h.get("disk"), {x["mount"]: {"r": x["read_Bps"], "w": x["write_Bps"], "b": x["busy_pct"]} for x in c["disks"]},
                           ("r", "w", "b"), len(t), HOUR)}
    up = g["uptime"]
    return {"schema": SCHEMA, "host": host(), "ts": int(now), "interval_s": FULL_STEP, **c,
            "uptime_s": None if up is None else int(up), "hist": hist, "raw": raw}


def now_record(raw: dict, old_raw, g: dict, interval: int, processes=None) -> dict:
    """live-now.json: the values now with rates since the previous one, and the processes; no history. ts and uptime_s keep
    fractions of a second, so two writes one second apart never look alike to the hub."""
    c = current(raw, old_raw or {}, g, NOW_MIN_DT, max(MAX_GAP, 2 * interval))
    up = g["uptime"]
    rec = {"schema": SCHEMA, "kind": "now", "host": host(), "ts": round(raw["ts"], 3), "interval_s": interval, **c,
           "uptime_s": None if up is None else round(up, 2), "raw": {"boot": raw["boot"]}}
    if processes is not None:
        rec["processes"] = processes
    return rec


def write_atomically(path: str, obj: dict) -> None:
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, separators=(",", ":"), allow_nan=False)
        os.chmod(tmp, 0o600)   # holds every process's command line: only root (the pusher) reads it
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_prev(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            prev = json.load(fh)
        return prev if isinstance(prev, dict) and prev.get("schema") == SCHEMA else {}
    except (OSError, ValueError):
        return {}


def read_interval(path: str | None = None) -> int:
    """Whole seconds from the interval file, clamped to 1-60; 10 when it is missing, unreadable, not a finite number, or not
    refreshed for INTERVAL_STALE seconds (so a stopped pusher never leaves the machine on a fast interval)."""
    try:
        with open(path or INTERVAL_FILE, encoding="utf-8") as fh:
            v = float(fh.read(64).strip())
            age = time.time() - os.fstat(fh.fileno()).st_mtime
    except (OSError, ValueError):
        return DEFAULT_INTERVAL
    if not math.isfinite(v) or age > INTERVAL_STALE:
        return DEFAULT_INTERVAL
    return int(min(MAX_INTERVAL, max(MIN_INTERVAL, round(v))))


def next_wake(now: float, interval: int) -> float:
    return min((math.floor(now / interval) + 1) * interval, (math.floor(now / FULL_STEP) + 1) * FULL_STEP)


def sd_notify(msg: str) -> None:
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr[0] == "@":
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sk:
            sk.connect(addr)
            sk.sendall(msg.encode())
    except OSError:
        pass


class Stop(Exception):
    pass


class Loop:
    """Each tick reads the counters and gauges once, writes live-now.json when the tick falls on a multiple of the interval,
    and live.json at each 10 s boundary (its rates from the previous live.json's counters). A failed tick is logged and the
    next one runs as planned."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.gpus = GPUs()
        self.prev_full = load_prev(OUT)
        ts = self.prev_full.get("ts")
        self.full_slot = math.floor(ts / FULL_STEP) if isinstance(ts, (int, float)) else None
        self.now_slot, self.now_raw, self.procs = None, None, None
        self.interval = DEFAULT_INTERVAL
        self.errors, self.last_log = 0, 0.0

    def tick(self, now: float, force: bool = False) -> tuple:
        self.interval = read_interval()
        nslot, fslot = (self.interval, math.floor(now / self.interval)), math.floor(now / FULL_STEP)
        now_due = force or nslot != self.now_slot
        full_due = force or (fslot != self.full_slot and now - fslot * FULL_STEP < FULL_LATE)
        if not (now_due or full_due):
            return False, False
        raw, g = read_counters(now), read_gauges(self.gpus)
        failed = None
        if now_due:
            self.procs = self.procs or ProcWorker(Processes(self.gpus))
            rec = now_record(raw, self.now_raw, g, self.interval, self.procs.get(g, self.interval))
            self.now_slot, self.now_raw = nslot, raw
            try:
                write_atomically(NOW_OUT, rec)
            except OSError as e:          # live.json is still written; the failure is raised after it
                failed = e
        if full_due:
            self.full_slot = fslot
            try:
                out = full_record(self.prev_full, now, raw, g)
            except (TypeError, AttributeError, KeyError, IndexError, ValueError):   # a damaged previous file: start over
                out = full_record({}, now, raw, g)
            self.prev_full = out
            write_atomically(OUT, out)
        if failed is not None:
            raise failed
        return now_due, full_due

    def failed(self, e: BaseException) -> None:
        self.errors += 1
        t = time.monotonic()
        if t - self.last_log >= 60 or self.errors == 1:
            log(f"tick failed ({type(e).__name__}: {e}); {self.errors} failed tick(s) so far")
            self.last_log = t

    def run(self) -> int:
        sleeping, stopping = [False], [False]

        def on_term(signum, frame):
            stopping[0] = True
            if sleeping[0]:
                raise Stop

        signal.signal(signal.SIGTERM, on_term)
        signal.signal(signal.SIGINT, on_term)
        sd_notify("READY=1")
        log(f"writing {NOW_OUT} at the interval in {INTERVAL_FILE} and {OUT} every {FULL_STEP} s")
        target = self.clock()
        try:
            while not stopping[0]:
                delay = target - self.clock()
                if delay > FULL_STEP + 1:          # the clock was set back: plan from the new time
                    target = next_wake(self.clock(), self.interval) + 0.002
                    continue
                if delay > 0:
                    sleeping[0] = True
                    try:
                        if stopping[0]:
                            break
                        time.sleep(min(delay, 1.0))
                    finally:
                        sleeping[0] = False
                    iv = read_interval()          # a new interval takes effect within a second
                    if iv != self.interval:
                        target = min(target, next_wake(self.clock(), iv) + 0.002)
                    continue
                try:
                    self.tick(self.clock())
                except Exception as e:             # noqa: BLE001 - one bad tick never ends the loop
                    self.failed(e)
                sd_notify("WATCHDOG=1")
                target = next_wake(self.clock(), self.interval) + 0.002
        except Stop:
            pass
        sd_notify("STOPPING=1")
        log("stopped")
        return 0


def main(argv: list) -> int:
    if argv == ["--once"]:
        loop = Loop()
        loop.tick(time.time(), force=True)     # processes have no CPU % yet on a first read (ranked by CPU time)
        return 0
    if argv:
        print("usage: raven-collect.py [--once]", file=sys.stderr)
        return 2
    return Loop().run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
