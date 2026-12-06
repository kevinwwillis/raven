#!/usr/bin/env python3
"""Raven's one config file (raven.toml): the hub (the machine that receives every push and serves the page) and the
machines it shows. Every part reads it through here: the page server, the receiver, and the install scripts (through
`ravenconf.py shell`). Python 3.11+ standard library only.

Where the file is: $RAVEN_CONFIG if set, else raven.toml in the folder above the calling script's folder, which is the
install folder on the hub (site/server.py and bin/mm-in.py both sit one level below it) and the repo root in a checkout.

    python3 ravenconf.py shell [raven.toml]   prints the settings as shell assignments (RAVEN_HUB_ADDRESS=... etc.)
    python3 ravenconf.py check [raven.toml]   checks the file and prints a summary
"""
import os
import re
import shlex
import sys
import tomllib
import urllib.parse

ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
FINGERPRINT = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}$")
# Values that end up in shell commands, ssh arguments, authorized_keys and systemd env files: plain characters only,
# and never a leading dash (it would read as an option).
HOST = re.compile(r"^[A-Za-z0-9._:][A-Za-z0-9._:-]*$")
SSH_DEST = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._@:-]*$")
PATH = re.compile(r"^(/[A-Za-z0-9._-]+)+$")   # at least one component; no empty ones ("//")
RESERVED = {"overview", "settings", "layout"}   # the page's overview tab, and the state files settings.json and layout.json
COLORS = 5            # the page has five machine colors (--m0 .. --m4); more machines reuse them in turn


class ConfigError(Exception):
    pass


def default_path(caller: str | None = None) -> str:
    if os.environ.get("RAVEN_CONFIG"):
        return os.environ["RAVEN_CONFIG"]
    base = os.path.dirname(os.path.abspath(caller or sys.argv[0] or __file__))
    return os.path.join(os.path.dirname(base), "raven.toml")


def _text(d: dict, key: str, where: str, default=None, limit: int = 200) -> str:
    v = d.get(key, default)
    if not isinstance(v, str) or not v.strip() or len(v) > limit or any(ord(c) < 32 for c in v):
        raise ConfigError(f"{where}.{key}: a line of text is required (got {v!r})")
    return v.strip()


def parse(data: dict) -> dict:
    """Check a loaded raven.toml and return it with defaults filled in. Raises ConfigError on anything wrong."""
    hub = data.get("hub")
    if not isinstance(hub, dict):
        raise ConfigError("[hub] is missing")
    out_hub = {
        "name": _text(hub, "name", "hub"),
        "address": _text(hub, "address", "hub"),
        "user": _text(hub, "user", "hub"),
        "dir": _text(hub, "dir", "hub"),
        "host_key": _text(hub, "host_key", "hub"),
        "machine": hub.get("machine", ""),
    }
    if not HOST.match(out_hub["address"]):
        raise ConfigError(f"hub.address: a host name or IP address is required (got {out_hub['address']!r})")
    if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", out_hub["user"]):
        raise ConfigError(f"hub.user: a user name is required (got {out_hub['user']!r})")
    if not PATH.match(out_hub["dir"]) or any(c in (".", "..") for c in out_hub["dir"].split("/")):
        raise ConfigError(f"hub.dir: an absolute path of letters, digits, '.', '_', '-' and '/' is required (got {out_hub['dir']!r})")
    if not FINGERPRINT.match(out_hub["host_key"]):
        raise ConfigError("hub.host_key: the hub's ED25519 host key fingerprint is required, as ssh-keygen -lf prints it "
                          f"(SHA256:...; got {out_hub['host_key']!r})")
    port = hub.get("page_port", 18120)
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ConfigError(f"hub.page_port: a port from 1024 to 65535 is required (got {port!r})")
    out_hub["page_port"] = port
    out_hub["ssh"] = _text(hub, "ssh", "hub", default=f"{out_hub['user']}@{out_hub['address']}")
    if not SSH_DEST.match(out_hub["ssh"]):
        raise ConfigError(f"hub.ssh: an ssh destination such as user@host or a Host alias is required (got {out_hub['ssh']!r})")
    origins = hub.get("page_origins")
    if not isinstance(origins, list) or not origins or not all(isinstance(o, str) and re.match(r"^https?://[^/\s]+$", o.strip().rstrip("/"))
                                                  for o in origins):
        raise ConfigError("hub.page_origins: a list of the page's addresses such as \"https://hub.example.ts.net:8458\" is required "
                          "(the page server refuses settings and layout changes from any other address)")
    out_hub["page_origins"] = [o.strip().lower().rstrip("/") for o in origins]

    machines = data.get("machines")
    if not isinstance(machines, list) or not machines:
        raise ConfigError("at least one [[machines]] entry is required")
    out_m, seen = [], set()
    for i, m in enumerate(machines):
        where = f"machines[{i}]"
        if not isinstance(m, dict):
            raise ConfigError(f"{where}: a table is required")
        mid = m.get("id")
        if not isinstance(mid, str) or not ID.match(mid):
            raise ConfigError(f"{where}.id: lower-case letters, digits and dashes, up to 40, are required (got {mid!r})")
        if mid in seen or mid in RESERVED:
            raise ConfigError(f"{where}.id: {mid!r} is used twice or is reserved")
        seen.add(mid)
        away = m.get("away_note", "")
        if not isinstance(away, str) or len(away) > 200:
            raise ConfigError(f"{where}.away_note: a short line of text is required")
        out_m.append({"id": mid, "label": _text(m, "label", where, default=mid, limit=40), "away_note": away.strip(),
                      "color": len(out_m) % COLORS})
    if not isinstance(out_hub["machine"], str):
        raise ConfigError(f"hub.machine: a machine id is required (got {out_hub['machine']!r})")
    if out_hub["machine"] and out_hub["machine"] not in seen:
        raise ConfigError(f"hub.machine: {out_hub['machine']!r} is not one of the machines")
    # Required, so a hub config that forgot it never silently stores every command line; an empty list is allowed.
    privacy = data.get("privacy")
    redact = privacy.get("redact") if isinstance(privacy, dict) else None
    if not isinstance(redact, list) or not all(
            isinstance(alt, list) and alt and all(isinstance(w, str) and w.strip() and len(w) <= 100 and not re.search(r"[\\'\"]", w)
                                                  for w in alt) for alt in redact):
        raise ConfigError("[privacy] redact: a list of word lists is required, such as [[\"my files\", \"private\"]], or [] for none "
                          "(words without quotes or backslashes)")
    out_p = {"redact": [[" ".join(w.lower().split()) for w in alt] for alt in redact]}
    # Optional: processes inside a container whose name holds one of these words show only their program's name (a container's
    # command line need not say what it serves). Read by the collector, through `docker ps`.
    containers = privacy.get("containers", [])
    if not isinstance(containers, list) or not all(isinstance(w, str) and re.match(r"^[A-Za-z0-9._-]{1,64}$", w) for w in containers):
        raise ConfigError("[privacy] containers: a list of container-name words (letters, digits, '.', '_', '-') is required, or leave it out")
    out_p["containers"] = [w.lower() for w in containers]
    return {"hub": out_hub, "machines": out_m, "privacy": out_p}


