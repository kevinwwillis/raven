#!/usr/bin/env python3
"""Push this machine's readings to the hub over one open connection. Runs as root under
mm-pushd.service, in place of mm-push.timer (kept for rollback).

It keeps one ssh connection to the hub open, with the same key, forced command and pinned host key as mm-push.sh, and sends
frames on it: each new live-now.json (the collector's values now, written at the set interval) and live.json whenever it
changes (every 10 s). A frame is a header line "now <bytes>" or "full <bytes>" and the file's bytes; the connection starts
with the line "MMSTREAM 1". The hub's mm-in.py answers every frame with one line, "ok <interval>" or
"refused <interval> <why>": the interval set for this machine on the page. It is written to MM_INTERVAL_FILE
(/run/machine-monitor/interval), which the collector reads every tick.

Same freshness rule as mm-push.sh: a file more than 30 s old, or dated more than 5 s in the future, is not sent, so a
stalled collector shows as stale on the page. A dropped connection is opened again after 1 s, then 2, 4 ... 60 s while it
keeps failing. Nothing is connected while there is nothing to send. On the hub itself (MM_LOCAL=1) the frames go to mm-in.py
directly, run as the hub user, without ssh.

Environment (/etc/machine-monitor-push.env, written by install-push.sh from raven.toml): MM_LIVE (live.json), MM_LIVE_NOW
(default: live-now.json beside it), MM_LOCAL, MM_INTERVAL_FILE, MM_MACHINE (this machine's id), MM_HUB (user@address to
push to), MM_HUB_USER and MM_HUB_BIN (the hub user and the folder holding mm-in.py, used on the hub itself), and MM_RECEIVER_CMD (tests only: the receiver command line instead of ssh). Standard library only.
"""
import os
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time

