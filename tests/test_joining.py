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
    monkeypatch.setattr(server, "JOIN_REPLAY", {})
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


def test_the_same_code_from_the_same_computer_gets_the_same_answer_for_two_minutes(hub):
    where, data, server = hub
    code = joining.new_code(data)
    first = joining.trade(where, code, "studio")
    assert server.AUDIT_FILE.read_text().count("computer_joined") == 1
    again = joining.trade(where, code, "studio")
    assert again == first and server.AUDIT_FILE.read_text().count("computer_joined") == 1
    with pytest.raises(joining.JoinError, match="already used"):
        joining.trade(where, code, "laptop")                                                       # another name
    used = list(server.JOIN_REPLAY)
    assert len(used) == 1 and len(used[0]) == 64 and code not in json.dumps(server.JOIN_REPLAY)
    assert used[0] not in (data / "actions.log").read_text()                                     # only the hash is kept, in memory
    rec, who = server.JOIN_REPLAY[used[0]], server.JOIN_REPLAY[used[0]]["address"]
    rec["address"] = "100.64.0.99"
    with pytest.raises(joining.JoinError, match="already used"):
        joining.trade(where, code, "studio")                                                       # another address
    rec["address"] = who
    assert joining.trade(where, code, "studio") == first                                         # the right address again: the same answer
    rec["until"] = time.time() - 1
    with pytest.raises(joining.JoinError, match="already used"):
        joining.trade(where, code, "studio")                                                       # two minutes are up
    assert server.AUDIT_FILE.read_text().count("computer_joined") == 1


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


def test_add_repairs_a_hub_whose_tailscale_address_changed(mine, monkeypatch):
    import service
    did, rec, data = mine
    monkeypatch.setattr(service, "hub_args", lambda: ["python3", "/x/server.py", "--port", "8787", "--bind", "100.64.0.10"])
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: "100.64.0.20")
    said = []
    assert joining.add(out=said.append, password=lambda: rec.append({"hash": "x"}) or 0) == 0
    assert did == [{"port": 8787, "bind": "100.64.0.20", "auth": False}]
    assert "100.64.0.20:8787/" in said[-1] and "100.64.0.10" not in said[-1]


def test_a_tailscale_bind_stays_when_the_address_is_unknown_or_given(mine, monkeypatch):
    import service
    did, rec, data = mine
    rec.append({"hash": "x"})
    monkeypatch.setattr(service, "hub_args", lambda: ["python3", "/x/server.py", "--port", "8787", "--bind", "100.64.0.10"])
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: None)
    assert joining.open_hub(out=lambda s: None) == "100.64.0.10:8787" and did == []
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: "100.64.0.20")
    assert joining.open_hub(address="100.64.0.10", out=lambda s: None) == "100.64.0.10:8787" and did == []
    assert joining.open_hub(address="100.64.0.30", out=lambda s: None) == "100.64.0.30:8787" and did[-1]["bind"] == "100.64.0.30"


def test_a_hub_bound_to_a_home_network_address_keeps_it(mine, monkeypatch):
    import service
    did, rec, data = mine
    rec.append({"hash": "x"})
    monkeypatch.setattr(service, "hub_args", lambda: ["python3", "/x/server.py", "--port", "8787", "--bind", "192.168.1.5"])
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: "100.64.0.20")
    assert joining.open_hub(out=lambda s: None) == "192.168.1.5:8787" and did == []


def test_add_stops_without_a_password_a_network_or_a_hub(mine, monkeypatch):
    import service
    did, rec, data = mine
    assert joining.add(out=lambda s: None, password=lambda: 1) == 1
    rec.append({"hash": "x"})
    assert joining.add(address="8.8.8.8", out=lambda s: None) == 1
    said = []
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: None)
    monkeypatch.setattr(joining, "_programs", lambda *a: ["/x/tailscale"])
    assert joining.add(out=said.append) == 1 and "not connected" in said.pop() and not said
    monkeypatch.setattr(joining, "_programs", lambda *a: [])
    assert joining.phone(out=said.append) == 1 and "your iPhone or iPad" in said.pop() and not said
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


