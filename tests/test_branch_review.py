import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import beacon  # noqa: E402
import gitview  # noqa: E402


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True).stdout


def repo(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    git(d, "init", "-q", "-b", "main")
    git(d, "config", "user.email", "t@t")
    git(d, "config", "user.name", "t")
    (d / "a.txt").write_text("one\n")
    git(d, "add", "-A")
    git(d, "commit", "-qm", "start")
    git(d, "checkout", "-qb", "assistant/20261206-1200")
    (d / "a.txt").write_text("one\ntwo\n")
    git(d, "commit", "-qam", "Add two")
    return d


def test_agent_branches_are_listed_with_what_they_add(tmp_path):
    d = repo(tmp_path)
    git(d, "branch", "feature/mine")                                  # a person's branch is never listed
    rows = gitview.agent_branches(str(d))
    assert [r["name"] for r in rows] == ["assistant/20261206-1200"] and rows[0]["ahead"] == 1 and rows[0]["base"] == "main"
    assert gitview.collect_repo(str(d))["review"] == rows
    assert gitview.clean_branches(rows + [{"name": "evil; rm", "base": "main", "ahead": 1, "t": 1}]) == rows
    txt = gitview.branch_diff(str(d), "assistant/20261206-1200")
    assert "Add two" in txt and "+two" in txt


def test_merge_switches_to_main_and_never_deletes(tmp_path):
    d = repo(tmp_path)
    ok, msg = gitview.merge_branch(str(d), "assistant/20261206-1200")
    assert ok, msg
    assert git(d, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main" and "two" in (d / "a.txt").read_text()
    assert "assistant/20261206-1200" in git(d, "branch")
    assert gitview.agent_branches(str(d)) == []                       # nothing left to review


def test_merge_refuses_uncommitted_work_and_conflicts_leave_things_as_they_were(tmp_path):
    d = repo(tmp_path)
    (d / "a.txt").write_text("dirty\n")
    ok, msg = gitview.merge_branch(str(d), "assistant/20261206-1200")
    assert not ok and "uncommitted" in msg
    git(d, "checkout", "-q", "--", "a.txt")
    git(d, "checkout", "-q", "main")
    (d / "a.txt").write_text("one\nother\n")
    git(d, "commit", "-qam", "Conflicting")
    head = git(d, "rev-parse", "HEAD")
    ok, msg = gitview.merge_branch(str(d), "assistant/20261206-1200")
    assert not ok and "conflict" in msg and git(d, "rev-parse", "HEAD") == head and not git(d, "status", "--porcelain").strip()
    assert not gitview.merge_branch(str(d), "main")[0]                # only agent branches


def test_set_aside_renames_and_can_be_restored(tmp_path):
    d = repo(tmp_path)
    ok, msg = gitview.set_aside(str(d), "assistant/20261206-1200")
    assert ok and "set-aside/assistant/20261206-1200" in git(d, "branch") and git(d, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert gitview.agent_branches(str(d)) == []


def test_reporter_branch_ops_need_control_and_stay_in_home(tmp_path):
    d = repo(tmp_path)
    cmd = {"op": "git_branch_diff", "args": {"pane": "w0:p0", "path": str(d), "branch": "assistant/20261206-1200"}}
    assert not beacon.execute(cmd, allow_control=False)[0]
    ok, msg = beacon.execute(cmd)
    assert not ok and "home folder" in msg                            # tmp_path is outside the home folder


def test_hub_git_view_carries_branches_to_review():
    import server
    r = {"name": "p", "path": "/x/p", "branch": "main", "dirty": 0, "commits": [], "review": [{"name": "assistant/a", "base": "main", "ahead": 1, "t": 1, "s": "x"}]}
    assert server._repo_view(r, 40)["review"][0]["name"] == "assistant/a"
