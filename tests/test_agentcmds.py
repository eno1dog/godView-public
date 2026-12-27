"""The / commands an agent offers: built-in ones and the person's own, from the places each agent looks in."""
import json
import time

import pytest

import agentcmds
import beacon
import server


def put(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def names(tool, cwd, home, kind="yours"):
    return [x["name"] for x in agentcmds.commands(tool, str(cwd), str(home))["commands"] if x["kind"] == kind]


@pytest.fixture
def home(tmp_path):
    put(tmp_path / "shop/.git/HEAD")
    (tmp_path / "shop/src").mkdir()
    return tmp_path


def test_claude_commands_skills_and_plugins(home):
    put(home / ".claude/commands/tidy.md", "---\ndescription: Tidy the code\nargument-hint: [folder]\n---\nDo it")
    put(home / ".claude/commands/team/ship.md", "no settings here")
    put(home / ".claude/skills/draw/SKILL.md", "---\nname: draw\ndescription: >\n  Draws a picture\n---\n")
    put(home / ".claude/skills/secret/SKILL.md", "---\ndescription: x\nuser-invocable: false\n---\n")
    put(home / "shop/.claude/commands/tidy.md", "---\ndescription: The shop's own\n---\n")
    for p, on in (("good", True), ("off", False)):
        put(home / f"plug/{p}/commands/go.md", "---\ndescription: Go\n---\n")
    put(home / ".claude/plugins/installed_plugins.json", json.dumps({"plugins": {f"{p}@x": [{"scope": "user", "installPath": str(home / "plug" / p)}] for p in ("good", "off")}}))
    put(home / ".claude/settings.json", json.dumps({"enabledPlugins": {"good@x": True, "off@x": False}}))
    assert names("claude", home / "shop/src", home) == ["/tidy", "/team:ship", "/draw", "/good:go"]
    all_ = {x["name"]: x for x in agentcmds.commands("claude", str(home / "shop/src"), str(home))["commands"]}
    assert all_["/tidy"]["help"] == "The shop's own" and all_["/draw"]["help"] == "Draws a picture"      # the nearest wins
    assert agentcmds.commands("claude", str(home), str(home))["commands"][-4]["arg"] == "folder"
    assert all_["/clear"]["ask"] and all_["/resume"]["menu"]


def test_codex_skills_are_called_with_a_dollar_and_opencode_commands_with_a_slash(home):
    put(home / ".agents/skills/plan-it/SKILL.md", "---\ndescription: Plans\n---\n")
    put(home / "shop/.opencode/commands/team/review.md", "Review it")
    put(home / ".config/opencode/command/old.md", "Old place")
    assert names("codex", home / "shop", home) == ["$plan-it"]
    assert names("opencode", home / "shop", home) == ["/team/review", "/old"]
    assert names("somethingelse", home / "shop", home) == [] == agentcmds.built_in("somethingelse")


def test_your_own_command_replaces_a_built_in_one(home):
    put(home / ".claude/commands/review.md", "---\ndescription: Mine\n---\n")
    all_ = [x for x in agentcmds.commands("claude", str(home), str(home))["commands"] if x["name"] == "/review"]
    assert [x["help"] for x in all_] == ["Mine"]


def test_odd_names_and_folders_outside_home_are_left_out(home, tmp_path_factory):
    put(home / ".claude/commands/bad name;rm.md", "x")
    other = tmp_path_factory.mktemp("other")
    put(other / ".claude/commands/theirs.md", "x")
    assert names("claude", other, home) == []


def test_reporter_answers_for_its_own_panes(home, monkeypatch):
    put(home / ".claude/commands/tidy.md", "x")
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: {"panes": [{"pane_id": "w1:p1", "agent": "claude", "cwd": str(home)}]})
    ok, out = beacon.execute({"op": "read_commands", "args": {"pane": "w1:p1"}}, home=str(home))
    assert ok and "/tidy" in [x["name"] for x in json.loads(out)["commands"]]
    assert beacon.execute({"op": "read_commands", "args": {"pane": "w1:p9"}}, home=str(home)) == (False, "no such pane on this machine")
    assert not beacon.execute({"op": "read_commands", "args": {"pane": "w1:p1"}}, allow_control=False, home=str(home))[0]


def test_hub_asks_the_other_computer_and_makes_do_without(monkeypatch):
    rec = {"t": time.time(), "data": {"control": True, "panes": [{"pane_id": "w1:p1", "agent": "claude", "cwd": "/x"}]}}
    monkeypatch.setitem(server.MACHINES, "box", rec)
    mine = {"name": "/tidy", "help": "t", "kind": "yours", "evil": "<b>", "pick": [1]}
    st, r = server.agent_commands("box/w1:p1", ask=lambda *a: ({"tool": "claude", "commands": [mine, {"name": "rm -rf"}, 7]}, None, 200))
    assert st == 200 and r["commands"] == [{"name": "/tidy", "help": "t", "kind": "yours", "pick": ["1"]}] and "partial" not in r
    st, r = server.agent_commands("box/w1:p1", ask=lambda *a: (None, "op 'read_commands' is not allowed", 502))
    assert st == 200 and r["partial"] and "/clear" in [x["name"] for x in r["commands"]]
    assert server.agent_commands("box/w9:p9")[0] == 404 and server.agent_commands("box/;")[0] == 400


def test_a_slash_command_for_opencode_gets_a_moment_before_enter(monkeypatch):
    monkeypatch.setattr(beacon, "MENU_S", 0)
    for agent, text, want in (("opencode", "/models", [("pane", "send-text", "w1:p1", "/models"), ("pane", "send-keys", "w1:p1", "enter")]),
                              ("opencode", "hello", [("pane", "run", "w1:p1", "hello")]), ("claude", "/clear", [("pane", "run", "w1:p1", "/clear")])):
        sent = []
        run = lambda *a, **k: sent.append(a) or (True, "ok")
        assert beacon.execute({"op": "send_prompt", "args": {"pane": "w1:p1", "text": text}}, runner=run, status_of=lambda p: "idle", agent_of=lambda p: agent)[0]
        assert sent == want
        sent.clear()
        monkeypatch.setattr(server, "local_pane", lambda p: {"agent": agent})
        assert server.type_line("w1:p1", text, run=run)[0] and sent == want
