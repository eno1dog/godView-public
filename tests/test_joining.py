"""Another computer joins the hub with one command: godctl add, godctl join, and the hub's side of it."""
import json
import threading
import time

import pytest

import joining
import setup_here
from test_setup_here import newcomer  # noqa: F401


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """A real hub's web server, with made-up keys."""
    import auth
    import server
    data = tmp_path / "hubdata"
    data.mkdir()
    monkeypatch.setattr(server, "DATA", data)
    monkeypatch.setattr(server, "BEACON_KEY", "made-up-master")
    monkeypatch.setattr(server, "AUTH_ON", True)
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "JOIN_LIMIT", auth.LoginLimiter())
    monkeypatch.setattr(server, "AUDIT_FILE", data / "actions.log")
    monkeypatch.setattr(server.gitview, "machine_name", lambda: "homeserver")
    srv = server.HubServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{srv.server_address[1]}", data, server
    srv.shutdown()
    srv.server_close()


def test_a_code_works_once_and_gives_a_key_for_that_name_only(hub):
    where, data, server = hub
    code = joining.new_code(data)
    assert code not in (data / "join.json").read_text() and (data / "join.json").stat().st_mode & 0o077 == 0
    got = joining.trade(where, code.lower().replace("-", ""), "studio")                          # typed by hand is fine too
    assert server.beacon_machine_of(got["key"]) == "studio" and got["key"] != "made-up-master" and "made-up-master" not in json.dumps(got)
    with pytest.raises(joining.JoinError, match="already used"):
        joining.trade(where, code, "laptop")
    log = (data / "actions.log").read_text()
    assert "computer_joined" in log and "studio" in log and code not in log and got["key"] not in log


def test_an_old_code_a_wrong_one_and_none_at_all(hub):
    where, data, server = hub
    assert not joining.is_right(data, "")
    old = joining.new_code(data, now=time.time() - joining.LASTS - 1)
    with pytest.raises(joining.JoinError, match="older than 15 minutes"):
        joining.trade(where, old, "studio")
    good = joining.new_code(data)
    for _ in range(4):
        with pytest.raises(joining.JoinError):
            joining.trade(where, "AAAA-AAAA-AAAA", "studio")
    with pytest.raises(joining.JoinError, match="Too many"):                                       # guessing is stopped, also with the right one
        joining.trade(where, good, "studio")


def test_a_name_that_is_taken_or_odd_does_not_cost_the_code(hub):
    where, data, server = hub
    code = joining.new_code(data)
    server.MACHINES["studio"] = {"t": time.time(), "data": {}}
    for name in ("studio", "homeserver"):
        with pytest.raises(joining.JoinError, match="is there already"):
            joining.trade(where, code, name)
    with pytest.raises(joining.JoinError, match="can't be used"):
        joining.trade(where, code, "a/../b c")
    server.MACHINES["studio"]["t"] -= 3600                                                         # gone for an hour: set up again
    assert joining.trade(where, code, "studio")["key"]


def test_what_is_pasted():
    assert joining.parse(" 100.64.0.10:8787/ABCD-EFGH-JKLM\n") == ("100.64.0.10:8787", "ABCD-EFGH-JKLM")
    assert joining.parse("http://100.64.0.10/ABCD-EFGH-JKLM")[0] == "100.64.0.10:8787"
    for bad in ("", "ABCD-EFGH-JKLM", "100.64.0.10:8787", "100.64.0.10:8787/AB;rm -rf", None):
        with pytest.raises(joining.JoinError):
            joining.parse(bad)


def test_the_hub_is_never_opened_to_the_internet():
    assert joining.why_not("100.64.0.10") is None and joining.why_not("192.168.1.4") is None
    for bad in ("0.0.0.0", "127.0.0.1", "8.8.8.8", "100.63.0.1", "server", "::1"):
        assert joining.why_not(bad)


@pytest.fixture
def mine(monkeypatch, tmp_path):
    """godctl add on a computer that keeps its own hub running on loopback, without a password."""
    import auth
    import service
    did, rec = [], []
    monkeypatch.setenv("GODVIEW_DATA", str(tmp_path))
    monkeypatch.setattr(service, "our_hub", lambda *a: 8787)
    monkeypatch.setattr(service, "hub_args", lambda: ["python3", "/x/server.py", "--port", "8787"])
    monkeypatch.setattr(service, "install_hub", lambda **k: did.append(k))
    monkeypatch.setattr(auth, "load_record", lambda *a: rec[-1] if rec else None)
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: "100.64.0.10")
    monkeypatch.setattr(joining, "reaches", lambda *a, **k: True)
    return did, rec, tmp_path


