"""Regression tests for settings, shell rc, and worktree-setup files written safely."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import doctor  # noqa: E402
import setup_here  # noqa: E402
import wtsetup  # noqa: E402


def test_shell_update_writes_through_a_link_atomically_and_keeps_its_mode(tmp_path, monkeypatch):
    target = tmp_path / "dotfiles" / "zshrc"
    target.parent.mkdir()
    target.write_text("alias x='y'\n")
    os.chmod(target, 0o600)
    link = tmp_path / ".zshrc"
    link.symlink_to(target)
    assert setup_here.add_to_shell(link, "zsh", "/bin", tmp_path)
    assert link.is_symlink() and "godview" in target.read_text()
    assert target.stat().st_mode & 0o777 == 0o600
    assert not list(target.parent.glob(".zshrc.*.tmp"))
    assert setup_here.remove_from_shell(link)
    assert link.is_symlink() and target.read_text() == "alias x='y'\n" and target.stat().st_mode & 0o777 == 0o600


def test_shell_update_leaves_the_old_file_when_the_replace_fails(tmp_path, monkeypatch):
    rc = tmp_path / ".zshrc"
    rc.write_text("mine\n")
    monkeypatch.setattr(setup_here.os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        setup_here.add_to_shell(rc, "zsh", "/bin", tmp_path)
    assert rc.read_text() == "mine\n" and not list(tmp_path.glob(".zshrc.*.tmp"))


def test_doctor_save_is_private_atomic_and_safe_on_failure(tmp_path, monkeypatch):
    real = tmp_path / "settings.json"
    real.write_text("{}")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    doctor._save(link, {"a": 1}, mode=0o600)
    assert link.is_symlink() and json.loads(real.read_text()) == {"a": 1}
    assert real.stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob(".settings.json.*.tmp"))
    real.write_text("keep")
    monkeypatch.setattr(doctor.os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("no room")))
    with pytest.raises(OSError):
        doctor._save(real, {"b": 2})
    assert real.read_text() == "keep" and not list(tmp_path.glob(".settings.json.*.tmp"))


@pytest.fixture
def wt_for_setup(tmp_path, monkeypatch):
    root = tmp_path / "gv-worktrees"
    wt = root / "wt"
    wt.mkdir(parents=True)
    monkeypatch.setattr(wtsetup, "read", lambda p: ("true\n", None))
    monkeypatch.setattr(wtsetup, "approved", lambda p, t: True)
    monkeypatch.setattr(wtsetup, "_key", lambda p: str(tmp_path / "main"))
    monkeypatch.setattr(wtsetup.gitview, "toplevel", lambda p: p)
    monkeypatch.setattr(wtsetup, "_shell", lambda: "/bin/sh")
    return root, wt


def test_worktree_setup_log_never_follows_a_symlink(wt_for_setup, tmp_path, monkeypatch):
    root, wt = wt_for_setup
    target = tmp_path / "outside.log"
    target.write_text("do not touch\n")
    log = wt / "godview-setup.log"
    log.symlink_to(target)
    monkeypatch.setattr(wtsetup, "_log", lambda p: str(log))
    r = wtsetup.begin(str(wt), wait=0.5, root=str(root))
    assert r["state"] == "failed" and "could not start" in r["say"]
    assert target.read_text() == "do not touch\n" and log.is_symlink()


def test_worktree_setup_log_is_private(wt_for_setup, monkeypatch):
    root, wt = wt_for_setup
    log = wt / "godview-setup.log"
    monkeypatch.setattr(wtsetup, "_log", lambda p: str(log))
    r = wtsetup.begin(str(wt), wait=2, root=str(root))
    assert r["state"] == "ok", r
    assert log.stat().st_mode & 0o777 == 0o600 and "[setup done" in log.read_text()
