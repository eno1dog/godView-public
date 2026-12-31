"""Where a new project goes, and giving one another place."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import beacon  # noqa: E402
import groups  # noqa: E402
import gvtools  # noqa: E402
import projects  # noqa: E402
import server  # noqa: E402
import setup_here  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "me"
    monkeypatch.setenv("HOME", str(h))
    (h / "Projects" / "shop").mkdir(parents=True)
    (h / "Projects" / "shop" / "a.txt").write_text("kept")
    return str(h)


def panes(*cwds):
    return lambda *a: {"result": {"snapshot": {"panes": [{"pane_id": f"w{i}:p1", "cwd": c} for i, c in enumerate(cwds)]}}}


def test_new_projects_go_into_the_folder_you_chose(home):
    new = {"name": "blog", "tool": "shell", "count": 0, "git": "none"}
    assert projects.plan(new, home)["path"] == f"{home}/Projects/blog"
    assert projects.set_default_parent("~/work/code", home) == "~/work/code" and os.path.isdir(f"{home}/work/code")
    assert projects.plan(new, home)["path"] == f"{home}/work/code/blog"
    assert projects.plan({**new, "parent": "~/Projects"}, home)["path"] == f"{home}/Projects/blog"      # said for this one
    assert projects.list_dirs("~", home)["projects"] == "~/work/code"
    for bad in ("/etc", "~", "~/.ssh", "~/Library/x", "", None, "~/../you"):
        with pytest.raises(projects.ProjectError):
            projects.set_default_parent(bad, home)
    assert projects.default_parent(home) == "~/work/code"
    Path(home, projects.HOME_FILE).write_text('{"folder": "/etc"}')
    assert projects.default_parent(home) == "~/Projects"


def test_a_move_says_first_what_it_will_do_and_then_does_it(home):
    a = {"path": f"{home}/Projects/shop", "to": f"{home}/work", "name": "store"}
    said = projects.move(a, home=home, herdr=panes(home))
    assert said["moved"] is False and os.path.exists(f"{home}/Projects/shop/a.txt") and not os.path.exists(f"{home}/work")
    done = projects.move({**a, "go": True}, home=home, herdr=panes(home))
    assert done["moved"] and Path(home, "work/store/a.txt").read_text() == "kept" and not os.path.exists(f"{home}/Projects/shop")
    assert projects.move({"path": f"{home}/work/store", "name": "shop", "go": True}, home=home)["full"] == f"{home}/work/shop"      # only its name


def test_a_move_never_takes_a_folder_from_under_someone_or_over_something(home):
    shop = f"{home}/Projects/shop"
    os.makedirs(f"{home}/work/shop")
    os.makedirs(f"{home}/Desktop")
    os.symlink(shop, f"{home}/Projects/link")
    for a, why in (({"path": shop, "to": f"{home}/work"}, "already exists"), ({"path": shop}, "there already"), ({"path": shop, "to": shop + "/in"}, "into itself"),
                   ({"path": f"{home}/Projects", "to": f"{home}/work"}, "new projects go into"), ({"path": f"{home}/Desktop", "to": f"{home}/work"}, "belongs to the computer"),
                   ({"path": shop, "to": "/tmp"}, "inside your home"), ({"path": f"{home}/Projects/link", "to": f"{home}/work", "name": "x"}, "is a link"),
                   ({"path": f"{home}/none", "to": f"{home}/work"}, "not a folder")):
        with pytest.raises(projects.ProjectError, match=why):
            projects.move({**a, "go": True}, home=home, herdr=panes())
    with pytest.raises(projects.ProjectError, match="1 terminal is open"):
        projects.move({"path": shop, "to": f"{home}/code", "go": True}, home=home, herdr=panes(shop + "/src", shop + "-two"))

    def dead(*a):
        raise RuntimeError("no server")
    with pytest.raises(projects.ProjectError, match="can't tell"):
        projects.move({"path": shop, "to": f"{home}/code", "go": True}, home=home, herdr=dead)
    assert Path(shop, "a.txt").read_text() == "kept" and not os.path.exists(f"{home}/code")


def test_a_moved_repository_keeps_its_worktrees(home):
    shop, tree = f"{home}/Projects/shop", f"{home}/trees/shop-fix"
    git = lambda at, *a: subprocess.run(["git", "-C", at, "-c", "user.name=x", "-c", "user.email=x@example.com", *a], capture_output=True, text=True, check=True).stdout      # noqa: E731
    git(shop, "init", "-q")
    git(shop, "add", "-A")
    git(shop, "commit", "-qm", "one")
    git(shop, "worktree", "add", "-q", tree)
    assert projects.move({"path": shop, "to": f"{home}/work", "go": True}, home=home)["moved"]
    assert "a.txt" in git(tree, "ls-files") and tree in git(f"{home}/work/shop", "worktree", "list")


def test_only_a_computer_that_lets_projects_be_made_moves_them(home):
    for op, args in (("move_project", {"path": f"{home}/Projects/shop", "to": f"{home}/w"}), ("projects_home", {"path": "~/w"})):
        ok, why = beacon.execute({"op": op, "args": {"pane": "w0:p0", **args}}, home=home, herdr=panes())
        assert not ok and "not enabled" in why
        ok, _ = beacon.execute({"op": op, "args": {"pane": "w0:p0", **args}}, home=home, herdr=panes(), allow_create=True)
        assert ok
    assert beacon._clean_home("~/a b/c") == "~/a b/c"
    assert {beacon._clean_home(x) for x in (None, 3, "/etc", "~/../x", "~/a\nb", "~")} == {"~/Projects"}


def test_what_the_hub_keeps_by_folder_follows(tmp_path, monkeypatch):
    g = groups.Groups(tmp_path / "g.json")
    gid = g.save(None, "Shop", [{"machine": "studio", "path": "/home/me/p/shop"}, {"machine": "laptop", "path": "/home/me/p/shop"}, {"machine": "studio", "path": "/home/me/p/shop-two"}])
    monkeypatch.setattr(server, "GROUPS", g)
    r = {"was_full": "/home/me/p/shop", "full": "/home/me/w/store", "moved": False}
    server.project_moved("studio", r)
    server.project_moved("studio", {**r, "moved": True})
    have = [(f["machine"], f["path"]) for f in next(x for x in json.loads((tmp_path / "g.json").read_text())["groups"] if x["id"] == gid)["folders"]]
    assert have == [("studio", "/home/me/w/store"), ("laptop", "/home/me/p/shop"), ("studio", "/home/me/p/shop-two")]


def test_setup_asks_where_projects_go(home):
    said, out = iter(["/etc", "~/code"]), []
    assert setup_here.ask_projects(lambda q: next(said), out.append, home) == "~/code"
    assert any("home folder" in x for x in out) and setup_here.ask_projects(lambda q: "", out.append, home) == "~/code"


def test_a_folder_can_be_planned_while_choosing():
    sh = gvtools.FolderShell(lambda p: {"path": p, "dirs": []}, "~/Projects")
    assert sh.plan("2027/web") and sh.cwd == "~/Projects/2027/web" and sh.run("ls")[0] == ["(no folders here)"]
    assert not any(sh.plan(x) for x in ("..", ".ssh", "a//b", "", "$(x)")) and sh.cwd == "~/Projects/2027/web"
