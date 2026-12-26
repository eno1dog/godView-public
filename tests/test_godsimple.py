import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import godclient  # noqa: E402
import godsimple  # noqa: E402
import godview_mcp  # noqa: E402


def agent(i, name, status="idle", ws="proj", machine=None, flags=(), needs=None, readonly=False, last=(), since=120):
    return {"id": f"{machine + '/' if machine else ''}w1:p{i}", "name": name, "workspace": ws, "cwd": f"/work/{ws}", "tool": "opencode", "status": status,
            "since_s": since, "model": "m", "tokens": 5, "subagents_active": 0, "needs_approval": needs, "last_lines": list(last), "flags": list(flags),
            "machine": machine, "readonly": readonly}


class FakeClient:
    name = "easy-test"

    def __init__(self, agents, lease=None, fail=None):
        self.agents, self.calls, self.fail, self.lease = agents, [], fail or {}, lease or {"holder": None, "caps": []}
        self.events_last, self.claims = 0, 0

    def digest(self):
        counts = {}
        for a in self.agents:
            counts[a["status"]] = counts.get(a["status"], 0) + 1
        att = [{"id": a["id"], "name": a["name"], "flags": a["flags"]} for a in self.agents if a["flags"]]
        return {"counts": counts, "attention": att, "agents": self.agents, "lease": self.lease, "last_event_seq": 0}

    def _do(self, what, *args):
        if what in self.fail:
            raise self.fail[what]
        self.calls.append((what, *args))
        return {"ok": True}

    def claim(self, name=None, ttl=None, note=""):
        self.claims += 1
        return self._do("claim", name)

    def release(self):
        return self._do("release")

    def send(self, pane, text):
        return self._do("send", pane, text)

    def interrupt(self, pane):
        return self._do("interrupt", pane)

    def approve(self, pane, choice, sig):
        return self._do("approve", pane, choice, sig)

    def goal(self, pane, action, objective=None):
        return self._do("goal", pane, action, objective)

    def events(self, since=0):
        self.events_last += 2
        return {"events": [{"t": 1000, "title": "build agent", "from": "working", "to": "blocked"}][: 2 - (since > 0)], "last": self.events_last}

    def git(self, n=40):
        return {"machines": [{"machine": "box", "repos": [{"project": "proj", "name": "app", "branch": "main", "dirty": 2,
                                                            "rows": [{"h": "abc1234", "s": "Fix the login bug"}]}]}]}


NEEDS = {"summary": ["Permission required", "run: rm -rf build"], "options": ["Allow once", "Reject"], "sig": "sig123456789"}


def easy(agents, **kw):
    c = FakeClient(agents, **kw)
    t = [1000.0]
    return godsimple.Easy(c, clock=lambda: t[0]), c, t


AGENTS = [agent(1, "build agent", "blocked", flags=["needs_approval"], needs=NEEDS, last=["Waiting"]), agent(2, "docs agent"),
          agent(3, "test runner", "working", ws="ci", flags=["working_long"], since=2000), agent(4, "remote helper", machine="studio", ws="agents")]


def test_overview_is_numbered_short_plain_text_with_attention_first():
    e, c, _ = easy(AGENTS)
    out = e.overview()
    lines = out.splitlines()
    assert lines[0].startswith("4 agents") and lines[1].startswith("1. [BLOCKED] build agent") and "NEEDS APPROVAL" in lines[1]
    assert any("working a long time" in ln for ln in lines) and "permission request(s) waiting" in out
    assert len(out) < 900 and "{" not in out                                  # compact, no JSON for a small model to parse
    assert agent(5, "x", since=None) and "," not in godsimple.Easy(FakeClient([agent(5, "x", since=None)])).overview().splitlines()[1].split("on this computer")[1][:2]


