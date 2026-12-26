"""GODVIEW_DATA: the hub's keys, settings and history can live apart from its code. Unset, everything stays beside the code."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

import godclient
import server

ROOT = Path(__file__).resolve().parent.parent


def test_by_default_everything_stays_beside_the_code():
    assert server.DATA == server.ROOT and server.AGENT_KEY_FILE == server.ROOT / "agent.key"
    assert server.data_problem() is None and godclient.data_dir() == godclient.HERE


def test_no_state_file_is_tied_to_the_code_folder():
    src = (ROOT / "server.py").read_text()
    left = re.findall(r'ROOT / "([\w.-]+\.(?:json|key|strict|log))"', src)
    assert left == ["controllers.example.json", "agent.key"]       # the shipped example, and data_problem() looking for keys left behind
    assert "load_config(ROOT)" not in src


def test_it_refuses_a_folder_the_keys_were_never_moved_to(tmp_path, monkeypatch):
    code, data = tmp_path / "code", tmp_path / "data"
    code.mkdir()
    (code / "agent.key").write_text("k" * 40)
    monkeypatch.setattr(server, "ROOT", code)
    monkeypatch.setattr(server, "DATA", data)
    assert "has no keys" in server.data_problem() and not list(data.iterdir())
    shutil.copy(code / "agent.key", data)
    assert server.data_problem() is None
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(server, "DATA", tmp_path / "file" / "x")
    assert "cannot use the data folder" in server.data_problem()


def test_clients_on_the_hub_find_the_key_there(tmp_path, monkeypatch):
    for k in ("GODVIEW_KEY", "GODVIEW_KEY_FILE", "GODVIEW_BEACON_KEY"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / "agent.key").write_text("agent\n")
    (tmp_path / "beacon.key").write_text("beacon\n")
    monkeypatch.setenv("GODVIEW_DATA", str(tmp_path))
    assert godclient.find_key() == "agent" and godclient.find_key(beacon=True) == "beacon"


@pytest.mark.parametrize("apart", [True, False])
def test_a_real_hub_keeps_its_files_in_the_right_folder(tmp_path, apart):
    """Started from the hub bundle's own files, with an empty home and no herdr."""
    import importlib.machinery
    import importlib.util
    ld = importlib.machinery.SourceFileLoader("godctl_data", str(ROOT / "godctl"))
    godctl = importlib.util.module_from_spec(importlib.util.spec_from_loader("godctl_data", ld))
    ld.exec_module(godctl)
    code, data, home = tmp_path / "code", tmp_path / "data", tmp_path / "home"
    code.mkdir()
    home.mkdir()
    for f in godctl.BUNDLES["hub"]:
        (shutil.copytree if (ROOT / f).is_dir() else shutil.copy)(ROOT / f, code / f)
    before = {p.name for p in code.iterdir()}
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", **({"GODVIEW_DATA": str(data)} if apart else {})}
    p = subprocess.Popen([sys.executable, "server.py", "--port", str(port)], cwd=code, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        where = data if apart else code
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2).close()
                break
            except OSError:
                time.sleep(0.1)
        key = (where / "agent.key").read_text().strip()
        assert os.stat(where / "agent.key").st_mode & 0o077 == 0
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/agent/digest", headers={"Authorization": "Bearer " + key})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert "agents" in json.loads(r.read())
    finally:
        p.terminate()
        p.wait(10)
    new = {f.name for f in code.iterdir()} - before
    assert (new == set()) if apart else ({"agent.key", "beacon.key", "brain.key"} <= new and not data.exists())