def test_add_asks_for_a_password_opens_the_hub_and_prints_one_line(mine):
    did, rec, data = mine
    said = []
    assert joining.add(out=said.append, password=lambda: rec.append({"hash": "x"}) or 0) == 0
    assert did == [{"port": 8787, "bind": "100.64.0.10", "auth": False}]
    line = next(x for x in said[-1].splitlines() if "install.sh" in x).strip()
    assert line.startswith("curl -fsSL https://godviewer.com/install.sh | sh -s -- --join 100.64.0.10:8787/")
    assert joining.is_right(data, joining.parse(line.split()[-1])[1])


def test_add_stops_without_a_password_a_network_or_a_hub(mine, monkeypatch):
    import service
    did, rec, data = mine
    assert joining.add(out=lambda s: None, password=lambda: 1) == 1
    rec.append({"hash": "x"})
    assert joining.add(address="8.8.8.8", out=lambda s: None) == 1
    said = []
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: None)
    assert joining.add(out=said.append) == 1 and "tailscale.com/download" in said[0]
    monkeypatch.setattr(service, "our_hub", lambda *a: None)
    assert joining.add(address="100.64.0.10", out=said.append) == 1
    assert not did and not (data / "join.json").exists()


@pytest.fixture
def second(newcomer, monkeypatch):  # noqa: F811
    import service
    home, did = newcomer
    monkeypatch.setattr(service, "install", lambda role, **k: did.append((role, k)))
    monkeypatch.setattr(service, "restart_beacon", lambda *a: True)
    return home, did


def test_join_does_everything_after_one_question(second, hub):
    home, did = second
    where, data, server = hub
    link, asked, said = f"{where}/{joining.new_code(data)}", [], []
    assert joining.join(link, machine="studio", ask=lambda q: asked.append(q) or "n", out=said.append) == 1
    assert len(asked) == 1 and not did and not joining.key_file().exists()                         # no changes nothing, and the code still works
    assert joining.join(link, machine="studio", ask=lambda q: "", out=said.append) == 0
    role, k = next(d for d in did if d[0] == "beacon")
    assert k["url"] == f"http://{where}" and k["machine"] == "studio" and k["allow_control"] and k["allow_create"]
    assert server.beacon_machine_of(joining.key_file().read_text().strip()) == "studio" and joining.key_file().stat().st_mode & 0o077 == 0
    assert "herdr-auto" in (home / ".zshrc").read_text() and ("get herdr",) in did
    gv = json.loads((home / ".config/gv/config.json").read_text())
    assert gv["hub_ssh"].endswith("@127.0.0.1") and gv["hub_web"] == f"http://{where}/godview"
    assert setup_here.setup(undo=True, out=lambda s: None) == 0 and not joining.key_file().exists()


def test_only_watching_and_a_code_that_fails_changes_nothing(second, hub):
    home, did = second
    where, data, _ = hub
    said = []
    assert joining.join(f"{where}/AAAA-AAAA-AAAA", machine="studio", yes=True, out=said.append) == 1
    assert not did and not list(home.rglob("*rc")) and any("Nothing was changed" in s for s in said)
    assert joining.join(f"{where}/{joining.new_code(data)}", machine="studio", watch=True, yes=True, out=said.append) == 0
    assert "allow_control" not in next(k for r, *k in did if r == "beacon")[0]


def test_a_reporter_set_up_by_hand_is_left_alone(second, hub, monkeypatch):
    import service
    home, did = second
    where, data, _ = hub
    f = service.beacon_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("mine")
    said = []
    assert joining.join(f"{where}/{joining.new_code(data)}", machine="studio", yes=True, out=said.append) == 1
    assert "by hand" in said[-1] and not did and f.read_text() == "mine"
    assert not service.leave() and f.exists()


def test_gv_keeps_the_hub_it_was_told(second):
    home, _ = second
    f = home / ".config/gv/config.json"
    f.parent.mkdir(parents=True)
    f.write_text('{"hub_ssh": "server", "order": ["a"]}')
    assert joining.point_gv("100.64.0.10:8787", "sam") == "server" and json.loads(f.read_text()) == {"hub_ssh": "server", "order": ["a"]}
    f.write_text('{"order": ["a"]}')
    assert joining.point_gv("100.64.0.10:8787", "-oProxyCommand=x") == "100.64.0.10" and json.loads(f.read_text())["order"] == ["a"]