def normal_text(text: str) -> str:
    """The text [privacy] redact is matched against: URL-decoded, octal and hex escapes decoded, a backslash before a space
    dropped, other backslashes made slashes, lower-cased, quotes and whitespace runs made one space."""
    t = urllib.parse.unquote_plus(text)
    t = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), t)
    t = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), t)
    t = re.sub(r"\\(?=\s)", "", t).replace("\\", "/").lower()
    return re.sub(r"[\s'\"]+", " ", t)


def redactor(cfg: dict):
    """A function texts -> True when they match [privacy] redact: every word of one entry appears somewhere in them, after
    normal_text, and a space, '-' or '_' in a word also matches any run of other separators ("a%20b", "a\\ b", "a_b", "a-b",
    "ab"). The collector and the receiver both use this one matcher. Matching too much only hides a command line."""
    alts = tuple(tuple(re.compile(r"[^a-z0-9]*".join(map(re.escape, re.split(r"[ _-]+", w)))) for w in alt)
                 for alt in cfg["privacy"]["redact"])

    def private(*texts) -> bool:
        low = normal_text(" ".join(t for t in texts if isinstance(t, str)))
        return any(all(w.search(low) for w in alt) for alt in alts)
    return private


def load(path: str | None = None, caller: str | None = None) -> dict:
    path = path or default_path(caller)
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path}; copy raven.example.toml there and fill it in") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    try:
        return parse(data)
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}") from None


def shell(cfg: dict) -> str:
    h = cfg["hub"]
    pairs = {"RAVEN_HUB_NAME": h["name"], "RAVEN_HUB_ADDRESS": h["address"], "RAVEN_HUB_USER": h["user"],
             "RAVEN_HUB_DIR": h["dir"], "RAVEN_HUB_HOST_KEY": h["host_key"], "RAVEN_HUB_MACHINE": h["machine"], "RAVEN_HUB_SSH": h["ssh"],
             "RAVEN_HUB_PAGE_PORT": str(h["page_port"]),
             "RAVEN_MACHINES": " ".join(m["id"] for m in cfg["machines"])}
    return "".join(f"{k}={shlex.quote(v)}\n" for k, v in pairs.items())


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3) or argv[1] not in ("shell", "check"):
        print(__doc__.strip().split("\n\n")[-1], file=sys.stderr)
        return 2
    try:
        cfg = load(argv[2] if len(argv) == 3 else os.environ.get("RAVEN_CONFIG") or "raven.toml")
    except ConfigError as e:
        print(f"REFUSE {e}", file=sys.stderr)
        return 1
    if argv[1] == "shell":
        sys.stdout.write(shell(cfg))
    else:
        print(f"ok: hub {cfg['hub']['name']} ({cfg['hub']['address']}), machines {', '.join(m['id'] for m in cfg['machines'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
