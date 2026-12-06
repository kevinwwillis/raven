#!/usr/bin/env python3
"""Fill a state folder with made-up machines, so the page can be tried (and screenshotted) without any real machine.

    python3 tools/demo.py <state dir> [--loop]

Builds the last hour of readings for each machine in raven.demo.toml through the collector's own record code
(collector/raven-collect.py: full_record and now_record), from synthetic counters, then writes <machine>.json and
<machine>.now.json as the receiver would, stamped with `received`. --loop keeps adding a reading every 2 s.
Run the page on it:

    RAVEN_CONFIG=raven.demo.toml MM_STATE_DIR=<state dir> MM_NOW_DIR=<state dir> python3 site/server.py

Nothing here reads the machine it runs on: names, hardware, processes and numbers are all invented. The page shows
"nas" as stale (it stopped reporting 20 minutes ago), to show how a machine that cannot be read looks.
"""
import importlib.util
import json
import math
import os
import random
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["RAVEN_CONFIG"] = os.path.join(ROOT, "raven.demo.toml")   # always the made-up machines, never your own config
_spec = importlib.util.spec_from_file_location("raven_collect", os.path.join(ROOT, "collector", "raven-collect.py"))
rc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rc)

GiB, TiB = 1024 ** 3, 1024 ** 4

# Each made-up machine: threads, memory, swap areas, disks (mount, device, fs, size, used fraction), interfaces, GPUs
# (name, VRAM MiB, power limit W), a CPU temperature base (None: no sensor), how busy it is, and its processes.
MACHINES = {
    "workstation": dict(threads=16, mem=64 * GiB, swap=[("/dev/zram0", "zram", 16 * GiB), ("/swap.img", "file", 8 * GiB)],
                        disks=[("/", "nvme0n1p2", "ext4", 1.8 * TiB, 0.46), ("/data", "sda1", "ext4", 3.6 * TiB, 0.71)],
                        net=["enp6s0", "wlp5s0"], gpus=[("NVIDIA GeForce RTX 4070", 12282, 200)], temp=46, load=0.22,
                        procs=[("firefox", "/usr/lib/firefox/firefox", "alex"), ("code", "/usr/share/code/code --type=renderer", "alex"),
                               ("python3", "python3 analysis.py --input runs/2026-11", "alex"), ("Xorg", "/usr/lib/xorg/Xorg :0", "root")]),
    "gpu-box": dict(threads=32, mem=128 * GiB, swap=[("/swapfile", "file", 32 * GiB)],
                    disks=[("/", "nvme0n1p2", "ext4", 0.9 * TiB, 0.38), ("/scratch", "nvme1n1", "xfs", 3.6 * TiB, 0.83)],
                    net=["eno1"], gpus=[("NVIDIA GeForce RTX 3090", 24576, 350), ("NVIDIA GeForce RTX 3090", 24576, 350)], temp=48,
                    load=0.42, gpu=0.9, job=420, procs=[("python", "python train.py --model resnet50 --epochs 90 --gpus 0,1", "sam"),
                                      ("python", "python -m jupyter lab --no-browser", "sam"), ("dockerd", "/usr/bin/dockerd", "root")]),
    "homelab": dict(threads=12, mem=32 * GiB, swap=[("/dev/zram0", "zram", 8 * GiB)],
                    disks=[("/", "nvme0n1p2", "ext4", 0.45 * TiB, 0.52), ("/srv/photos", "sdb1", "ext4", 7.3 * TiB, 0.64)],
                    net=["enp5s0"], gpus=[("NVIDIA GeForce GTX 1660 SUPER", 6144, 125)], temp=41, load=0.18,
                    procs=[("immich", "node /usr/src/app/dist/main immich", "immich"), ("python3", "python3 -m immich_ml", "immich"),
                           ("postgres", "postgres: main checkpointer", "postgres"), ("nginx", "nginx: worker process", "www-data")]),
    "nas": dict(threads=4, mem=16 * GiB, swap=[("/dev/sda2", "partition", 4 * GiB)],
                disks=[("/", "sda1", "ext4", 0.11 * TiB, 0.31), ("/tank", "md0", "ext4", 14.5 * TiB, 0.77)],
                net=["eth0"], gpus=[], temp=38, load=0.06, stale_min=20,
                procs=[("smbd", "/usr/sbin/smbd --foreground", "root"), ("rsync", "rsync -a /tank/photos backup:/photos", "root")]),
    "cloud-vps": dict(threads=2, mem=4 * GiB, swap=[], disks=[("/", "vda1", "ext4", 0.08 * TiB, 0.42)], net=["ens3"], gpus=[],
                      temp=None, load=0.12, procs=[("caddy", "caddy run --config /etc/caddy/Caddyfile", "caddy"),
                                                    ("node", "node server.js", "app")]),
}


