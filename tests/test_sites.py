"""Sites being built on a computer: found when asked, and opened for one device only."""
import json
import subprocess
import sys
import time
import urllib.request

import pytest

import beacon
import server
import sites
from test_app_auth import get, hub, post, sign_in  # noqa: F401
from test_auth import secured  # noqa: F401
from test_previews import free_port


@pytest.fixture
def site(tmp_path):
    p = tmp_path / "home/shop"
    p.mkdir(parents=True)
    (p / "index.html").write_text("<html><title>My  &amp;\n shop</title>hello")
    port = free_port()
    s = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"], cwd=p, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        if sites.look("127.0.0.1", port) is not None:
            break
        time.sleep(0.05)
    yield tmp_path / "home", port, s.pid
    s.kill()
    s.wait()


def test_both_ways_of_listing_ports_are_read():
    ss = 'LISTEN 0 511 127.0.0.1:5173 0.0.0.0:* users:(("node",pid=12,fd=20))\nLISTEN 0 5 [::1]:3000 [::]:* users:(("next-server",pid=13,fd=2))\nLISTEN 0 5 0.0.0.0:22 0.0.0.0:*\nLISTEN 0 5 100.64.0.2:9000 0.0.0.0:* users:(("x",pid=14,fd=2))'
    assert sites.parse_ss(ss) == {5173: ("127.0.0.1", 12, "node"), 3000: ("::1", 13, "next-server")}
    lsof = "p12\ncnode\nf20\nn127.0.0.1:5173\np13\ncPython\nf3\nn*:8000\nf4\nn[::1]:3000\nf5\nn100.64.0.2:9000\n"
    assert sites.parse_lsof(lsof) == {5173: ("127.0.0.1", 12, "node"), 8000: ("127.0.0.1", 13, "Python"), 3000: ("::1", 13, "Python")}


def test_a_real_site_is_found_with_its_title(site):
    home, port, pid = site
    found = sites.running(home)
    assert [(x["port"], x["title"], x["cwd"]) for x in found] == [(port, "My & shop", str((home / "shop").resolve()))]
    assert sites.running(home, skip=(pid,)) == []


def test_only_web_servers_in_project_folders_count(tmp_path):
    home = tmp_path.resolve()
    (home / "gv").mkdir()
    (home / "gv/godctl").write_text("")
    where = {1: str(home / "shop"), 2: str(home), 3: "/usr/lib", 4: str(home / "gv"), 5: str(home / ".vscode/x"), 6: str(home / "db"), 7: str(home / "low")}
    ports = {3000 + p: ("127.0.0.1", p, "ollama" if p == 6 else "node") for p in range(1, 7)}
    ports[80] = ("127.0.0.1", 7, "node")
    assert [x["port"] for x in sites.running(home, lambda: ports, where.get, lambda h, p: "")] == [3001]
    assert sites.running(home, lambda: ports, where.get, lambda h, p: None) == []       # it isn't a web server


def test_the_door_lets_in_one_device_and_closes_when_unused(site, monkeypatch):
    home, port, _ = site
    d = sites.Doors(lambda: "127.0.0.1", lambda: sites.running(home))
    monkeypatch.setattr(sites, "TAILNET", [sites.ipaddress.ip_network("100.64.0.0/10"), sites.ipaddress.ip_network("127.0.0.1/32")])
    for who in ("", "8.8.8.8", "192.168.1.5"):
        assert d.open(port, who)[0] is False
    assert d.open(port + 1, "127.0.0.1")[0] is False and not d.open_
    ok, url = d.open(port, "100.64.0.9")                                    # someone else's door: we are turned away
    assert ok
    with pytest.raises(OSError):
        urllib.request.urlopen(url, timeout=3)
    assert d.open(port, "127.0.0.1") == (True, url)
    assert b"hello" in urllib.request.urlopen(url, timeout=3).read()
    d.tidy(time.time() + sites.IDLE_S - 5)
    assert port in d.open_
    d.tidy(time.time() + sites.IDLE_S + 5)
    assert not d.open_
    with pytest.raises(OSError):
        urllib.request.urlopen(url, timeout=3)


