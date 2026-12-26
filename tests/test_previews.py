"""Previews: apps the God View can start by name on a computer and open over Tailscale."""
import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import beacon  # noqa: E402
import previews  # noqa: E402
import server  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / "proj").mkdir(parents=True)
    return h


def entry(home, **kw):
    return dict({"name": "app", "cwd": str(home / "proj"), "cmd": [sys.executable, "-m", "http.server", "{p}", "--bind", "127.0.0.1"], "port": free_port(), "public_port": free_port(), "env": {}, "allow": ["127.0.0.1"]}, **kw)


def real(e):                                                                    # a working command for the chosen port
    return dict(e, cmd=[x.replace("{p}", str(e["port"])) for x in e["cmd"]])


def test_config_accepts_a_project_command_and_refuses_anything_that_could_run_arbitrary_things(home, tmp_path):
    ok = previews.clean_entry(real(entry(home)), str(home))
    assert ok["name"] == "app" and ok["cmd"][0] == sys.executable
    for bad, why in [(dict(name="Bad Name"), "name"), (dict(name=""), "name"), (dict(cwd="/etc"), "cwd"), (dict(cwd=str(home)), "cwd"), (dict(cwd=str(home / "missing")), "cwd"),
                     (dict(cmd="rm -rf /"), "cmd"), (dict(cmd=[]), "cmd"), (dict(cmd=["ok", 5]), "cmd"), (dict(cmd=["x"] * 30), "cmd"), (dict(port=80), "port"), (dict(port=True), "port"),
                     (dict(public_port=70000), "public_port"), (dict(env={"lower": "x"}), "env"), (dict(env={"A": 5}), "env"),
                     (dict(allow=[]), "allow"), (dict(allow=["not an ip"]), "allow"), (dict(allow=None), "allow")]:
        with pytest.raises(previews.PreviewError):
            previews.clean_entry(dict(real(entry(home)), **bad), str(home))
    e = real(entry(home))
    with pytest.raises(previews.PreviewError):
        previews.clean_entry(dict(e, public_port=e["port"]), str(home))                # the app and the tailnet door must differ


def test_add_replaces_by_name_refuses_clashing_ports_and_invalid_entries_in_the_file_are_skipped(home, tmp_path):
    conf = tmp_path / "p.json"
    a = real(entry(home))
    previews.add_entry(a, conf, str(home))
    previews.add_entry(dict(a, cmd=[sys.executable, "-V"]), conf, str(home))           # same name: replaced
    assert [x["cmd"][-1] for x in previews.load_config(conf, str(home))] == ["-V"]
    with pytest.raises(previews.PreviewError):
        previews.add_entry(real(entry(home, name="other", port=a["port"])), conf, str(home))
    conf.write_text(json.dumps([{"name": "x"}, "junk", dict(a)]))
    assert [x["name"] for x in previews.load_config(conf, str(home))] == ["app"]
    assert previews.remove_entry("app", conf, str(home)) and not previews.remove_entry("app", conf, str(home))
    assert previews.load_config(tmp_path / "none.json") == [] and oct((conf.stat().st_mode) & 0o777) == "0o600"


def test_start_serves_the_app_through_the_forwarder_reports_status_and_stops_cleanly(home, tmp_path):
    e = real(entry(home))
    conf = tmp_path / "c.json"
    previews.save_config([e], conf)
    (home / "proj" / "index.html").write_text("hello from the app")
    subprocess.run(["git", "init", "-q", "-b", "main", str(home / "proj")], check=True)
    for a in (["config", "user.email", "t@t"], ["config", "user.name", "t"], ["config", "commit.gpgsign", "false"], ["add", "."], ["commit", "-qm", "one"]):
        subprocess.run(["git", "-C", str(home / "proj"), *a], check=True, capture_output=True)
    pv = previews.Previews(conf=conf, state=tmp_path / "s.json", host=lambda: "127.0.0.1", home=str(home), log_dir=tmp_path / "logs")
    assert pv.start("nope")[0] is False
    ok, msg = pv.start("app")
    assert ok, msg
    try:
        for _ in range(40):
            try:
                body = urllib.request.urlopen(f"http://127.0.0.1:{e['public_port']}/index.html", timeout=2).read().decode()
                break
            except OSError:
                time.sleep(0.1)
        assert body == "hello from the app"                                             # reached through the public port, served by the app on its own port
        st = pv.status()[0]
        assert st["running"] and st["url"] == f"http://127.0.0.1:{e['public_port']}/" and st["behind"] == 0 and st["branch"] == "main" and st["commit"]
        assert pv.start("app") == (True, "app is already running")
        (home / "proj" / "new.txt").write_text("x")
        subprocess.run(["git", "-C", str(home / "proj"), "add", "."], check=True)
        subprocess.run(["git", "-C", str(home / "proj"), "commit", "-qm", "two"], check=True, capture_output=True)
        pv._behind.clear()
        assert pv.status()[0]["behind"] == 1                                            # a commit landed since it started: the running code is one commit old
        assert pv.restart("app")[0] and pv.status()[0]["behind"] == 0
    finally:
        assert pv.stop("app")[0]
    assert pv.status()[0]["running"] is False and pv.status()[0]["url"] == ""
    with pytest.raises(OSError):
        urllib.request.urlopen(f"http://127.0.0.1:{e['public_port']}/", timeout=1)      # the door is closed again
    assert pv.stop("app") == (True, "app was not running")


