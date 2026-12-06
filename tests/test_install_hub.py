"""hub/install-hub.sh and hub/rollback-hub.sh, run as the current user with stub root-only commands.
RAVEN_SYSROOT stands in for / (the unit, tmpfiles entry and rollback script); hub.dir is a temp folder."""
import getpass
import os
import re
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
ME = getpass.getuser()
STUBS = {
    "id": f'case "$*" in "-u") echo 0;; *) exec /usr/bin/id "$@";; esac',
    "sudo": '[ "$1" = -u ] && shift 2; [ -n "${FAIL_CHECK:-}" ] && [ "$3" = check ] && exit 1; exec "$@"',
    "install": 'a=(); s=0; for x in "$@"; do if [ $s = 1 ]; then s=0; continue; fi; case "$x" in -o|-g) s=1;; *) a+=("$x");; esac; done; '
               'exec /usr/bin/install "${a[@]}"',
    "chown": "exit 0",
    "systemctl": 'echo "systemctl $*" >> "$CALLS"; [ "$1" = is-active ] && exit 1; [ "$1" = show ] && { echo 0; exit 0; }; '
                 '[ "$1" = restart ] && [ -n "${FAIL_RESTART:-}" ] && [ -f "$FAIL_RESTART" ] && exit 1; exit 0',
    "systemd-tmpfiles": "exit 0",
    "journalctl": "exit 0",
    "curl": 'exit "${CURL_RC:-0}"',
    "pkill": "exit 0",
}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def hub(tmp_path):
    stub = tmp_path / "stubs"
    stub.mkdir()
    for name, body in STUBS.items():
        (stub / name).write_text("#!/bin/bash\n" + body + "\n")
        (stub / name).chmod(0o755)
    sysroot = tmp_path / "sys"
    for d in ("etc/systemd/system", "etc/tmpfiles.d", "usr/local/sbin"):
        (sysroot / d).mkdir(parents=True)
    d = tmp_path / "hubdir"
    conf = tmp_path / "raven.toml"
    text = (ROOT / "raven.test.toml").read_text()
    text = text.replace('user = "raven"', f'user = "{ME}"').replace('dir = "/srv/raven-test"', f'dir = "{d}"')
    conf.write_text(text + f"\n")
    port = free_port()
    conf.write_text(conf.read_text().replace("[hub]\n", f"[hub]\npage_port = {port}\n", 1))
    env = {**os.environ, "PATH": f"{stub}:{os.environ['PATH']}", "RAVEN_CONFIG": str(conf), "RAVEN_SYSROOT": str(sysroot),
           "CALLS": str(tmp_path / "calls.log")}

    def run(**extra):
        return subprocess.run(["bash", str(ROOT / "hub/install-hub.sh")], env={**env, **extra}, capture_output=True, text=True)
    return {"run": run, "dir": d, "sys": sysroot, "conf": conf, "env": env}


def test_raven_test_toml_has_the_fields_the_fixture_rewrites():
    t = (ROOT / "raven.test.toml").read_text()
    assert 'user = "raven"' in t and 'dir = "/srv/raven-test"' in t


def test_a_fresh_install_and_an_update_keep_the_previous_version(hub):
    r = hub["run"]()
    assert r.returncode == 0, r.stdout + r.stderr
    d = hub["dir"]
    assert (d / "site/server.py").is_file() and (d / "bin/mm-in.py").is_file() and (d / "state").is_dir()
    assert oct((d / "raven.toml").stat().st_mode & 0o777) == "0o640"
    unit = (hub["sys"] / "etc/systemd/system/machine-monitor-page.service").read_text()
    assert f"User={ME}\n" in unit and f"ExecStart=/usr/bin/python3 {d}/site/server.py" in unit and "@" not in unit
    assert (hub["sys"] / "usr/local/sbin/raven-rollback-hub").is_file()
    assert not list(d.glob(".stage-*"))                       # the staging folder is removed
    (d / "site/marker").write_text("old site")
    (d / "state/settings.json").write_text("{}")
    r = hub["run"]()
    assert r.returncode == 0, r.stdout + r.stderr
    prevs = sorted(d.glob("prev-*"))
    assert prevs and (prevs[-1] / "site/marker").read_text() == "old site"
    assert (prevs[-1] / "raven.toml").is_file() and (prevs[-1] / "etc/machine-monitor-page.service").is_file()
    assert not (d / "site/marker").exists() and (d / "state/settings.json").read_text() == "{}"


