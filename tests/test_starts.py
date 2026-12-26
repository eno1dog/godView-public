"""Starting work through the assistant (the assistant): project list, caps, the hub endpoint and the easy verbs."""
import time

import pytest

import godclient
import godsimple
import server
import starts
from test_godsimple import FakeClient, agent
from test_hub_features import A, call, hub, push  # noqa: F401  (the hub fixture)

NOW = 1_000_000


def test_projects_merge_panes_and_repos_newest_first():
    machines = {"laptop": {"t": NOW, "data": {"create": True, "control": True,
                "workspaces": [{"workspace_id": "w1", "label": "astro"}],
                "panes": [{"pane_id": "w1:p1", "workspace_id": "w1", "agent": "opencode", "agent_status": "idle", "cwd": "/Users/l/astro"},
                          {"pane_id": "w1:p2", "workspace_id": "w1", "agent": "shell", "agent_status": "unknown", "cwd": "/Users/l/astro/"}]}},
                "studio": {"t": NOW - 999, "data": {"create": True, "panes": [], "workspaces": []}}}
    git = {"laptop": {"repos": [{"path": "/Users/l/astro", "name": "astro", "dirty": 2, "branch": "main", "commits": [{"t": NOW - 60}]},
                                {"path": "/Users/l/gazette", "name": "gazette", "commits": [{"t": NOW - 30}]}]},
           "studio": {"repos": [{"path": "/Users/w/moss", "name": "moss", "commits": [{"t": NOW - 10}]}]}}
    ps = starts.projects("hub", [], [], machines, git, now=NOW)
    assert [(p["machine"], p["name"]) for p in ps] == [("studio", "moss"), ("laptop", "gazette"), ("laptop", "astro")]
    astro = ps[2]
    assert astro["workspace"] == "w1" and astro["agents"] == [{"id": "laptop/w1:p1", "status": "idle", "tool": "opencode"}] and astro["dirty"] == 2
    assert ps[0]["can_start"] is False            # the studio is not reporting: no work can start there
    assert ps[1]["can_start"] is True


def test_relay_computers_serve_models_and_never_host_work(hub, ledger, monkeypatch):
    machines = {"horizon-llm": {"t": NOW, "data": {"create": True, "control": True, "panes": [], "workspaces": []}}}
    git = {"horizon-llm": {"repos": [{"path": "/home/agent/10_Gazette", "name": "10_Gazette", "commits": [{"t": NOW - 60}]}]}}
    ps = starts.projects("hub", [], [], machines, git, now=NOW)
    assert [(p["machine"], p["name"]) for p in ps] == [("horizon-llm", "10_Gazette")]
    assert ps[0]["can_start"] is False and ps[0].get("relay") is True   # its beacon says create=True; the policy overrules it
    code, out = server.project_exec("create", "horizon-llm", {"mode": "existing", "path": "/home/agent/10_Gazette"})
    assert code == 403 and "relay" in out["error"]
    assert server.project_exec("session", "horizon-llm", {"workspace": "w1"})[0] == 403
    with pytest.raises(starts.StartError, match="relay"):
        server.start_session("hermes-text", {"machine": "horizon-llm", "path": "/home/agent/10_Gazette"})
    monkeypatch.setattr(server, "project_exec", lambda *a, **k: pytest.fail("nothing may be sent to the relay"))
    code, d = call(hub, "POST", "/api/agent/start", A, {"name": "hermes-text", "what": "session", "machine": "horizon-llm", "path": "/home/agent/10_Gazette"})
    assert code == 400 and "relay" in d["error"]                       # refused before anything is sent


def test_wrap_task_adds_branch_rules_and_defaults_to_improve():
    t = starts.wrap_task("", "assistant/x")
    assert t.startswith("Improve this project") and "assistant/x" in t and "Never push" in t
    with pytest.raises(starts.StartError):
        starts.wrap_task("x" * 5000, "b")


def test_ledger_caps_sessions_per_hour_and_active_loops():
    clock = [NOW]
    led = starts.Ledger(clock=lambda: clock[0])
    for _ in range(starts.SESSIONS_PER_HOUR):
        led.add("session", "hermes-text")
    with pytest.raises(starts.StartError, match="limit"):
        led.check_session()
    clock[0] += 3601
    led.check_session()                                # an hour later it is fine again
    for i in range(starts.ACTIVE_LOOPS_MAX):
        led.add("loop", "hermes-text", loop=f"L{i}")
    with pytest.raises(starts.StartError, match="limit"):
        led.check_loop([f"L{i}" for i in range(10)])
    led.check_loop(["L0"])                             # finished loops do not count


