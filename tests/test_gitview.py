import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import gitview  # noqa: E402


def git(repo, *args):
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "HOME": str(repo), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def make_repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "commit.gpgsign", "false")
    for name in ("a", "b"):
        (tmp_path / name).write_text(name)
        git(tmp_path, "add", name)
        git(tmp_path, "commit", "-q", "-m", f"add {name}")
    git(tmp_path, "checkout", "-q", "-b", "idea")
    (tmp_path / "c").write_text("c")
    git(tmp_path, "add", "c")
    git(tmp_path, "commit", "-q", "-m", "idea work")
    git(tmp_path, "checkout", "-q", "main")
    (tmp_path / "d").write_text("d")
    git(tmp_path, "add", "d")
    git(tmp_path, "commit", "-q", "-m", "main work")
    git(tmp_path, "merge", "-q", "--no-ff", "idea", "-m", "merge idea")
    return tmp_path


def test_collect_and_layout_branch_and_merge(tmp_path):
    repo = gitview.collect_repo(make_repo(tmp_path))
    assert repo["branch"] == "main" and repo["dirty"] == 0
    assert [c["s"] for c in repo["commits"]][0] == "merge idea"
    assert len(repo["commits"]) == 5
    rows = gitview.layout(repo["commits"])
    assert rows[0]["merge"] and rows[0]["head"]
    assert rows[-1]["root"]
    assert any("idea" in r["r"] for r in rows)
    text = "\n".join("".join(ch for ch, _ in r["c"]) for r in rows)
    assert "╮" in text and "╯" in text
    assert len({len(r["c"]) for r in rows}) == 1


def test_dirty_count_and_not_a_repo(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "new.txt").write_text("x")
    assert gitview.collect_repo(repo)["dirty"] == 1
    other = tmp_path.parent / "plain-dir"
    other.mkdir()
    assert gitview.collect_repo(other) is None


def test_render_text_has_header_and_refs(tmp_path):
    out = gitview.render_text(gitview.collect_repo(make_repo(tmp_path)))
    assert out.splitlines()[0].startswith(tmp_path.name)
    assert "(main" in out and "merge idea" in out


def test_clean_repo_rejects_bad_input():
    good = {"name": "r", "path": "/x", "branch": "main", "dirty": 2,
            "commits": [{"h": "a" * 40, "p": [], "t": 1, "a": "me", "r": ["main"], "s": "hi"}]}
    assert gitview.clean_repo(good)["dirty"] == 2
    bad = dict(good, commits=[{"h": "zzz", "p": [], "t": 1}])
    assert gitview.clean_repo(bad) is None
    assert gitview.clean_repo({"name": "r"}) is None
    assert gitview.clean_repo("nope") is None


def test_layout_empty():
    assert gitview.layout([]) == []


def test_find_repos_in_or_below_a_project_folder(tmp_path):
    project = tmp_path / "project"
    (project / "app").mkdir(parents=True)
    (project / "node_modules" / "dep").mkdir(parents=True)
    (project / "docs" / "deep" / "deeper").mkdir(parents=True)
    git(project / "app", "init", "-q", "-b", "main")
    git(project / "node_modules" / "dep", "init", "-q", "-b", "main")           # must be skipped
    git(project / "docs" / "deep" / "deeper", "init", "-q", "-b", "main")        # three levels down: out of reach
    assert [Path(p).name for p in gitview.find_repos(project)] == ["app"]
    assert [Path(p).name for p in gitview.find_repos(project / "app")] == ["app"]  # a repo folder resolves to itself
    assert gitview.find_repos(tmp_path / "missing") == []
    empty = tmp_path / "empty"
    empty.mkdir()
    assert gitview.find_repos(empty) == []


