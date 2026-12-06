#!/usr/bin/python3
"""Hub side of the machine-monitor push: the forced command for one machine's push key.

authorized_keys line on the hub (pusher/authorize-on-hub.sh):
  restrict,command="<hub dir>/bin/mm-in.py <machine>",from="<that machine's Tailscale address>" ssh-ed25519 ... mm-push <machine>

Reads one live.json (collector/raven-collect.py, or any collector writing the same shape) of at most 1 MB from stdin within READ_TIMEOUT seconds, checks that
it is a JSON object with a numeric `ts` and no non-finite numbers, and that it is a NEW reading: a later one than the stored
reading, judged by the machine's boot id and uptime (`raw.boot`, `uptime_s`), which do not depend on its wall clock. The same
boot with an uptime that is not higher is a replay or a late push and is refused; a new boot is accepted. Without boot and
uptime it falls back to `ts`: a `ts` that is not higher is refused, a lower one only while the stored file is younger than
CLOCK_RESET_AFTER (so a clock set back recovers), an equal one always. A stalled collector's file pushed again therefore
never gets a fresh `received` (the page judges freshness by `received`). Then it stamps `received` with the hub's clock and
writes the file atomically to <hub dir>/state/<machine>.json. It can write nothing else.

How old a reading may be when it is first stamped is bounded by the pusher (mm-push.sh, mm-pushd.py), which does not send a
live file more than 30 s old or dated in the future.

Stream mode: when the input starts with the line "MMSTREAM 1", the connection stays open and carries
frames, each a header line "now <bytes>" or "full <bytes>" and that many bytes. A full frame is checked and stored as above;
a now frame (live-now.json: the values now, no history, at most 256 KB) gets the same checks against the stored now file and
is stored as <machine>.now.json. Each frame is answered with one line, "ok <interval>" or "refused <interval> <why>": the
interval set for this machine in settings.json (the page server writes it), which the pusher hands to the collector. The
connection ends after IDLE_TIMEOUT s without a frame, at EOF, or when the framing is lost. Input that does not start with
that line is the old one-shot push, unchanged.

The machine is named by the key (the argument), not by the payload: a dual-boot PC may report a different host name
from each OS. The machine names and the hub dir come from raven.toml (ravenconf.py). Standard library only.
"""
import glob
import json
import math
import os
import signal
import sys
import tempfile
import time

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
import ravenconf  # noqa: E402  (next to mm-in.py, or in the folder above: the install folder or the repo root)

CONFIG = ravenconf.load(caller=__file__)
OUT = os.environ.get("MM_STATE") or os.path.join(CONFIG["hub"]["dir"], "state")
# The now files (about 70 KB, rewritten every interval) live in a tmpfs when the hub has one set up for them, so they do
# not wear the disk; the page server reads them from the same place. Without it, they go with the rest.
NOW_RUN = "/run/machine-monitor-page"


def dir_for(kind: str) -> str:
    if kind == "now":
        d = os.environ.get("MM_NOW_DIR") or (NOW_RUN if os.path.isdir(NOW_RUN) else None)
        if d:
            return d
    return OUT
MACHINES = {m["id"] for m in CONFIG["machines"]}
MAX = 1024 * 1024
READ_TIMEOUT = 20          # seconds; a push that has not arrived by then is dropped
CLOCK_RESET_AFTER = 300    # seconds without an accepted push before a lower ts is accepted again
TMP_MAX_AGE = 600          # a temp file older than this was left by a killed run
MAGIC = b"MMSTREAM 1\n"     # first line of a stream connection (mm-pushd.py); anything else is a one-shot push
MAX_NOW = 256 * 1024       # a live-now.json is about 70 KB with its process list, which the collector keeps under 160 KB
LIMIT = {"full": MAX, "now": MAX_NOW}
SUFFIX = {"full": ".json", "now": ".now.json"}
DISCARD_MAX = 4 * MAX      # a larger frame is not skipped but ends the connection
IDLE_TIMEOUT = 120         # seconds without a frame header before a stream connection ends
FRAME_TIMEOUT = 20         # seconds to receive one frame's bytes after its header
DEFAULT_INTERVAL, MIN_INTERVAL, MAX_INTERVAL = 10, 1, 60


