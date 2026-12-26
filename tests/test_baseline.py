"""The open-source migration must not change what God View does. This freezes what other things depend on: how gv merges its
config, the digest that read-only displays poll (names and types of every field), and which files each bundle carries.

A failure means something changed. If that was the point of the change, record it again and read the diff before committing:
    python3 tests/test_baseline.py --update
"""
import importlib.machinery
import importlib.util
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FILE = Path(__file__).parent / "fixtures" / "baseline.json"
MY_CONFIG = ROOT / "private" / "gv-user-config.json"
PRIVATE_CFG = ROOT / "private" / "gv-config.json"            # this computer's real gv config (never committed)


def script(name):
    loader = importlib.machinery.SourceFileLoader("baseline_" + name, str(ROOT / name))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


def shape(v):
    """Field names and types, without the values."""
    if isinstance(v, dict):
        return {k: shape(v[k]) for k in sorted(v)}
    if isinstance(v, list):
        return [shape(v[0])] if v else []
    return "null" if v is None else "bool" if isinstance(v, bool) else "number" if isinstance(v, (int, float)) else type(v).__name__


def bundles():
    return {k: sorted(v) for k, v in script("godctl").BUNDLES.items()}         # without a private extras.json


def saved():
    return json.loads(FILE.read_text())


@pytest.fixture
def digest(tmp_path, monkeypatch):
    """The digest exactly as a display gets it over HTTP, from a made-up hub with one waiting agent, a pet, limits and a theme."""
    import gvtools
    import server
    for name in ("PET_FILE", "GV_REPORT_FILE", "DISPLAY_FILE", "TEXT_CHANNEL_FILE"):
        monkeypatch.setattr(server, name, tmp_path / name)
    monkeypatch.setattr(server, "PET", {"profile": None, "busy": 0.0})
    monkeypatch.setattr(server, "GV_REPORT", {"data": None})
    monkeypatch.setattr(server, "DISPLAY", {"data": None})
    monkeypatch.setattr(server, "AGENT_KEY", "baseline-key")
    monkeypatch.setattr(server, "HANDOFFS", {})
    pane = {"pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "blocked", "agent": "claude", "cwd": "/work/app",
            "terminal_title_stripped": "app"}
    snap = {"result": {"snapshot": {"panes": [pane], "workspaces": [{"workspace_id": "w1", "label": "app"}]}}}
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, snap))
    monkeypatch.setattr(server, "pane_last", lambda p: (p["pane_id"], ["Do you want to proceed?"]))
    monkeypatch.setattr(server, "read_prompt", lambda pid: {"summary": "run ls", "options": ["Allow once", "Reject"], "sig": "s1"})
    monkeypatch.setattr(server, "load_sessions", lambda ps: {})
    monkeypatch.setattr(server, "remote_panes", lambda now: ([], {}, {}, {}, {}, {}))
    monkeypatch.setattr(server, "remote_prompts", lambda: {})
    monkeypatch.setattr(server, "hardware_digest", lambda: [])     # depends on which computers report
    server.set_gv_report({"pet": gvtools.pet_profile({"pet": "fox"}, now=1000),
                          "limits": [{"name": "claude", "age_s": 5, "5h": {"pct": 20, "resets": "4h"}, "week": {"pct": 50, "resets": "2d"}}],
                          "theme": {"id": "dark", "label": "Dark", "bg": "#000000", "text": "#ffffff"}})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/agent/digest", headers={"Authorization": "Bearer baseline-key"})
        with urllib.request.urlopen(req, timeout=10) as r:
            yield json.loads(r.read())
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_digest_keeps_every_field_and_type(digest, request):
    assert digest["agents"] and digest["attention"] and digest["pet"] and digest["plan_limits"] and digest["theme"]
    got = shape(digest)
    if request.config.getoption("--update-baseline", default=False):
        FILE.write_text(json.dumps({"bundles": bundles(), "digest": got}, indent=1, sort_keys=True) + "\n")
    assert got == saved()["digest"]


def test_each_bundle_carries_the_same_files():
    got = bundles()
    assert got == saved()["bundles"]
    for files in got.values():
        assert [f for f in files if not (ROOT / f).exists()] == []


def test_gv_config_file_wins_over_the_defaults(tmp_path, monkeypatch):
    gv = script("gv")
    mine = {"hub_ssh": "hub", "hub_web": "http://hub:8787/godview", "port": 19999, "local": "laptop", "skip": ["nas"],
            "short": {"gpu-box": "gpu"}, "ssh": {"studio": "me@studio"}}
    f = tmp_path / "config.json"
    f.write_text(json.dumps(mine))
    monkeypatch.setattr(gv, "CFG_FILE", str(f))
    c = gv.load_cfg()
    assert {k: c[k] for k in ("hub_ssh", "hub_web", "port", "local", "skip")} == {k: mine[k] for k in ("hub_ssh", "hub_web", "port", "local", "skip")}
    assert c["short"]["gpu-box"] == "gpu" and c["ssh"]["studio"] == "me@studio"
    assert {"hub_ssh", "hub_web", "local", "port", "short", "skip", "ssh"} <= set(c)


@pytest.mark.skipif(not (PRIVATE_CFG.exists() and MY_CONFIG.exists()), reason="no private/ here (only on a computer being migrated)")
def test_my_config_file_gives_the_settings_gv_had_before(monkeypatch):
    """private/gv-user-config.json is what goes to ~/.config/gv/config.json: with it, every old setting is what it was."""
    gv = script("gv")
    monkeypatch.setattr(gv, "CFG_FILE", str(MY_CONFIG))
    got, before = gv.load_cfg(), json.loads(PRIVATE_CFG.read_text())
    assert {k: got[k] for k in before} == before


if __name__ == "__main__":
    sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", __file__] + (["--update-baseline"] if "--update" in sys.argv else [])))