def test_a_copy_already_running_for_the_project_is_adopted_and_a_stranger_on_the_port_is_refused(home, tmp_path):
    e = real(entry(home))
    (home / "proj" / "index.html").write_text("already here")
    conf = tmp_path / "c.json"
    previews.save_config([e], conf)
    pv = previews.Previews(conf=conf, state=tmp_path / "s.json", host=lambda: "127.0.0.1", home=str(home), log_dir=tmp_path / "logs")
    other = subprocess.Popen([sys.executable, "-m", "http.server", str(e["port"]), "--bind", "127.0.0.1"], cwd=str(home / "proj"))      # an agent started the app by hand
    try:
        for _ in range(40):
            if previews._listening(e["port"]):
                break
            time.sleep(0.1)
        if not previews.listener_pid(e["port"]) or "/proc" not in __import__("os").listdir("/") and not Path("/proc").exists():
            pytest.skip("cannot see the listening process on this system")
        ok, msg = pv.start("app")
        assert ok and "already running" in msg and pv.status()[0]["running"] is True
        for _ in range(40):
            try:
                assert urllib.request.urlopen(f"http://127.0.0.1:{e['public_port']}/index.html", timeout=2).read() == b"already here"
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("the adopted app is not reachable through the public port")
        pv.stop("app")
    finally:
        other.terminate()
        other.wait(5)
    stranger = subprocess.Popen([sys.executable, "-m", "http.server", str(e["port"]), "--bind", "127.0.0.1"], cwd=str(tmp_path))          # some other program, another folder
    try:
        for _ in range(40):
            if previews._listening(e["port"]):
                break
            time.sleep(0.1)
        ok, msg = pv.start("app")
        assert not ok and "already used by something else" in msg
    finally:
        stranger.terminate()
        stranger.wait(5)


def test_start_reports_a_command_that_exits_at_once_and_a_missing_tailscale_address(home, tmp_path):
    e = real(entry(home, cmd=[sys.executable, "-c", "print('boom'); raise SystemExit(3)"]))
    conf = tmp_path / "c.json"
    previews.save_config([e], conf)
    pv = previews.Previews(conf=conf, state=tmp_path / "s.json", host=lambda: "127.0.0.1", home=str(home), log_dir=tmp_path / "logs")
    ok, msg = pv.start("app")
    assert not ok and "exited right away" in msg and "boom" in msg and pv.status()[0]["running"] is False
    assert previews.Previews(conf=conf, state=tmp_path / "s2.json", host=lambda: None, home=str(home), log_dir=tmp_path / "logs").start("app") == (False, "this computer has no Tailscale address, so a preview could not be opened from other computers")


