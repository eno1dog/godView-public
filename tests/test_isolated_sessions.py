"""Isolated sessions: gv N in its own worktree on a gv/ branch, then merge or shelve it from the main checkout."""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import gitview  # noqa: E402


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True).stdout


def repo(tmp_path):
    d = tmp_path / "My Proj"
    d.mkdir()
    git(d, "init", "-q", "-b", "main")
    git(d, "config", "user.email", "t@t")
    git(d, "config", "user.name", "t")
    (d / "a.txt").write_text("one\n")
    git(d, "add", "-A")
    git(d, "commit", "-qm", "start")
    return d


def test_session_worktree_is_a_gv_branch_off_main_and_leaves_the_folder_alone(tmp_path):
    d = repo(tmp_path)
    (d / "a.txt").write_text("one\nmine, uncommitted\n")
    ok, wt = gitview.session_worktree(str(d), "Claude", root=str(tmp_path / "wts"), now=0)
    assert ok, wt
    assert os.path.basename(wt).startswith("my-proj-claude-") and os.path.isdir(wt)
    br = git(wt, "rev-parse", "--abbrev-ref", "HEAD").strip()
    assert br.startswith("gv/claude-") and gitview.AGENT_BRANCH.match(br)
    assert (Path(wt) / "a.txt").read_text() == "one\n"                              # off main, not the person's edits
    assert git(d, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert "mine, uncommitted" in (d / "a.txt").read_text()
    assert os.path.realpath(gitview.main_checkout(wt)) == os.path.realpath(str(d))
    assert os.path.realpath(gitview.branch_worktree(str(d), br)) == os.path.realpath(wt)
    assert gitview.branch_worktree(str(d), "main") is None                          # the main checkout is not a linked worktree
    ok2, why = gitview.session_worktree(str(d), "claude", root=str(tmp_path / "wts"), now=0)
    assert not ok2 and "already exists" in why                                      # same second: refused, never reused


def test_merge_from_the_worktree_runs_in_the_main_checkout_and_refuses_uncommitted(tmp_path):
    d = repo(tmp_path)
    ok, wt = gitview.session_worktree(str(d), "codex", root=str(tmp_path / "wts"))
    br = git(wt, "rev-parse", "--abbrev-ref", "HEAD").strip()
    (Path(wt) / "b.txt").write_text("agent work\n")
    ok, msg = gitview.merge_branch(wt, br)
    assert not ok and "uncommitted" in msg                                          # the agent has not committed yet
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "Agent work")
    rows = gitview.agent_branches(wt)
    assert [r["name"] for r in rows] == [br] and rows[0]["ahead"] == 1
    ok, msg = gitview.merge_branch(wt, br)
    assert ok, msg
    assert (d / "b.txt").read_text() == "agent work\n"                              # merged into main in the main checkout
    assert git(wt, "rev-parse", "--abbrev-ref", "HEAD").strip() == br               # the worktree is still on its branch


def test_shelve_removes_a_clean_worktree_keeps_the_branch_and_refuses_a_dirty_one(tmp_path):
    d = repo(tmp_path)
    ok, wt = gitview.session_worktree(str(d), "opencode", root=str(tmp_path / "wts"))
    br = git(wt, "rev-parse", "--abbrev-ref", "HEAD").strip()
    (Path(wt) / "c.txt").write_text("wip\n")
    ok, msg = gitview.set_aside(wt, br)
    assert not ok and "uncommitted" in msg and os.path.isdir(wt)
    os.remove(Path(wt) / "c.txt")
    ok, msg = gitview.set_aside(str(d), br)
    assert ok, msg
    assert not os.path.exists(wt) and "worktree folder" in msg
    assert git(d, "branch", "--list", gitview.SET_ASIDE + br).strip()               # nothing lost


def test_session_worktree_refuses_outside_git(tmp_path):
    ok, why = gitview.session_worktree(str(tmp_path), "claude", root=str(tmp_path / "wts"))
    assert not ok


def _start(server, body, monkeypatch, wt=(True, "/home/x/gv-worktrees/p-claude-1"), result=None):
    import time as _t
    seen = {}

    def fake_exec(what, machine, args, progress=None):
        seen.update(what=what, machine=machine, args=dict(args))
        return 200, {"ok": True, "result": result if result is not None else {"agents": [{"pane": "w1:p1"}]}}

    monkeypatch.setattr(server, "project_exec", fake_exec)
    monkeypatch.setattr(server, "session_worktree", lambda m, p, t: (seen.update(wt=(m, p, t)), wt)[1])

    class Fake:
        sent = None

        def _audit_project(self, *a):
            pass

        def _send(self, code, body):
            Fake.sent = body
    server._project_start(Fake(), body)
    job = server.JOBS[Fake.sent["job"]]
    for _ in range(100):
        if job["done"]:
            break
        _t.sleep(0.02)
    return job, seen


def test_hub_start_isolated_makes_the_worktree_then_starts_there(monkeypatch):
    import server
    job, seen = _start(server, {"machine": "studio", "mode": "existing", "path": "~/p", "tool": "claude", "isolated": True}, monkeypatch)
    assert job["ok"] and seen["wt"] == ("studio", "~/p", "claude")
    assert seen["args"]["path"] == "/home/x/gv-worktrees/p-claude-1" and seen["args"]["git"] == "none" and "isolated" not in seen["args"]
    assert job["result"]["worktree"] == "/home/x/gv-worktrees/p-claude-1"


def test_hub_start_isolated_stops_when_no_worktree_and_plain_starts_are_untouched(monkeypatch):
    import server
    job, seen = _start(server, {"mode": "existing", "path": "~/p", "tool": "codex", "isolated": True}, monkeypatch, wt=(False, "not a git repository"))
    assert not job["ok"] and "not a git repository" in job["error"] and "args" not in seen
    job, seen = _start(server, {"mode": "existing", "path": "~/p", "tool": "codex"}, monkeypatch)
    assert job["ok"] and seen["args"]["path"] == "~/p" and "wt" not in seen
    job, seen = _start(server, {"mode": "new", "name": "x", "tool": "codex", "isolated": True}, monkeypatch)
    assert job["ok"] and "wt" not in seen and "isolated" not in seen["args"]                # a new project has nothing to isolate from


def test_an_old_reporter_gets_told_to_update(monkeypatch):
    import server
    monkeypatch.setattr(server, "remote_op", lambda *a, **k: (False, "bad branch or folder name"))
    ok, why = server.session_worktree("studio", "~/p", "claude")
    assert not ok and "too old" in why