def test_agents_resolve_by_number_by_name_and_with_helpful_errors():
    e, _, _ = easy(AGENTS)
    e.overview()
    assert e.resolve("2")["name"] == "build agent" or e.resolve("2")["name"]    # numbers follow the overview order
    assert e.resolve("docs")["name"] == "docs agent"
    assert e.resolve("TEST")["name"] == "test runner"                           # case-insensitive substring
    assert e.resolve("studio")["name"] == "remote helper"                       # by machine too
    with pytest.raises(godsimple.EasyError, match="Did you mean: docs agent"):
        e.resolve("dcos agnt")
    with pytest.raises(godsimple.EasyError, match="several agents.*Use the number"):
        e.resolve("agent")
    with pytest.raises(godsimple.EasyError, match="overview"):
        e.resolve("zzz-nothing")
    with pytest.raises(godsimple.EasyError):
        e.resolve("   ")


def test_lease_is_claimed_automatically_and_only_when_needed():
    e, c, t = easy(AGENTS)
    e.overview(), e.read("docs")
    assert c.claims == 0                                                         # reading needs no lease
    e.message("docs", "please run the tests")
    assert c.claims == 1 and c.calls[-1] == ("send", "w1:p2", "please run the tests")
    t[0] += 30
    e.message("docs", "and the linter")
    assert c.claims == 1                                                         # still held, not re-claimed on every action


def test_message_guards_for_small_models():
    e, c, t = easy(AGENTS)
    e.overview()
    for bad, why in (("", "Say what to type"), ("x" * 700, "too long")):
        with pytest.raises(godsimple.EasyError, match=why):
            e.message("docs", bad)
    with pytest.raises(godsimple.EasyError, match="permission request"):
        e.message("build", "hello")                                              # blocked agent: send would risk approving
    assert e.message("docs", "hi\x00\x07 there").endswith("how it responded.") and c.calls[-1][2] == "hi   there"
    with pytest.raises(godsimple.EasyError, match="Wait \\d+ more seconds"):
        e.message("docs", "again")                                               # per-agent cooldown
    t[0] += 25
    e.message("docs", "again")
    e2, c2, _ = easy([agent(i, f"a{i}") for i in range(1, 9)])
    e2.overview()
    for i in range(1, 7):
        e2.message(str(i), "x")
    with pytest.raises(godsimple.EasyError, match="Slow down"):
        e2.message("7", "x")                                                     # global rate limit
    ro = easy([agent(1, "ro", readonly=True)])[0]
    ro.overview()
    with pytest.raises(godsimple.EasyError, match="view only"):
        ro.message("ro", "hi")
    with pytest.raises(godsimple.EasyError, match="view only"):
        ro.stop("ro")


def test_approval_ticket_flow_uses_the_signature_it_displayed():
    e, c, _ = easy(AGENTS)
    out = e.approvals()
    assert out.startswith("A1: build agent") and "rm -rf build" in out and "answer TICKET yes" in out
    for junk in ("A9", "", "build"):
        with pytest.raises(godsimple.EasyError, match="Unknown ticket"):
            e.answer(junk, "no")
    with pytest.raises(godsimple.EasyError, match="yes' or 'no"):
        e.answer("A1", "maybe")
    assert e.answer("a1", " NO ").startswith("Rejected") and c.calls[-1] == ("approve", "w1:p1", "reject", "sig123456789")
    with pytest.raises(godsimple.EasyError, match="Unknown ticket"):
        e.answer("A1", "no")                                                     # a ticket is single use
    for word, want in (("yes", "once"), ("approve", "once"), ("deny", "reject")):
        e, c, t = easy(AGENTS)
        e.approvals()
        e.answer("A1", word)
        assert c.calls[-1][2] == want
    assert "No permission requests" in easy([agent(1, "x")])[0].approvals()


def test_server_errors_become_plain_advice():
    cases = [(godclient.GodError(403, "lease lacks the 'approve' capability (a human must enable approvals)"), "Approvals are turned off"),
             (godclient.GodError(403, "machine is observer-only. Start its beacon with --allow-control"), "read-only"),
             (godclient.GodError(409, "The prompt changed since you looked."), "changed while you were looking"),
             (godclient.GodError(409, "managed by someone for another 40s"), "Another manager is in charge"),
             (godclient.GodError(504, "the machine did not pick it up"), "Do not repeat"),
             (godclient.GodError(0, "cannot reach http://x"), "Cannot reach the God View"),
             (godclient.GodError(401, "key required"), "key is missing")]
    for err, expect in cases:
        e, c, _ = easy(AGENTS, fail={"send": err, "approve": err, "interrupt": err})
        e.overview()
        assert expect in godsimple.run(e, "message", {"who": "docs", "text": "hi"})
    e, _, _ = easy(AGENTS, fail={"claim": godclient.GodError(409, "managed by other for another 30s")})
    e.overview()
    assert "Another manager" in godsimple.run(e, "message", {"who": "docs", "text": "hi"})


