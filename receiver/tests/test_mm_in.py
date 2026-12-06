import importlib.util
import io
import json
import os
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location("mm_in", Path(__file__).parents[1] / "mm-in.py")
mm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mm)


def run(monkeypatch, tmp_path, machine, body: bytes) -> int:
    monkeypatch.setattr(mm, "OUT", str(tmp_path))
    return mm.main(["mm-in.py", machine], io.BytesIO(body))


def test_writes_the_machine_file_with_hub_time(monkeypatch, tmp_path):
    t0 = time.time()
    assert run(monkeypatch, tmp_path, "server1", json.dumps({"ts": 5, "host": "x", "cpu": {"pct": 1}}).encode()) == 0
    d = json.loads((tmp_path / "server1.json").read_text())
    assert d["machine"] == "server1" and d["host"] == "x" and d["ts"] == 5 and d["received"] >= t0
    assert [p.name for p in tmp_path.iterdir()] == ["server1.json"]   # no temp file left


def test_machine_comes_from_the_key_not_the_payload(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "desktop", json.dumps({"ts": 1, "host": "desktop-1", "machine": "server2"}).encode()) == 0
    assert json.loads((tmp_path / "desktop.json").read_text())["machine"] == "desktop"
    assert not (tmp_path / "server2.json").exists()


def test_refusals_write_nothing(monkeypatch, tmp_path):
    cases = [("nobody", b'{"ts":1}'), ("../etc", b'{"ts":1}'), ("server1", b"[1,2]"), ("server1", b"not json"),
             ("server1", b'{"ts":"1"}'), ("server1", b'{"ts":true}'), ("server1", b'{"ts":NaN}'), ("server1", b'{"x":1}'),
             ("server1", b'{"ts":1,"pad":"' + b"a" * (mm.MAX) + b'"}')]
    for machine, body in cases:
        assert run(monkeypatch, tmp_path, machine, body) == 2, (machine, body[:30])
    assert list(tmp_path.iterdir()) == []


def test_wrong_argument_count_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(mm, "OUT", str(tmp_path))
    assert mm.main(["mm-in.py"], io.BytesIO(b'{"ts":1}')) == 2
    assert mm.main(["mm-in.py", "server1", "server2"], io.BytesIO(b'{"ts":1}')) == 2


# ---- review 1 (2026-11-05): a stalled collector, huge numbers, timeouts, left-over temp files ----

def test_same_or_older_ts_is_refused_and_received_does_not_advance(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "server2", b'{"ts": 100}') == 0
    first = json.loads((tmp_path / "server2.json").read_text())["received"]
    assert run(monkeypatch, tmp_path, "server2", b'{"ts": 100}') == 2          # the same file pushed again
    assert run(monkeypatch, tmp_path, "server2", b'{"ts": 50}') == 2           # a late, older push
    assert json.loads((tmp_path / "server2.json").read_text())["received"] == first
    assert run(monkeypatch, tmp_path, "server2", b'{"ts": 110}') == 0


def test_lower_ts_is_accepted_after_the_clock_reset_window(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "server1", b'{"ts": 1000}') == 0
    p = tmp_path / "server1.json"
    d = json.loads(p.read_text()); d["received"] -= mm.CLOCK_RESET_AFTER + 1; p.write_text(json.dumps(d))
    assert run(monkeypatch, tmp_path, "server1", b'{"ts": 10}') == 0          # the machine's clock was set back


def test_huge_integer_ts_is_refused_not_a_crash(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "server1", b'{"ts": 1' + b"0" * 400 + b"}") == 2
    assert list(tmp_path.iterdir()) == []


def test_stale_temp_files_are_swept_fresh_ones_kept(monkeypatch, tmp_path):
    old, new = tmp_path / ".server1.abc.tmp", tmp_path / ".server2.def.tmp"
    old.write_text("x"); new.write_text("y")
    t = time.time() - mm.TMP_MAX_AGE - 5
    os.utime(old, (t, t))
    assert run(monkeypatch, tmp_path, "hub-box", b'{"ts": 1}') == 0
    assert not old.exists() and new.exists()