def test_a_config_that_does_not_load_changes_nothing(hub):
    assert hub["run"]().returncode == 0
    d = hub["dir"]
    before = {p: p.read_bytes() for p in (d / "raven.toml", d / "bin/mm-in.py", d / "site/server.py")}
    n_prev = len(list(d.glob("prev-*")))
    r = hub["run"](FAIL_CHECK="1")
    assert r.returncode == 1 and "nothing changed" in r.stdout
    assert {p: p.read_bytes() for p in before} == before and len(list(d.glob("prev-*"))) == n_prev
    assert not list(d.glob(".stage-*"))


def test_a_page_that_does_not_answer_is_rolled_back(hub):
    assert hub["run"]().returncode == 0
    d = hub["dir"]
    (d / "site/marker").write_text("working site")
    r = hub["run"](CURL_RC="7")
    assert r.returncode == 1 and "putting the previous version back" in r.stdout and "rolled back" in r.stdout, r.stdout + r.stderr
    assert (d / "site/marker").read_text() == "working site"          # the old site is live again
    assert list(d.glob("rolled-back-*"))


@pytest.mark.parametrize("bad", ["/etc/raven", "/usr/local/raven", "/var/lib", "/srv"])
def test_system_folders_are_refused(hub, bad):
    hub["conf"].write_text(hub["conf"].read_text().replace(f'dir = "{hub["dir"]}"', f'dir = "{bad}"'))
    r = hub["run"]()
    assert r.returncode == 2 and "system folder" in r.stdout


def test_a_folder_owned_by_someone_else_is_refused(hub):
    hub["conf"].write_text(hub["conf"].read_text().replace(f'dir = "{hub["dir"]}"', 'dir = "/var/tmp"'))
    if os.stat("/var/tmp").st_uid == os.getuid():
        pytest.skip("/var/tmp is ours here")
    r = hub["run"]()
    assert r.returncode == 2 and "not owned by" in r.stdout


def test_a_failed_restart_is_rolled_back_too(hub, tmp_path):
    assert hub["run"]().returncode == 0
    d = hub["dir"]
    (d / "site/marker").write_text("working site")
    flag = tmp_path / "fail"
    flag.write_text("1")
    r = hub["run"](FAIL_RESTART=str(flag))
    flag.unlink()            # the rollback's own restart works
    assert r.returncode != 0 and "putting the previous version back" in r.stdout, r.stdout + r.stderr
    assert (d / "site/marker").read_text() == "working site"


def test_the_kept_version_is_private_to_the_installer(hub):
    assert hub["run"]().returncode == 0 and hub["run"]().returncode == 0
    p = sorted(hub["dir"].glob("prev-*"))[-1]
    assert oct(p.stat().st_mode & 0o777) == "0o700" and oct((p / "etc").stat().st_mode & 0o777) == "0o700"


def test_a_port_held_by_another_program_is_refused(hub):
    port = int(re.search(r"page_port = (\d+)", hub["conf"].read_text()).group(1))
    s = socket.socket()
    s.bind(("127.0.0.1", port))
    s.listen()
    try:
        r = hub["run"]()
    finally:
        s.close()
    assert r.returncode == 2 and "already in use" in r.stdout


def test_a_users_home_folder_is_refused(hub):
    home = os.path.expanduser("~")
    hub["conf"].write_text(hub["conf"].read_text().replace(f'dir = "{hub["dir"]}"', f'dir = "{home}"'))
    r = hub["run"]()
    assert r.returncode == 2 and "home folder" in r.stdout