def refuse(why: str) -> int:
    print(f"refused: {why}", file=sys.stderr)
    return 2


def no_constants(c):
    raise ValueError(c)   # NaN, Infinity: not JSON


def number(v):
    """v as a finite float, or None (not a number, a bool, NaN, or too large for a float)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def mark(d) -> tuple:
    """(ts, boot, uptime) of a reading; boot and uptime are None when missing."""
    raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
    boot = raw.get("boot") if isinstance(raw.get("boot"), str) else None
    return number(d.get("ts")), boot, number(d.get("uptime_s"))


def stored(path: str):
    """The stored reading as a dict, or None."""
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def not_new(d: dict, old, now: float):
    """Why d is not a new reading compared with the stored one, or None when it is."""
    if old is None:
        return None
    ts, boot, up = mark(d)
    ots, oboot, oup = mark(old)
    if boot and oboot and up is not None and oup is not None:
        if boot != oboot:
            return None                                   # rebooted: a new reading whatever the clocks say
        return None if up > oup else "same boot and uptime not higher (replayed or late push)"
    if ots is None or ts > ots:
        return None
    if ts == ots:
        return "same ts (replayed push)"
    received = number(old.get("received"))
    if received is not None and now - received < CLOCK_RESET_AFTER:
        return "ts lower than the stored reading"
    return None                                           # clock set back, nothing accepted for a while: start over


def sweep(now: float) -> None:
    for p in {q for d in {OUT, dir_for("now")} for q in glob.glob(os.path.join(d, ".*.tmp"))}:
        try:
            if now - os.path.getmtime(p) > TMP_MAX_AGE:
                os.unlink(p)
        except OSError:
            pass


def timed_out(signum, frame):
    raise TimeoutError


def whole_seconds(v):
    """v as a whole number of seconds clamped to 1-60, or None when it is not a whole number (bools, 2.5, "2" are not)."""
    f = number(v)
    if f is None or f != int(f):
        return None
    return int(min(MAX_INTERVAL, max(MIN_INTERVAL, f)))


def interval_for(machine: str) -> int:
    """The interval set for this machine in settings.json ({"default": 10, "machines": {"server1": 2}}), written by the page
    server: its own value, else the default, else 10; whole seconds, clamped to 1-60. A missing or broken file means 10."""
    s = stored(os.environ.get("MM_SETTINGS") or os.path.join(OUT, "settings.json")) or {}
    ms = s.get("machines") if isinstance(s.get("machines"), dict) else {}
    for v in (ms.get(machine), s.get("default")):
        w = whole_seconds(v)
        if w is not None:
            return w
    return DEFAULT_INTERVAL


# The collector already cuts these command lines down to the program's name; the hub checks again with the same matcher
# ([privacy] redact in raven.toml, ravenconf.redactor), so a machine with an older collector never stores one.
PRIVATE = ravenconf.redactor(CONFIG)


def redact_processes(d: dict) -> None:
    """Replace the command line of every process (CPU and GPU lists) that matches [privacy] redact with its program's name."""
    p = d.get("processes")
    if not isinstance(p, dict):
        return
    for key in ("cpu", "gpu"):
        rows = p.get(key)
        if not isinstance(rows, list):
            continue
        for r in rows:
            if not isinstance(r, dict):
                continue
            if PRIVATE(str(r.get("cmd") or ""), str(r.get("name") or "")):
                # the program's name (a service's name) stays; its arguments, which can hold paths, do not
                prog = str(r.get("cmd") or "").split(" ", 1)[0].replace("\\", "/").rsplit("/", 1)[-1]
                r["cmd"] = str(r.get("name") or prog or "?")[:200]
                r["redacted"] = True