def test_read_timeout_is_refused(monkeypatch, tmp_path):
    class Slow:
        def read(self, n):
            raise TimeoutError
    monkeypatch.setattr(mm, "OUT", str(tmp_path))
    assert mm.main(["mm-in.py", "server1"], Slow()) == 2


# ---- review 2 (2026-11-06): replays judged by boot and uptime, equal ts, non-finite numbers ----

def reading(ts, boot="b1", up=100, **extra):
    return json.dumps({"ts": ts, "uptime_s": up, "raw": {"boot": boot}, **extra}).encode()


def test_same_boot_needs_a_higher_uptime_whatever_the_clock(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "server2", reading(1000, up=100)) == 0
    assert run(monkeypatch, tmp_path, "server2", reading(5000, up=100)) == 2     # replay with a forward-jumped clock
    assert run(monkeypatch, tmp_path, "server2", reading(10, up=110)) == 0       # clock set back, a new reading
    p = tmp_path / "server2.json"
    d = json.loads(p.read_text()); d["received"] -= 10_000; p.write_text(json.dumps(d))
    assert run(monkeypatch, tmp_path, "server2", reading(10, up=110)) == 2       # a replay stays refused however long ago


def test_a_new_boot_is_accepted(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "desktop", reading(1000, boot="b1", up=5000)) == 0
    assert run(monkeypatch, tmp_path, "desktop", reading(900, boot="b2", up=30)) == 0


def test_equal_ts_without_boot_is_refused_even_after_the_window(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "server1", b'{"ts": 100}') == 0
    p = tmp_path / "server1.json"
    d = json.loads(p.read_text()); d["received"] -= mm.CLOCK_RESET_AFTER + 1; p.write_text(json.dumps(d))
    assert run(monkeypatch, tmp_path, "server1", b'{"ts": 100}') == 2


def test_overflowing_float_anywhere_is_refused(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "server1", b'{"ts": 1, "cpu": {"pct": 1e999}}') == 2
    assert list(tmp_path.iterdir()) == [] or not (tmp_path / "server1.json").exists()


# ---- stream mode: frames over one open connection, the interval in every reply ----

import subprocess
import sys

import pytest


def frame(kind, d):
    b = d if isinstance(d, bytes) else json.dumps(d).encode()
    return f"{kind} {len(b)}\n".encode() + b


def streamrun(monkeypatch, tmp_path, machine, *frames, settings=None):
    monkeypatch.setattr(mm, "OUT", str(tmp_path))
    monkeypatch.delenv("MM_SETTINGS", raising=False)
    if settings is not None:
        (tmp_path / "settings.json").write_text(settings if isinstance(settings, str) else json.dumps(settings))
    out = io.BytesIO()
    code = mm.main(["mm-in.py", machine], io.BytesIO(mm.MAGIC + b"".join(frames)), out)
    return code, out.getvalue().decode().splitlines()


def now_reading(ts, up, boot="b1", **extra):
    return {"schema": 1, "kind": "now", "ts": ts, "uptime_s": up, "raw": {"boot": boot}, "cpu": {"pct": 5.0}, **extra}


