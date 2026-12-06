import gzip
import importlib.util
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("mm_page", Path(__file__).parents[1] / "server.py")
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)


@pytest.fixture
def state(monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "STATE_DIR", str(tmp_path))
    srv._cache.clear()
    return tmp_path


def put(state, name, received, **extra):
    d = {"schema": 1, "host": "whatever", "ts": received - 5, "machine": name, "received": received,
         "cpu": {"pct": 12.5}, "raw": {"x": 1}, "day": {"t": [1]}, "hist": {"t": [1, 2]}, **extra}
    (state / f"{name}.json").write_text(json.dumps(d))
    return d


def by_name(snap):
    return {m["machine"]: m for m in snap["machines"]}


def test_fixed_machine_list_in_order_and_never_reported(state):
    snap = srv.snapshot(now=1000.0)
    assert [m["machine"] for m in snap["machines"]] == ["desktop", "server1", "server2", "hub-box", "cloud-vm"]
    assert all(m["state"] == "never" and m["data"] is None for m in snap["machines"])
    assert snap["now"] == 1000.0 and snap["live_s"] == 30


def test_live_and_stale_judged_by_received_not_ts(state):
    put(state, "server1", 1000.0 - 10, ts=1)                 # old machine clock, fresh received: live
    put(state, "server2", 1000.0 - 31, ts=999_999)           # machine clock in the future, old received: stale
    put(state, "hub-box", 1000.0 - 30)                    # exactly 30 s: still live
    m = by_name(srv.snapshot(now=1000.0))
    assert (m["server1"]["state"], m["server1"]["age_s"]) == ("live", 10.0)
    assert (m["server2"]["state"], m["server2"]["age_s"]) == ("stale", 31.0)
    assert m["hub-box"]["state"] == "live"


def test_reply_drops_raw_and_day_and_keeps_the_rest(state):
    put(state, "server1", 995.0)
    d = by_name(srv.snapshot(now=1000.0))["server1"]["data"]
    assert "raw" not in d and "day" not in d
    assert d["cpu"] == {"pct": 12.5} and d["hist"] == {"t": [1, 2]} and d["machine"] == "server1"


@pytest.mark.parametrize("body", [
    b'{"ts": 1, "machine": "server1", "received": ',        # cut off
    b"[1, 2, 3]",                                         # not an object
    b'{"ts": 1, "machine": "server1"}',                     # no received
    b'{"ts": "1", "machine": "server1", "received": 5}',    # ts not a number
    b'{"ts": 1, "machine": "server1", "received": NaN}',    # not JSON
    b'{"ts": 1, "machine": "server2", "received": 5}',      # names another machine
    b'\xff\xfe garbage',
])
def test_bad_data(state, body):
    (state / "server1.json").write_bytes(body)
    m = by_name(srv.snapshot(now=1000.0))["server1"]
    assert m["state"] == "bad" and m["data"] is None and m["error"]


def test_infinite_number_makes_only_that_machine_bad(http, state):
    put(state, "server1", time.time())
    (state / "server2.json").write_text(
        '{"ts": 1, "machine": "server2", "received": %f, "cpu": {"pct": 1e999}}' % time.time())
    code, _, body = get(http + "/api/machines")
    assert code == 200
    m = by_name(json.loads(body))
    assert m["server2"]["state"] == "bad" and m["server2"]["data"] is None
    assert m["server1"]["state"] == "live"


def test_too_large_file_is_bad(state, monkeypatch):
    monkeypatch.setattr(srv, "MAX_FILE", 100)
    put(state, "server1", 999.0, pad="x" * 200)
    assert by_name(srv.snapshot(now=1000.0))["server1"]["state"] == "bad"


def test_other_files_in_the_folder_are_never_read(state):
    put(state, "server1", 999.0)
    (state / "evil.json").write_text(json.dumps({"machine": "evil", "ts": 1, "received": 999}))
    (state / ".server1.json.tmp").write_text("{}")
    snap = srv.snapshot(now=1000.0)
    assert {m["machine"] for m in snap["machines"]} == set(srv.MACHINES)
    with pytest.raises(ValueError):
        srv.read_machine("../etc/passwd", 1000.0)