def accept(machine: str, kind: str, raw: bytes):
    """Check one reading and store it as <machine>.json (kind "full") or <machine>.now.json (kind "now").
    Returns None when stored, else why it was refused."""
    if len(raw) > LIMIT[kind]:
        return "too large"
    try:
        d = json.loads(raw, parse_constant=no_constants)
    except (ValueError, RecursionError):
        return "not JSON"
    if not isinstance(d, dict):
        return "not an object"
    if number(d.get("ts")) is None:
        return "ts is not a number"
    now = time.time()
    out = dir_for(kind)
    path = os.path.join(out, f"{machine}{SUFFIX[kind]}")
    why = not_new(d, stored(path), now)
    if why:
        return f"not a new reading: {why}"
    d["machine"] = machine
    d["received"] = now
    redact_processes(d)
    try:
        body = json.dumps(d, separators=(",", ":"), allow_nan=False)   # 1e999 parses to inf: refuse, never store it
    except ValueError:
        return "a number is not finite"
    os.makedirs(out, exist_ok=True)
    sweep(now)
    fd, tmp = tempfile.mkstemp(dir=out, prefix=f".{machine}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(body)
        os.chmod(tmp, 0o640)   # command lines of the machine's processes: the hub user (the page server) only
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return None


def read_exact(stdin, n: int) -> bytes:
    parts, got = [], 0
    while got < n:
        b = stdin.read(min(n - got, 65536))
        if not b:
            break
        parts.append(b)
        got += len(b)
    return b"".join(parts)


def stream(machine: str, stdin, stdout) -> int:
    """Frames over one open connection until EOF or IDLE_TIMEOUT seconds without a frame. Each frame is a header line
    "now <bytes>" or "full <bytes>" and then exactly that many bytes; each gets one reply line, "ok <interval>" or
    "refused <interval> <why>", so the pusher learns the machine's interval with every frame. A header that cannot be
    parsed, or a frame cut off, ends the connection (the framing is lost); the pusher reconnects."""
    def reply(line: str) -> None:
        stdout.write(line.encode() + b"\n")
        stdout.flush()

    reply(f"hello {interval_for(machine)}")
    while True:
        signal.alarm(IDLE_TIMEOUT)
        try:
            head = stdin.readline(64)
        except TimeoutError:
            return 0                                   # idle: end; the pusher reconnects when it has something to send
        finally:
            signal.alarm(0)
        if not head:
            return 0
        parts = head.decode("ascii", "replace").split()
        if not head.endswith(b"\n") or len(parts) != 2 or parts[0] not in LIMIT or not parts[1].isdigit() or len(parts[1]) > 9:
            reply(f"refused {interval_for(machine)} bad frame header")
            print("refused: bad frame header; connection ended", file=sys.stderr)
            return 2
        kind, n = parts[0], int(parts[1])
        if n > DISCARD_MAX:
            reply(f"refused {interval_for(machine)} frame too large")
            print("refused: frame too large to skip; connection ended", file=sys.stderr)
            return 2
        signal.alarm(FRAME_TIMEOUT)
        try:
            body = read_exact(stdin, n)
        except TimeoutError:
            print("refused: timed out reading a frame; connection ended", file=sys.stderr)
            return 2
        finally:
            signal.alarm(0)
        if len(body) < n:
            print("refused: frame cut off; connection ended", file=sys.stderr)
            return 2
        why = accept(machine, kind, body)
        iv = interval_for(machine)
        reply(f"ok {iv}" if why is None else f"refused {iv} {why}")


def main(argv=None, stdin=None, stdout=None) -> int:
    argv = sys.argv if argv is None else argv
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout.buffer if stdout is None else stdout
    machine = argv[1] if len(argv) == 2 else ""
    if machine not in MACHINES:
        return refuse("unknown machine")
    signal.signal(signal.SIGALRM, timed_out)
    signal.alarm(READ_TIMEOUT)
    try:
        head = stdin.read(len(MAGIC))
        if head == MAGIC:
            signal.alarm(0)
            try:
                return stream(machine, stdin, stdout)
            except BrokenPipeError:
                return 0                               # the pusher went away
        raw = head + stdin.read(MAX + 1 - len(head))   # one-shot: the whole live.json, then EOF (mm-push.sh)
    except TimeoutError:
        return refuse("timed out reading")
    finally:
        signal.alarm(0)
    why = accept(machine, "full", raw)
    return refuse(why) if why else 0


if __name__ == "__main__":
    sys.exit(main())