def test_report_is_bounded_and_beacon_ops_are_by_name_and_need_control(home, tmp_path, monkeypatch):
    rows = [{"name": "ok", "running": 1, "url": "http://100.1.2.3:8780/", "uptime": 5, "behind": 3, "branch": "b", "commit": "abc"},
            {"name": "Bad Name"}, {"name": "x", "url": "javascript:alert(1)", "behind": -4}, "junk"] + [{"name": f"p{i}"} for i in range(20)]
    out = previews.clean_report(rows)
    assert len(out) <= previews.MAX_PREVIEWS and out[0]["url"] == "http://100.1.2.3:8780/" and out[0]["behind"] == 3
    assert [r for r in out if r["name"] == "x"][0]["url"] == "" and [r for r in out if r["name"] == "x"][0]["behind"] == 0 and all(r["name"] != "Bad Name" for r in out)
    assert previews.clean_report(None) == []
    e = real(entry(home))
    conf = tmp_path / "c.json"
    previews.save_config([e], conf)
    pv = previews.Previews(conf=conf, state=tmp_path / "s.json", host=lambda: "127.0.0.1", home=str(home), log_dir=tmp_path / "logs")
    monkeypatch.setitem(beacon._PREVIEWS, "obj", pv)

    class R:
        def __call__(self, *a):
            return True, "ok"
    cmd = lambda op, name: {"op": op, "args": {"pane": "w0:p0", "name": name}}      # noqa: E731
    assert beacon.execute(cmd("preview_start", "../etc"), R(), lambda p: "idle") == (False, "bad preview name")
    assert beacon.execute(cmd("preview_start", "ghost"), R(), lambda p: "idle")[0] is False
    assert not beacon.execute(cmd("preview_start", "app"), R(), lambda p: "idle", allow_control=False)[0]
    ok, msg = beacon.execute(cmd("preview_start", "app"), R(), lambda p: "idle")
    try:
        assert ok and pv.status()[0]["running"]
    finally:
        assert beacon.execute(cmd("preview_stop", "app"), R(), lambda p: "idle")[0]
    assert beacon.clean_machine({"machine": "m1", "panes": [], "workspaces": [], "previews": rows})["previews"][0]["name"] == "ok"


def test_hub_route_needs_the_page_token_a_reporting_computer_with_control_and_a_known_preview(monkeypatch):
    import threading
    monkeypatch.setitem(server.MACHINES, "vm", {"t": time.time(), "data": {"control": False, "panes": [], "previews": [{"name": "app"}]}})
    assert server.preview_action("vm", "app", "start")[0] == 403                          # the reporter does not allow control
    server.MACHINES["vm"]["data"]["control"] = True
    assert server.preview_action("vm", "ghost", "start")[0] == 404 and server.preview_action("vm", "app", "nuke")[0] == 400 and server.preview_action("gone", "app", "start")[0] == 409
    seen = []

    def reporter():
        for _ in range(100):
            cmds = server.COMMANDS.get("vm") or []
            if cmds:
                c = cmds.pop()
                server.PENDING[c["id"]].update(ok=True, result="app started on 100.1.2.3:8780")
                server.PENDING[c["id"]]["event"].set()
                seen.append((c["op"], c["args"]["name"]))
                return
            time.sleep(0.02)
    t = threading.Thread(target=reporter)
    t.start()
    st, body = server.preview_action("vm", "app", "restart")
    t.join()
    assert st == 200 and body["ok"] and seen == [("preview_restart", "app")]


def test_snapshot_and_reset_bring_test_data_back_to_a_clean_copy_without_piling_up(home, tmp_path):
    import sqlite3
    live, pristine = home / "proj" / "data", home / "clean" / "app-data"
    live.mkdir(parents=True)
    (live / "backups").mkdir()
    (live / "backups" / "big.bak").write_text("x" * 1000)
    (live / "notes.csv").write_text("a,b")
    con = sqlite3.connect(live / "app.sqlite3")
    con.execute("create table t (v text)")
    con.execute("insert into t values ('clean row')")
    con.commit()
    con.close()
    e = real(entry(home, data={"live": str(live), "pristine": str(pristine), "exclude": ["backups"]}))
    conf = tmp_path / "c.json"
    previews.save_config([e], conf)
    pv = previews.Previews(conf=conf, state=tmp_path / "s.json", host=lambda: "127.0.0.1", home=str(home), log_dir=tmp_path / "logs")
    assert pv.reset("app")[0] is False and "no clean copy" in pv.reset("app")[1]
    assert pv.status()[0]["resettable"] is False and pv.status()[0]["snapshot_age"] == -1
    ok, msg = pv.snapshot("app")
    assert ok and "2 files" in msg and not (pristine / "backups").exists()               # excluded names stay out, so the clean copy stays small
    assert pv.status()[0]["resettable"] is True and pv.status()[0]["snapshot_age"] >= 0
    # testing piles things up ...
    con = sqlite3.connect(live / "app.sqlite3")
    con.executemany("insert into t values (?)", [("junk",)] * 50)
    con.commit()
    con.close()
    (live / "backups" / "more.bak").write_text("y" * 5000)
    (live / "extra.txt").write_text("left over")
    ok, msg = pv.reset("app")
    assert ok and "reset to the clean copy" in msg
    con = sqlite3.connect(live / "app.sqlite3")
    assert con.execute("select v from t").fetchall() == [("clean row",)]
    con.close()
    assert (live / "notes.csv").read_text() == "a,b" and not (live / "extra.txt").exists() and not (live / "backups").exists()
    assert not Path(str(live) + ".old").exists() and not Path(str(live) + ".new").exists()


