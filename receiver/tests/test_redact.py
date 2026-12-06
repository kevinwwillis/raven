"""The hub repeats the collector's redaction: a command line holding every word of an entry in raven.toml's
[privacy] redact list is never stored. These tests use raven.test.toml's list."""
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("mm_in_redact", Path(__file__).parents[1] / "mm-in.py")
mm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mm)


def row(cmd, name=None, **kw):
    return {"pid": 7, "user": "u", "name": name or cmd.split(" ")[0].rsplit("/", 1)[-1], "cmd": cmd, "redacted": False, **kw}


def test_the_list_comes_from_the_config():
    assert mm.CONFIG["privacy"]["redact"] == [["secret project", "plans"], ["vault-app"], ["vault", "rsync"]]


def test_matching_command_lines_are_cut_to_the_program_name_in_both_lists():
    d = {"processes": {"cpu": [row("/usr/lib/vault-rsync/rsync -i /data/x.tar"), row("python3 fit.py"),
                               row("cp /data/Secret Project/plans/a.pdf /tmp", name="cp")],
                       "gpu": [row("/opt/vault-app/bin/vault-app --serve", name="vault-app")]}}
    mm.redact_processes(d)
    cpu, gpu = d["processes"]["cpu"], d["processes"]["gpu"]
    assert (cpu[0]["cmd"], cpu[0]["redacted"]) == ("rsync", True)
    assert (cpu[1]["cmd"], cpu[1]["redacted"]) == ("python3 fit.py", False)
    assert (cpu[2]["cmd"], cpu[2]["redacted"]) == ("cp", True)
    assert gpu[0]["cmd"] == "vault-app" and gpu[0]["redacted"]          # a service's name, no arguments
    assert all("project" not in r["cmd"].lower() for r in cpu + gpu)


def test_one_word_of_an_entry_alone_is_not_enough():
    d = {"processes": {"cpu": [row("cat plans.txt", name="cat"), row("vlc vault.mkv", name="vlc")], "gpu": []}}
    mm.redact_processes(d)
    assert [r["redacted"] for r in d["processes"]["cpu"]] == [False, False]


def test_odd_spellings_of_a_phrase_are_caught():
    for cmd in ["locate /data/Secret%20Project plans", "cp X:\\Secret project\\plans\\a.pdf .", "ls 'Secret project' plans",
                "ls /data/secret_project/plans", "ls /data/SECRET-PROJECT/plans"]:
        d = {"processes": {"cpu": [row(cmd, name="x")], "gpu": []}}
        mm.redact_processes(d)
        assert d["processes"]["cpu"][0] == {**row(cmd, name="x"), "cmd": "x", "redacted": True}, cmd


def test_escaped_spaces_are_caught_too():
    for sep in ["\\ ", "+", "\t", " ", "\\040", "\\x20", "  "]:
        cmd = f"sh -c ls /home/x/Secret{sep}project/plans/x"
        d = {"processes": {"cpu": [row(cmd, name="sh")], "gpu": []}}
        mm.redact_processes(d)
        assert d["processes"]["cpu"][0]["cmd"] == "sh", sep


def test_a_stored_now_file_never_holds_a_matching_command_line(monkeypatch, tmp_path):
    monkeypatch.setattr(mm, "OUT", str(tmp_path))
    d = {"ts": 1000.0, "processes": {"cpu": [row("/usr/lib/vault-rsync/rsync -i /data/x.tar")], "gpu": None}}
    assert mm.accept("hub-box", "now", json.dumps(d).encode()) is None
    stored = json.loads((tmp_path / "hub-box.now.json").read_text())
    assert stored["processes"]["cpu"][0]["cmd"] == "rsync" and stored["processes"]["cpu"][0]["redacted"] is True


def test_odd_shapes_are_left_alone():
    for d in [{}, {"processes": None}, {"processes": {"cpu": "x", "gpu": [1, None]}}]:
        mm.redact_processes(d)


def test_now_files_go_to_the_tmpfs_folder_when_set(monkeypatch, tmp_path):
    run, state = tmp_path / "run", tmp_path / "state"
    run.mkdir()
    monkeypatch.setattr(mm, "OUT", str(state))
    monkeypatch.setenv("MM_NOW_DIR", str(run))
    assert mm.accept("server1", "now", json.dumps({"ts": 1000.0}).encode()) is None
    assert (run / "server1.now.json").exists() and not (state / "server1.now.json").exists()
    assert mm.accept("server1", "full", json.dumps({"ts": 1000.0}).encode()) is None
    assert (state / "server1.json").exists()