def test_stream_stores_full_and_now_files_and_replies_with_the_interval(monkeypatch, tmp_path):
    code, lines = streamrun(monkeypatch, tmp_path, "server2",
                            frame("full", json.loads(reading(1000, up=100))), frame("now", now_reading(1000.5, 100.5)),
                            frame("now", now_reading(1001.5, 101.5)), settings={"default": 5, "machines": {"server2": 2}})
    assert code == 0 and lines == ["hello 2", "ok 2", "ok 2", "ok 2"]
    full = json.loads((tmp_path / "server2.json").read_text())
    now = json.loads((tmp_path / "server2.now.json").read_text())
    assert full["machine"] == "server2" and full["ts"] == 1000
    assert now["machine"] == "server2" and now["ts"] == 1001.5 and now["received"] >= full["received"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["server2.json", "server2.now.json", "settings.json"]


@pytest.mark.parametrize("settings,machine,want", [
    (None, "server1", 10),
    ({"default": 3}, "server1", 3),
    ({"default": 3, "machines": {"server2": 2}}, "server1", 3),
    ({"default": 0, "machines": {}}, "server1", 1),
    ({"default": 100}, "server1", 60),
    ({"default": 3, "machines": {"server1": 2.5}}, "server1", 3),
    ({"default": 3, "machines": {"server1": True}}, "server1", 3),
    ({"default": 3, "machines": {"server1": "2"}}, "server1", 3),
    ({"default": "x", "machines": {"server1": 4.0}}, "server1", 4),
    ({"default": "x"}, "server1", 10),
    ("{not json", "server1", 10),
    ("[1]", "server1", 10),
    ({"default": 3, "machines": [1]}, "server1", 3),
])
def test_interval_from_settings(monkeypatch, tmp_path, settings, machine, want):
    _, lines = streamrun(monkeypatch, tmp_path, machine, settings=settings)
    assert lines == [f"hello {want}"]


def test_settings_change_shows_in_the_next_reply(monkeypatch, tmp_path):
    monkeypatch.setattr(mm, "OUT", str(tmp_path))
    (tmp_path / "settings.json").write_text('{"default": 10}')

    class Feed(io.BytesIO):
        n = 0

        def readline(self, limit=-1):
            Feed.n += 1
            if Feed.n == 2:            # between the first and second frame, the page saves a new interval
                (tmp_path / "settings.json").write_text('{"default": 10, "machines": {"hub-box": 1}}')
            return super().readline(limit)

    out = io.BytesIO()
    body = mm.MAGIC + frame("now", now_reading(1, 1)) + frame("now", now_reading(2, 2))
    assert mm.main(["mm-in.py", "hub-box"], Feed(body), out) == 0
    assert out.getvalue().decode().splitlines() == ["hello 10", "ok 10", "ok 1"]


def test_stream_refusals_keep_the_connection(monkeypatch, tmp_path):
    big = json.dumps(now_reading(3, 3, pad="x" * mm.MAX_NOW)).encode()
    code, lines = streamrun(monkeypatch, tmp_path, "server1",
                            frame("now", now_reading(1, 10.5)),
                            frame("now", now_reading(2, 10.5)),          # same boot, same uptime: a replay
                            frame("now", b"[1]"), frame("now", b"nope"), frame("now", b'{"ts": 1e999, "uptime_s": 11}'),
                            frame("now", big),                           # too large for a now frame, skipped
                            frame("now", now_reading(4, 11.5)))
    assert code == 0
    assert lines[0] == "hello 10" and lines[1] == "ok 10"
    assert [ln.split(" ", 2)[2] for ln in lines[2:7]] == [
        "not a new reading: same boot and uptime not higher (replayed or late push)", "not an object", "not JSON",
        "ts is not a number", "too large"]
    assert lines[7] == "ok 10"
    assert json.loads((tmp_path / "server1.now.json").read_text())["ts"] == 4
    assert not (tmp_path / "server1.json").exists()


def test_now_and_full_are_judged_separately(monkeypatch, tmp_path):
    code, lines = streamrun(monkeypatch, tmp_path, "server1", frame("now", now_reading(1010.2, 110.2)),
                            frame("full", json.loads(reading(1010, up=110))))
    assert lines == ["hello 10", "ok 10", "ok 10"]       # the full reading is not compared with the newer now reading


@pytest.mark.parametrize("bad", [b"now 12", b"now x\n", b"part 3\nabc", b"now 1 2\n", b"now -1\n", b"now 1234567890\n",
                                 b"now " + b"9" * 70 + b"\n"])
def test_bad_frame_header_ends_the_connection(monkeypatch, tmp_path, bad):
    code, lines = streamrun(monkeypatch, tmp_path, "server1", bad, frame("now", now_reading(1, 1)))
    assert code == 2 and lines[0] == "hello 10" and lines[1].startswith("refused 10 ") and len(lines) == 2
    assert not (tmp_path / "server1.now.json").exists()


def test_cut_off_frame_ends_the_connection_and_stores_nothing(monkeypatch, tmp_path):
    code, lines = streamrun(monkeypatch, tmp_path, "server1", frame("now", now_reading(1, 1))[:-3])
    assert code == 2 and lines == ["hello 10"] and not (tmp_path / "server1.now.json").exists()


def test_idle_stream_ends_cleanly(monkeypatch, tmp_path):
    monkeypatch.setattr(mm, "OUT", str(tmp_path))

    class Idle:
        def __init__(self):
            self.head = io.BytesIO(mm.MAGIC)

        def read(self, n):
            return self.head.read(n)

        def readline(self, n):
            raise TimeoutError

    out = io.BytesIO()
    assert mm.main(["mm-in.py", "server1"], Idle(), out) == 0 and out.getvalue() == b"hello 10\n"


def test_one_shot_shorter_than_the_stream_marker_still_works(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, "server1", b'{"ts":1}') == 0
    assert json.loads((tmp_path / "server1.json").read_text())["ts"] == 1


def test_stream_over_real_pipes_answers_each_frame_before_the_next(tmp_path):
    """The receiver must flush each reply: the pusher waits for it before sending the next frame."""
    env = {**os.environ, "MM_STATE": str(tmp_path)}
    env.pop("MM_SETTINGS", None)
    (tmp_path / "settings.json").write_text('{"default": 10, "machines": {"desktop": 2}}')
    p = subprocess.Popen([sys.executable, str(Path(mm.__file__)), "desktop"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env)
    try:
        p.stdin.write(mm.MAGIC)
        p.stdin.flush()
        assert p.stdout.readline() == b"hello 2\n"
        for k in range(3):
            p.stdin.write(frame("now", now_reading(1000 + k, 50 + k)))
            p.stdin.flush()
            assert p.stdout.readline() == b"ok 2\n"
            assert json.loads((tmp_path / "desktop.now.json").read_text())["ts"] == 1000 + k
        p.stdin.close()
        assert p.wait(timeout=5) == 0
    finally:
        if p.poll() is None:
            p.kill()


# ---- the running-processes field of live-now.json ----

# collect_live.py keeps `processes` under PROCS_MAX_BYTES (160 KB) of JSON; the rest of a now file is a few KB (about 5 KB on
# desktop-1, more on the servers with many disks and threads). MAX_NOW (256 KB) leaves about 96 KB for the rest.
PROCS_MAX_BYTES = 160 * 1024


def processes_field(target):
    """A processes field of about `target` bytes: 100 CPU rows with 512-character command lines, then GPU rows."""
    cpu = [{"pid": 1000 + i, "ppid": 1, "user": "alice", "name": "python3", "state": "running", "nice": 0, "threads": 8,
            "rss": 123456789, "mem_pct": 0.37, "cmd": "python3 " + "a" * 504, "redacted": False, "cpu_pct": 99.9,
            "start": 1763200000.25} for i in range(100)]
    d = {"ok": True, "error": None, "sort": "cpu_pct", "window_s": 1.0, "total": 2345, "running": 3, "tasks": 4567,
         "shown": 100, "cpu": cpu, "gpu": [], "gpu_error": None, "cmd_max": 512, "read_ms": 80.5}
    while len(json.dumps(d, separators=(",", ":"))) < target:
        d["gpu"].append({"gpu": 0, "pid": 5000 + len(d["gpu"]), "type": "C", "gpu_mem": 2147483648, "gpu_util": 55.0,
                         "gpu_mem_util": 20.0, "user": "alice", "name": "python3", "cmd": "python3 train.py", "redacted": False})
    return d


def test_a_now_frame_with_the_largest_processes_field_is_accepted_and_stored_whole(monkeypatch, tmp_path):
    procs = processes_field(PROCS_MAX_BYTES - 200)
    rest = {"pad": "x" * (64 * 1024)}                     # far more than the rest of a now file is today
    body = json.dumps(now_reading(1, 1, processes=procs, **rest), separators=(",", ":")).encode()
    assert len(body) <= mm.MAX_NOW
    code, lines = streamrun(monkeypatch, tmp_path, "server1", frame("now", body))
    assert code == 0 and lines == ["hello 10", "ok 10"]
    assert json.loads((tmp_path / "server1.now.json").read_text())["processes"] == procs
