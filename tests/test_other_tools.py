"""Tools godView only knows the basics of (Pi, Copilot, Antigravity and the rest): their questions are never read or answered."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import agents
import beacon
import projects
import pytest
import server
import toolinfo

PR = {"summary": ["Run it?"], "options": ["Allow once", "Reject"], "selected": 0, "sig": "abcdef012345", "labels": ["Allow once", "Reject"]}


def snap(tool, status="blocked"):
    return {"version": "0.9.5", "panes": [{"pane_id": "w1:p1", "workspace_id": "w1", "agent": tool, "agent_status": status, "cwd": "/work/shop"}], "workspaces": []}


def report(tool):
    return beacon.collect("box", {}, snapshot=snap(tool), now=100.0, pane_sessions=lambda panes: {}, reader=lambda pid: "Allow once   Reject", discovered=lambda have: [], past=lambda have: [],
                                sessions=lambda ids: {}, prompt_reader=lambda pid: dict(PR))


def test_a_reporter_reads_questions_only_of_the_three_it_knows():
    assert report("claude")["panes"][0].get("prompt")
    for tool in ("pi", "copilot", "agy", "gemini"):
        pane = report(tool)["panes"][0]
        assert pane["agent"] == tool and pane["agent_status"] == "blocked" and "prompt" not in pane


def test_the_hub_drops_a_question_an_older_reporter_read_from_another_tool():
    def cleaned(tool):
        p = report("claude")
        p["panes"][0]["agent"] = tool
        return beacon.clean_machine(json.loads(json.dumps(p)))["panes"][0]
    assert cleaned("claude").get("prompt")
    assert "prompt" not in cleaned("copilot") and cleaned("copilot")["agent_status"] == "blocked"


def test_no_answer_goes_into_another_tools_pane(monkeypatch):
    pressed = []
    for tool, reads in (("pi", False), ("claude", True)):
        monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda tool=tool: snap(tool))
        assert beacon.reads_questions("w1:p1") is reads
    assert not beacon.reads_questions("w9:p9")
    monkeypatch.setattr(server, "local_pane", lambda pane: {"pane_id": pane, "agent": "copilot"})
    monkeypatch.setattr(server, "herdr", lambda *a, **k: pressed.append(a) or (True, "Allow once Reject"))
    assert server.read_prompt("w1:p1") is None and not pressed


def test_only_installed_tools_are_reported_and_an_old_reporter_still_counts(tmp_path):
    seen = toolinfo.detect(tmp_path, which=lambda n: "/bin/" + n if n in ("claude", "copilot", "pi") else None, run=lambda *a, **k: 1 / 0)
    assert seen["copilot"]["installed"] and "agy" not in seen and "pi" not in seen          # /bin/pi is some other program
    kept = toolinfo.clean({**seen, "made-up": {"installed": True}})
    assert kept["copilot"]["installed"] and "made-up" not in kept
    assert set(toolinfo.clean({"claude": {"installed": True}})) == {"claude", "codex", "opencode", "hermes"}


def test_a_new_session_needs_the_tool_to_be_there(tmp_path):
    ask = {"mode": "existing", "path": str(tmp_path), "tool": "agy", "count": 1}
    with pytest.raises(projects.ProjectError, match="Antigravity is not installed"):
        projects.plan(ask, str(tmp_path), which=lambda n: None)
    assert projects.plan(ask, str(tmp_path), which=lambda n: "/bin/" + n)["tool"] == "agy"


def test_no_words_are_typed_into_a_tool_that_may_be_asking_something():
    calls, notes, warnings = [], [], []

    def herdr(*a):
        calls.append(a)
        if a[:2] == ("agent", "start"):
            raise RuntimeError("not ready")
        return {"result": {"agents": [{"name": "shop-1"}] if len(calls) > 1 else []}}
    projects._launch(herdr, ["w1:p1"], "shop", {"tool": "agy", "model": "", "prompt": "go", "trust": False}, lambda s: None, lambda m: None, notes, warnings)
    assert not [c for c in calls if c[:2] == ("agent", "prompt")] and any("answer its question first" in w for w in warnings)
    assert not agents.is_full("agy")


def test_herdr_not_started_is_said_before_anything_is_made(tmp_path):
    def herdr(*a):
        raise server.spinup.SpinupError('herdr workspace list failed: {"error":{"code":"server_not_running"}}')
    ask = {"mode": "new", "name": "shop", "parent": "Projects", "tool": "shell", "git": "none"}
    ok, said = beacon._project_op("create_project", ask, home=str(tmp_path), herdr=herdr)
    assert not ok and "herdr isn't running" in said and not (tmp_path / "Projects").exists()

    def broken(*a):
        raise server.spinup.SpinupError("something else")
    assert beacon._project_op("create_project", ask, home=str(tmp_path), herdr=broken) == (False, "something else")


def test_the_wall_says_which_chats_can_be_read(monkeypatch):
    agents_ = [{"id": f"box/w1:p{i}", "tool": t, "status": "idle"} for i, t in enumerate(("claude", "agy", "agy", "amp", "hermes", "shell"))]
    monkeypatch.setattr(server, "digest_now", lambda: {"agents": agents_, "counts": {}, "attention": []})
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, ""))
    monkeypatch.setattr(server, "chats_now", lambda panes: {"box/w1:p1": "a1", "box/w1:p3": "m1"})
    got = [(a.get("tool_name"), a.get("chat")) for a in server.wall_payload()["agents"]]
    assert got == [("Claude Code", True), ("Antigravity", True), ("Antigravity", False), ("Amp", False), ("Hermes", False), (None, None)]      # an id alone is not a chat
