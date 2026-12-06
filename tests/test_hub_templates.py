"""The hub's systemd unit and tmpfiles entry are templates filled from raven.toml by hub/install-hub.sh."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]
FILL = re.search(r"^fill\(\) \{ (.*); \}$", (ROOT / "hub/install-hub.sh").read_text(), re.M).group(1)


def fill(name, user="raven", d="/srv/raven-test", port="18120", protect="true"):
    script = f'U={user}; DIR={d}; PORT={port}; PROTECT_HOME={protect}; set -- "$0"; {FILL}'
    return subprocess.run(["bash", "-c", script, str(ROOT / "site" / name)], capture_output=True, text=True, check=True).stdout


def test_templates_name_no_machine_of_ours():
    for name in ("machine-monitor-page.service.in", "machine-monitor-page.tmpfiles.in"):
        text = (ROOT / "site" / name).read_text()
        assert "/srv/" not in text and "@USER@" in text   # the hub user and folder come from raven.toml


def test_filled_unit_and_tmpfiles():
    unit = fill("machine-monitor-page.service.in")
    assert "@" not in unit and "#T " not in unit
    assert "User=raven\n" in unit and "ExecStart=/usr/bin/python3 /srv/raven-test/site/server.py\n" in unit
    assert "ReadWritePaths=/srv/raven-test/state\n" in unit and "ProtectHome=true\n" in unit and "127.0.0.1:18120" in unit
    tmp = fill("machine-monitor-page.tmpfiles.in")
    assert tmp.splitlines()[-1] == "d /run/machine-monitor-page 0755 raven raven -" and "@" not in tmp


def test_install_hub_picks_protect_home_for_a_folder_under_home():
    text = (ROOT / "hub/install-hub.sh").read_text()
    assert 'case "$DIR" in /home/*) PROTECT_HOME=read-only' in text