LIVE = os.environ.get("MM_LIVE", "")
LIVE_NOW = os.environ.get("MM_LIVE_NOW") or os.path.join(os.path.dirname(LIVE), "live-now.json")
INTERVAL_FILE = os.environ.get("MM_INTERVAL_FILE", "/run/machine-monitor/interval")
LOCAL = os.environ.get("MM_LOCAL", "0") == "1"
SSH = ["ssh", "-T", "-i", "/root/.ssh/mm_push_ed25519", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", "-o", "StrictHostKeyChecking=yes",
       "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "UserKnownHostsFile=/root/.ssh/known_hosts", os.environ.get("MM_HUB", "")]
LOCAL_CMD = ["runuser", "-u", os.environ.get("MM_HUB_USER", ""), "--",
             os.path.join(os.environ.get("MM_HUB_BIN", ""), "mm-in.py"), os.environ.get("MM_MACHINE", "")]
MAGIC = b"MMSTREAM 1\n"
MAX_AGE = 30                 # seconds; an older file is not sent (as mm-push.sh)
MAX_FUTURE = 5               # seconds; a file dated further ahead is not sent (clock changed?)
LIMIT = {"full": 1024 * 1024, "now": 256 * 1024}    # what mm-in.py accepts
POLL = 0.1                   # seconds between looks at the two files
REPLY_TIMEOUT = 15           # seconds to wait for the receiver's answer to a frame
BACKOFF_MAX = 60


class Dropped(Exception):
    """The connection is no longer usable."""


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


class Conn:
    """One receiver process (ssh to the hub, or mm-in.py itself on the hub) with a line-reading helper that has a timeout."""

    def __init__(self, cmd: list):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        self.buf = b""
        try:
            self.p.stdin.write(MAGIC)
            hello = self.line()
            if not hello.startswith("hello "):
                raise Dropped(f"the receiver did not answer the stream marker (got {hello[:80]!r}); is mm-in.py on the hub "
                              "the stream version?")
        except BaseException as e:
            self.close()
            if isinstance(e, OSError):
                raise Dropped(f"could not start the stream ({e})") from None
            raise
        self.hello = hello

    def alive(self) -> bool:
        return self.p.poll() is None

    def line(self, timeout: float | None = None) -> str:
        timeout = REPLY_TIMEOUT if timeout is None else timeout
        end = time.monotonic() + timeout
        fd = self.p.stdout.fileno()
        while b"\n" not in self.buf:
            left = end - time.monotonic()
            if left <= 0:
                raise Dropped(f"no answer from the receiver within {timeout:g} s")
            r, _, _ = select.select([fd], [], [], left)
            if not r:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                raise Dropped(f"the receiver closed the connection (exit {self.p.poll()})")
            self.buf += chunk
            if len(self.buf) > 4096 and b"\n" not in self.buf:
                raise Dropped("the receiver sent an over-long line")
        line, _, self.buf = self.buf.partition(b"\n")
        return line.decode("utf-8", "replace")

    def send(self, kind: str, body: bytes) -> str:
        try:
            self.p.stdin.write(f"{kind} {len(body)}\n".encode() + body)
        except (BrokenPipeError, OSError) as e:
            raise Dropped(f"sending failed ({e})") from None
        return self.line()

    def close(self) -> None:
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.p.stdout.close()


def parse_interval(line: str):
    """(interval, refusal reason or None) from "ok N", "refused N why" or "hello N"; raises Dropped on anything else."""
    parts = line.split(" ", 2)
    if len(parts) >= 2 and parts[0] in ("ok", "refused", "hello") and parts[1].isdigit() and 1 <= int(parts[1]) <= 60:
        return int(parts[1]), (parts[2] if parts[0] == "refused" and len(parts) == 3 else None)
    raise Dropped(f"unreadable answer from the receiver: {line[:120]!r}")


def write_interval(n: int, last: list) -> None:
    """Write the interval when it changed or the file is gone, and touch it otherwise, so the collector can tell a live
    pusher (it falls back to 10 s when the file is missing or not refreshed for a while). A failed write is logged at most
    once a minute and never ends the connection."""
    try:
        _write_interval(n, last)
    except OSError as e:
        if time.monotonic() - _iv_err[0] > 60:
            _iv_err[0] = time.monotonic()
            log(f"could not write the interval file {INTERVAL_FILE}: {e}")


_iv_err = [-1e9]


def _write_interval(n: int, last: list) -> None:
    if last[0] == n and os.path.exists(INTERVAL_FILE):
        os.utime(INTERVAL_FILE)
        return
    folder = os.path.dirname(INTERVAL_FILE)
    os.makedirs(folder, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".interval.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{n}\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, INTERVAL_FILE)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    if last[0] != n:
        log(f"interval is now {n} s")
    last[0] = n


def take(kind: str, path: str, sent: dict, now: float):
    """The file's bytes when it changed since it was last looked at and may be sent, else None."""
    try:
        fh = open(path, "rb")
    except OSError:
        return None
    with fh:
        st = os.fstat(fh.fileno())
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        if sent.get(kind) == key:
            return None
        sent[kind] = key                           # looked at: a stale or oversized file is not retried every poll
        age = now - st.st_mtime
        if age > MAX_AGE:
            log(f"{path} is {age:.0f} s old; collector stalled? not sent")
            return None
        if age < -MAX_FUTURE:
            log(f"{path} is dated {-age:.0f} s in the future (clock changed?); not sent")
            return None
        if st.st_size == 0 or st.st_size > LIMIT[kind]:
            log(f"{path} is {st.st_size} bytes; not sent")
            return None
        return fh.read(LIMIT[kind] + 1)


def receiver_cmd() -> list:
    if os.environ.get("MM_RECEIVER_CMD"):
        return shlex.split(os.environ["MM_RECEIVER_CMD"])
    return LOCAL_CMD if LOCAL else SSH


def run(stop=lambda: False) -> int:
    if not LIVE:
        log("MM_LIVE unset")
        return 2
    missing = [k for k in (("MM_HUB_USER", "MM_HUB_BIN", "MM_MACHINE") if LOCAL else ("MM_HUB",))
               if not os.environ.get(k)] if not os.environ.get("MM_RECEIVER_CMD") else []
    if missing:
        log(f"{', '.join(missing)} unset; run install-push.sh again")
        return 2
    conn, sent, last_iv, backoff, retry_at = None, {}, [None], 1, 0.0
    try:
        while not stop():
            now = time.time()
            pending = []
            for kind, path in (("full", LIVE), ("now", LIVE_NOW)):   # full first, so the same tick's now frame lands last
                body = take(kind, path, sent, now)
                if body is not None:
                    pending.append((kind, body))
            if conn is not None and not conn.alive():   # the receiver ended (idle for 2 min, or the hub restarted it)
                conn.close()
                conn = None
            if pending and conn is None and time.monotonic() < retry_at:
                for kind, _ in pending:
                    sent.pop(kind, None)           # look again after the back-off
                pending = []
            for i, (kind, body) in enumerate(pending):
                try:
                    if conn is None:
                        conn = Conn(receiver_cmd())
                        write_interval(parse_interval(conn.hello)[0], last_iv)
                        log("connected")
                    iv, why = parse_interval(conn.send(kind, body))
                    write_interval(iv, last_iv)
                    backoff = 1
                    if why:
                        log(f"the hub refused the {kind} frame: {why}")
                except (Dropped, OSError) as e:
                    log(f"connection lost: {e}; next try in {backoff} s")
                    if conn is not None:
                        conn.close()
                        conn = None
                    retry_at = time.monotonic() + backoff
                    backoff = min(BACKOFF_MAX, backoff * 2)
                    for k, _ in pending[i:]:
                        sent.pop(k, None)          # this frame and any after it: send once connected again
                    break
            time.sleep(POLL)
    finally:
        if conn is not None:
            conn.close()
    return 0


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    log(f"mm-pushd: {LIVE_NOW} and {LIVE} to {shlex.join(receiver_cmd())}; interval to {INTERVAL_FILE}")
    return run()


if __name__ == "__main__":
    sys.exit(main())
