"""A new worktree gets the private files the project names, and nothing else."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gitview  # noqa: E402


def git(d, *a):
    subprocess.run(["git", "-C", str(d), "-c", "user.name=a", "-c", "user.email=a@example.com", *a], check=True, capture_output=True)


def test_private_files_come_along(tmp_path):
    top = tmp_path / "app"
    (top / "conf").mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "main", str(top))
    (top / ".gitignore").write_text(".env*\nconf/\nlink\n")
    (top / ".worktreeinclude").write_text(".env\nconf/*.key\nlink\nnotes.txt\nREADME.md\n")
    (top / "README.md").write_text("tracked\n")
    git(top, "add", ".")
    git(top, "commit", "-qm", "one")
    (top / "README.md").write_text("changed, not committed\n")
    (top / ".env").write_text("A=1\n")
    os.chmod(top / ".env", 0o600)
    (top / ".env.other").write_text("no\n")
    (top / "conf" / "a é.key").write_text("k\n")
    (top / "conf" / "b.txt").write_text("no\n")
    (top / "notes.txt").write_text("new, but git doesn't ignore it\n")
    (tmp_path / "secret").write_text("outside\n")
    (top / "link").symlink_to(tmp_path / "secret")
    ok, wt = gitview.session_worktree(str(top), "claude", root=str(tmp_path / "wt"))
    assert ok, wt
    got = {str(p.relative_to(wt)) for p in Path(wt).rglob("*") if p.is_file() and p.name != ".git"}
    assert got == {".gitignore", ".worktreeinclude", "README.md", ".env", "conf/a é.key"}
    assert (Path(wt) / "README.md").read_text() == "tracked\n" and (Path(wt) / ".env").stat().st_mode & 0o777 == 0o600
    assert gitview._git(wt, "status", "--porcelain") == ""
    (top / ".worktreeinclude").unlink()
    ok, wt = gitview.session_worktree(str(top), "codex", root=str(tmp_path / "wt"))
    assert ok and not (Path(wt) / ".env").exists()