def test_a_reporter_answers_the_hub(monkeypatch):
    monkeypatch.setattr(sites, "running", lambda home=None: [{"port": 5173}])
    monkeypatch.setattr(sites, "DOORS", type("D", (), {"open": staticmethod(lambda port, who: (port == 5173, f"http://100.64.0.2:{port}"))}))
    go = lambda op, **a: beacon.execute({"op": op, "args": {"pane": "w0:p0", **a}})
    assert json.loads(go("list_sites")[1]) == {"sites": [{"port": 5173}]}
    assert go("open_site", port=5173, who="100.64.0.9") == (True, '{"url": "http://100.64.0.2:5173"}')
    assert go("open_site", port=1, who="100.64.0.9")[0] is False and go("open_site", port="5173", who="x") == (False, "bad request") == go("open_site", port=5173)
    assert beacon.execute({"op": "open_site", "args": {"pane": "w0:p0", "port": 5173, "who": "x"}}, allow_control=False)[0] is False


def test_the_hub_asks_every_computer(monkeypatch):
    now = time.time()
    monkeypatch.setattr(server, "MACHINES", {m: {"t": now, "data": {"control": m != "view"}} for m in ("studio", "old", "view")})
    monkeypatch.setattr(sites, "running", lambda: [{"port": 3000, "title": "Here", "cwd": "/h/a", "by": "node", "host": "::1"}])
    ask = lambda m, op, a, w: ({"sites": [{"port": 5173, "title": "x" * 200, "cwd": "/h/b"}, {"port": "bad"}, 5]}, None, 200) if m == "studio" else (None, "op 'list_sites' is not allowed", 502)
    st, b = server.all_sites(ask)
    assert st == 200 and b["silent"] == ["old"]
    assert {(x["port"], len(x["title"])) for x in b["sites"]} == {(3000, 4), (5173, 80)} and "host" not in b["sites"][0]


def test_opening_through_the_hub(monkeypatch):
    monkeypatch.setattr(server, "MACHINES", {"studio": {"t": time.time(), "data": {"control": True}}, "gone": {"t": 0, "data": {"control": True}}, "view": {"t": time.time(), "data": {}}})
    says = lambda r, e=None: lambda m, op, a, w: (r, e, 200)
    assert server.open_site("studio", 5173, "100.64.0.9", says({"url": "http://100.64.0.2:45173"})) == (200, {"ok": True, "url": "http://100.64.0.2:45173"})
    assert server.open_site("studio", 5173, "x", says({"url": "https://evil.example/"}))[0] == 502
    assert "update it" in server.open_site("studio", 5173, "x", says(None, "op 'open_site' is not allowed"))[1]["error"]
    assert [server.open_site(m, p, "x")[0] for m, p in (("gone", 1), ("view", 1), ("nope", 1), ("studio", "1"), ("studio", True))] == [409, 403, 409, 400, 400]


def test_only_a_signed_in_device_gets_a_door(hub, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(sites, "DOORS", type("D", (), {"open": staticmethod(lambda port, who: (seen.append((port, who)) or True, "http://100.64.0.2:1"))}))
    assert post(hub, "/api/app/site", {"machine": "", "port": 3000})[0] in (401, 403) and not seen
    token = sign_in(hub)[0]
    assert post(hub, "/api/app/site", {"machine": "", "port": 3000}, token)[2]["url"] == "http://100.64.0.2:1" and seen == [(3000, "127.0.0.1")]
    monkeypatch.setattr(server, "all_sites", lambda: (200, {"sites": []}))
    assert get(hub, "/api/app/sites", token) == (200, {"sites": []})


def test_a_device_behind_tailscale_serve_is_let_in_by_its_own_address(hub, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(sites, "DOORS", type("D", (), {"open": staticmethod(lambda port, who: (seen.append(who) or True, "http://100.64.0.2:1"))}))
    token = sign_in(hub)[0]
    post(hub, "/api/app/site", {"machine": "", "port": 3000}, token, **{"X-Forwarded-For": "100.64.0.77"})
    post(hub, "/api/app/site", {"machine": "", "port": 3000}, token, **{"X-Forwarded-For": "6.6.6.6, 100.64.0.77"})   # the proxy's entry is the last
    post(hub, "/api/app/site", {"machine": "", "port": 3000}, token, **{"X-Forwarded-For": "not an address"})
    assert seen == ["100.64.0.77", "100.64.0.77", "127.0.0.1"]
