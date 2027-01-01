"""The computers that report to a hub: removing one for good, updating one, adding one over ssh."""
import time
from types import SimpleNamespace

import beacon
import computers
import joining
import pytest
import server
import service
import updater
from test_hub_features import A, B, call, hub  # noqa: F401
from test_updater import pair, publish  # noqa: F401

REPORT = {"machine": "box", "panes": [], "workspaces": [], "control": True, "create": True, "build": {"at": "abc1234", "git": True}}


@pytest.fixture
def keys(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "KEYS", computers.Keys(tmp_path / "removed.json"))
    monkeypatch.setattr(server, "KNOWN_FILE", tmp_path / "known.json")
    monkeypatch.setattr(server, "WATCH", {**server.WATCH, "known": None, "silent": {}})
    monkeypatch.setattr(server, "GIT_REMOTE", {})
    return tmp_path / "removed.json"


def page(base, body):
    import json
    import urllib.error
    import urllib.request
    req = urllib.request.Request(base + "/api/computers", method="POST", headers={"Content-Type": "application/json", "X-Herdr-Web": server.TOKEN}, data=json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_a_removed_computer_stays_out_until_it_joins_again(hub, keys, monkeypatch):  # noqa: F811
    report = lambda key, **k: call(hub, "POST", "/api/agent/machine", key, {**REPORT, **k})[0]        # noqa: E731
    old, other = server.beacon_key_for("box"), server.beacon_key_for("nas")
    assert old == "m1.box." + __import__("hmac").new(B.encode(), b"beacon:box", "sha256").hexdigest()[:40]         # keys given out before this existed still work
    assert report(old) == 200 and report(other, machine="nas") == 200
    st, d = call(hub, "GET", "/api/computers")
    assert st == 200 and [c["name"] for c in d["computers"]] == ["box", "nas"] and d["computers"][0]["can_update"] and d["computers"][0]["version"] == "abc1234"
    assert call(hub, "POST", "/api/computers", A, {"op": "remove", "name": "box"})[0] in (401, 403)                 # an assistant's key can't
    assert page(hub, {"op": "remove", "name": "nobody"})[0] == 404 and page(hub, {"op": "x", "name": "box"})[0] == 400
    server.JOIN_REPLAY["h"] = {"name": "box", "address": "1", "until": time.time() + 99}
    server.DOOR.open()
    ask = server.DOOR.ask("box", False, "100.64.0.9")
    server.DOOR.answer(ask["id"], ask["number"], True)
    st, d = page(hub, {"op": "remove", "name": "box"})
    assert st == 200 and [c["name"] for c in d["computers"]] == ["nas"] and "box" not in server.MACHINES and "h" not in server.JOIN_REPLAY
    assert server.DOOR.look(ask["id"], ask["ticket"], "100.64.0.9")[0] == "gone"                                    # its old answer would hold the new key
    assert report(old) in (401, 403) and report(B) in (401, 403) and call(hub, "GET", "/api/agent/commands?machine=box", old)[0] in (401, 403)
    assert report(other, machine="nas") == 200 and report(B, machine="third") == 200
    server.KEYS = computers.Keys(keys)                                                                              # the hub restarts
    assert report(old) in (401, 403)
    new = server.beacon_key_for("box")
    assert new != old and report(new) == 200 and report(old) in (401, 403)
    page(hub, {"op": "remove", "name": "box"})
    assert report(new) in (401, 403) and server.beacon_key_for("box") not in (old, new) and keys.stat().st_mode & 0o777 == 0o600
    keys.write_text("{")
    monkeypatch.setattr(server, "KEYS", computers.Keys(keys))
    assert report(other, machine="nas") in (401, 403) and page(hub, {"op": "remove", "name": "nas"})[0] == 500       # who was removed isn't known: nobody gets in


def test_updating_is_asked_of_that_computer(monkeypatch, keys):
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": time.time(), "data": {"panes": [], "control": True}}})
    for answer, st, word in (((True, "updated to abc"), 200, "updated"), ((False, "op 'update_here' is not allowed"), 409, "godctl update"), ((False, "you have uncommitted changes"), 409, "uncommitted")):
        monkeypatch.setattr(server, "remote_op", lambda m, op, a, wait=0, answer=answer: answer if (m, op) == ("box", "update_here") else None)
        got = server.computers_op({"op": "update", "name": "box"})
        assert got[0] == st and word in str(got[1])


def test_a_computer_updates_itself_and_answers_before_it_restarts(pair, monkeypatch):  # noqa: F811
    src, remote, copy = pair
    did = []
    real = updater.apply
    monkeypatch.setattr(updater, "apply", lambda root=None, restart=True: real(copy, restart))
    monkeypatch.setattr(service, "our_beacon", lambda *a: True)
    monkeypatch.setattr(service, "restart_hub", lambda *a: did.append("hub"))
    monkeypatch.setattr(service, "restart_beacon", lambda *a: did.append("beacon"))
    monkeypatch.setattr(computers.threading, "Timer", lambda s, f: SimpleNamespace(start=lambda: did.append((s, f))))
    cmd = {"op": "update_here", "args": {"pane": "w0:p0"}}
    assert beacon.execute(cmd)[0] is False and did == []                          # not without --allow-create
    assert beacon.execute(cmd, allow_create=True) == (True, "already up to date") and did == []
    publish(src, remote, "two\n", "Second")
    ok, said = beacon.execute(cmd, allow_create=True)
    assert ok and "restarts now" in said and (copy / "a.txt").read_text() == "two\n" and did[0][0] >= 5
    did.pop()[1]()
    assert did == ["hub", "beacon"]
    (copy / "a.txt").write_text("mine\n")
    publish(src, remote, "three\n", "Third")
    ok, said = beacon.execute(cmd, allow_create=True)
    assert not ok and "uncommitted" in said and (copy / "a.txt").read_text() == "mine\n"
    monkeypatch.setattr(service, "our_beacon", lambda *a: None)
    assert "by hand" in beacon.execute(cmd, allow_create=True)[1]


def test_versions(pair):  # noqa: F811
    src, remote, copy = pair
    first = updater.status(copy, fetch=False)["current"]
    publish(src, remote, "two\n", "Second")
    updater.apply(copy)
    computers._BUILD.update(t=0, v=None)
    try:
        now = computers.build(root=copy)
        assert now["git"] and now["at"] != first
        assert [computers.compare(x, copy) for x in (now["at"], first, "deadbee", "")] == ["same", "older", "", ""]
    finally:
        computers._BUILD.update(t=0, v=None)
    assert computers.clean_build({"at": "abc", "git": 1}) == {"at": "abc", "git": False} and computers.clean_build({"at": "--x"}) is None and computers.clean_build("x") is None
    assert beacon.clean_machine({**REPORT, "build": {"at": "<b>"}})["build"] is None


def test_adding_over_ssh_shows_it_asks_and_runs_it():
    ran, said = [], []
    run = lambda a: ran.append(a) or SimpleNamespace(returncode=0)                # noqa: E731
    go = lambda host, yes="y", **k: computers.add_over_ssh(host, "get | sh -s -- --join 1/AB", ask=lambda q: yes, out=said.append, run=run, **k)      # noqa: E731
    for bad in ("-oProxyCommand=x", "a b", "", "sam@-x", "box;ls"):
        assert go(bad) == 2
    assert go("sam@box", "n") == 1 and ran == [] and "--join 1/AB" in said[-2]
    assert go("sam@box", name="my box", watch=True) == 0
    assert ran == [["ssh", "-t", "--", "sam@box", "get | sh -s -- --join 1/AB --machine 'my box' --watch"]]
    over = []
    assert joining.add(ssh="-x", out=said.append, over=lambda *a, **k: over.append(a)) == 2 and over == []