@pytest.fixture
def ledger(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "LEDGER", starts.Ledger())
    monkeypatch.setattr(server, "LOOPS", {})
    monkeypatch.setattr(server, "loops_save", lambda: None)
    return server.LEDGER


def test_hub_refuses_manager_brains_and_unknown_keys(hub, ledger):
    assert call(hub, "POST", "/api/agent/start", None, {"name": "x", "what": "session"})[0] == 401
    code, d = call(hub, "POST", "/api/agent/start", A, {"name": "ctl-ollama-studio-mac", "what": "session", "path": "/x"})
    assert code == 403 and "brains" in d["error"]
    code, d = call(hub, "POST", "/api/agent/start", A, {"name": "hermes-text", "what": "dance"})
    assert code == 400


def test_hub_starts_a_session_in_the_background_with_branch_rules(hub, ledger, monkeypatch):
    seen = {}

    def fake_exec(what, machine, args, progress=None):
        seen.update(what=what, machine=machine, args=args)
        return 200, {"ok": True, "result": {"path": "/Users/l/astro", "agents": [{"pane": "w3:p1"}]}}
    monkeypatch.setattr(server, "project_exec", fake_exec)
    code, d = call(hub, "POST", "/api/agent/start", A, {"name": "hermes-text", "what": "session", "machine": "laptop", "path": "/Users/l/astro", "task": "add a dark mode"})
    assert code == 200 and d["start"]["state"] == "starting" and d["start"]["branch"].startswith("assistant/")
    for _ in range(50):
        if ledger.items[-1]["state"] != "starting":
            break
        time.sleep(0.05)
    assert seen["what"] == "create" and seen["machine"] == "laptop" and seen["args"]["mode"] == "existing" and seen["args"]["count"] == 1
    assert seen["args"]["prompt"].startswith("add a dark mode") and "Never push" in seen["args"]["prompt"]
    assert ledger.items[-1]["state"] == "started" and ledger.items[-1]["panes"] == ["laptop/w3:p1"]
    code, d = call(hub, "GET", "/api/agent/starts", A)
    assert code == 200 and d["starts"][-1]["state"] == "started"


def test_hub_adds_to_an_open_workspace_and_records_failures(hub, ledger, monkeypatch):
    seen = {}
    monkeypatch.setattr(server, "project_exec", lambda what, machine, args, progress=None: (seen.update(what=what, args=args), (403, {"ok": False, "error": "laptop does not allow creating projects"}))[1])
    code, d = call(hub, "POST", "/api/agent/start", A, {"name": "hermes-text", "what": "session", "machine": "laptop", "workspace": "w1"})
    assert code == 200
    for _ in range(50):
        if ledger.items[-1]["state"] != "starting":
            break
        time.sleep(0.05)
    assert seen["what"] == "session" and seen["args"]["workspace"] == "w1"
    assert ledger.items[-1]["state"] == "failed" and "allow" in ledger.items[-1]["error"]


def test_hub_starts_a_loop_and_shows_its_progress(hub, ledger, monkeypatch):
    monkeypatch.setattr(server, "loop_start", lambda pane, opts: {"id": "abc123", "machine": "laptop", "hours": opts["hours"], "pane": "w1:p1"})
    code, d = call(hub, "POST", "/api/agent/start", A, {"name": "hermes-text", "what": "loop", "pane": "laptop/w1:p1", "hours": 3})
    assert code == 200 and d["start"]["loop"] == "abc123" and d["start"]["branch"] == "self-improve/abc123"


class StartClient(FakeClient):
    def __init__(self, agents, projects, fail_start=None):
        super().__init__(agents)
        self._p, self.started, self.fail_start = projects, [], fail_start

    def projects(self):
        return {"projects": self._p}

    def starts(self):
        return {"starts": [{"kind": "loop", "machine": "laptop", "pane": "laptop/w1:p1", "state": "running", "rounds": 2, "phase": "build", "t": time.time() - 120, "last": "added tests"}]}

    def start(self, what, **kw):
        if self.fail_start:
            raise self.fail_start
        self.started.append((what, kw))
        return {"ok": True, "start": {"branch": "assistant/x" if what == "session" else "self-improve/l1", "hours": kw.get("hours", 2)}}


def proj(name, machine="laptop", agents=(), can=True, t=NOW):
    return {"machine": machine, "path": f"/Users/l/{name}", "name": name, "workspace": "", "agents": list(agents), "last_commit": t, "dirty": 0, "branch": "main", "can_start": can}