def test_scan_finds_nested_repos_and_pick_orders_by_recent_commit(tmp_path):
    import subprocess
    def mk(rel, when):
        d = tmp_path / rel
        d.mkdir(parents=True)
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
               "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "x"], cwd=d, check=True, env=env)
        return str(d)
    old, new, deep = mk("Projects/old", "2020-01-01T00:00:00"), mk("Projects/new", "2026-01-01T00:00:00"), mk("Work/a/b/deep", "2024-01-01T00:00:00")
    (tmp_path / "Projects" / "node_modules" / "skipme" / ".git").mkdir(parents=True)
    found = gitview.scan_repos(tmp_path)
    assert set(found) == {old, new, deep}                                   # node_modules is skipped, repos are not descended into
    picked = gitview.pick_repos([], [tmp_path], max_repos=2)
    assert list(picked) == [new, deep]                                      # newest first, capped
    keep = gitview.pick_repos([(old, "mine")], [tmp_path], 2)
    assert list(keep) == [old, new] and keep[old] == "mine"                 # agent folders always come first


# ---- the same repository on several computers, and tool scratch folders ----
def test_norm_remote_matches_the_same_repo_written_differently():
    a = gitview.norm_remote("git@github.com:Someone/After.git")
    assert a == gitview.norm_remote("https://github.com/someone/After") == gitview.norm_remote("https://token@github.com/someone/After.git/") == "github.com/someone/after"
    assert gitview.norm_remote("") == "" and gitview.norm_remote(None) == ""


def test_is_noise_flags_tool_scratch_not_projects():
    assert gitview.is_noise("/Users/w/.hermes/cache/scratch/codex_fix_smoke")
    assert gitview.is_noise("/Users/w/.config/home-dashboard/workspaces/consults/x")
    assert gitview.is_noise("/Users/w/Projects/cyberlab/vendor/intercode")
    assert not gitview.is_noise("/Users/w/Projects/home-dashboard") and not gitview.is_noise("/home/agent/projects/Aifter")


def test_scan_skips_noise_repos(tmp_path):
    for d in ("Projects/real", ".hermes/cache/scratch/junk", "Projects/vendor/lib"):
        (tmp_path / d / ".git").mkdir(parents=True)
    got = gitview.scan_repos(tmp_path)
    assert [os.path.basename(x) for x in got] == ["real"]


def test_clean_repo_keeps_a_normalised_remote():
    r = gitview.clean_repo({"name": "a", "path": "/x/a", "branch": "main", "dirty": 0, "remote": "git@github.com:Me/A.git", "commits": []})
    assert r["remote"] == "github.com/me/a"


# ---- ahead/behind and push ----
def test_ahead_behind_and_push_publish_a_new_branch_then_follow_it(tmp_path):
    bare = tmp_path / "remote.git"
    bare.mkdir()
    git(bare, "init", "-q", "--bare", "-b", "main")
    repo = tmp_path / "work"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "f").write_text("1")
    git(repo, "add", "f")
    git(repo, "commit", "-q", "-m", "one")
    assert gitview.collect_repo(repo)["ahead"] == -1                              # no upstream yet: a push would publish the branch
    assert gitview.push_current(repo)[0] is False                                 # no origin remote
    git(repo, "remote", "add", "origin", str(bare))
    ok, msg = gitview.push_current(repo)
    assert ok and "new branch" in msg
    r = gitview.collect_repo(repo)
    assert (r["ahead"], r["behind"]) == (0, 0)
    (repo / "f").write_text("2")
    git(repo, "commit", "-q", "-am", "two")
    assert gitview.collect_repo(repo)["ahead"] == 1
    ok, msg = gitview.push_current(repo)
    assert ok and msg == "pushed main" and gitview.collect_repo(repo)["ahead"] == 0
    # the remote moves on: the local repo is behind, and a push is refused rather than forced
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True, capture_output=True)
    git(other, "config", "commit.gpgsign", "false")
    (other / "g").write_text("g")
    git(other, "add", "g")
    git(other, "commit", "-q", "-m", "elsewhere")
    git(other, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q")
    (repo / "f").write_text("3")
    git(repo, "commit", "-q", "-am", "three")
    r = gitview.collect_repo(repo)
    assert (r["ahead"], r["behind"]) == (1, 1)
    ok, msg = gitview.push_current(repo)
    assert not ok and "push failed" in msg
    assert gitview.clean_repo(dict(r, commits=[]))["ahead"] == 1 and gitview.clean_repo(dict(r, commits=[], ahead=-5))["ahead"] == -1
