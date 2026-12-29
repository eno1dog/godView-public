"""godctl update and install.sh, against throwaway git repositories (no network)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import updater

HERE = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("git") or not shutil.which("sh"), reason="needs git and sh")


def git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=Tess", "-c", "user.email=tess@example.com", *a], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def pair(tmp_path):
    """A remote with one commit, and a copy cloned from it."""
    src = tmp_path / "work"
    src.mkdir()
    git(src, "init", "-q", "-b", "main")
    (src / "a.txt").write_text("one\n")
    git(src, "add", "."); git(src, "commit", "-qm", "first")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(remote)], check=True)
    copy = tmp_path / "copy"
    subprocess.run(["git", "clone", "-q", str(remote), str(copy)], check=True)
    return src, remote, copy


def publish(src, remote, text, subject):
    (src / "a.txt").write_text(text)
    git(src, "commit", "-qam", subject)
    git(src, "push", "-q", str(remote), "main")


def test_up_to_date_then_behind_then_updated(pair):
    src, remote, copy = pair
    s = updater.status(copy)
    assert s["ok"] and s["behind"] == 0 and updater.apply(copy)["why"] == "already up to date"
    publish(src, remote, "two\n", "Second thing")
    publish(src, remote, "three\n", "Third thing")
    s = updater.status(copy)
    assert s["behind"] == 2 and s["new"] == ["Third thing", "Second thing"]
    r = updater.apply(copy)
    assert r["ok"] and r["updated"] and r["from"] != r["to"] and r["restart"] and (copy / "a.txt").read_text() == "three\n"
    assert updater.status(copy)["behind"] == 0


def test_never_discards_your_changes_or_merges(pair):
    src, remote, copy = pair
    publish(src, remote, "two\n", "Second thing")
    (copy / "a.txt").write_text("mine\n")                                   # an edit that isn't committed
    r = updater.apply(copy)
    assert not r["ok"] and "uncommitted" in r["why"] and (copy / "a.txt").read_text() == "mine\n"
    git(copy, "checkout", "--", "a.txt")
    (copy / "b.txt").write_text("local\n"); git(copy, "add", "."); git(copy, "commit", "-qm", "local only")   # and one commit of your own
    r = updater.apply(copy)
    assert not r["ok"] and "fast-forward" in r["why"] and updater.status(copy)["ahead"] == 1


def test_a_copy_without_git_or_a_remote_says_so(tmp_path, pair):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "not made with git" in updater.status(plain)["why"]
    _, _, copy = pair
    git(copy, "checkout", "-q", "-b", "side")
    assert "doesn't follow" in updater.status(copy)["why"]


def test_an_unreachable_remote_is_reported_not_raised(pair):
    _, remote, copy = pair
    shutil.rmtree(remote)
    s = updater.status(copy)
    assert not s["ok"] and "could not reach" in s["why"]


def test_install_script_installs_updates_and_removes(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", "--no-hardlinks", str(HERE), str(remote)], check=True)
    env = {**os.environ, "HOME": str(tmp_path / "home"), "GODVIEW_REPO": str(remote), "GODVIEW_HOME": str(tmp_path / "gv"),
           "GODVIEW_BIN": str(tmp_path / "bin"), "GODVIEW_DATA": str(tmp_path / "data")}
    for k in ("GODVIEW_INSTALLED", "GODVIEW_URL"):
        env.pop(k, None)
    (tmp_path / "home").mkdir()
    run = lambda *a: subprocess.run(["sh", str(HERE / "install.sh"), *a], env=env, capture_output=True, text=True, cwd=str(tmp_path))
    dry = run("--dry-run")
    assert dry.returncode == 0 and "would" in dry.stdout and not (tmp_path / "gv").exists() and not (tmp_path / "bin").exists()
    r = run()
    assert r.returncode == 0, r.stdout + r.stderr
    for c in ("gv", "godctl", "godview-hub"):
        assert os.access(tmp_path / "bin" / c, os.X_OK)
    assert (tmp_path / "gv" / "server.py").exists() and "godctl update" in r.stdout
    chk = subprocess.run([str(tmp_path / "bin" / "godctl"), "update", "--check"], env=env, capture_output=True, text=True)
    assert json.loads(chk.stdout)["ok"] is True, chk.stdout + chk.stderr
    assert run().returncode == 0                                              # a second run is an update, and harmless
    assert run("--uninstall").returncode == 0 and not (tmp_path / "gv").exists() and not (tmp_path / "bin" / "gv").exists()


def test_install_script_refuses_a_folder_that_is_not_its_own(tmp_path):
    (tmp_path / "gv").mkdir()
    env = {**os.environ, "GODVIEW_REPO": str(tmp_path / "nowhere"), "GODVIEW_HOME": str(tmp_path / "gv"), "GODVIEW_BIN": str(tmp_path / "bin"), "HOME": str(tmp_path)}
    r = subprocess.run(["sh", str(HERE / "install.sh")], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "not a godView copy" in r.stdout + r.stderr


def test_the_watch_asks_once_a_day_and_says_what_to_do(pair, monkeypatch):
    src, remote, copy = pair
    t, asked = [1_000_000], []
    real = updater._git
    monkeypatch.setattr(updater, "_git", lambda root, *a, **k: (asked.append(1) if a[0] == "fetch" else None, real(root, *a, **k))[1])
    w = updater.Watch(copy, clock=lambda: t[0])
    assert w.look() == "" and len(asked) == 1
    publish(src, remote, "two\n", "second")
    t[0] += 600
    assert w.look() == "" and len(asked) == 1                                     # not a day later yet
    t[0] += 86400
    assert w.look() == "update" and len(asked) == 2 and w.asked == t[0]
    assert updater.Watch(copy, clock=lambda: t[0], asked=t[0]).look() == "update" and len(asked) == 2      # reopened: still known, nothing asked
    assert w.look(ask=False) == ""                                                # switched off
    assert updater.apply(copy)["updated"] and w.look() == ""                      # only a text file changed: nothing to restart
    (src / "server.py").write_text("x = 1\n")
    git(src, "add", ".")
    publish(src, remote, "three\n", "code")
    assert updater.apply(copy)["updated"] and w.look() == "restart"


def test_the_watch_tries_again_in_an_hour_and_never_nags_a_changed_copy(pair):
    src, remote, copy = pair
    t = [1_000_000]
    w = updater.Watch(copy, clock=lambda: t[0])
    remote.rename(remote.with_name("away"))
    assert w.look() == "" and w.next == t[0] + 3600 and not w.asked
    remote.with_name("away").rename(remote)
    publish(src, remote, "two\n", "second")
    t[0] += 3700
    assert w.look() == "update"
    (copy / "a.txt").write_text("mine\n")
    assert w.look() == ""                                                         # it could not be installed here