def test_improve_all_loops_idle_agents_starts_new_ones_and_skips_busy_projects():
    idle = agent(1, "astro helper", machine="laptop")
    busy = agent(2, "gazette worker", status="working", machine="laptop")
    ps = [proj("astro", agents=[{"id": idle["id"], "status": "idle", "tool": "opencode"}]),
          proj("gazette", agents=[{"id": busy["id"], "status": "working", "tool": "opencode"}]),
          proj("moss", machine="studio"), proj("locked", can=False)]
    c = StartClient([idle, busy], ps)
    out = godsimple.run(godsimple.Easy(c), "improve_all", {})
    kinds = [(w, kw.get("pane") or kw.get("path")) for w, kw in c.started]
    assert kinds == [("loop", idle["id"]), ("session", "/Users/l/moss")]
    assert "Started work on 2 projects" in out and "gazette (already busy)" in out and "locked" in out and "don't merge" in out


def test_start_and_progress_verbs():
    c = StartClient([], [proj("astro")])
    e = godsimple.Easy(c)
    assert "P1. astro on laptop" in godsimple.run(e, "projects", {})
    out = godsimple.run(e, "start", {"project": "P1", "task": "add dark mode"})
    assert "Starting a new opencode agent in astro" in out and c.started[0][1]["task"] == "add dark mode"
    assert "round 2 (build)" in godsimple.run(e, "progress", {})
    assert "No project matches" in godsimple.run(e, "start", {"project": "nope"})


def test_start_errors_come_back_as_advice():
    c = StartClient([], [proj("astro")], fail_start=godclient.GodError(400, "already started 10 sessions in the last hour (the limit is 10)"))
    out = godsimple.run(godsimple.Easy(c), "start", {"project": "astro"})
    assert "limit" in out


def test_protected_live_folders_are_flagged_skipped_and_refused(hub, ledger, monkeypatch):
    ps = starts.projects("hub", [], [], {}, {"studio": {"repos": [{"path": "/Users/w/home-dashboard", "commits": [{"t": NOW}]}]}}, now=NOW)
    assert ps and ps[0]["protected"] is True
    c = StartClient([], [proj("home-dashboard") | {"protected": True}, proj("astro")])
    out = godsimple.run(godsimple.Easy(c), "improve_all", {"n": 1})
    assert [kw["path"] for _, kw in c.started] == ["/Users/l/astro"] and "home-dashboard" not in out
    assert "protected live folder" in godsimple.run(godsimple.Easy(c), "start", {"project": "home-dashboard"})
    monkeypatch.setattr(server, "project_exec", lambda *a, **k: pytest.fail("must not start"))
    code, d = call(hub, "POST", "/api/agent/start", A, {"name": "hermes-text", "what": "session", "machine": "studio", "path": "/Users/w/herdr-web"})
    assert code == 400 and "protected" in d["error"]


def test_protected_folders_are_caught_whatever_the_spelling(tmp_path):
    import os
    assert starts.is_protected("/Users/x/Desktop/godView")
    assert starts.is_protected("~/code/Herdr-Web/sub")
    live = tmp_path / "home-dashboard"
    live.mkdir()
    link = tmp_path / "innocent"
    os.symlink(live, link)
    assert starts.is_protected(str(link))                            # a link to a live folder
    assert not starts.is_protected(str(tmp_path / "other"))


def test_template_paths_cannot_write_into_git_in_any_case():
    import projects
    for bad in (".GIT/hooks/pre-commit", ".Git/config", "a/.git./x"):
        with pytest.raises(projects.ProjectError):
            projects.template_files({bad: "x"})
    assert projects.template_files({".gitignore": "x", "docs/a.md": "y"})


def test_claude_trusts_only_folders_already_among_your_projects(hub, ledger, monkeypatch):
    seen = []
    monkeypatch.setattr(server, "project_exec", lambda what, machine, args, progress=None: (seen.append(args), (200, {"ok": True, "result": {}}))[1])
    monkeypatch.setattr(server, "projects_now", lambda: [{"machine": "laptop", "path": "/Users/l/astro", "protected": False, "workspace": "", "agents": []}])
    for path in ("/Users/l/astro", "/Users/l/just-cloned"):
        assert call(hub, "POST", "/api/agent/start", A, {"name": "hermes-text", "what": "session", "machine": "laptop", "path": path, "tool": "claude"})[0] == 200
    for _ in range(50):
        if len(seen) == 2:
            break
        time.sleep(0.05)
    assert [a["trust"] for a in seen] == [True, False]


def test_ledger_add_cannot_slip_past_the_cap():
    led = starts.Ledger(clock=lambda: NOW)
    for _ in range(starts.SESSIONS_PER_HOUR):
        led.add("session", "hermes-text")
    with pytest.raises(starts.StartError, match="limit"):
        led.add("session", "hermes-text")
