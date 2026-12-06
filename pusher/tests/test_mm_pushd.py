import importlib.util
import json
import os
import shlex
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mm_pushd", HERE / "mm-pushd.py")
pd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pd)
RECEIVER = HERE.parent / "receiver" / "mm-in.py"


@pytest.fixture
def env(monkeypatch, tmp_path):
    data, state = tmp_path / "data", tmp_path / "state"
    data.mkdir(); state.mkdir()
    monkeypatch.setattr(pd, "LIVE", str(data / "live.json"))
    monkeypatch.setattr(pd, "LIVE_NOW", str(data / "live-now.json"))
    monkeypatch.setattr(pd, "INTERVAL_FILE", str(tmp_path / "run" / "interval"))
    monkeypatch.setattr(pd, "POLL", 0.02)
    monkeypatch.setenv("MM_STATE", str(state))
    monkeypatch.setenv("MM_NOW_DIR", str(state))
    monkeypatch.delenv("MM_SETTINGS", raising=False)
    monkeypatch.setenv("MM_RECEIVER_CMD", f"{shlex.quote(sys.executable)} {shlex.quote(str(RECEIVER))} server2")
    return data, state, tmp_path


class Runner:
    def __init__(self):
        self.stopped = threading.Event()
        self.t = threading.Thread(target=lambda: pd.run(self.stopped.is_set), daemon=True)
        self.t.start()

    def stop(self):
        self.stopped.set()
        self.t.join(10)
        assert not self.t.is_alive()


def write(p, d):
    tmp = Path(str(p) + ".tmp")
    tmp.write_text(json.dumps(d))
    os.replace(tmp, p)


def wait_for(cond, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if cond():
                return True
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.02)
    return False


def now_reading(k):
    return {"schema": 1, "kind": "now", "ts": 1000 + k, "uptime_s": 50 + k, "raw": {"boot": "b1"}, "cpu": {"pct": float(k)}}


def full_reading(k):
    return {"schema": 1, "ts": 1000 + 10 * k, "uptime_s": 50 + 10 * k, "raw": {"boot": "b1"}, "hist": {"t": [1]}}


def test_frames_reach_the_receiver_and_the_interval_comes_back(env):
    data, state, tmp = env
    (state / "settings.json").write_text('{"default": 10, "machines": {"server2": 2}}')
    r = Runner()
    try:
        write(data / "live.json", full_reading(0))
        assert wait_for(lambda: json.loads((state / "server2.json").read_text())["ts"] == 1000)
        assert wait_for(lambda: (tmp / "run" / "interval").read_text() == "2\n")
        for k in range(1, 4):
            write(data / "live-now.json", now_reading(k))
            assert wait_for(lambda: json.loads((state / "server2.now.json").read_text())["ts"] == 1000 + k)
        (state / "settings.json").write_text('{"default": 10, "machines": {"server2": 7}}')
        write(data / "live-now.json", now_reading(4))
        assert wait_for(lambda: (tmp / "run" / "interval").read_text() == "7\n")
        write(data / "live.json", full_reading(1))
        assert wait_for(lambda: json.loads((state / "server2.json").read_text())["ts"] == 1010)
    finally:
        r.stop()
    assert not list((tmp / "run").glob(".*.tmp"))


def test_stale_and_future_files_are_not_sent(env):
    data, state, _ = env
    write(data / "live.json", full_reading(0))
    old = time.time() - 31
    os.utime(data / "live.json", (old, old))
    write(data / "live-now.json", now_reading(1))
    ahead = time.time() + 60
    os.utime(data / "live-now.json", (ahead, ahead))
    r = Runner()
    time.sleep(0.5)
    r.stop()
    assert not (state / "server2.json").exists() and not (state / "server2.now.json").exists()


def test_reconnects_after_the_receiver_goes_away(env, monkeypatch, tmp_path):
    data, state, _ = env
    # a receiver that answers the stream marker and one frame, then exits (as if hub-box dropped the connection)
    fake = tmp_path / "one_frame.py"
    log = tmp_path / "conns.log"
    fake.write_text(
        "import sys\n"
        f"open({str(log)!r}, 'a').write('conn\\n')\n"
        "i, o = sys.stdin.buffer, sys.stdout.buffer\n"
        "assert i.readline() == b'MMSTREAM 1\\n'\n"
        "o.write(b'hello 3\\n'); o.flush()\n"
        "kind, n = i.readline().split()\n"
        "i.read(int(n))\n"
        f"open({str(log)!r}, 'a').write(kind.decode() + '\\n')\n"
        "o.write(b'ok 3\\n'); o.flush()\n")
    monkeypatch.setenv("MM_RECEIVER_CMD", f"{shlex.quote(sys.executable)} {shlex.quote(str(fake))}")
    r = Runner()
    try:
        for k in range(1, 4):
            write(data / "live-now.json", now_reading(k))
            assert wait_for(lambda: log.read_text().count("now") == k), log.read_text() if log.exists() else ""
    finally:
        r.stop()
    assert log.read_text().count("conn") == 3


def test_a_receiver_that_does_not_speak_the_stream_is_dropped_and_retried_later(env, monkeypatch, capsys):
    data, _, _ = env
    monkeypatch.setattr(pd, "REPLY_TIMEOUT", 0.3)
    monkeypatch.setenv("MM_RECEIVER_CMD", "sleep 30")      # an old mm-in.py waits for EOF and says nothing
    write(data / "live-now.json", now_reading(1))
    r = Runner()
    time.sleep(1.2)
    r.stop()
    err = capsys.readouterr().err
    assert "no answer from the receiver" in err and "next try in 1 s" in err and "next try in 2 s" not in err.split("next try in 1 s")[0]


@pytest.mark.parametrize("line,want", [("ok 2", (2, None)), ("refused 60 not JSON", (60, "not JSON")), ("hello 1", (1, None))])
def test_parse_interval(line, want):
    assert pd.parse_interval(line) == want


@pytest.mark.parametrize("line", ["ok", "ok 0", "ok 61", "fine 2", "ok two", ""])
def test_parse_interval_rejects_anything_else(line):
    with pytest.raises(pd.Dropped):
        pd.parse_interval(line)


def test_an_unwritable_interval_file_is_logged_not_fatal(monkeypatch, tmp_path, capsys):
    (tmp_path / "ro").write_text("a file, so no folder can be made under it")
    monkeypatch.setattr(pd, "INTERVAL_FILE", str(tmp_path / "ro" / "interval"))
    monkeypatch.setattr(pd, "_iv_err", [-1e9])
    pd.write_interval(2, [None])                 # must not raise: the connection carries on
    assert "could not write the interval file" in capsys.readouterr().err


def test_an_unchanged_interval_is_touched(monkeypatch, tmp_path):
    f = tmp_path / "interval"
    monkeypatch.setattr(pd, "INTERVAL_FILE", str(f))
    last = [None]
    pd.write_interval(2, last)
    os.utime(f, (1, 1))
    pd.write_interval(2, last)
    assert f.stat().st_mtime > 1e9 and f.read_text() == "2\n"
