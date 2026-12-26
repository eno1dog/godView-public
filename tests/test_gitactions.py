import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gitview  # noqa: E402


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True, env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(cwd)})


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@t"), ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@t")):
        monkeypatch.setenv(k, v)
    r = tmp_path / "r"
    r.mkdir()
    sh(r, "git", "init", "-q", "-b", "main")
    (r / "a.txt").write_text("one\n")
    sh(r, "git", "add", "-A")
    sh(r, "git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "first commit")
    return r


def head(r):
    return subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def test_show_commit_returns_patch_text_and_refuses_anything_but_a_hex_id(repo):
    h = head(repo)
    t = gitview.show_commit(repo, h[:8])
    assert "first commit" in t and "+one" in t and "a.txt" in t
    for bad in ("--output=/tmp/x", "HEAD", "main; rm -rf /", "", None, "zz11zz11"):
        assert gitview.show_commit(repo, bad) is None
    assert gitview.show_commit(repo, "deadbeef") is None                              # a well-formed id that does not exist


def test_worktree_diff_lists_changes_and_untracked_files_and_caps_its_size(repo):
    assert gitview.worktree_diff(repo).startswith("nothing uncommitted")
    (repo / "a.txt").write_text("one\ntwo\n")
    (repo / "new.txt").write_text("fresh\n")
    t = gitview.worktree_diff(repo)
    assert "M a.txt" in t and "+two" in t and "new.txt" in t
    (repo / "big.txt").write_text("x" * 5000)
    sh(repo, "git", "add", "big.txt")
    assert "cut:" in gitview.worktree_diff(repo, max_chars=300)


def test_commit_all_adds_everything_validates_the_message_and_never_pushes(repo):
    assert gitview.commit_all(repo, "ok") == (False, "write a commit message of 3 to 500 characters")
    assert gitview.commit_all(repo, "fine message") == (False, "nothing to commit")
    (repo / "a.txt").write_text("changed\n")
    (repo / "b.txt").write_text("brand new\n")
    ok, msg = gitview.commit_all(repo, "  Add   b and change a \n second line ")
    assert ok and "Add b and change a second line" in msg
    log = subprocess.run(["git", "-C", str(repo), "log", "--format=%s", "-n1"], capture_output=True, text=True).stdout.strip()
    assert log == "Add b and change a second line"
    assert subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True).stdout == ""
    (repo / "c.txt").write_text("-n --amend")
    assert gitview.commit_all(repo, "--amend -a")[0] is True                          # a message that looks like a flag is just text
    assert subprocess.run(["git", "-C", str(repo), "log", "--format=%s", "-n1"], capture_output=True, text=True).stdout.strip() == "--amend -a"


def test_pull_fast_forwards_but_refuses_to_merge_or_clobber(repo, tmp_path):
    clone = tmp_path / "clone"
    sh(tmp_path, "git", "clone", "-q", str(repo), str(clone))
    assert gitview.pull_ff(clone) == (True, "Already up to date.")
    (repo / "a.txt").write_text("upstream\n")
    sh(repo, "git", "-c", "commit.gpgsign=false", "commit", "-q", "-am", "upstream change")
    ok, msg = gitview.pull_ff(clone)
    assert ok and (clone / "a.txt").read_text() == "upstream\n"
    (clone / "a.txt").write_text("local divergent\n")
    sh(clone, "git", "-c", "commit.gpgsign=false", "commit", "-q", "-am", "local change")
    (repo / "a.txt").write_text("upstream two\n")
    sh(repo, "git", "-c", "commit.gpgsign=false", "commit", "-q", "-am", "upstream two")
    ok, msg = gitview.pull_ff(clone)
    assert not ok and "git pull failed" in msg and (clone / "a.txt").read_text() == "local divergent\n"