class Sim:
    """One machine's counters and gauges, stepped forward in time."""

    def __init__(self, mid: str, spec: dict, seed: int):
        self.id, self.s, self.r = mid, spec, random.Random(seed)
        self.boot = f"{seed:08x}-0000-4000-8000-{seed:012x}"
        self.up0 = self.r.uniform(2, 20) * 86400
        self.cpu = [0.0, 0.0]
        self.threads = {str(i): [0.0, 0.0] for i in range(spec["threads"])}
        self.disk = {d[1]: [0, 0, 0] for d in spec["disks"]}
        self.netc = {n: [0, 0] for n in spec["net"]}
        self.used = {d[0]: d[4] for d in spec["disks"]}
        self.state, self.t_start = {}, None

    def walk(self, key: str, base: float, spread: float, pull: float = 0.08) -> float:
        """A value in [0, 1] that wanders around base (a mean-reverting random walk), so plots look like real readings."""
        v = self.state.get(key, base)
        v += pull * (base - v) + self.r.gauss(0, spread)
        v = min(1.0, max(0.0, v))
        self.state[key] = v
        return v

    def step(self, t: float, dt: float) -> tuple:
        s, r = self.s, self.r
        if self.t_start is None:
            self.t_start = t
        job = s.get("job")                      # a training run: busy, with a short pause every `job` seconds
        pause = job is not None and (t % job) < 40
        load = self.walk("load", 0.05 if pause else s["load"], 0.03)
        busy_all = 0.0
        for k in self.threads:
            b = self.walk("t" + k, load, 0.07, 0.25)
            busy_all += b
            tot = self.threads[k]
            tot[0] += dt
            tot[1] += dt * (1 - b)
        n = len(self.threads)
        self.cpu[0] += dt * n
        self.cpu[1] += dt * (n - busy_all)
        for d in s["disks"]:
            c = self.disk[d[1]]
            burst = self.walk("d" + d[1], 0.08, 0.06, 0.2) ** 2
            c[0] += int(dt * (1e6 + 400e6 * burst))
            c[1] += int(dt * (5e5 + 200e6 * self.walk("w" + d[1], 0.05, 0.05, 0.2) ** 2))
            c[2] += int(dt * 1000 * min(1.0, 0.01 + 1.2 * burst))
            self.used[d[0]] = min(0.99, self.used[d[0]] + 1e-7 * dt)
        for k, c in self.netc.items():
            main = k == s["net"][0]
            c[0] += int(dt * (60e6 if main else 3e5) * self.walk("rx" + k, 0.15, 0.06, 0.15) ** 2)
            c[1] += int(dt * (20e6 if main else 1e5) * self.walk("tx" + k, 0.15, 0.06, 0.15) ** 2)
        raw = {"ts": t, "boot": self.boot, "disk": {k: list(v) for k, v in self.disk.items()},
               "net": {k: list(v) for k, v in self.netc.items()}, "cpu": [round(x, 2) for x in self.cpu],
               "threads": {k: [round(x, 2) for x in v] for k, v in self.threads.items()}}
        memt = s["mem"]
        memu = int(memt * (0.2 + 0.5 * self.walk("mem", s["load"], 0.005, 0.02)))
        areas = [{"name": nm, "kind": kd, "size": int(sz), "used": int(sz * (0.12 if kd == "zram" else 0.03))} for nm, kd, sz in s["swap"]]
        swap = {"total": sum(a["size"] for a in areas), "used": sum(a["used"] for a in areas), "areas": areas}
        gpus = []
        for i, (name, vram, plim) in enumerate(s["gpus"]):
            target = 0.04 if pause else s.get("gpu", s["load"])
            u = 100 * self.walk(f"g{i}", target, 0.04, 0.3)
            vm = 0.1 + 0.65 * self.walk(f"v{i}", s.get("gpu", s["load"]), 0.004, 0.02)
            gpus.append({"index": i, "name": name, "util": round(u), "mem_used_mib": float(int(vram * vm)),
                         "mem_total_mib": float(vram), "temp_c": round(34 + 0.42 * u + r.uniform(-0.5, 0.5), 1),
                         "power_w": round(plim * (0.07 + 0.83 * u / 100), 2), "power_limit_w": float(plim)})
        mounts = [{"mount": d[0], "dev": d[1], "fstype": d[2], "ro": False} for d in s["disks"]]
        space = {d[0]: (int(d[3]), int(d[3] * self.used[d[0]]), int(d[3] * (0.95 - self.used[d[0]]))) for d in s["disks"]}
        temp = None if s["temp"] is None else round(s["temp"] + 28 * load + r.uniform(-0.5, 0.5), 1)
        g = {"mounts": mounts, "space": space, "gpus": gpus, "mem": {"total": memt, "used": memu, "avail": memt - memu},
             "swap": swap, "load": [round(n * load * f, 2) for f in (1.0, 0.95, 0.9)], "uptime": self.up0 + (t - self.t_start),
             "cpu_temp": temp}
        return raw, g, load

    def processes(self, load: float, gpus: list, interval: int) -> dict:
        r, cpu, gpu = self.r, [], []
        for k, (name, cmd, user) in enumerate(self.s["procs"]):
            pid = 1000 + 731 * (k + 1)
            pct = round(max(0.1, 100 * load * (2.5 if k == 0 else 0.5) * r.uniform(0.6, 1.2)), 1)
            rss = int(self.s["mem"] * (0.06 if k == 0 else 0.01) * r.uniform(0.8, 1.2))
            cpu.append({"pid": pid, "ppid": 1, "user": user, "name": name, "state": "running" if k == 0 else "sleeping", "nice": 0,
                        "threads": 8 + 4 * k, "rss": rss, "mem_pct": round(100 * rss / self.s["mem"], 2), "cmd": cmd, "redacted": False,
                        "cpu_pct": pct, "start": round(time.time() - 3600 * (k + 1), 2)})
        if gpus:
            for gi, gd in enumerate(gpus):
                name, cmd, user = self.s["procs"][0]
                gpu.append({"gpu": gi, "pid": 1731, "type": "C", "gpu_mem": int(gd["mem_used_mib"] * 0.9 * 1048576),
                            "gpu_util": float(gd["util"]), "gpu_mem_util": float(round(gd["util"] * 0.6)), "user": user, "name": name,
                            "cmd": cmd, "redacted": False})
        cpu.sort(key=lambda p: p["cpu_pct"], reverse=True)
        return {"ok": True, "error": None, "sort": "cpu_pct", "window_s": float(interval), "total": 180 + 40 * len(cpu),
                "running": 2, "tasks": 900, "shown": len(cpu), "cpu": cpu, "gpu": gpu, "gpu_error": None, "cmd_max": rc.CMD_MAX,
                "read_ms": 12.0}


