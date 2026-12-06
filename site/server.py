#!/usr/bin/env python3
"""Machine monitor page server: serves the page, /api/machines, /api/now and /api/settings on
127.0.0.1:18120.

/api/machines returns the five state files that mm-in.py writes (one per machine, replaced atomically every 10 s), each
with its state and age judged by `received` (the hub's clock), never by the machine's own `ts`:
  live   received <= LIVE_S seconds ago
  stale  received longer ago (the page shows "last report N min ago" and grays the values)
  never  no file for that machine
  bad    the file is not a JSON object with a numeric `received` and `ts`, names another machine, is too large, or
         holds a number JSON cannot carry (such as 1e999, which parses to infinity)

/api/now returns, per machine, its <machine>.now.json (the values now, pushed at the machine's interval), judged
the same way, with `set_s` (the interval set in settings.json) and `running_s` (the interval the machine reports it ran at,
`interval_s` in its now file; null without one). A machine not yet upgraded has no now file: state "never".

/api/settings: GET returns the update intervals ({"default": 10, "machines": {"server2": 2}}, plus `intervals`, each machine's
effective value). PUT replaces them: a JSON body (Content-Type application/json, at most MAX_BODY bytes) with `default` and
an optional `machines` map, every value a whole number of seconds from 1 to 60, machine names only from MACHINES; anything
else is refused with 400, and a request from another origin (an Origin header that is not this page's, or a
Sec-Fetch-Site other than same-origin) with 403. The file is settings.json in STATE_DIR, replaced atomically; mm-in.py reads
it and tells each machine its interval in the reply to each push.

/api/layout: the page's layout, shared by every browser: for each view ("overview" or a machine) the panels
turned on in their order, each panel's place on the grid ("pos": {id: [column, row, width, height]}, counted from 0),
the grid size ("grid": "auto" or [columns, rows], 1-8 each) and whether the GPUs share one panel ("combine");
the Plots menu choices per kind of panel; and whether the left panel is compact. GET returns it ({"stored": false, ...}
before anything was saved, so the page can move a browser's old choices up once). PATCH sets one part: {"view": v,
"panels": [ids]}, {"view": v, "pos": {...}} (every place of the view at once: a drop moves several panels),
{"view": v, "grid": g}, {"view": v, "combine": bool}, {"plots": kind, "w": {part: weight}, "hide": [parts]},
{"compact": bool}, or {"views": {v: {panels, pos, grid, combine}, ...}}, which replaces those views whole (a layout
copied to other machines; a panel a machine lacks is kept as a "hole:<id>" panel); PUT replaces the whole layout. Same origin checks as settings. A layout stored by older versions
("sizes" instead of "pos") is moved over by migrate_layout.py.
The file is layout.json in STATE_DIR, replaced atomically.

The machine names come from raven.toml (ravenconf.py), read once at start; the server opens nothing outside STATE_DIR and nothing in it except
<machine>.json and <machine>.now.json for those names, settings.json and layout.json, the only two files it writes. It logs
to stderr (the journal). Standard library only.
The `raw` counters and the 1-minute `day` history are left out of the reply: the page does not draw them and they are
about half of each file.
"""
import gzip
import http.server
import json
import math
import os
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import ravenconf  # noqa: E402  (next to server.py, or in the folder above: the install folder or the repo root)

CONFIG = ravenconf.load(caller=__file__)
STATE_DIR = os.environ.get("MM_STATE_DIR") or os.path.join(CONFIG["hub"]["dir"], "state")
HOST = "127.0.0.1"
PORT = int(os.environ.get("MM_PORT") or CONFIG["hub"]["page_port"])   # MM_PORT: for a local test run beside the real one
MACHINES = tuple(m["id"] for m in CONFIG["machines"])
# what the page needs from the config, served as /config.js (a script, so the page's CSP stays script-src 'self')
PAGE_CONFIG = ("window.RAVEN_CONFIG = " + json.dumps({"hub": CONFIG["hub"]["name"], "machines": [
    {k: m[k] for k in ("id", "label", "away_note", "color")} for m in CONFIG["machines"]]}) + ";\n").encode()
