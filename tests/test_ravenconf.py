"""raven.toml checks (ravenconf.py): what is accepted, what is refused, and the shell form the install scripts eval."""
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ravenconf  # noqa: E402

FP = "SHA256:" + "A" * 43


def base(**hub):
    h = {"name": "hub", "address": "100.64.0.1", "user": "raven", "dir": "/srv/raven", "host_key": FP,
         "page_origins": ["https://hub.example.ts.net:8458"], **hub}
    return {"hub": h, "machines": [{"id": "desktop", "label": "Desktop", "away_note": "Off."}, {"id": "hub"}],
            "privacy": {"redact": []}}


def test_the_shipped_example_and_the_private_config_are_valid():
    for f in ("raven.example.toml", "raven.toml", "raven.test.toml"):
        if (ROOT / f).exists():
            ravenconf.load(str(ROOT / f))


def test_defaults_and_colors():
    c = ravenconf.parse(base(machine="hub"))
    assert c["hub"]["ssh"] == "raven@100.64.0.1" and c["hub"]["page_port"] == 18120 and c["privacy"] == {"redact": [], "containers": []}
    d = base(); d["privacy"] = {"redact": [["My  Files", "Private"]]}
    assert ravenconf.parse(d)["privacy"]["redact"] == [["my files", "private"]]
    assert c["machines"][1] == {"id": "hub", "label": "hub", "away_note": "", "color": 1}
    six = base(); six["machines"] = [{"id": f"m{i}"} for i in range(6)]
    assert [m["color"] for m in ravenconf.parse(six)["machines"]] == [0, 1, 2, 3, 4, 0]


@pytest.mark.parametrize("change, why", [
    (lambda d: d.pop("hub"), "[hub] is missing"),
    (lambda d: d["hub"].update(address="a b;rm"), "hub.address"),
    (lambda d: d["hub"].update(user="Root!"), "hub.user"),
    (lambda d: d["hub"].update(dir="relative/path"), "hub.dir"),
    (lambda d: d["hub"].update(dir="/srv/x; touch /tmp/PWNED; echo"), "hub.dir"),
    (lambda d: d["hub"].update(dir="/a b"), "hub.dir"),
    (lambda d: d["hub"].update(dir='/a"b'), "hub.dir"),
    (lambda d: d["hub"].update(dir="/srv/../etc"), "hub.dir"),
    (lambda d: d["hub"].update(dir="/"), "hub.dir"),
    (lambda d: d["hub"].update(dir="//"), "hub.dir"),
    (lambda d: d["hub"].update(dir="/a//b"), "hub.dir"),
    (lambda d: d["hub"].update(dir="/a/."), "hub.dir"),
    (lambda d: d["hub"].update(dir="/a/"), "hub.dir"),
    (lambda d: d["hub"].update(address="-oProxyCommand=x"), "hub.address"),
    (lambda d: d["hub"].update(ssh="-oProxyCommand=x"), "hub.ssh"),
    (lambda d: d["hub"].update(machine=["a"]), "hub.machine"),
    (lambda d: d["hub"].update(machine=0), "hub.machine"),
    (lambda d: d["hub"].update(page_port=80), "hub.page_port"),
    (lambda d: d["hub"].update(page_port=True), "hub.page_port"),
    (lambda d: d["hub"].pop("page_origins"), "hub.page_origins"),
    (lambda d: d["hub"].update(page_origins=[]), "hub.page_origins"),
    (lambda d: d.pop("privacy"), "[privacy] redact"),
    (lambda d: d.update(privacy={}), "[privacy] redact"),
    (lambda d: d.update(privacy={"redact": [["a\\b"]]}), "[privacy] redact"),
    (lambda d: d.update(privacy={"redact": [["it's"]]}), "[privacy] redact"),
    (lambda d: d["machines"].append({"id": "settings"}), "reserved"),
    (lambda d: d["machines"].append({"id": "layout"}), "reserved"),
    (lambda d: d["hub"].update(host_key="SHA256:short"), "hub.host_key"),
    (lambda d: d["hub"].update(ssh="host; rm -rf /"), "hub.ssh"),
    (lambda d: d["hub"].update(page_origins=["https://x.example/path"]), "hub.page_origins"),
    (lambda d: d["hub"].update(machine="nope"), "hub.machine"),
    (lambda d: d.update(machines=[]), "at least one"),
    (lambda d: d["machines"].append({"id": "desktop"}), "used twice"),
    (lambda d: d["machines"].append({"id": "overview"}), "reserved"),
    (lambda d: d["machines"].append({"id": "Bad_Name"}), "machines[2].id"),
    (lambda d: d["machines"].append({"id": "x", "label": "a\nb"}), "machines[2].label"),
    (lambda d: d.update(privacy={"redact": ["flat"]}), "[privacy] redact"),
    (lambda d: d.update(privacy={"redact": [[]]}), "[privacy] redact"),
    (lambda d: d.update(privacy={"redact": [["ok", ""]]}), "[privacy] redact"),
])
def test_refuses(change, why):
    d = base(); change(d)
    with pytest.raises(ravenconf.ConfigError, match=__import__("re").escape(why)):
        ravenconf.parse(d)


def test_shell_output_round_trips_through_bash(tmp_path):
    f = tmp_path / "raven.toml"
    f.write_text((ROOT / "raven.example.toml").read_text())
    out = subprocess.run([sys.executable, str(ROOT / "ravenconf.py"), "shell", str(f)], capture_output=True, text=True, check=True).stdout
    got = subprocess.run(["bash", "-c", out + 'printf "%s|%s|%s" "$RAVEN_HUB_SSH" "$RAVEN_HUB_DIR" "$RAVEN_MACHINES"'],
                         capture_output=True, text=True, check=True).stdout
    assert got == "raven@100.64.0.1|/srv/raven|desktop server1 hub"


def test_missing_file_and_bad_toml_are_refused(tmp_path):
    with pytest.raises(ravenconf.ConfigError, match="no config file"):
        ravenconf.load(str(tmp_path / "none.toml"))
    (tmp_path / "bad.toml").write_text("[hub\n")
    with pytest.raises(ravenconf.ConfigError, match="bad.toml"):
        ravenconf.load(str(tmp_path / "bad.toml"))
    r = subprocess.run([sys.executable, str(ROOT / "ravenconf.py"), "check", str(tmp_path / "bad.toml")], capture_output=True, text=True)
    assert r.returncode == 1 and r.stderr.startswith("REFUSE")


def test_private_containers():
    d = base(); d["privacy"] = {"redact": [], "containers": ["Media-Box", "vault"]}
    assert ravenconf.parse(d)["privacy"]["containers"] == ["media-box", "vault"]
    for bad in ("vault", ["a b"], ["x;y"], [""], [1]):
        d["privacy"]["containers"] = bad
        with pytest.raises(ravenconf.ConfigError):
            ravenconf.parse(d)


def test_redactor_matches_every_word_with_separators():
    d = base(); d["privacy"] = {"redact": [["my files", "private"], ["vault-app"]]}
    private = ravenconf.redactor(ravenconf.parse(d))
    assert private("cp /data/My%20Files/x /private/y")
    assert private("cp /data/my\\ files/x", "/srv/PRIVATE")       # words may come from the command line and the folder
    assert private("run --dir=/x/my_files/private")
    assert private("/opt/vault-app/bin/server") and private("/opt/vault_app") and private("/opt/VaultApp")
    assert not private("cp /data/my files/x")                     # one word of two is not enough
    assert not private(None, "") and not ravenconf.redactor(ravenconf.parse(base()))("anything private")
