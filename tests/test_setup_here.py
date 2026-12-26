"""godctl init and the installed commands."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import setup_here

ROOT = Path(__file__).resolve().parent.parent


def test_missing_git_stops_before_anything_is_made(monkeypatch):
    lines = []
    assert setup_here.run(out=lines.append, which=lambda n: None) == 1
    assert "MISSING  git" in lines[1] and "Install what is missing" in lines[-1]


def test_init_creates_private_keys_in_the_data_folder_and_prints_the_next_steps(tmp_path):
    code = tmp_path / "code"                                                 # a clean copy: this folder may have keys of its own
    code.mkdir()
    for f in [*ROOT.glob("*.py"), *ROOT.glob("*.example.json"), ROOT / "godctl", ROOT / "MANAGER.md"]:
        shutil.copy(f, code)
    env = dict(os.environ, GODVIEW_DATA=str(tmp_path / "data"), HOME=str(tmp_path))
    for _ in range(2):                                                       # running it again keeps the same keys
        r = subprocess.run([sys.executable, str(code / "godctl"), "init", "--port", "9911"], env=env, capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        key = (tmp_path / "data" / "agent.key").read_text()
    assert (tmp_path / "data" / "agent.key").stat().st_mode & 0o077 == 0 and (tmp_path / "data" / "beacon.key").exists()
    assert (tmp_path / "data" / "agent.key").read_text() == key and key.strip() not in r.stdout
    assert "--port 9911" in r.stdout and "no password" in r.stdout


def test_every_file_the_hub_serves_is_in_the_package():
    import fnmatch
    import re
    toml = (ROOT / "pyproject.toml").read_text()
    globs = re.findall(r'"([^"]+)"', toml.split("godview_app = [")[1].split("]")[0])
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("godctl_pkg", str(ROOT / "godctl"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    for f in {f for files in mod.BUNDLES.values() for f in files if not (ROOT / f).is_dir()}:
        assert (f.endswith(".py") and "/" not in f) or any(fnmatch.fnmatch(f, g) for g in globs), f