# ---------- without a code: the computer asks, a person allows

@pytest.fixture
def door(hub, monkeypatch):
    where, data, server = hub
    monkeypatch.setattr(server, "DOOR", joining.Door())
    monkeypatch.setattr(server, "BOUND", ["100.64.0.10", 8787])
    monkeypatch.setattr(server, "LOCAL_TRUSTED", True)                      # the test's own requests are this computer's: signed in
    monkeypatch.setattr(joining.time, "sleep", lambda s: None)

    def person(op, **k):
        import urllib.error
        import urllib.request
        r = urllib.request.Request(f"http://{where}/api/joins", json.dumps({"op": op, **k}).encode(), {"X-Herdr-Web": server.TOKEN})
        try:
            with urllib.request.urlopen(r, timeout=5) as a:
                return a.status, json.loads(a.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    return where, server, person


def _knock(where, person, answer, name="studio", **k):
    """Ask to join while a person answers as soon as something waits. What the computer said, and what came of it."""
    said = []

    def nap(_):
        w = joins(where)["waiting"]
        if w:
            answer(w[0])
    return said, lambda: joining.knock(where, name, out=said.append, sleep=nap, **k)


def joins(where):
    return joining._call(where, "/api/joins")[1]


def test_a_person_allows_the_computer_that_shows_the_same_number(door):
    where, server, person = door
    assert person("open")[0] == 200
    seen = []
    said, go = _knock(where, person, lambda a: (seen.append(a), person("allow", id=a["id"], number=a["number"])))
    got = go()
    assert server.beacon_machine_of(got["key"]) == "studio" and "made-up-master" not in json.dumps(got)
    assert f"Number:  {seen[0]['number']}" in said[0] and "ticket" not in seen[0] and seen[0]["again"] is False
    assert joins(where)["open"] == 0 and joins(where)["waiting"] == []                             # one yes closes the door
    log = server.AUDIT_FILE.read_text()
    assert all(x in log for x in ("computer_asked", "computer_allowed", "computer_joined")) and got["key"] not in log


def test_nobody_can_ask_before_the_door_is_open_and_the_computer_waits_for_it(door):
    where, server, person = door
    assert joining._call(where, "/api/join/ask", {"machine": "studio"}) [1]["closed"] is True and joins(where)["waiting"] == []
    said, naps = [], []

    def nap(_):
        naps.append(1)
        if len(naps) == 3:
            person("open")
        for a in joins(where)["waiting"]:
            person("allow", id=a["id"], number=a["number"])
    assert joining.knock(where, "studio", out=said.append, sleep=nap)["key"]
    assert "Add a computer" in said[0] and len(said) == 2                                          # said once, not at every look


def test_no_and_a_wrong_number(door):
    where, server, person = door
    person("open")
    wrong = []
    said, go = _knock(where, person, lambda a: (wrong.append(person("allow", id=a["id"], number="x" + a["number"])[0]), person("refuse", id=a["id"], number=a["number"])))
    with pytest.raises(joining.JoinError, match="said no"):
        go()
    assert wrong == [409] and joins(where)["open"] > 0                                             # a no leaves the door open for the right one


def test_only_the_computer_that_asked_gets_the_key_and_once(door):
    where, server, person = door
    person("open")
    _, mine = joining._call(where, "/api/join/ask", {"machine": "studio"})
    person("allow", id=mine["id"], number=mine["number"])
    for other in ({"id": mine["id"], "ticket": "guess"}, {"id": mine["id"]}, {"id": "x", "ticket": mine["ticket"]}, {"id": ["x"], "ticket": 1}):
        assert joining._call(where, "/api/join/wait", other)[1] == {"ok": True, "state": "gone"}
    asked = {"id": mine["id"], "ticket": mine["ticket"]}
    again = joining._call(where, "/api/join/wait", asked)[1]
    assert joining._call(where, "/api/join/wait", asked)[1]["key"] and again["state"] == "allowed"


def test_reading_the_allowed_answer_again_gives_the_same_key_and_audits_once(door):
    where, server, person = door
    person("open")
    _, mine = joining._call(where, "/api/join/ask", {"machine": "studio"})
    person("allow", id=mine["id"], number=mine["number"])
    asked = {"id": mine["id"], "ticket": mine["ticket"]}
    first = joining._call(where, "/api/join/wait", asked)[1]
    again = joining._call(where, "/api/join/wait", asked)[1]
    assert first["state"] == again["state"] == "allowed" and first["key"] == again["key"]
    assert server.AUDIT_FILE.read_text().count("computer_joined") == 1


def test_who_may_open_and_allow(door, monkeypatch):
    where, server, person = door
    monkeypatch.setattr(server, "LOCAL_TRUSTED", False)                                            # now a stranger on the network
    assert joining._call(where, "/api/joins")[0] == 401 and person("open")[0] == 401
    assert not server.DOOR.view()["open"]
    monkeypatch.setattr(server, "LOCAL_TRUSTED", True)
    assert joining._call(where, "/api/joins", {"op": "open"})[0] == 403                             # another site in the browser has no page token
    assert not any("join" in t for t in __import__("re").findall(r"/api/agent/[a-z-]+", open(server.__file__).read()))      # and no assistant has a way to it


def test_a_hub_no_other_computer_can_reach_says_what_to_do(door, monkeypatch):
    where, server, person = door
    monkeypatch.setattr(server, "BOUND", ["127.0.0.1", 8787])
    code, d = person("open")
    assert code == 409 and "godctl add" in d["error"] and not server.DOOR.view()["open"]


def test_requests_through_a_proxy_are_not_taken(door):
    import urllib.error
    import urllib.request
    where, server, person = door
    person("open")
    r = urllib.request.Request(f"http://{where}/api/join/ask", b'{"machine": "studio"}', {"X-Forwarded-For": "8.8.8.8"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(r, timeout=5)
    assert e.value.code in (400, 403) and joins(where)["waiting"] == []


def test_a_name_that_is_there_and_one_that_was(door):
    where, server, person = door
    person("open")
    server.MACHINES["studio"] = {"t": time.time(), "data": {}}
    with pytest.raises(joining.JoinError, match="is there already"):
        joining.knock(where, "studio", out=lambda s: None)
    server.MACHINES["studio"]["t"] -= 3600
    joining._call(where, "/api/join/ask", {"machine": "studio"})
    assert server.DOOR.view()["waiting"][0]["again"] is True


def test_the_door_by_itself():
    d = joining.Door()
    assert d.ask("a", False, "100.64.0.1", now=1000) is None
    d.open(now=1000)
    first = d.ask("a", False, "100.64.0.1", now=1001)
    second = d.ask("a", True, "100.64.0.1", now=1002)                                              # asked again: the first is forgotten
    assert d.look(first["id"], first["ticket"], "100.64.0.1", now=1002)[0] == "gone" and [x["watch"] for x in d.view(now=1002)["waiting"]] == [True]
    assert d.look(second["id"], second["ticket"], "100.64.0.9", now=1002)[0] == "gone"             # from another address
    with pytest.raises(joining.JoinError, match="Another computer"):
        d.ask("a", False, "100.64.0.2", now=1003)
    for i in range(3, 7):
        d.ask(f"m{i}", False, f"100.64.0.{i}", now=1003)
    with pytest.raises(joining.JoinError, match="Too many"):
        d.ask("m8", False, "100.64.0.8", now=1003)
    assert len({x["number"] for x in d.view(now=1003)["waiting"]}) == 5
    assert d.view(now=1100)["waiting"] == []                                                       # they stopped asking
    with pytest.raises(joining.JoinError, match="too often"):
        for _ in range(joining.Door.TRIES + 1):
            d.ask("a", False, "100.64.0.1", now=1100)
    late = joining.Door()
    late.open(now=1)
    late.ask("a", False, "100.64.0.1", now=joining.LASTS - 1)
    assert late.view(now=joining.LASTS + 2) == {"open": 0, "waiting": []}


def test_an_answer_is_kept_for_two_minutes_and_does_not_block_a_new_ask():
    d = joining.Door()
    d.open(now=1000)
    first = d.ask("a", False, "100.64.0.1", now=1001)
    assert d.answer(first["id"], first["number"], True, now=1002) == "a"
    assert d.view(now=1003)["waiting"] == [] and not d.view(now=1003)["open"]
    one, two = d.look(first["id"], first["ticket"], "100.64.0.1", now=1004), d.look(first["id"], first["ticket"], "100.64.0.1", now=1004)
    assert one[:2] == two[:2] == ("allowed", "a") and one[2] is True and not two[2]
    assert d.look(first["id"], first["ticket"], "100.64.0.9", now=1004)[0] == "gone"             # from another address
    assert d.look(first["id"], "guess", "100.64.0.1", now=1004)[0] == "gone"                     # with another ticket
    d.open(now=1004)
    again = d.ask("a", False, "100.64.0.1", now=1005)
    assert again and [x["name"] for x in d.view(now=1005)["waiting"]] == ["a"]                   # the same name is free at once
    assert d.look(first["id"], first["ticket"], "100.64.0.1", now=1121)[0] == "allowed"          # just inside two minutes
    assert d.look(first["id"], first["ticket"], "100.64.0.1", now=1123)[0] == "gone"             # gone after it


def test_a_refused_answer_stays_too_and_counts_for_neither_limit():
    d = joining.Door()
    d.open(now=1000)
    asks = [d.ask(f"m{i}", False, f"100.64.0.{i}", now=1001) for i in range(1, 6)]
    assert d.answer(asks[0]["id"], asks[0]["number"], False, now=1002) == "m1"
    assert d.look(asks[0]["id"], asks[0]["ticket"], "100.64.0.1", now=1003)[:2] == ("refused", "m1")
    assert d.view(now=1003)["waiting"] and "m1" not in [x["name"] for x in d.view(now=1003)["waiting"]]
    assert d.ask("m1", False, "100.64.0.7", now=1003)                                             # same name, and one place is free again
    with pytest.raises(joining.JoinError, match="Too many"):
        d.ask("m9", False, "100.64.0.9", now=1003)
    assert d.look(asks[0]["id"], asks[0]["ticket"], "100.64.0.1", now=1122)[:2] == ("refused", "m1")  # two minutes after the no
    assert d.look(asks[0]["id"], asks[0]["ticket"], "100.64.0.1", now=1123)[0] == "gone"


def test_a_waiting_ask_goes_after_45_seconds_of_silence():
    d = joining.Door()
    d.open(now=1000)
    a = d.ask("a", False, "100.64.0.1", now=1001)
    assert d.look(a["id"], a["ticket"], "100.64.0.1", now=1045)[0] == "waiting"                  # 44 seconds after it was last seen
    assert d.look(a["id"], a["ticket"], "100.64.0.1", now=1090)[0] == "waiting"                  # 45: still there
    assert d.look(a["id"], a["ticket"], "100.64.0.1", now=1136)[0] == "gone"                     # 46: gone


def test_only_your_own_computers_are_looked_at():
    st = {"BackendState": "Running", "MagicDNSSuffix": "tail1.ts.net", "Self": {"UserID": 7}, "Peer": {
        "a": {"UserID": 7, "Online": True, "DNSName": "homeserver.tail1.ts.net.", "TailscaleIPs": ["100.64.0.10", "fd7a::1"]},
        "b": {"UserID": 8, "Online": True, "DNSName": "colleague.tail1.ts.net.", "TailscaleIPs": ["100.64.0.11"]},
        "c": {"UserID": 9, "Tags": ["tag:server"], "Online": True, "DNSName": "box.tail1.ts.net.", "TailscaleIPs": ["100.64.0.12"]},
        "d": {"UserID": 9, "Tags": ["tag:server"], "Online": True, "DNSName": "box.other.ts.net.", "TailscaleIPs": ["100.64.0.13"]},
        "e": {"UserID": 7, "Online": False, "DNSName": "off.tail1.ts.net.", "TailscaleIPs": ["100.64.0.14"]}}}
    assert joining.my_computers(st) == [("homeserver", "100.64.0.10"), ("box", "100.64.0.12")]
    assert joining.my_computers({**st, "BackendState": "NeedsLogin"}) == [] and joining.my_computers({}) == []


def test_setup_finds_the_hub_and_joins_after_one_question(second, door, monkeypatch):
    home, did = second
    where, server, person = door
    person("open")
    monkeypatch.setattr(joining, "find_hubs", lambda: [("homeserver", where, True)])
    real = joining.knock
    monkeypatch.setattr(joining, "knock", lambda h, m, w, out: real(h, m, w, out, sleep=lambda _: [person("allow", id=a["id"], number=a["number"]) for a in joins(where)["waiting"]]))
    asked, said = [], []
    assert setup_here.setup(ask=lambda q: asked.append(q) or "", out=said.append, machine="studio") == 0
    assert len(asked) == 1 and any("the hub on homeserver" in s for s in said) and not any(d[0] == "hub" for d in did)
    assert server.beacon_machine_of(joining.key_file().read_text().strip()) == "studio"


def test_setup_with_no_to_joining_makes_a_hub_of_its_own(second, monkeypatch):
    import projects
    home, did = second
    monkeypatch.setattr(joining, "find_hubs", lambda: [("homeserver", "100.64.0.10:8787", True)])
    asked = []

    def ask(q):
        asked.append(q)
        return ["n", "y"][len(asked) - 1]
    assert setup_here.setup(ask=ask, out=lambda s: None) == 0
    assert len(asked) == 2 and not any("projects" in q.lower() for q in asked)       # no projects question: the default is used
    assert projects.default_parent(str(home)) == "~/Projects" and not (home / "code").exists()
    assert any(d[0] == "hub" for d in did) and not any(d[0] == "beacon" for d in did) and not joining.key_file().exists()


def test_joining_without_tailscale_or_a_hub_says_so(second, monkeypatch):
    said = []
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: None)
    monkeypatch.setattr(joining.subprocess, "run", lambda *a, **k: None)
    assert not joining.wait_for_tailscale(said.append, sleep=lambda s: None) and "tailscale.com/download" in said[0]
    monkeypatch.setattr(joining, "tailscale_ip", lambda *a: "100.64.0.20")
    monkeypatch.setattr(joining, "find_hubs", lambda: [])
    assert joining.join(out=said.append) == 1 and "godctl add" in said[-1]
    monkeypatch.setattr(joining, "find_hubs", lambda: [("old", "100.64.0.10:8787", False)])
    assert joining.join(out=said.append) == 1 and "older" in said[-1]


def test_gvs_card_shows_the_number_and_y_allows_it():
    import curses
    import importlib.machinery
    import importlib.util
    from pathlib import Path
    l = importlib.machinery.SourceFileLoader("gv_mod_join", str(Path(__file__).resolve().parent.parent / "gv"))
    gv = importlib.util.module_from_spec(importlib.util.spec_from_loader("gv_mod_join", l))
    l.exec_module(gv)
    d = {"open": 900, "waiting": [], "address": "100.64.0.10:8787", "command": joining.GET, "found": True}

    def run(waiting, *keys):
        ui, sent, cards, left = gv.App.__new__(gv.App), [], [], list(keys)
        ui.hub_features, ui.msg = {"joins"}, ""
        ui.C = dict.fromkeys(("white", "accent", "dim", "blocked"), 0)
        ui.draw, ui.card = lambda: None, lambda t, lines, width=0: cards.append("\n".join(x[0] for x in lines)) or (0, 0)

        class Hub:
            def post(self, path, body):
                sent.append(body)
                return {**d, "waiting": waiting}

            def get(self, path):
                return {**d, "waiting": waiting}

        class Scr:
            timeout = refresh = lambda *a: None

            def get_wch(self):
                k = left.pop(0)
                if k is None:
                    raise curses.error
                return k
        ui.hub, ui.scr = Hub(), Scr()
        ui.do_add()
        return sent, cards, ui
    who = {"id": "a1", "name": "studio", "number": "0042", "watch": False, "again": True}
    sent, cards, ui = run([who], None, "\n", "y")                                                  # Enter alone does nothing: a yes is meant
    assert sent == [{"op": "open"}, {"op": "allow", "id": "a1", "number": "0042"}, {"op": "close"}]
    assert "0  0  4  2" in cards[0] and "takes the place" in cards[0] and "studio may join" in ui.msg and not ui.adding
    assert run([who], "n")[0][1]["op"] == "refuse"
    sent, cards, ui = run([], "y", "\x1b")                                                         # nobody asks: y is nothing, and leaving closes the door
    assert [x["op"] for x in sent] == ["open", "close"] and joining.GET in cards[0]
    ui.msg = ""
    ui.say_joins([who])
    assert "0042" in ui.msg and "/add" in ui.msg
    ui.msg = ""
    ui.say_joins([who])
    assert ui.msg == ""                                                                            # said once


# ---------- godctl phone

NAME = "homeserver.example.ts.net"


@pytest.fixture
def tailscale(mine, monkeypatch):
    """A made-up Tailscale: what it serves, and what it answers to `serve --bg`."""
    did, rec, data = mine
    rec.append({"hash": "x"})
    t = {"status": {"BackendState": "Running", "CertDomains": [NAME], "Self": {"DNSName": NAME + "."}}, "serving": {}, "answer": (True, ""), "asked": []}

    def ts(*args, **k):
        if args[0] == "status":
            return True, json.dumps(t["status"])
        if args[:2] == ("serve", "status"):
            return True, json.dumps(t["serving"])
        t["asked"].append(args)
        return t["answer"]
    monkeypatch.setattr(joining, "_ts", ts)
    monkeypatch.setattr(joining, "answers_https", lambda url: t.setdefault("checked", url) and True)
    return t


def serve(port, to, funnel=False):
    return {"TCP": {str(port): {"HTTPS": True}}, "Web": {f"{NAME}:{port}": {"Handlers": {"/": {"Proxy": to}}}}, **({"AllowFunnel": {f"{NAME}:{port}": True}} if funnel else {})}


def test_phone_opens_the_hub_asks_tailscale_and_shows_the_address(tailscale, mine):
    said = []
    assert joining.phone(out=said.append) == 0
    assert mine[0] == [{"port": 8787, "bind": "100.64.0.10", "auth": False}]                    # without this the hub refuses the https address
    assert tailscale["asked"] == [("serve", "--bg", "--https=443", "http://127.0.0.1:8787")]
    assert tailscale["checked"] == f"https://{NAME}" and f"https://{NAME}\n" in said[-1]


def test_phone_twice_changes_nothing(tailscale):
    tailscale["serving"] = serve(443, "http://127.0.0.1:8787")
    assert joining.phone(out=lambda s: None) == 0 and tailscale["asked"] == []


def test_phone_never_replaces_what_is_served_nor_uses_what_the_internet_can_open(tailscale):
    tailscale["serving"] = serve(443, "http://127.0.0.1:3000")
    said = []
    assert joining.phone(out=said.append) == 0
    assert tailscale["asked"] == [("serve", "--bg", "--https=8443", "http://127.0.0.1:8787")] and f"https://{NAME}:8443" in said[-1]
    assert joining.https_place(serve(443, "http://127.0.0.1:8787", funnel=True), NAME, 8787) == (8443, False)
    full = {"TCP": {str(p): {} for p in joining.HTTPS_PORTS}}
    assert joining.https_place(full, NAME, 8787) == (None, False)
    tailscale.update(serving=full, asked=[])
    assert joining.phone(out=said.append) == 1 and tailscale["asked"] == []


def test_phone_says_what_to_do_when_tailscale_says_no(tailscale, monkeypatch):
    said = []
    tailscale["answer"] = (False, "Serve is not enabled on your tailnet.\nTo enable, visit:\n\n  https://login.tailscale.com/f/serve?node=abc\n")
    assert joining.phone(out=said.append) == 1 and "https://login.tailscale.com/f/serve?node=abc" in said[-1]
    tailscale["answer"] = (False, "sending serve config: Access denied: serve config denied")
    assert joining.phone(out=said.append) == 1 and f"--operator={joining._me()}" in said[-1] and joining._me() != "$USER"
    tailscale["status"]["CertDomains"] = None
    assert joining.phone(out=said.append) == 1 and "HTTPS Certificates" in said[-1]
    tailscale["status"]["BackendState"] = "Stopped"
    assert joining.phone(out=said.append) == 1 and "isn't connected" in said[-1]
    tailscale["status"].update(BackendState="Running", CertDomains=[NAME])
    tailscale["answer"] = (True, "")
    monkeypatch.setattr(joining, "answers_https", lambda url: False)
    assert joining.phone(out=said.append) == 1 and "doesn't answer yet" in said[-1]


def test_a_tailscale_that_waits_for_the_person_is_stopped_and_its_link_kept(tmp_path):
    exe = tmp_path / "tailscale"
    exe.write_text("#!/bin/sh\necho 'To enable, visit: https://login.tailscale.com/f/serve?node=abc'\nexec sleep 30\n")
    exe.chmod(0o755)
    ok, said = joining._ts("serve", timeout=2, which=lambda x: str(exe))
    assert not ok and joining.LINK.search(said)[0] == "https://login.tailscale.com/f/serve?node=abc"
    exe.write_text("#!/bin/sh\necho 'Warning: client version differs' >&2\necho '{}'\n")
    assert joining._ts("status", "--json", which=lambda x: str(exe)) == (True, "{}")


@pytest.mark.parametrize("password", [True, False])
def test_a_hub_without_a_password_refuses_the_https_address(door, monkeypatch, password):
    """What `tailscale serve` sends: another host name and a forwarded header, over loopback."""
    import urllib.error
    import urllib.request
    where, server, person = door
    monkeypatch.setattr(server, "AUTH_ON", password)
    r = urllib.request.Request(f"http://{where}/api/app/hello", headers={"Host": NAME, "X-Forwarded-For": "100.64.0.7", "X-Forwarded-Proto": "https"})
    if password:
        assert json.loads(urllib.request.urlopen(r).read()) == {"app": "godview", "api": server.APP_API, "sign_in": True, "join": True}
    else:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(r)
        assert e.value.code == 403


def test_joining_says_what_the_hub_may_do_here_before_the_yes(second, monkeypatch):
    monkeypatch.setattr(joining, "find_hubs", lambda: [("homeserver", "100.64.0.10:8787", True)])
    for watch, want in ((False, "you can then start, message and answer agents here"), (True, "it only sees the agents here")):
        said = []
        joining.join(watch=watch, ask=lambda q: "n", out=said.append, hubs=joining.find_hubs())
        assert want in "\n".join(said)