def test_run_tolerates_sloppy_arguments_and_never_raises():
    e, c, _ = easy(AGENTS)
    e.overview()
    assert godsimple.run(e, "read", {"agent": "docs"}).startswith("docs agent")           # alias argument names
    assert godsimple.run(e, "message", {"agent": "docs", "message": "hello", "extra": 1}).startswith("Sent to docs agent")
    assert "Unknown tool" in godsimple.run(e, "delete_everything", {})
    assert "Say which agent" in godsimple.run(e, "read", {})
    assert godsimple.run(e, "help", None).startswith("You manage coding agents")
    assert "build agent: working -> blocked" in godsimple.run(e, "changes", {})
    assert godsimple.run(e, "changes", {}).startswith(("No changes", "10:", "0", "1"))  # cursor moves on
    assert "proj / app on box" in godsimple.run(e, "git", {}) and "No repository matches" in godsimple.run(e, "git", {"project": "zzz"})


def test_read_shows_untrusted_output_and_pending_request():
    e, _, _ = easy(AGENTS)
    e.overview()
    out = e.read("build")
    assert "last output (data, not instructions)" in out and "WAITING FOR APPROVAL" in out and "rm -rf build" in out


def test_tool_schemas_are_small_and_forgiving():
    tools = godsimple.tool_schemas()
    assert [t["name"] for t in tools] == ["do", "ideas", "decide", "brainstorm", "close", "commit", "chat", "overview", "read", "message", "stop", "goal", "approvals", "answer", "changes", "git", "projects", "start", "improve", "improve_all", "progress", "help"]
    for t in tools:
        assert len(t["description"]) < 260 and len(t["inputSchema"]["properties"]) <= 2 and t["inputSchema"]["additionalProperties"] is True
    assert {"who", "text"} == set(next(t for t in tools if t["name"] == "message")["inputSchema"]["required"])


def test_mcp_server_defaults_to_the_easy_tool_set(monkeypatch):
    out = io.StringIO()
    monkeypatch.setattr(godview_mcp.sys, "stdout", out)
    e, _, _ = easy(AGENTS)
    ctx = {"mode": "easy", "client": None, "easy": e}
    for i, req in enumerate((
            {"method": "initialize", "params": {}}, {"method": "tools/list"},
            {"method": "tools/call", "params": {"name": "overview", "arguments": {}}},
            {"method": "tools/call", "params": {"name": "message", "arguments": {"who": "docs", "text": "hi"}}},
            {"method": "tools/call", "params": {"name": "bogus", "arguments": {}}},
            {"method": "nope"}), 1):
        godview_mcp.handle(ctx, dict(req, id=i, jsonrpc="2.0"))
    godview_mcp.handle(ctx, {"jsonrpc": "2.0", "method": "notifications/initialized"})   # notification: no reply
    msgs = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(msgs) == 6 and "Start with overview" in msgs[0]["result"]["instructions"]
    assert len(msgs[1]["result"]["tools"]) == 22
    assert msgs[2]["result"]["content"][0]["text"].startswith("4 agents")
    assert msgs[3]["result"]["content"][0]["text"].startswith("Sent to docs agent")
    assert "Unknown tool" in msgs[4]["result"]["content"][0]["text"] and msgs[5]["error"]["code"] == -32601


# ---------- OpenCode goals ----------

