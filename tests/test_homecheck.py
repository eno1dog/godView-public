"""Can this computer be left alone? The notes about power, sleep, disk, logins and the Tailscale key."""
import json
import sys
import time
from collections import namedtuple
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import beacon  # noqa: E402
import homecheck  # noqa: E402
import server  # noqa: E402

NOW = 1_800_000_000.0
Usage = namedtuple("Usage", "total used free")


def says(text, code=0):
    return lambda args, **k: (code, text)


def iso(days):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW + days * 86400))


def test_power_and_sleep():
    on = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged; 0:00 remaining present: true"
    assert homecheck.power(says(on))["state"] == "ok"
    off = homecheck.power(says(on.replace("AC Power", "Battery Power").replace("100%", "41%")))
    assert off["state"] == "bad" and "41% left" in off["text"]
    assert homecheck.power(says("Now drawing from 'AC Power'\n")) is None                      # a desktop has no battery to watch
    table = "Battery Power:\n sleep                1\nAC Power:\n displaysleep         10\n sleep                %s\n"
    assert homecheck.sleep(says(table % 0))["state"] == "ok"                                   # the battery's own setting doesn't matter
    late = homecheck.sleep(says(table % 5))
    assert late["state"] == "warn" and "after 5 min" in late["text"]
    assert homecheck.sleep(says("", 1)) is None


def test_disk():
    assert [homecheck.disk(Usage(0, 0, gb * 1e9))["state"] for gb in (200, 12, 2)] == ["ok", "warn", "bad"]


def test_logins_say_until_when_and_never_guess():
    here = lambda name: "/bin/" + name
    claude = lambda d: homecheck.claude(NOW, says("a notice first\n" + json.dumps(d)), here)
    assert claude({"loggedIn": True, "loginExpiresAt": iso(28.5)})["state"] == "ok" and "28 days" in claude({"loggedIn": True, "loginExpiresAt": iso(28.5)})["text"]
    assert claude({"loggedIn": True, "loginExpiresAt": iso(3)})["state"] == "warn"
    assert claude({"loggedIn": True, "loginExpiresAt": iso(-1)})["state"] == "bad"
    assert claude({"loggedIn": False})["state"] == "bad" and claude({"loggedIn": True})["text"] == "signed in"
    assert claude({"something": "else"}) is None and homecheck.claude(NOW, says("error: unknown command"), here) is None
    assert homecheck.claude(NOW, says("{}"), lambda n: None) is None
    assert homecheck.codex(says("Logged in using ChatGPT"), here)["state"] == "ok"
    assert homecheck.codex(says("Not logged in", 1), here)["state"] == "bad" and homecheck.codex(says("usage: codex", 2), here) is None


def test_tools_are_found_with_a_services_short_path(tmp_path, monkeypatch):
    (tmp_path / ".local/bin").mkdir(parents=True)
    exe = tmp_path / ".local/bin/claude"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(homecheck.Path, "home", lambda: tmp_path)
    assert homecheck.find("claude") == str(exe) and homecheck.find("no-such-tool") is None


def test_the_tailscale_key():
    here = lambda name: "/bin/" + name
    ts = lambda me, **d: homecheck.tailscale(NOW, says(json.dumps({"BackendState": "Running", "Self": me, **d})), here)
    assert ts({"KeyExpiry": iso(90)})["state"] == "ok" and ts({"KeyExpiry": iso(20)})["state"] == "warn" and ts({"KeyExpiry": iso(-2)})["state"] == "bad"
    assert "doesn't end" in ts({})["text"] and ts({"Expired": True})["state"] == "bad" and ts({}, BackendState="NeedsLogin")["state"] == "bad"


def test_one_failing_check_leaves_the_others(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("no")
    monkeypatch.setattr(homecheck, "codex", broken)
    monkeypatch.setattr(homecheck, "claude", lambda now: homecheck._note("Claude login", "ok", "signed in"))
    monkeypatch.setattr(homecheck, "tailscale", lambda now: None)
    assert [r["name"] for r in homecheck.collect(NOW, mac=False)] == ["disk space", "Claude login"]


def test_only_a_computer_marked_always_on_is_checked(tmp_path):
    asked = []
    w = homecheck.Watch(tmp_path / "always-on", lambda: asked.append(1) or [{"name": "power", "state": "ok", "text": "plugged in", "t": time.time()}])
    assert w.notes() == [] and not asked
    (tmp_path / "always-on").write_text("")
    w.notes()
    for _ in range(100):
        if w.notes():
            break
        time.sleep(0.02)
    assert w.notes()[0]["name"] == "power" and len(asked) == 1                                 # and not again for five minutes
    (tmp_path / "always-on").unlink()
    assert w.notes() == []


def test_the_notes_travel_and_the_hub_watches_its_own_computer(monkeypatch):
    rows = [homecheck._note(f"n{i}", "ok", "fine") | {"t": time.time(), "age": 1} for i in range(9)]
    assert len(beacon.clean_machine({"machine": "laptop", "panes": [], "workspaces": [], "services": rows})["services"]) == 9
    monkeypatch.setattr(homecheck.WATCH, "notes", lambda now=None: [homecheck._note("Claude login", "bad", "signed out") | {"t": time.time()}])
    monkeypatch.setattr(server.servicestatus, "collect", lambda *a, **k: [])
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setitem(server.WATCH, "svc", {})
    sent = []
    monkeypatch.setattr(server, "notify_alert", lambda event, key, **k: sent.append((event, k.get("detail"))))
    monkeypatch.setattr(server, "audit_system", lambda *a, **k: None)
    assert server.machines_payload()["local_services"][0]["text"] == "signed out"
    server.watch_services("home", server.local_services())
    server.watch_services("home", server.local_services())
    assert len(sent) == 1 and sent[0][0] == "service" and "Claude login on home: signed out" in sent[0][1]
