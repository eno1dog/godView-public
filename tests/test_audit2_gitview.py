"""Regression tests for pull prompting, included-file containment, and the changes cache."""
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import gitview  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.name=T", "-c", "user.email=t@t", *a],
                          capture_output=True, text=True, check=True).stdout


def test_pull_never_waits_for_a_terminal_password(monkeypatch):
    seen = []
    monkeypatch.setattr(gitview, "_run", lambda path, *a, **kw: (seen.append((a, kw)) or (0, "up to date\n", "")))
    ok, text = gitview.pull_ff("/repo")
    assert ok and "up to date" in text and seen[0][0] == ("pull", "--ff-only")
    assert seen[0][1]["env"] == {"GIT_TERMINAL_PROMPT": "0"}


def test_included_files_are_never_made_through_a_link_in_the_worktree(tmp_path):
    top = tmp_path / "proj"
    top.mkdir()
    git(top, "init", "-q")
    (top / ".gitignore").write_text("secret.env\n")
    (top / ".worktreeinclude").write_text("secret.env\n")
    (top / "dir/sub").mkdir(parents=True)
    (top / "dir/sub/secret.env").write_text("secret")

    outside, wt = tmp_path / "outside", tmp_path / "wt"
    outside.mkdir()
    wt.mkdir()
    (wt / "dir").symlink_to(outside, target_is_directory=True)
    assert gitview.copy_included(str(top), str(wt)) == 0
    assert not (outside / "sub").exists()                       # no directory was made outside the new worktree

    wt2 = tmp_path / "wt2"
    wt2.mkdir()
    assert gitview.copy_included(str(top), str(wt2)) == 1
    assert (wt2 / "dir/sub/secret.env").read_text() == "secret"


def test_changes_cache_is_bounded_and_does_not_duplicate_background_work(monkeypatch):
    monkeypatch.setattr(gitview, "_CHANGES", {})
    monkeypatch.setattr(gitview, "_CHANGES_BUSY", set())
    monkeypatch.setattr(gitview, "_CHANGES_SEM", None)
    monkeypatch.setattr(gitview, "CHANGES_KEEP", 3)
    monkeypatch.setattr(gitview, "CHANGES_TTL", 10)
    for i in range(5):
        assert gitview.changes_cached(f"/p{i}", now=100 + i, compute=lambda p, i=i: i, background=False) == i
    assert len(gitview._CHANGES) == 3 and "/p4" in gitview._CHANGES and "/p0" not in gitview._CHANGES

    started, gate = [], threading.Event()

    def slow(p):
        started.append(p)
        gate.wait(2)
        return 7

    assert gitview.changes_cached("/slow", now=time.time(), compute=slow, background=True) is None
    assert gitview.changes_cached("/slow", now=time.time(), compute=slow, background=True) is None
    assert "/slow" in gitview._CHANGES_BUSY
    gate.set()
    for _ in range(200):
        with gitview._CHANGES_LOCK:
            if "/slow" not in gitview._CHANGES_BUSY:
                break
        time.sleep(0.01)
    assert started == ["/slow"] and gitview._CHANGES["/slow"][1] == 7