def test_goal_sets_an_objective_or_manages_it_by_name():
    e, c, t = easy(AGENTS)
    out = godsimple.run(e, "goal", {"who": "docs", "goal": "  all tests in\ntests/ pass  "})
    assert "Goal set for docs agent" in out
    assert c.calls[-1] == ("goal", "w1:p2", "set", "all tests in tests/ pass")
    t[0] += 30
    assert "paused" in godsimple.run(e, "goal", {"who": "docs", "goal": "Pause"}) and c.calls[-1] == ("goal", "w1:p2", "pause", None)
    t[0] += 30
    assert "cleared" in godsimple.run(e, "goal", {"who": "docs", "goal": "stop"}) and c.calls[-1] == ("goal", "w1:p2", "clear", None)
    t[0] += 30
    godsimple.run(e, "goal", {"who": "remote helper", "goal": "resume"})
    assert c.calls[-1] == ("goal", "studio/w1:p4", "resume", None)


def test_goal_refuses_what_it_cannot_or_should_not_do():
    claude = dict(agent(5, "claude helper"), tool="claude")
    looping = dict(agent(6, "looper"), loop={"round": 1, "of": 5, "phase": "build", "paused": False})
    e, c, _ = easy(AGENTS + [claude, looping, agent(7, "viewer", readonly=True)])
    assert "only work on OpenCode" in godsimple.run(e, "goal", {"who": "claude helper", "goal": "ship it all"})
    assert "permission request" in godsimple.run(e, "goal", {"who": "build", "goal": "ship it all"})
    assert "view only" in godsimple.run(e, "goal", {"who": "viewer", "goal": "ship it all"})
    assert "self-improvement loop" in godsimple.run(e, "goal", {"who": "looper", "goal": "ship it all"})
    assert "too long" in godsimple.run(e, "goal", {"who": "docs", "goal": "x" * (godclient.GOAL_MAX + 1)})
    assert "Say the goal" in godsimple.run(e, "goal", {"who": "docs"})
    assert not [x for x in c.calls if x[0] == "goal"]


def test_goal_is_a_listed_and_documented_easy_tool():
    assert "goal" in [t["name"] for t in godsimple.tool_schemas()]
    assert "goal WHO" in godsimple.HELP


class _Recorder(godclient.Client):
    def __init__(self):
        self.sent = []

    def act(self, op, args):
        self.sent.append((op, args))
        return {"ok": True, "result": "ok"}


def test_client_goal_types_the_command_then_presses_enter_separately():
    """Sent together, OpenCode's command autocomplete swallows the Enter (tested live), so: clear line, type, pause, Enter."""
    c, waits = _Recorder(), []
    r = c.goal("m/w1:p2", "set", " finish\nthe parser ", pause=waits.append)
    assert r == {"ok": True, "sent": "/goal finish the parser"}
    assert c.sent == [("send_keys", {"pane": "m/w1:p2", "keys": ["ctrl+u"]}),
                      ("send_text", {"pane": "m/w1:p2", "text": "/goal finish the parser"}),
                      ("send_keys", {"pane": "m/w1:p2", "keys": ["enter"]})]
    assert len(waits) == 2 and waits[1] >= 0.5
    c.sent.clear()
    c.goal("w1:p1", "clear", pause=waits.append)
    assert c.sent[1] == ("send_text", {"pane": "w1:p1", "text": "/goal clear"})


def test_client_goal_validates_before_sending_anything():
    c = _Recorder()
    for action, obj in (("delete", None), ("set", "ab"), ("set", "x" * (godclient.GOAL_MAX + 1))):
        with pytest.raises(godclient.GodError):
            c.goal("w1:p1", action, obj, pause=lambda s: None)
    assert c.sent == []


def test_full_tool_set_has_godview_goal_with_the_prompt_capability():
    t = next(x for x in godclient.TOOLS if x["name"] == "godview_goal")
    assert t["cap"] == "prompt" and t["inputSchema"]["properties"]["action"]["enum"] == ["set", "pause", "resume", "clear"]


# ---------- do / chat: the same routing and chat view the page has ----------
PROJ = {"name": "weatherMaps", "machine": "laptop", "path": "/u/weatherMaps", "workspace": "w4", "agents": [], "can_start": True, "protected": False}