def test_reset_restarts_a_running_app_and_data_folders_are_validated(home, tmp_path):
    live, pristine = home / "proj" / "data", home / "clean"
    live.mkdir(parents=True)
    (live / "f").write_text("1")
    for bad in (dict(live=str(live), pristine=str(live)), dict(live=str(live), pristine=str(live / "inner")), dict(live="/etc", pristine=str(pristine)), dict(live=str(live), pristine=str(pristine), exclude=["a/b"]), "nope"):
        with pytest.raises(previews.PreviewError):
            previews.clean_entry(dict(real(entry(home)), data=bad), str(home))
    e = real(entry(home, data={"live": str(live), "pristine": str(pristine), "exclude": []}))
    conf = tmp_path / "c.json"
    previews.save_config([e], conf)
    pv = previews.Previews(conf=conf, state=tmp_path / "s.json", host=lambda: "127.0.0.1", home=str(home), log_dir=tmp_path / "logs")
    assert pv.snapshot("app")[0]
    assert pv.start("app")[0]
    try:
        pid1 = pv._read()["app"]["pid"]
        (live / "f").write_text("changed while testing")
        ok, msg = pv.reset("app")
        assert ok and "started on" in msg and pv._read()["app"]["pid"] != pid1 and (live / "f").read_text() == "1"
    finally:
        pv.stop("app")
    assert pv.snapshot("nope")[0] is False and previews.clean_report([{"name": "a", "resettable": 1, "snapshot_age": -9}])[0]["snapshot_age"] == -1


def test_the_forwarder_drops_connections_from_addresses_that_are_not_on_the_allow_list(home, tmp_path):
    served = free_port()
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", served))
    srv.listen(4)
    got = []

    def app():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            got.append(c.recv(100))
            c.sendall(b"hello")
            c.close()
    import threading
    threading.Thread(target=app, daemon=True).start()
    pub = free_port()
    allowed = previews.Forwarder("127.0.0.1", pub, served, ["127.0.0.1"])
    allowed.start()
    s = socket.create_connection(("127.0.0.1", pub), timeout=3)
    s.sendall(b"ping")
    assert s.recv(10) == b"hello" and got == [b"ping"]
    s.close()
    allowed.stop()
    pub2 = free_port()
    strict = previews.Forwarder("127.0.0.1", pub2, served, ["100.64.0.9"])             # this machine's loopback address is not on the list
    strict.start()
    s = socket.create_connection(("127.0.0.1", pub2), timeout=3)
    try:
        s.sendall(b"secret")
    except OSError:
        pass
    s.settimeout(3)
    try:
        data = s.recv(10)
    except OSError:                                                                      # reset by the forwarder: also "closed"
        data = b""
    assert data == b"" and got == [b"ping"]                                              # closed without a byte forwarded either way
    s.close()
    strict.stop()
    srv.close()


def test_resume_reopens_the_door_of_a_preview_started_elsewhere_and_closes_it_when_the_app_dies(home, tmp_path):
    e = real(entry(home))
    conf = tmp_path / "c.json"
    previews.save_config([e], conf)
    (home / "proj" / "index.html").write_text("hi")
    a = previews.Previews(conf=conf, state=tmp_path / "s.json", host=lambda: "127.0.0.1", home=str(home), log_dir=tmp_path / "logs")
    assert a.start("app")[0]
    a.fwd.pop("app").stop()                                       # as if started from the command line: that process is gone and so is its forwarder
    b = previews.Previews(conf=conf, state=tmp_path / "s.json", host=lambda: "127.0.0.1", home=str(home), log_dir=tmp_path / "logs")      # the reporter
    try:
        b.resume()
        for _ in range(40):
            try:
                assert urllib.request.urlopen(f"http://127.0.0.1:{e['public_port']}/index.html", timeout=2).read() == b"hi"
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("the door did not reopen")
    finally:
        a.stop("app")
        b.fwd.pop("app").stop() if "app" in b.fwd else None
    b.resume()
    assert "app" not in b.fwd and b.status()[0]["running"] is False


def test_a_forwarder_gives_its_port_back_at_once_so_restart_can_bind_it_again(home):
    pub = free_port()
    for _ in range(5):
        f = previews.Forwarder("127.0.0.1", pub, free_port(), ["127.0.0.1"])
        f.start()
        time.sleep(0.05)                                      # the accept loop is running (blocked waiting), as in a live reporter
        f.stop()                                              # must free the port before it returns