def write(path: str, obj: dict) -> None:
    rc.write_atomically(path, obj)


def build(state: str, now: float, sims: dict, prev: dict, last_raw: dict, interval: int = 2) -> None:
    for mid, sim in sims.items():
        stale = sim.s.get("stale_min")
        end = now - 60 * stale if stale else now
        if stale and mid in prev:
            continue                               # a stopped machine gets no new readings
        if mid not in prev:                        # the last hour, at 10 s
            t0 = math.floor((end - 3600) / 10) * 10
            p, last = {}, None
            for k in range(361):
                t = t0 + 10 * k
                if last is not None:
                    last_raw[mid] = last[0]
                raw, g, load = sim.step(t, 10)
                p = rc.full_record(p, t, raw, g)
                last = (raw, g, load)
            prev[mid] = p
        else:
            p = prev[mid]
            raw, g, load = sim.step(now, interval)
            if now - p["ts"] >= 10:
                p = rc.full_record(p, now, raw, g)
                prev[mid] = p
            last = (raw, g, load)
        raw, g, load = last
        cores = len(sim.threads)                   # the collector reads os.cpu_count(); use the made-up machine's own
        rec = dict(prev[mid], host=mid, machine=mid, received=end, cpu=dict(prev[mid]["cpu"], cores=cores))
        write(os.path.join(state, f"{mid}.json"), rec)
        n = rc.now_record(raw, last_raw.get(mid), g, interval, sim.processes(load, g["gpus"], interval))
        last_raw[mid] = raw
        write(os.path.join(state, f"{mid}.now.json"), dict(n, host=mid, machine=mid, received=end, cpu=dict(n["cpu"], cores=cores)))


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--loop"]
    if len(args) != 1:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    state = args[0]
    os.makedirs(state, exist_ok=True)
    sims = {mid: Sim(mid, spec, seed) for seed, (mid, spec) in enumerate(MACHINES.items(), start=11)}
    prev, last_raw = {}, {}
    build(state, time.time(), sims, prev, last_raw)
    print(f"demo machines written to {state}", file=sys.stderr)
    while "--loop" in sys.argv:
        time.sleep(2)
        build(state, time.time(), sims, prev, last_raw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