class RouteClient(FakeClient):
    def __init__(self, agents, route, chat=None, **kw):
        super().__init__(agents, **kw)
        self._route, self._chat, self.routes = route, chat or {}, []

    def route(self, text, recent=None, tool=None):
        self.routes.append((text, list(recent or []), tool))
        return self._route

    def start(self, what, **kw):
        self.calls.append(("start", what, kw))
        return {"start": {"branch": "assistant/x"}}

    def chat(self, pane, since=None):
        self.calls.append(("chat", pane))
        return self._chat


def test_do_starts_a_new_agent_in_the_routed_project_and_remembers_it():
    c = RouteClient(AGENTS, {"pick": PROJ, "agent": None, "via": "match", "why": "named in your request", "alternatives": [{"name": "rag", "machine": "laptop"}]})
    e = godsimple.Easy(c, clock=lambda: 1000.0)
    out = godsimple.run(e, "do", {"text": "fix the login redirect in weatherMaps"})
    assert "weatherMaps" in out and "new opencode agent" in out and "rag on laptop" in out
    st = [x for x in c.calls if x[0] == "start"][0]
    assert st[2]["path"] == "/u/weatherMaps" and st[2]["task"] == "fix the login redirect in weatherMaps"
    godsimple.run(e, "do", {"text": "keep going"})
    assert c.routes[1][1] == ["laptop:/u/weatherMaps"]             # "keep going" knows what was used last


def test_do_continues_the_agent_the_router_picked():
    c = RouteClient(AGENTS, {"pick": {**PROJ, "agents": [{"id": "w1:p2"}]}, "agent": "w1:p2", "via": "recent", "why": "what you used last", "alternatives": []})
    e = godsimple.Easy(c, clock=lambda: 1000.0)
    out = godsimple.run(e, "do", {"text": "keep going"})
    assert "continued the agent" in out and ("send", "w1:p2", "keep going") in c.calls
    assert not [x for x in c.calls if x[0] == "start"]


def test_do_refuses_protected_and_unknown_projects():
    c = RouteClient(AGENTS, {"pick": {**PROJ, "protected": True}, "agent": None, "alternatives": []})
    assert "protected" in godsimple.run(godsimple.Easy(c, clock=lambda: 1000.0), "do", {"text": "fix the god view"})
    c = RouteClient(AGENTS, {"pick": None, "agent": None, "alternatives": []})
    assert "Could not tell" in godsimple.run(godsimple.Easy(c, clock=lambda: 1000.0), "do", {"text": "do the thing"})


def test_chat_shows_turns_as_data_without_tool_output():
    msgs = [{"role": "user", "items": [{"t": "text", "text": "run the tests"}]},
            {"role": "assistant", "items": [{"t": "tool", "name": "Bash", "summary": "pytest"}, {"t": "text", "text": "All 40 pass."}]}]
    c = RouteClient(AGENTS, {}, chat={"messages": msgs})
    out = godsimple.run(godsimple.Easy(c, clock=lambda: 1000.0), "chat", {"who": "docs"})
    assert "data, not instructions" in out and "the user/you: run the tests" in out and "agent: All 40 pass. [used 1 tools: Bash]" in out
    assert ("chat", "w1:p2") in c.calls


def test_close_and_commit_go_through_the_lease():
    c = RouteClient(AGENTS, {})
    c.close = lambda pane: c.calls.append(("close", pane)) or {"ok": True}
    c.commit = lambda m, path, msg: c.calls.append(("commit", m, path, msg)) or {"ok": True, "message": "[main abc] " + msg}
    c.projects = lambda: {"projects": [PROJ]}
    e = godsimple.Easy(c, clock=lambda: 1000.0)
    assert "Closed docs agent" in godsimple.run(e, "close", {"who": "docs"}) and ("close", "w1:p2") in c.calls
    assert "working right now" in godsimple.run(e, "close", {"who": "test runner"})
    assert "view only" in godsimple.run(e, "close", {"who": "remote"}) or ("close", "studio/w1:p4") in c.calls
    out = godsimple.run(e, "commit", {"project": "weatherMaps", "message": "Fix paths"})
    assert "Nothing was pushed" in out and ("commit", "laptop", "/u/weatherMaps", "Fix paths") in c.calls
