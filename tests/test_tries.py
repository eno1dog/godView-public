"""One task given to several agents: each in its own copy, one kept, the others set aside."""
import json
import time
from pathlib import Path

import gitview
import pytest
import server
import tries
from test_isolated_sessions import git, repo


def done(t, rid):
    for _ in range(300):
        x = t.get(rid)
        if all(y["state"] != "starting" for y in x["tries"]):
            return x
        time.sleep(0.02)
    raise AssertionError("still starting")


def test_each_gets_the_same_task_and_one_failure_stops_nobody(tmp_path):
    t, seen = tries.Tries(tmp_path / "tries.json"), []

    def go(machine, args, step):
        step("making its own worktree")
        seen.append((machine, args))
        if args["tool"] == "codex":
            raise RuntimeError("no")
        if args["tool"] == "gemini":
            return 400, {"ok": False, "error": "not installed"}
        return 200, {"ok": True, "result": {"worktree": "/x/gv-worktrees/my-shop-claude-1231-220102", "agents": [{"pane": "box/w1:p1"}], "warnings": ["setup not run"]}}
    rid = t.start("box", "~/shop", " Fix it \n", ["codex", {"tool": "claude", "model": "opus"}, "gemini"], go, sleep=lambda s: None)
    x = done(t, rid)
    assert [y["state"] for y in x["tries"]] == ["failed", "started", "failed"] and x["tries"][2]["said"] == "not installed"
    assert x["tries"][1]["branch"] == "gv/claude-1231-220102" and x["tries"][1]["pane"] == "box/w1:p1" and x["tries"][1]["said"] == "setup not run"
    assert len({a["prompt"] for _, a in seen}) == 1 and seen[0][1]["prompt"].startswith("Fix it\n\nYou work in your own copy") and len(tries.AFTER) + tries.TASK_MAX <= 4000
    assert tries.Tries(tmp_path / "tries.json").view() == t.view() and (tmp_path / "tries.json").stat().st_mode & 0o777 == 0o600


def test_what_is_refused(tmp_path):
    t = tries.Tries(tmp_path / "tries.json")
    for task, who in (("", ["claude"] * 2), ("x" * 3601, ["claude"] * 2), ("x", ["claude"]), ("x", ["claude"] * 5), ("x", ["claude", "shell"]), ("x", ["claude", "rm"]), ("x", "claude"), ("x", [1, 2]),
                      ("x", ["claude", {"tool": "claude", "model": "a\x1b"}])):
        with pytest.raises(tries.TryError):
            t.start("", "~/p", task, who, None)
    assert t.view() == []
    (tmp_path / "tries.json").write_text(json.dumps([{"id": "t1", "kept": None, "tries": [{"state": "starting"}]}]))
    assert "restarted" in tries.Tries(tmp_path / "tries.json").get("t1", 0)["said"]
    (tmp_path / "tries.json").write_text("{")
    assert tries.Tries(tmp_path / "tries.json").view() == []


def test_keep_one_and_set_the_others_aside(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    d = repo(tmp_path)
    status = {}
    monkeypatch.setattr(server, "TRIES", tries.Tries(tmp_path / "tries.json"))
    monkeypatch.setattr(server, "GIT_LOCAL", {**server.GIT_LOCAL, "data": [{"path": str(d)}]})
    monkeypatch.setattr(server, "_pane_status", lambda p: status.get(p))
    monkeypatch.setattr(tries.time, "sleep", lambda s, real=time.sleep: real(min(s, 1.1)))

    def fake_exec(what, machine, args, progress=None):                # the agent: writes a file named after itself and commits it
        wt = Path(args["path"])
        (wt / (args["tool"] + ".txt")).write_text("made\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", "By " + args["tool"])
        return 200, {"ok": True, "result": {"agents": [{"pane": args["tool"]}]}}
    monkeypatch.setattr(server, "project_exec", fake_exec)
    assert server.tries_op({"op": "start", "path": "~/other", "task": "x", "who": ["claude", "codex"]})[0] == 404
    st, r = server.tries_op({"op": "start", "path": "~/My Proj", "task": "Do it", "who": ["claude", "codex", "opencode"]})       # as the git panel shows it
    assert st == 200, r
    x = done(server.TRIES, r["id"])
    assert all(t["state"] == "started" for t in x["tries"]), x
    act = lambda **b: (monkeypatch.setitem(server.GIT_LOCAL, "data", [{"path": str(d)}]), server.tries_op({"id": r["id"], **b}))[1]
    assert act(op="aside")[0] == 400 and act(op="keep", n=7)[0] == 400 and act(op="keep", n=True)[0] == 400
    status["codex"] = "working"
    assert act(op="keep", n=1) == (409, {"ok": False, "error": "it is still working"})
    assert act(op="keep", n=0)[0] == 200 and (d / "claude.txt").exists() and not (d / "codex.txt").exists()
    assert act(op="aside")[1]["left"] == ["codex: still working"]
    x = server.TRIES.get(r["id"])
    assert x["kept"] == 0 and [t["state"] for t in x["tries"]] == ["started", "started", "aside"]
    status.clear()
    (Path(x["tries"][1]["worktree"]) / "more.txt").write_text("not committed\n")
    assert "uncommitted" in act(op="aside")[1]["left"][0]
    assert gitview._git(str(d), "rev-parse", "-q", "--verify", "set-aside/" + x["tries"][2]["branch"])
    assert act(op="forget")[0] == 200 and server.tries_op({"op": "keep", "id": r["id"], "n": 0})[0] == 400 and server.tries_op({"op": "x", "id": "x"})[0] == 400
