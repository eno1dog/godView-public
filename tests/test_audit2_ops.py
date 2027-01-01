"""Regression tests for installer guards, launchers, tunnels, logs, and gv notifications."""
import ast
import importlib.machinery
import importlib.util
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent

_l = importlib.machinery.SourceFileLoader("gv_audit2", str(ROOT / "gv"))
_s = importlib.util.spec_from_loader("gv_audit2", _l)
gv = importlib.util.module_from_spec(_s)
_l.exec_module(gv)


def make_env(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path / "home"), "GODVIEW_HOME": str(tmp_path / "gv"),
           "GODVIEW_BIN": str(tmp_path / "bin"), "GODVIEW_DATA": str(tmp_path / "data")}
    for k in ("GODVIEW_REPO", "GODVIEW_URL", "GODVIEW_INSTALLED", "GODVIEW_BRANCH", "ZDOTDIR"):
        env.pop(k, None)
    (tmp_path / "home").mkdir(exist_ok=True)
    return env


def fake_bin(directory, name, body):
    p = directory / name
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(0o755)
    return p


def git(d, *a):
    subprocess.run(["git", "-C", str(d), "-c", "user.name=T", "-c", "user.email=t@t", *a],
                   capture_output=True, text=True, check=True)


@pytest.mark.skipif(not shutil.which("sh"), reason="needs sh")
def test_uninstall_dry_run_changes_nothing_and_real_uninstall_only_removes_our_copy(tmp_path):
    env = make_env(tmp_path)
    gvdir, bindir = Path(env["GODVIEW_HOME"]), Path(env["GODVIEW_BIN"])
    (gvdir / ".git").mkdir(parents=True)
    for f in ("server.py", "godctl", "install.sh"):
        (gvdir / f).write_text("# godview\n")
    bindir.mkdir()
    (bindir / "gv").write_text("#!/bin/sh\n# godview-installer\n")
    dry = subprocess.run(["sh", str(ROOT / "install.sh"), "--uninstall", "--dry-run"], env=env, capture_output=True, text=True)
    assert dry.returncode == 0 and "would remove" in dry.stdout and "removed " not in dry.stdout
    assert gvdir.exists() and (bindir / "gv").exists()
    real = subprocess.run(["sh", str(ROOT / "install.sh"), "--uninstall"], env=env, capture_output=True, text=True)
    assert real.returncode == 0 and not gvdir.exists() and not (bindir / "gv").exists()


