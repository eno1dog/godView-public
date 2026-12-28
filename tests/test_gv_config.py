"""gv's settings: neutral defaults, everything personal in ~/.config/gv/config.json, and a hub on this same computer."""
import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gvtools  # noqa: E402

_l = importlib.machinery.SourceFileLoader("gv_mod_config", str(ROOT / "gv"))
gv = importlib.util.module_from_spec(importlib.util.spec_from_loader("gv_mod_config", _l))
_l.exec_module(gv)


@pytest.fixture(autouse=True)
def labels(monkeypatch):
    monkeypatch.setattr(gvtools, "LABELS", dict(gvtools.LABELS))


def app(**cfg):
    a = gv.App.__new__(gv.App)
    a.cfg, a.hub_name, a.machines = {**gv.DEFAULTS, "local": "laptop", **cfg}, "hub", {"machines": []}
    return a


def test_no_config_file_means_a_hub_on_this_computer(tmp_path, monkeypatch):
    monkeypatch.setattr(gv, "CFG_FILE", str(tmp_path / "none.json"))
    c = gv.load_cfg()
    assert c["hub_ssh"] == "" and "127.0.0.1" in c["hub_web"] and c["short"] == c["ssh"] == {} and c["skip"] == []


def test_a_local_hub_is_reached_directly_and_says_so_when_it_is_not_running(monkeypatch):
    hub = gv.Hub({**gv.DEFAULTS, "local": "me"})
    assert hub.base == "http://127.0.0.1:8787"
    monkeypatch.setattr(hub, "_open", lambda: False)
    monkeypatch.setattr(gv.subprocess, "run", lambda *a, **k: pytest.fail("no ssh for a hub on this computer"))
    with pytest.raises(gv.HubError) as e:
        hub.connect()
    assert "no hub on this computer" in str(e.value) and e.value.not_sent
    assert gv.Hub({**gv.DEFAULTS, "hub_ssh": "box"}).base == "http://127.0.0.1:18788"


def test_with_a_local_hub_its_sessions_open_here_whatever_it_calls_itself():
    cfg = {**gv.DEFAULTS, "local": "me.lan"}
    gv.hub_is_here(cfg, "my-mac")
    row = {"machine": "my-mac", "pane": "w1:p1", "tool": "claude", "project": "app", "title": ""}
    assert cfg["local"] == "my-mac" and gv.open_command(cfg, row)[0] != "ssh"
    far = {**gv.DEFAULTS, "local": "laptop", "hub_ssh": "box"}
    gv.hub_is_here(far, "box")
    assert far["local"] == "laptop"


def test_machines_are_listed_in_the_configured_order():
    a = app(order=["studio", "hub", "gpu"])
    a.machines = {"machines": [{"machine": m} for m in ("zeta", "gpu", "laptop", "studio", "alpha")]}
    assert gv.App.machine_names(a) == ["laptop", "studio", "hub", "gpu", "alpha", "zeta"]
    a.cfg["order"] = []
    assert gv.App.machine_names(a) == ["laptop", "hub", "alpha", "gpu", "studio", "zeta"]


def test_codex_limits_come_from_the_machines_named(monkeypatch):
    monkeypatch.setattr(gvtools, "claude_limits", lambda: None)
    monkeypatch.setattr(gvtools, "codex_limits", lambda: None)
    monkeypatch.setattr(gvtools, "codex_limits_remote", lambda host: {"week": (91.0, "2d"), "from": host})
    a = app(codex_limits=["mac-studio", "no-route"], ssh={"mac-studio": "st"}, short={"mac-studio": "studio"})
    gv.App.load_limits(a)
    assert [n for n, _ in a.limits] == ["claude", "codex", "codex·studio"] and a.limits[2][1]["from"] == "st"
    assert "weekly" in gv.limit_warning(a.limits, "codex")


def test_launch_agent_names_come_from_the_config(tmp_path, monkeypatch):
    f = tmp_path / "config.json"
    f.write_text(json.dumps({"autostart_label": "com.me.gv", "tabnamer_label": "com.me.tabs"}))
    monkeypatch.setattr(gv, "CFG_FILE", str(f))
    gv.load_cfg()
    assert gvtools.autostart_path().endswith("/com.me.gv.plist") and gvtools.autostart_plist("/bin/gv")["Label"] == "com.me.gv"
    ran = []
    gvtools.reset_tabs(run=lambda c, **k: ran.append(c) or type("P", (), {"returncode": 0}))
    assert ran[0][-1].endswith("/com.me.tabs")
    gvtools.LABELS["tabnamer"] = ""
    assert gvtools.reset_tabs(run=lambda *a, **k: pytest.fail("nothing to restart")) is False


def test_codex_accounts_are_named_by_whose_they_are(monkeypatch):
    monkeypatch.setattr(gvtools, "claude_limits", lambda: None)
    monkeypatch.setattr(gvtools, "codex_limits", lambda: {"week": (5.0, "6d")})
    monkeypatch.setattr(gvtools, "codex_limits_remote", lambda host: {"week": (91.0, "2d")})
    a = app(codex_limits=["mac-studio"], ssh={"mac-studio": "st"}, short={"mac-studio": "studio"}, codex_owner={"": "Ann", "mac-studio": "Bo"})
    gv.App.load_limits(a)
    assert [n for n, _ in a.limits] == ["claude", "codex·Ann", "codex·Bo"]
    assert "weekly" in gv.limit_warning(a.limits, "codex")            # the warning still finds them by the tool's name


def test_a_reading_that_cannot_be_had_shows_the_last_one_older(monkeypatch):
    got = {"week": (40.0, "2d"), "age": 10.0}
    monkeypatch.setattr(gvtools, "claude_limits", lambda: None)
    monkeypatch.setattr(gvtools, "codex_limits", lambda: None)
    box = [got]
    monkeypatch.setattr(gvtools, "codex_limits_remote", lambda host: box[0])
    a = app(codex_limits=["mac-studio"], ssh={"mac-studio": "st"}, codex_owner={"mac-studio": "Bo"})
    clock = [1000.0]
    monkeypatch.setattr(gv.time, "time", lambda: clock[0])
    gv.App.load_limits(a)
    box[0], clock[0] = None, 1300.0                                   # the next try fails five minutes later
    gv.App.load_limits(a)
    assert a.limits[2][0] == "codex·Bo" and a.limits[2][1]["week"] == (40.0, "2d") and a.limits[2][1]["age"] == 310.0
    assert a.limits[0][1] is None                                      # never had one: still unread