LIVE_S = 30
MAX_FILE = 4 * 1024 * 1024          # mm-in.py accepts at most 1 MB; anything far larger is not its file
DROP_KEYS = ("raw", "day")
DEFAULT_INTERVAL, MIN_INTERVAL, MAX_INTERVAL = 10, 1, 60
MAX_BODY = 4096                     # a settings body is under 200 bytes
SUFFIX = {"full": ".json", "now": ".now.json"}
MAX_LAYOUT = 64 * 1024              # a layout body is a few KB
MAX_LAYOUT_FILE = 256 * 1024        # the stored layout; a write that would make it larger is refused
VIEWS = ("overview",) + MACHINES
MAX_GRID = 8                        # a chosen grid is at most 8 x 8 cells
MAX_ROW = 200                       # in Auto the rows grow with the panels
MAX_IDS, MAX_ID_LEN, MAX_PARTS, MAX_KIND_LEN = 200, 200, 30, 40
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC = {                           # URL path -> (file in static/, content type); nothing else is served
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/base.css": ("base.css", "text/css; charset=utf-8"),
    "/common.js": ("common.js", "text/javascript; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/settings.js": ("settings.js", "text/javascript; charset=utf-8"),
    "/layout.js": ("layout.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

_cache = {}
_lock = threading.Lock()
_settings_lock = threading.Lock()


def number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _no_constants(c):
    raise ValueError(c)


NOW_RUN = "/run/machine-monitor-page"   # where mm-in.py keeps the now files when the hub has this tmpfs folder


def now_dir() -> str:
    d = os.environ.get("MM_NOW_DIR") or (NOW_RUN if os.path.isdir(NOW_RUN) else None)
    return d or STATE_DIR


def read_machine(name, now, kind="full"):
    """One machine's entry for /api/machines (kind "full", <machine>.json) or /api/now (kind "now", <machine>.now.json)."""
    if name not in MACHINES:                      # never reached from a request; the list is fixed
        raise ValueError(name)
    path = os.path.join(now_dir() if kind == "now" else STATE_DIR, name + SUFFIX[kind])
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return {"machine": name, "state": "never", "age_s": None, "data": None}
    except OSError as e:
        return {"machine": name, "state": "bad", "age_s": None, "data": None, "error": f"cannot read the file ({e.strerror})"}
    key = (st.st_ino, st.st_mtime_ns, st.st_size)
    with _lock:
        hit = _cache.get((name, kind))
    if hit and hit[0] == key:
        data, error = hit[1], hit[2]
    else:
        data, error = None, None
        try:
            if st.st_size > MAX_FILE:
                raise ValueError(f"file too large ({st.st_size} bytes)")
            with open(path, "rb") as fh:
                d = json.loads(fh.read(MAX_FILE + 1), parse_constant=_no_constants)
            if not isinstance(d, dict):
                raise ValueError("not a JSON object")
            if number(d.get("received")) is None or number(d.get("ts")) is None:
                raise ValueError("no numeric received or ts")
            if d.get("machine") != name:
                raise ValueError("the file names another machine")
            data = {k: v for k, v in d.items() if k not in DROP_KEYS}
            # A number too large for a float (1e999) parses to inf, which JSON cannot carry: the whole file is bad
            # data, so one machine's file can never break the reply for the others.
            json.dumps(data, allow_nan=False)
        except (OSError, ValueError, TypeError, UnicodeDecodeError, RecursionError) as e:
            data = None
            error = str(e)[:300] or type(e).__name__
        with _lock:
            _cache[(name, kind)] = (key, data, error)
    if data is None:
        return {"machine": name, "state": "bad", "age_s": None, "data": None, "error": error}
    age = now - number(data["received"])
    return {"machine": name, "state": "live" if age <= LIVE_S else "stale", "age_s": round(age, 1), "data": data}


def snapshot(now=None):
    now = time.time() if now is None else now
    return {"now": now, "live_s": LIVE_S, "machines": [read_machine(m, now) for m in MACHINES]}


def whole_seconds(v):
    """v when it is a whole number of seconds from 1 to 60 (a JSON integer, not a bool), else None."""
    if isinstance(v, bool) or not isinstance(v, int) or not MIN_INTERVAL <= v <= MAX_INTERVAL:
        return None
    return v


def stored_seconds(v):
    """A stored value read the way mm-in.py reads it: a finite whole number (2 or 2.0, not a bool), clamped to 1-60; else None."""
    f = number(v)
    if f is None or f != int(f):
        return None
    return int(min(MAX_INTERVAL, max(MIN_INTERVAL, f)))


def load_settings():
    """The stored intervals as mm-in.py applies them, anything missing or invalid replaced by the default (10 s):
    {"default", "machines"}."""
    try:
        with open(os.path.join(STATE_DIR, "settings.json"), encoding="utf-8") as fh:
            s = json.loads(fh.read(MAX_BODY * 4), parse_constant=_no_constants)
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        s = None
    s = s if isinstance(s, dict) else {}
    ms = s.get("machines") if isinstance(s.get("machines"), dict) else {}
    return {"default": stored_seconds(s.get("default")) or DEFAULT_INTERVAL,
            "machines": {m: stored_seconds(ms.get(m)) for m in MACHINES if stored_seconds(ms.get(m)) is not None}}


def settings_reply(s):
    return {**s, "intervals": {m: s["machines"].get(m, s["default"]) for m in MACHINES},
            "min_s": MIN_INTERVAL, "max_s": MAX_INTERVAL}


def parse_change(body: bytes):
    """(change, None) for a valid PATCH body, else (None, why). A change is {"default": s} or {"machine": name, "s": s or
    null}; null puts the machine back on the default. One change at a time, merged into the stored settings, so two
    browsers changing different machines never undo each other."""
    try:
        d = json.loads(body, parse_constant=_no_constants)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, "the body is not JSON"
    if not isinstance(d, dict):
        return None, "the body must be a JSON object"
    if set(d) == {"default"}:
        if whole_seconds(d["default"]) is None:
            return None, f"default must be a whole number of seconds from {MIN_INTERVAL} to {MAX_INTERVAL}"
        return d, None
    if set(d) == {"machine", "s"}:
        if d["machine"] not in MACHINES:
            return None, f"unknown machine {str(d['machine'])[:40]!r}; known: {', '.join(MACHINES)}"
        if d["s"] is not None and whole_seconds(d["s"]) is None:
            return None, f"{d['machine']} must be a whole number of seconds from {MIN_INTERVAL} to {MAX_INTERVAL}, or null"
        return d, None
    return None, 'the body must be {"default": seconds} or {"machine": name, "s": seconds or null}'


def apply_change(s, c):
    s = {"default": s["default"], "machines": dict(s["machines"])}
    if "default" in c:
        s["default"] = c["default"]
    elif c["s"] is None:
        s["machines"].pop(c["machine"], None)
    else:
        s["machines"][c["machine"]] = c["s"]
    return s


def parse_settings(body: bytes):
    """(settings, None) for a valid PUT body, else (None, why)."""
    try:
        d = json.loads(body, parse_constant=_no_constants)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, "the body is not JSON"
    if not isinstance(d, dict):
        return None, "the body must be a JSON object"
    extra = set(d) - {"default", "machines"}
    if extra:
        return None, f"unknown field(s): {', '.join(sorted(map(str, extra)))[:200]}"
    if whole_seconds(d.get("default")) is None:
        return None, f"default must be a whole number of seconds from {MIN_INTERVAL} to {MAX_INTERVAL}"
    ms = d.get("machines", {})
    if ms is None:
        ms = {}
    if not isinstance(ms, dict):
        return None, "machines must be an object of machine name to seconds"
    out = {}
    for m, v in ms.items():
        if m not in MACHINES:
            return None, f"unknown machine {str(m)[:40]!r}; known: {', '.join(MACHINES)}"
        if v is None:
            continue                              # null: no override, the machine uses the default
        if whole_seconds(v) is None:
            return None, f"{m} must be a whole number of seconds from {MIN_INTERVAL} to {MAX_INTERVAL}"
        out[m] = v
    return {"default": d["default"], "machines": {m: out[m] for m in MACHINES if m in out}}, None


def save_settings(s):
    save_json("settings.json", s)


def _id(v, n=MAX_ID_LEN):
    """v when it is a usable id: a non-empty string of at most n printable characters."""
    return v if isinstance(v, str) and 0 < len(v) <= n and v.isprintable() else None


def _panels(v):
    if not isinstance(v, list) or len(v) > MAX_IDS or any(_id(x) is None for x in v):
        return None, f"panels must be a list of at most {MAX_IDS} panel ids"
    return list(dict.fromkeys(v)), None


def _pos(v, change=False):
    """{id: [column, row, width, height]}: whole numbers, columns 0-7, widths and heights 1-8, rows below MAX_ROW.
    In a change (PATCH) a place may be null, which removes that panel's place, and the whole value may be null, which
    removes every place of the view."""
    why = f"pos must be an object of panel id to [column, row, width, height] (columns 0-{MAX_GRID - 1}, sizes 1-{MAX_GRID})"
    if change and v is None:
        return None, None
    if not isinstance(v, dict) or len(v) > MAX_IDS:
        return None, why
    for k, r in v.items():
        if change and r is None and _id(k) is not None:
            continue
        if _id(k) is None or not isinstance(r, list) or len(r) != 4 or any(type(n) is not int for n in r):
            return None, why
        x, y, w, h = r
        if not (0 <= x and x + w <= MAX_GRID and 0 <= y < MAX_ROW and 1 <= w <= MAX_GRID and 1 <= h <= MAX_GRID):
            return None, why
    return {k: (None if r is None else list(r)) for k, r in v.items()}, None


def _grid(v):
    if v == "auto":
        return v, None
    if isinstance(v, list) and len(v) == 2 and all(type(n) is int and 1 <= n <= MAX_GRID for n in v):
        return list(v), None
    return None, f'grid must be "auto" or [columns, rows], each 1-{MAX_GRID}'


def _combine(v):
    return (v, None) if isinstance(v, bool) else (None, "combine must be true or false")


VIEW_FIELDS = {"panels": None, "pos": _pos, "grid": _grid, "combine": _combine}   # _panels is defined above


def _plots(d):
    w, hide = d.get("w", {}), d.get("hide", [])
    if not isinstance(w, dict) or len(w) > MAX_PARTS or any(_id(k, MAX_KIND_LEN) is None or number(x) is None or not 0.01 <= x <= 100 for k, x in w.items()):
        return None, "w must be an object of plot name to a weight from 0.01 to 100"
    if not isinstance(hide, list) or len(hide) > MAX_PARTS or any(_id(x, MAX_KIND_LEN) is None for x in hide):
        return None, "hide must be a list of plot names"
    return {"w": {k: float(x) for k, x in w.items()}, "hide": list(dict.fromkeys(hide))}, None


def _view_field(f, v):
    return (_panels if f == "panels" else VIEW_FIELDS[f])(v)


def _views(views):
    """({view: {field: value}}, None) for valid whole views, else (None, why)."""
    out = {}
    for v, x in views.items():
        if v not in VIEWS or not isinstance(x, dict) or set(x) - set(VIEW_FIELDS):
            return None, f"views must map one of {', '.join(VIEWS)} to {{{', '.join(VIEW_FIELDS)}}}"
        out[v] = {}
        for f in VIEW_FIELDS:
            if f in x:
                val, why = _view_field(f, x[f])
                if why:
                    return None, why
                out[v][f] = val
    return out, None


def _layout_doc(d):
    """(layout, None) for a valid whole layout, else (None, why)."""
    if not isinstance(d, dict) or set(d) - {"views", "plots", "compact"}:
        return None, 'the layout must be an object with "views", "plots" and "compact"'
    views, plots = d.get("views", {}), d.get("plots", {})
    if not isinstance(views, dict) or not isinstance(plots, dict) or len(plots) > MAX_PARTS:
        return None, "views and plots must be objects"
    out = {"views": {}, "plots": {}, "compact": d.get("compact", False)}
    if not isinstance(out["compact"], bool):
        return None, "compact must be true or false"
    vs, why = _views(views)
    if why:
        return None, why
    out["views"] = vs
    for k, x in plots.items():
        if _id(k, MAX_KIND_LEN) is None or not isinstance(x, dict) or set(x) - {"w", "hide"}:
            return None, "plots must map a kind of panel to {w, hide}"
        px, why = _plots(x)
        if why:
            return None, why
        out["plots"][k] = px
    return out, None


def layout_readable() -> bool:
    """True when there is no layout file yet, or the one there is a valid layout."""
    path = os.path.join(STATE_DIR, "layout.json")
    if not os.path.exists(path):
        return True
    try:
        with open(path, encoding="utf-8") as fh:
            return _layout_doc(json.loads(fh.read(MAX_LAYOUT_FILE + 1), parse_constant=_no_constants))[1] is None
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return False


def load_layout():
    """The stored layout, cleaned the way a write is checked; {"stored": False} and an empty layout when there is none
    or it cannot be read."""
    try:
        with open(os.path.join(STATE_DIR, "layout.json"), encoding="utf-8") as fh:
            d = json.loads(fh.read(MAX_LAYOUT_FILE + 1), parse_constant=_no_constants)
        out, why = _layout_doc(d)
        if not why:
            return {**out, "stored": True}
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        pass
    # a file that exists but cannot be read counts as stored: a browser must never create the layout over it
    return {"views": {}, "plots": {}, "compact": False, "stored": os.path.exists(os.path.join(STATE_DIR, "layout.json"))}


def parse_layout_put(body: bytes):
    try:
        d = json.loads(body, parse_constant=_no_constants)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, "the body is not JSON"
    return _layout_doc(d)


def parse_layout_change(body: bytes):
    """(change, None) for a valid PATCH body, else (None, why). Each change sets one part of the layout."""
    try:
        d = json.loads(body, parse_constant=_no_constants)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, "the body is not JSON"
    if not isinstance(d, dict):
        return None, "the body must be a JSON object"
    keys = set(d)
    if len(keys) == 2 and "view" in keys and (keys - {"view"}) <= set(VIEW_FIELDS):
        if d["view"] not in VIEWS:
            return None, f"view must be one of {', '.join(VIEWS)}"
        (f,) = keys - {"view"}
        v, why = _pos(d[f], change=True) if f == "pos" else _view_field(f, d[f])
        return (None, why) if why else ({"view": d["view"], f: v}, None)
    if "plots" in keys and keys <= {"plots", "w", "hide"}:
        if _id(d["plots"], MAX_KIND_LEN) is None:
            return None, "plots must name a kind of panel"
        v, why = _plots(d)
        return (None, why) if why else ({"plots": d["plots"], **v}, None)
    if keys == {"compact"}:
        return (d, None) if isinstance(d["compact"], bool) else (None, "compact must be true or false")
    if keys == {"views"}:   # whole views replaced at once (a layout copied to other machines, or its undo)
        if not isinstance(d["views"], dict) or not d["views"]:
            return None, "views must be an object of at least one view"
        v, why = _views(d["views"])
        return (None, why) if why else ({"views": v}, None)
    return None, 'the body must set one part: {"view", "panels"}, {"view", "pos"}, {"view", "grid"}, {"view", "combine"}, {"plots", "w", "hide"}, {"compact"} or {"views"}'


def apply_layout_change(old, c):
    s = {"views": {k: dict(v) for k, v in old["views"].items()}, "plots": dict(old["plots"]), "compact": old["compact"]}
    if "views" in c:
        s["views"].update(c["views"])
    elif "view" in c:
        (f,) = set(c) - {"view"}
        x = s["views"].setdefault(c["view"], {})
        if f == "pos":   # only the places sent change, so two browsers moving different panels never undo each other
            x["pos"] = {} if c["pos"] is None else {k: r for k, r in {**x.get("pos", {}), **c["pos"]}.items() if r is not None}
        else:
            x[f] = c[f]
    elif "plots" in c:
        if not c["w"] and not c["hide"]:
            s["plots"].pop(c["plots"], None)
        else:
            s["plots"][c["plots"]] = {"w": c["w"], "hide": c["hide"]}
    else:
        s["compact"] = c["compact"]
    return s


def save_json(name, obj):
    body = json.dumps(obj, separators=(",", ":"), allow_nan=False)
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix="." + name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(tmp, 0o644)
        os.replace(tmp, os.path.join(STATE_DIR, name))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def now_snapshot(now=None, procs=()):
    """/api/now: each machine's now file, its set interval and the interval it reports running at. A machine's process
    list (`processes`, about 60 KB) is sent only when the page asks for that machine (procs), so the reply stays small
    when the page polls every second."""
    now = time.time() if now is None else now
    s = load_settings()
    out = []
    for m in MACHINES:
        e = read_machine(m, now, "now")
        if e["data"] and m not in procs and "processes" in e["data"]:
            e["data"] = {k: v for k, v in e["data"].items() if k != "processes"}   # never mutate the cached copy
        d = e["data"] or {}
        running0 = number(d.get("interval_s"))
        if e["state"] == "stale" and running0 is not None and e["age_s"] is not None and e["age_s"] <= 2 * min(running0, MAX_INTERVAL) + 5:
            e["state"] = "live"
        e["set_s"] = s["machines"].get(m, s["default"])
        running = number(d.get("interval_s"))
        e["running_s"] = running if running is not None and MIN_INTERVAL <= running <= MAX_INTERVAL else None
        out.append(e)
    return {"now": now, "live_s": LIVE_S, "machines": out}


# The addresses the page is opened at. A write must come from one of them: comparing Origin with Host alone would let a
# page on another name that resolves to this server (DNS rebinding) pass, and tailscale serve may rewrite Host.
PAGE_ORIGINS = CONFIG["hub"]["page_origins"]


def same_origin(headers, port=PORT) -> bool:
    """False when the request comes from another site: a Sec-Fetch-Site other than same-origin, or an Origin that is not
    one of the page's own addresses (PAGE_ORIGINS, or this server on 127.0.0.1/localhost). A request without either
    header (curl on the hub) is allowed."""
    site = headers.get("Sec-Fetch-Site")
    if site is not None and site not in ("same-origin", "none"):
        return False
    origin = headers.get("Origin")
    if origin is None:
        return True
    own = set(PAGE_ORIGINS) | {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    return origin.strip().lower().rstrip("/") in own


def own_host(headers, port=PORT) -> bool:
    """False unless the Host header names this page: 127.0.0.1, localhost or [::1] (at any port: an ssh tunnel moves the
    port), or the host of a PAGE_ORIGINS entry (with or without its port). Refusing other names stops a DNS-rebinding page
    in the owner's browser from reading the machines' data through a name of its own that points at this server."""
    host = (headers.get("Host") or "").strip().lower()
    if not host or any(c in host for c in "@/\\?# "):
        return False
    try:
        name = urllib.parse.urlsplit("//" + host).hostname or ""
    except ValueError:
        return False
    if name in ("127.0.0.1", "localhost", "::1"):
        return True
    own = set()
    for o in PAGE_ORIGINS:
        u = urllib.parse.urlsplit(o)
        if u.hostname:
            own |= {u.netloc.lower(), u.hostname.lower()}
    return host in own


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "raven"
    timeout = 15                                   # a client that stalls mid-request is dropped, not kept as a thread
    sys_version = ""

    def _send(self, code, body, ctype, cache="no-store"):
        gz = "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) > 1024
        if gz:
            body = gzip.compress(body, 5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj):
        return self._send(code, json.dumps(obj, separators=(",", ":"), allow_nan=False).encode(), "application/json")

    def do_GET(self):
        if not own_host(self.headers, self.server.server_port):
            return self._send(421, b"this page answers only to its own address\n", "text/plain; charset=utf-8")
        path, _, query = self.path.split("#", 1)[0].partition("?")
        if path == "/api/machines":
            return self._json(200, snapshot())
        if path == "/api/now":
            try:
                q = ",".join(urllib.parse.parse_qs(query, max_num_fields=10).get("procs", []))
            except ValueError:
                return self._json(400, {"error": "too many query fields"})
            return self._json(200, now_snapshot(procs=tuple(m for m in q.split(",") if m in MACHINES)))
        if path == "/api/settings":
            return self._json(200, settings_reply(load_settings()))
        if path == "/api/layout":
            return self._json(200, load_layout())
        if path == "/config.js":
            return self._send(200, PAGE_CONFIG, "text/javascript; charset=utf-8", cache="no-cache")
        if path in STATIC:
            fname, ctype = STATIC[path]
            try:
                body = (STATIC_DIR / fname).read_bytes()
            except OSError:
                return self._send(500, b"missing page file\n", "text/plain; charset=utf-8")
            return self._send(200, body, ctype, cache="no-cache")
        return self._send(404, b"not found\n", "text/plain; charset=utf-8")

    do_HEAD = do_GET

    def do_PUT(self):
        return self._write({"/api/settings": (parse_settings, lambda old, s: s), "/api/layout": (parse_layout_put, lambda old, s: s)})

    def do_PATCH(self):
        return self._write({"/api/settings": (parse_change, apply_change), "/api/layout": (parse_layout_change, apply_layout_change)})

    # path -> (load, save, reply, body limit, what it is called in an error)
    STORES = {
        "/api/settings": (lambda: load_settings(), save_settings, lambda: settings_reply(load_settings()), MAX_BODY, "settings"),
        "/api/layout": (lambda: {k: v for k, v in load_layout().items() if k != "stored"}, lambda s: save_json("layout.json", s),
                        lambda: load_layout(), MAX_LAYOUT, "layout"),
    }

    def _write(self, routes):
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path not in routes:
            return self.do_POST()
        parse, merge = routes[path]
        load, save, reply, limit, what = self.STORES[path]
        if not own_host(self.headers, self.server.server_port):
            return self._json(421, {"error": "this page answers only to its own address"})
        if not same_origin(self.headers, self.server.server_port):
            return self._json(403, {"error": f"the {what} can only be changed from this page"})
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return self._json(400, {"error": "Content-Type must be application/json"})
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._json(400, {"error": "Content-Length is required"})
        if n < 0 or n > limit:
            return self._json(400, {"error": f"the body must be at most {limit} bytes"})
        body = self.rfile.read(n)
        if len(body) != n:
            return self._json(400, {"error": "the body ended early"})
        c, why = parse(body)
        if why:
            return self._json(400, {"error": why})
        create = path == "/api/layout" and self.command == "PUT" and "create=1" in self.path.partition("?")[2].split("&")
        try:
            with _settings_lock:
                if create and os.path.exists(os.path.join(STATE_DIR, "layout.json")):
                    return self._json(409, {"error": "the layout already exists"})
                if path == "/api/layout" and self.command == "PATCH" and not layout_readable():
                    return self._json(409, {"error": "the stored layout cannot be read; it was left as it is"})
                new = merge(load(), c)
                if path == "/api/layout":
                    new, why = _layout_doc(new)          # the merged layout must still be a valid one (limits included)
                    if why:
                        return self._json(400, {"error": why})
                    if len(json.dumps(new, separators=(",", ":"))) > MAX_LAYOUT_FILE:
                        return self._json(400, {"error": f"the layout would be larger than {MAX_LAYOUT_FILE // 1024} KB"})
                save(new)
        except OSError as e:
            return self._json(500, {"error": f"the {what} could not be saved ({e.strerror})"})
        return self._json(200, reply())

    def do_POST(self):
        self._send(405, b"read-only\n", "text/plain; charset=utf-8")

    do_DELETE = do_POST

    def log_request(self, code="-", size="-"):
        # the page polls /api/now up to once a second: log only writes and failures, not every successful read
        c = getattr(code, "value", code)
        if self.command in ("GET", "HEAD") and str(c).startswith(("2", "3")):
            return
        super().log_request(code, size)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))


def main():
    httpd = http.server.ThreadingHTTPServer((HOST, PORT), Handler)
    httpd.daemon_threads = True
    print(f"machine-monitor page on http://{HOST}:{PORT}/, state from {STATE_DIR}", file=sys.stderr, flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