def test_replaced_file_is_read_again(state):
    put(state, "server1", 999.0)
    assert by_name(srv.snapshot(now=1000.0))["server1"]["data"]["cpu"]["pct"] == 12.5
    time.sleep(0.01)
    put(state, "server1", 1009.0, cpu={"pct": 77.0})
    assert by_name(srv.snapshot(now=1010.0))["server1"]["data"]["cpu"]["pct"] == 77.0


@pytest.fixture
def http(state):
    httpd = srv.http.server.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def get_code(url, headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def get(url, headers=None, method="GET"):
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_http_api(http, state):
    put(state, "cloud-vm", time.time() - 2)
    code, h, body = get(http + "/api/machines")
    assert code == 200 and h["Content-Type"] == "application/json" and h["Cache-Control"] == "no-store"
    m = by_name(json.loads(body))
    assert m["cloud-vm"]["state"] == "live" and m["server1"]["state"] == "never"


def test_http_api_gzip(http, state):
    put(state, "server1", time.time(), pad="y" * 5000)
    code, h, body = get(http + "/api/machines?x=1", {"Accept-Encoding": "gzip"})
    assert code == 200 and h["Content-Encoding"] == "gzip"
    assert by_name(json.loads(gzip.decompress(body)))["server1"]["state"] == "live"


def test_http_page_and_static_files(http):
    code, h, body = get(http + "/")
    assert code == 200 and b"<title>Machines</title>" in body and "script-src 'self'" in h["Content-Security-Policy"]
    for path, ctype in [("/app.js", "text/javascript"), ("/common.js", "text/javascript"), ("/base.css", "text/css"), ("/favicon.svg", "image/svg+xml")]:
        code, h, _ = get(http + path)
        assert code == 200 and h["Content-Type"].startswith(ctype)


def test_config_js_names_the_machines_and_hub_from_raven_toml(http):
    code, h, body = get(http + "/config.js")
    assert code == 200 and h["Content-Type"].startswith("text/javascript")
    text = body.decode()
    assert text.startswith("window.RAVEN_CONFIG = ") and text.rstrip().endswith(";")
    cfg = json.loads(text[len("window.RAVEN_CONFIG = "):].rstrip().rstrip(";"))
    assert cfg["hub"] == "hub-box"
    assert [m["id"] for m in cfg["machines"]] == list(srv.MACHINES) == ["desktop", "server1", "server2", "hub-box", "cloud-vm"]
    assert cfg["machines"][0] == {"id": "desktop", "label": "desktop-1", "away_note": "Off, asleep or booted into Windows.", "color": 0}
    assert "address" not in text and "host_key" not in text and "100.64" not in text   # nothing about reaching the hub


@pytest.mark.parametrize("path", ["/server.py", "/../server.py", "/static/app.js", "/server1.json", "/state/server1.json", "/api/machines/server1", "/%2e%2e/server.py"])
def test_http_nothing_else_is_served(http, state, path):
    put(state, "server1", time.time())
    assert get(http + path)[0] == 404


def test_http_is_read_only(http):
    assert get(http + "/api/machines", method="POST")[0] == 405
    assert get(http + "/", method="DELETE")[0] == 405


# ---- /api/now and /api/settings ----

import importlib.util as _ilu

_spec = _ilu.spec_from_file_location("mm_in_for_server_tests", Path(__file__).parents[2] / "receiver" / "mm-in.py")
mm_in = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(mm_in)


def put_now(state, name, received, **extra):
    d = {"schema": 1, "kind": "now", "host": "h", "ts": received - 0.2, "machine": name, "received": received,
         "interval_s": 2, "cpu": {"pct": 40.0}, "raw": {"boot": "b"}, **extra}
    (state / f"{name}.now.json").write_text(json.dumps(d))
    return d


def send(url, body=None, headers=None, method="PUT"):
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    h = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_now_snapshot_judges_by_received_and_reports_set_and_running(state):
    put_now(state, "server2", 998.0)
    put_now(state, "hub-box", 960.0, interval_s=None)
    (state / "settings.json").write_text('{"default": 5, "machines": {"server2": 2}}')
    m = by_name(srv.now_snapshot(now=1000.0))
    assert (m["server2"]["state"], m["server2"]["age_s"], m["server2"]["set_s"], m["server2"]["running_s"]) == ("live", 2.0, 2, 2)
    assert m["server2"]["data"]["cpu"] == {"pct": 40.0} and "raw" not in m["server2"]["data"]
    assert (m["hub-box"]["state"], m["hub-box"]["set_s"], m["hub-box"]["running_s"]) == ("stale", 5, None)
    assert (m["server1"]["state"], m["server1"]["data"], m["server1"]["set_s"]) == ("never", None, 5)   # not upgraded yet


def test_now_file_naming_another_machine_is_bad(state):
    put_now(state, "server1", 999.0, machine="server2")
    assert by_name(srv.now_snapshot(now=1000.0))["server1"]["state"] == "bad"


def test_full_and_now_files_are_cached_apart(state):
    put(state, "server1", 999.0)
    put_now(state, "server1", 999.5)
    assert by_name(srv.snapshot(now=1000.0))["server1"]["data"]["cpu"]["pct"] == 12.5
    assert by_name(srv.now_snapshot(now=1000.0))["server1"]["data"]["cpu"]["pct"] == 40.0


@pytest.mark.parametrize("stored,want_default,want_machines", [
    (None, 10, {}),
    ('{"default": 3, "machines": {"server2": 2, "evil": 5}}', 3, {"server2": 2}),
    ('{"default": 100, "machines": {"server2": 0, "server1": 2.5, "hub-box": true, "desktop": 4.0}}', 60, {"server2": 1, "desktop": 4}),
    ("{broken", 10, {}),
    ("[]", 10, {}),
])
def test_stored_settings_are_read_as_the_receiver_reads_them(state, stored, want_default, want_machines):
    if stored is not None:
        (state / "settings.json").write_text(stored)
    s = srv.load_settings()
    assert s == {"default": want_default, "machines": want_machines}
    mm_in.OUT = str(state)                      # the page and mm-in.py agree on every machine's interval
    os.environ.pop("MM_SETTINGS", None)
    assert all(srv.settings_reply(s)["intervals"][m] == mm_in.interval_for(m) for m in srv.MACHINES)


def test_settings_get_put_round_trip(http, state):
    code, s = send(http + "/api/settings", method="GET")
    assert code == 200 and s["default"] == 10 and s["machines"] == {} and s["intervals"]["server1"] == 10
    assert (s["min_s"], s["max_s"]) == (1, 60)
    code, s = send(http + "/api/settings", {"default": 5, "machines": {"server2": 1, "hub-box": None}})
    assert code == 200 and s["default"] == 5 and s["machines"] == {"server2": 1}
    assert s["intervals"] == {"desktop": 5, "server1": 5, "server2": 1, "hub-box": 5, "cloud-vm": 5}
    assert json.loads((state / "settings.json").read_text()) == {"default": 5, "machines": {"server2": 1}}
    assert [p.name for p in state.iterdir()] == ["settings.json"]          # no temp file left
    code, s = send(http + "/api/settings", {"default": 60})
    assert code == 200 and s["machines"] == {} and s["intervals"]["server2"] == 60


@pytest.mark.parametrize("body,why", [
    ({"machines": {}}, "default"),
    ({"default": 0}, "default"),
    ({"default": 61}, "default"),
    ({"default": 2.5}, "default"),
    ({"default": True}, "default"),
    ({"default": "10"}, "default"),
    ({"default": 10, "machines": {"evil": 2}}, "unknown machine"),
    ({"default": 10, "machines": {"server1": 0}}, "server1"),
    ({"default": 10, "machines": {"server1": 2.0}}, "server1"),
    ({"default": 10, "machines": [1]}, "machines"),
    ({"default": 10, "extra": 1}, "unknown field"),
    ([10], "object"),
    (b"{not json", "not JSON"),
    (b'{"default": NaN}', "not JSON"),
])
def test_settings_put_refuses_bad_bodies_and_keeps_the_file(http, state, body, why):
    (state / "settings.json").write_text('{"default": 7}')
    code, r = send(http + "/api/settings", body)
    assert code == 400 and why in r["error"]
    assert json.loads((state / "settings.json").read_text()) == {"default": 7}


def test_settings_put_needs_json_type_and_a_small_body(http, state):
    assert send(http + "/api/settings", {"default": 5}, {"Content-Type": "text/plain"})[0] == 400
    code, r = send(http + "/api/settings", b'{"default": 5, "pad": "' + b"x" * srv.MAX_BODY + b'"}')
    assert code == 400 and "at most" in r["error"]
    assert not (state / "settings.json").exists()


@pytest.mark.parametrize("headers,ok", [
    ({}, True),
    ({"Origin": "ORIGIN"}, True),
    ({"Origin": "https://evil.example"}, False),
    ({"Origin": "null"}, False),
    ({"Sec-Fetch-Site": "same-origin"}, True),
    ({"Sec-Fetch-Site": "cross-site"}, False),
    ({"Sec-Fetch-Site": "same-site"}, False),
])
def test_settings_put_from_another_origin_is_refused(http, state, headers, ok):
    headers = {k: (http if v == "ORIGIN" else v) for k, v in headers.items()}
    code, _ = send(http + "/api/settings", {"default": 4}, headers)
    assert code == (200 if ok else 403)
    assert (state / "settings.json").exists() == ok


def test_other_puts_are_refused(http):
    assert get(http + "/api/machines", method="PUT")[0] == 405
    assert get(http + "/api/settings", method="POST")[0] == 405


def test_http_api_now(http, state):
    put_now(state, "server2", time.time() - 1)
    code, h, body = get(http + "/api/now")
    assert code == 200 and h["Cache-Control"] == "no-store" and "default-src 'none'" in h["Content-Security-Policy"]
    m = by_name(json.loads(body))
    assert m["server2"]["state"] == "live" and m["server2"]["running_s"] == 2 and m["server1"]["state"] == "never"


def test_patch_changes_one_machine_and_keeps_the_others(http, state):
    assert send(http + "/api/settings", {"default": 10, "machines": {"server2": 1}})[0] == 200
    code, r = send(http + "/api/settings", {"machine": "hub-box", "s": 5}, method="PATCH")   # a browser that never saw server2's
    assert code == 200 and r["machines"] == {"server2": 1, "hub-box": 5}
    code, r = send(http + "/api/settings", {"machine": "server2", "s": None}, method="PATCH")
    assert code == 200 and r["machines"] == {"hub-box": 5}
    code, r = send(http + "/api/settings", {"default": 3}, method="PATCH")
    assert code == 200 and r["default"] == 3 and r["machines"] == {"hub-box": 5}


@pytest.mark.parametrize("body", [{"machine": "nope", "s": 2}, {"machine": "server2", "s": 0}, {"machine": "server2", "s": 2.5},
                                  {"default": 61}, {"default": 5, "machine": "server2"}, {}, [1]])
def test_patch_refuses_bad_changes(http, state, body):
    assert send(http + "/api/settings", body, method="PATCH")[0] == 400
    assert not (state / "settings.json").exists()


def test_writes_are_refused_from_a_rebinding_name(http, state):
    # a page on another name resolving to this server sends Origin == Host; it is still not one of the page's addresses
    port = http.rsplit(":", 1)[1]
    h = {"Origin": f"http://evil.example:{port}", "Host": f"evil.example:{port}"}
    assert send(http + "/api/settings", {"default": 4}, h)[0] == 421
    assert send(http + "/api/settings", {"default": 4}, {"Origin": "https://hub.example.ts.net:8458"})[0] == 200


def test_reads_are_refused_from_a_rebinding_name(http, state):
    port = http.rsplit(":", 1)[1]
    for path in ("/api/machines", "/api/now", "/api/layout", "/"):
        assert get_code(http + path, {"Host": f"evil.example:{port}"}) == 421
        assert get_code(http + path, {"Host": "hub.example.ts.net:8458"}) == 200    # tailscale serve passes the page's name
        assert get_code(http + path, {"Host": "hub.example.ts.net"}) == 200
        assert get_code(http + path, {"Host": "localhost:9999"}) == 200                # an ssh tunnel on another port
    assert get_code(http + "/", {"Host": "x@127.0.0.1"}) == 421
    assert get_code(http + "/", {"Host": "127.0.0.1.evil.example"}) == 421


def test_a_now_file_on_a_long_interval_stays_live_for_two_intervals(state):
    put_now(state, "server2", 1000.0 - 50, interval_s=45)
    put_now(state, "server1", 1000.0 - 50, interval_s=2)
    m = by_name(srv.now_snapshot(1000.0))
    assert m["server2"]["state"] == "live" and m["server2"]["running_s"] == 45
    assert m["server1"]["state"] == "stale"


# ---- /api/layout ------------------------------------------------------------------------------------
def test_layout_starts_empty_and_round_trips(http, state):
    code, r = send(http + "/api/layout", method="GET")
    assert code == 200 and r == {"views": {}, "plots": {}, "compact": False, "stored": False}
    doc = {"views": {"server1": {"panels": ["procs", "cpu", "disk:/media/rd1"], "pos": {"procs": [0, 0, 1, 2], "cpu": [1, 0, 1, 1]},
                              "grid": [4, 3], "combine": True},
                     "overview": {"panels": ["cpu", "gpu"]}},
           "plots": {"gpu": {"w": {"use": 1.5, "vram": 0.5}, "hide": ["power"]}}, "compact": True}
    code, r = send(http + "/api/layout", doc, method="PUT")
    assert code == 200 and r["stored"] is True and r["compact"] is True
    assert r["views"]["server1"] == doc["views"]["server1"]
    assert r["views"]["overview"] == {"panels": ["cpu", "gpu"]}
    assert r["plots"]["gpu"] == {"w": {"use": 1.5, "vram": 0.5}, "hide": ["power"]}
    assert [p.name for p in state.iterdir()] == ["layout.json"]          # no temp file left


def test_layout_patch_views_replaces_those_views_whole(http, state):
    send(http + "/api/layout", {"views": {"server1": {"panels": ["cpu", "mem"], "pos": {"cpu": [0, 0, 1, 1]}, "grid": [3, 2], "combine": True},
                                          "hub-box": {"panels": ["cpu"]}}, "plots": {}, "compact": True}, method="PUT")
    copy = {"panels": ["cpu", "hole:gpu1", "procs"], "pos": {"cpu": [0, 0, 1, 1], "hole:gpu1": [1, 0, 1, 1], "procs": [2, 0, 1, 2]}, "grid": "auto"}
    code, r = send(http + "/api/layout", {"views": {"hub-box": copy, "cloud-vm": copy}}, method="PATCH")
    assert code == 200 and r["views"]["hub-box"] == copy and r["views"]["cloud-vm"] == copy
    assert r["views"]["server1"]["grid"] == [3, 2] and r["compact"] is True                        # the rest is kept
    code, r = send(http + "/api/layout", {"views": {"hub-box": {"panels": ["cpu"]}}}, method="PATCH")   # undo: back whole
    assert r["views"]["hub-box"] == {"panels": ["cpu"]}
    for bad in [{"views": {}}, {"views": []}, {"views": {"nope": {}}}, {"views": {"hub-box": {"sizes": {}}}},
                {"views": {"hub-box": {"pos": {"cpu": None}}}}, {"views": {"hub-box": {"grid": [9, 1]}}}]:
        assert send(http + "/api/layout", bad, method="PATCH")[0] == 400, bad


def test_layout_patch_pos_changes_only_the_places_sent(http, state):
    send(http + "/api/layout", {"views": {"server1": {"panels": ["cpu", "mem", "procs"], "pos": {"cpu": [0, 0, 1, 1], "mem": [1, 0, 1, 1]}}},
                                "plots": {}, "compact": False}, method="PUT")
    code, r = send(http + "/api/layout", {"view": "server1", "pos": {"procs": [2, 0, 1, 2]}}, method="PATCH")   # another browser's move
    assert code == 200 and r["views"]["server1"]["pos"] == {"cpu": [0, 0, 1, 1], "mem": [1, 0, 1, 1], "procs": [2, 0, 1, 2]}
    code, r = send(http + "/api/layout", {"view": "server1", "pos": {"mem": None, "cpu": [0, 1, 1, 1]}}, method="PATCH")
    assert code == 200 and r["views"]["server1"]["pos"] == {"cpu": [0, 1, 1, 1], "procs": [2, 0, 1, 2]}
    code, r = send(http + "/api/layout", {"view": "server1", "pos": None}, method="PATCH")   # Auto: every place removed
    assert code == 200 and r["views"]["server1"]["pos"] == {}
    code, _ = send(http + "/api/layout", {"views": {"server1": {"pos": {"cpu": None}}}, "plots": {}, "compact": False}, method="PUT")
    assert code == 400                                                                        # a stored layout has no nulls


def test_layout_patch_sets_one_part_and_keeps_the_rest(http, state):
    send(http + "/api/layout", {"views": {"server1": {"panels": ["cpu"]}}, "plots": {}, "compact": False}, method="PUT")
    code, r = send(http + "/api/layout", {"view": "server1", "pos": {"cpu": [0, 0, 2, 2]}}, method="PATCH")
    assert code == 200 and r["views"]["server1"] == {"panels": ["cpu"], "pos": {"cpu": [0, 0, 2, 2]}}
    for part in [{"grid": [8, 8]}, {"grid": "auto"}, {"combine": True}]:
        code, r = send(http + "/api/layout", {"view": "server1", **part}, method="PATCH")
        assert code == 200 and all(r["views"]["server1"][k] == v for k, v in part.items()) and r["views"]["server1"]["pos"] == {"cpu": [0, 0, 2, 2]}
    code, r = send(http + "/api/layout", {"view": "server2", "panels": ["gpu0", "gpu0", "cpu"]}, method="PATCH")
    assert r["views"]["server2"] == {"panels": ["gpu0", "cpu"]} and r["views"]["server1"]["panels"] == ["cpu"]
    code, r = send(http + "/api/layout", {"plots": "cpu", "w": {"use": 2}, "hide": []}, method="PATCH")
    assert r["plots"] == {"cpu": {"w": {"use": 2.0}, "hide": []}}
    code, r = send(http + "/api/layout", {"plots": "cpu", "w": {}, "hide": []}, method="PATCH")   # back to the default: dropped
    assert r["plots"] == {}
    code, r = send(http + "/api/layout", {"compact": True}, method="PATCH")
    assert r["compact"] is True and r["views"]["server2"]["panels"] == ["gpu0", "cpu"]


@pytest.mark.parametrize("body", [
    {"view": "evil", "panels": []}, {"view": "server1", "panels": "cpu"}, {"view": "server1", "panels": [1]},
    {"view": "server1", "panels": ["x" * 201]}, {"view": "server1", "panels": ["a\nb"]}, {"view": "server1", "panels": ["c"] * 201},
    {"view": "server1", "sizes": {"cpu": "2x2"}}, {"view": "server1", "size": ["cpu", "2x2"]}, {"view": "server1", "panels": [], "pos": {}},
    {"view": "server1", "pos": {"cpu": [0, 0, 1]}}, {"view": "server1", "pos": {"cpu": [7, 0, 2, 1]}}, {"view": "server1", "pos": {"cpu": [0, 0, 0, 1]}},
    {"view": "server1", "pos": {"cpu": [0, 0, 9, 1]}}, {"view": "server1", "pos": {"cpu": [-1, 0, 1, 1]}}, {"view": "server1", "pos": {"cpu": [0, 200, 1, 1]}},
    {"view": "server1", "pos": {"cpu": [0, 0, 1.0, 1]}}, {"view": "server1", "pos": {"cpu": [True, 0, 1, 1]}}, {"view": "server1", "pos": []},
    {"view": "server1", "grid": [9, 2]}, {"view": "server1", "grid": [0, 2]}, {"view": "server1", "grid": "big"}, {"view": "server1", "grid": [2]},
    {"view": "server1", "combine": 1},
    {"plots": "cpu", "w": {"use": 0}}, {"plots": "cpu", "w": {"use": True}}, {"plots": "cpu", "hide": "use"}, {"plots": "", "w": {}},
    {"compact": 1}, {}, [1],
])
def test_layout_patch_refuses_bad_changes(http, state, body):
    assert send(http + "/api/layout", body, method="PATCH")[0] == 400
    assert not (state / "layout.json").exists()


@pytest.mark.parametrize("body", [{"views": {"evil": {}}}, {"views": {}, "extra": 1}, {"compact": "yes"}, {"views": {"server1": {"panels": [], "x": 1}}},
                                  {"views": {"server1": {"panels": [], "sizes": {}}}}])
def test_layout_put_refuses_bad_documents(http, state, body):
    assert send(http + "/api/layout", body, method="PUT")[0] == 400


def test_layout_writes_are_refused_from_another_site_and_a_broken_file_reads_as_empty(http, state):
    assert send(http + "/api/layout", {"compact": True}, {"Origin": "https://evil.example"}, method="PATCH")[0] == 403
    (state / "layout.json").write_text("{broken")
    assert send(http + "/api/layout", method="GET")[1]["stored"] is True          # never replaced by a browser's old choices
    assert send(http + "/api/layout", {"compact": True}, method="PATCH")[0] == 409   # nor by a change: the file is left as it is
    assert (state / "layout.json").read_text() == "{broken"


# ---- the running-processes field ----

PROCS = {"ok": True, "error": None, "sort": "cpu_pct", "window_s": 1.0, "total": 1234, "running": 3, "tasks": 2345, "shown": 1,
         "cpu": [{"pid": 42, "ppid": 1, "user": "alice", "name": "python3", "state": "running", "nice": 0, "threads": 4,
                  "rss": 1048576, "mem_pct": 0.01, "cmd": "python3 fit.py", "redacted": False, "cpu_pct": 99.5,
                  "start": 1763200000.25}],
         "gpu": [{"gpu": 0, "pid": 42, "type": "C", "gpu_mem": 2147483648, "gpu_util": 87.0, "gpu_mem_util": 30.0,
                  "user": "alice", "name": "python3", "cmd": "python3 fit.py", "redacted": False}],
         "gpu_error": None, "cmd_max": 512, "read_ms": 75.2}


def test_api_now_passes_the_processes_field_through(http, state):
    put_now(state, "server1", time.time() - 1, processes=PROCS)
    put_now(state, "server2", time.time() - 1, processes={"ok": False, "error": "psutil not installed (apt python3-psutil)"})
    code, h, body = get(http + "/api/now?procs=server1,server2", {"Accept-Encoding": "gzip"})
    m = by_name(json.loads(gzip.decompress(body)))
    assert code == 200 and m["server1"]["data"]["processes"] == PROCS
    assert m["server2"]["data"]["processes"]["ok"] is False and "processes" not in (m["hub-box"]["data"] or {})


def test_api_now_sends_processes_only_for_the_machines_asked_for(http, state):
    put_now(state, "server1", time.time() - 1, processes=PROCS)
    put_now(state, "server2", time.time() - 1, processes=PROCS)
    for q, want in [("", set()), ("?procs=server2", {"server2"}), ("?procs=evil,server1", {"server1"})]:
        m = by_name(json.loads(get(http + "/api/now" + q)[2]))
        assert {k for k in ("server1", "server2") if "processes" in m[k]["data"]} == want
        assert m["server1"]["data"]["ts"] and m["server2"]["data"]["ts"]        # the other values are always there
    m = by_name(json.loads(get(http + "/api/now?procs=server1")[2]))          # the cached copy was not changed
    assert m["server1"]["data"]["processes"] == PROCS


def test_layout_create_only_when_absent_and_a_broken_file_is_never_replaced(http, state):
    doc = {"views": {"server1": {"panels": ["cpu"]}}, "plots": {}, "compact": False}
    assert send(http + "/api/layout?create=1", doc, method="PUT")[0] == 200
    assert send(http + "/api/layout?create=1", {**doc, "compact": True}, method="PUT")[0] == 409
    assert send(http + "/api/layout", method="GET")[1]["compact"] is False
    (state / "layout.json").write_text("{broken")
    assert send(http + "/api/layout", method="GET")[1]["stored"] is True


def test_layout_patch_that_would_exceed_the_limits_is_refused(http, state):
    for i in range(srv.MAX_PARTS):
        assert send(http + "/api/layout", {"plots": f"k{i}", "w": {"a": 1}, "hide": []}, method="PATCH")[0] == 200
    assert send(http + "/api/layout", {"plots": "one-more", "w": {"a": 1}, "hide": []}, method="PATCH")[0] == 400
    assert len(send(http + "/api/layout", method="GET")[1]["plots"]) == srv.MAX_PARTS


def test_api_now_with_many_query_fields_answers(http, state):
    code, h, body = get(http + "/api/now?" + "&".join(f"x{i}=1" for i in range(20)))
    assert code == 400
    put_now(state, "server1", time.time() - 1, processes=PROCS)
    m = by_name(json.loads(get(http + "/api/now?procs=server2&procs=server1")[2]))
    assert "processes" in m["server1"]["data"]


def test_layout_that_would_grow_past_the_file_cap_is_refused(http, state):
    long = lambda v, i: [f"{v}-{i}-{k}-" + "x" * 180 for k in range(200)]
    codes = []
    for v in srv.VIEWS:
        codes.append(send(http + "/api/layout", {"view": v, "panels": long(v, 0)}, method="PATCH")[0])
        codes.append(send(http + "/api/layout", {"view": v, "pos": {i: [0, 0, 2, 2] for i in long(v, 1)}}, method="PATCH")[0])
    assert 400 in codes and codes[0] == 200
    r = send(http + "/api/layout", method="GET")[1]
    assert r["stored"] is True and r["views"]                                    # what was stored is still read whole


def test_a_layout_stored_before_task_008_reads_as_unreadable_until_it_is_moved(http, state):
    old = {"views": {"server1": {"panels": ["procs", "cpu", "mem"], "sizes": {"procs": "1x2"}}}, "plots": {}, "compact": False}
    (state / "layout.json").write_text(json.dumps(old))
    (state / "layout.json").chmod(0o644)
    assert send(http + "/api/layout", {"compact": True}, method="PATCH")[0] == 409            # never written over
    mspec = importlib.util.spec_from_file_location("migrate_layout", Path(__file__).parents[1] / "migrate_layout.py")
    migrate_layout = importlib.util.module_from_spec(mspec)
    mspec.loader.exec_module(migrate_layout)
    assert migrate_layout.main(str(state)) == 0
    assert (state / "layout.json").stat().st_mode & 0o777 == 0o644                             # the page can still read it
    assert json.loads((state / "layout.json.pre-008").read_text()) == old
    r = send(http + "/api/layout", method="GET")[1]
    assert r["views"]["server1"] == {"panels": ["procs", "cpu", "mem"], "pos": {"procs": [0, 0, 1, 2], "cpu": [1, 0, 1, 1], "mem": [1, 1, 1, 1]}}
    assert send(http + "/api/layout", {"compact": True}, method="PATCH")[0] == 200
    assert migrate_layout.main(str(state)) == 0                                                # a second run changes nothing