@pytest.mark.skipif(not shutil.which("sh"), reason="needs sh")
def test_uninstall_and_update_refuse_a_git_folder_that_is_not_a_godview_copy(tmp_path):
    env = make_env(tmp_path)
    gvdir, bindir = Path(env["GODVIEW_HOME"]), Path(env["GODVIEW_BIN"])
    (gvdir / ".git").mkdir(parents=True)
    (gvdir / "keep.txt").write_text("mine\n")
    bindir.mkdir()
    (bindir / "gv").write_text("#!/bin/sh\n# godview-installer\n")
    r = subprocess.run(["sh", str(ROOT / "install.sh"), "--uninstall"], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "not a godView copy" in r.stdout + r.stderr
    assert (gvdir / "keep.txt").exists() and (bindir / "gv").exists()
    r = subprocess.run(["sh", str(ROOT / "install.sh"), "--no-setup"], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "not a godView copy" in r.stdout + r.stderr and (gvdir / "keep.txt").exists()


@pytest.mark.skipif(not shutil.which("sh") or not shutil.which("git"), reason="needs sh and git")
def test_launchers_handle_spaces_and_quotes_in_the_install_path(tmp_path):
    src = tmp_path / "repo"
    src.mkdir()
    git(src, "init", "-q", "-b", "main")
    (src / "server.py").write_text("")
    (src / "install.sh").write_text("")
    (src / "godctl").write_text("import sys\n")
    (src / "launch.py").write_text("import sys\n\ndef gv():\n    print('GOT', sys.argv[1:])\n")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "minimal")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    gvdir = home / "gv code's"
    bindir = tmp_path / "bin with space"
    env = {**os.environ, "HOME": str(home), "GODVIEW_REPO": str(src), "GODVIEW_HOME": str(gvdir),
           "GODVIEW_BIN": str(bindir), "GODVIEW_DATA": str(tmp_path / "data")}
    for k in ("GODVIEW_URL", "GODVIEW_INSTALLED"):
        env.pop(k, None)
    r = subprocess.run(["sh", str(ROOT / "install.sh"), "--no-setup"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    launcher = bindir / "gv"
    text = launcher.read_text()
    assert launcher.exists() and "godview-installer" in text and "gv code" in text
    got = subprocess.run([str(launcher), "a b", "x'y", "$HOME"], env=env, capture_output=True, text=True, timeout=30)
    assert got.returncode == 0, got.stdout + got.stderr
    assert got.stdout.startswith("GOT ") and ast.literal_eval(got.stdout.strip()[4:]) == ["a b", "x'y", "$HOME"]


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
def test_herdr_up_log_file_is_private_and_not_at_a_predictable_shared_path(tmp_path):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_bin(bin_dir, "herdr", "exit 0")
    fake_bin(bin_dir, "opencode", "exit 0")
    fake_bin(bin_dir, "curl", "exit 1")
    fake_bin(bin_dir, "sleep", "exit 0")
    fake_bin(bin_dir, "open", "exit 0")
    fake_bin(bin_dir, "python3", 'printf "%s\\n" "$*"')
    env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""), "TMPDIR": str(tmp)}
    r = subprocess.run([shutil.which("bash"), str(ROOT / "herdr-up")], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stdout + r.stderr
    m = re.search(r"web UI started \(log: (.+)\)", r.stdout)
    assert m, r.stdout
    log = Path(m.group(1))
    assert log.parent.parent == tmp and log.parent.name.startswith("herdr-web.")
    for _ in range(100):
        if log.exists() and "--port" in log.read_text():
            break
        time.sleep(0.02)
    assert "--port 8787" in log.read_text()
    assert log.parent.stat().st_mode & 0o777 == 0o700 and log.stat().st_mode & 0o777 == 0o600


def run_tunnel_once(tmp_path, alias):
    bin_dir = tmp_path / f"bin-{bool(alias)}"
    bin_dir.mkdir()
    log = tmp_path / f"ssh-argv-{bool(alias)}.txt"
    fake_bin(bin_dir, "ssh", 'printf "%s\\n" "$@" > "$SSH_LOG_ARGV"')
    env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""), "SSH_LOG_ARGV": str(log)}
    if alias is None:
        env.pop("GODVIEW_TUNNEL_ALIAS", None)
    else:
        env["GODVIEW_TUNNEL_ALIAS"] = alias
    p = subprocess.Popen(["/bin/sh", str(ROOT / "godview-tunnel"), "user", "18787", "target:8787", "192.168.1.5"],
                         env=env, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(200):
            if log.exists() and log.read_text().splitlines()[-1:]:
                lines = log.read_text().splitlines()
                if lines[-1] == "user@192.168.1.5":
                    return lines
            time.sleep(0.01)
        return log.read_text().splitlines() if log.exists() else []
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.wait()


def test_tunnel_passes_host_key_alias_as_one_quoted_argument(tmp_path):
    lines = run_tunnel_once(tmp_path, 'my "alias" *')
    assert 'HostKeyAlias=my "alias" *' in lines
    assert lines[lines.index('HostKeyAlias=my "alias" *') - 1] == "-o"
    assert "-N" in lines and "-o" in lines and "127.0.0.1:18787:target:8787" in lines and "user@192.168.1.5" in lines
    lines = run_tunnel_once(tmp_path, None)
    assert not any(line.startswith("HostKeyAlias=") for line in lines)
    assert "-N" in lines and "user@192.168.1.5" in lines


def test_attach_script_uses_a_private_temp_file_and_stays_valid_shell():
    s = gv.attach_script("wE:p1", "studio: codex · it's")
    assert '"${TMPDIR:-/tmp}/gvattach.XXXXXX"' in s
    assert "gvattach.$$" not in s and "Could not make a temporary file" in s
    for sh in filter(shutil.which, ("sh", "bash", "zsh")):
        assert subprocess.run([sh, "-n", "-c", s]).returncode == 0, sh


def test_notify_passes_text_and_title_as_arguments_not_into_the_script(monkeypatch):
    calls, done = [], threading.Event()

    def fake_run(argv, **kw):
        calls.append(argv)
        done.set()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(gv, "subprocess", SimpleNamespace(run=fake_run, SubprocessError=subprocess.SubprocessError))
    text, title = 'hi "there" \\ $(touch x)\nline2', 'title "with" quotes'
    gv.notify(text, title)
    assert done.wait(2)
    argv = calls[0]
    assert argv[0] == "osascript" and argv[1] == "-e" and "on run argv" in argv[2] and "display notification (item 1 of argv)" in argv[2]
    assert argv[-3:] == ["--", text, title]
