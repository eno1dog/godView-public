"""What still runs in the background of a chat."""
import json

import appsync
import beacon
import pytest
import running
import server

T = "2026-12-01T10:00:%02d.000Z"


class Chat:
    def __init__(self, home, sid="s1", cwd="/work/shop"):
        self.home, self.sid, self.cwd, self.n = home, sid, cwd, 0
        self.f = home / ".claude" / "projects" / "-work-shop" / f"{sid}.jsonl"
        self.f.parent.mkdir(parents=True, exist_ok=True)
        self.watch = running.Watch(home)

    def add(self, **r):
        self.n += 1
        with open(self.f, "a") as fh:
            fh.write(json.dumps({"timestamp": T % self.n, **r}) + "\n")

    def call(self, i, name, **a):
        self.add(type="assistant", message={"role": "assistant", "content": [{"type": "tool_use", "id": i, "name": name, "input": a}]})

    def result(self, i, **got):
        self.add(type="user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": i, "content": "ok"}]}, toolUseResult=got)

    def ended(self, task, how="completed"):
        self.add(type="queue-operation", operation="enqueue", content=f"<task-notification>\n<task-id>{task}</task-id>\n<status>{how}</status>\n<summary>x</summary>\n</task-notification>")

    def runs(self):
        return [(j["kind"], j["what"]) for j in self.watch.look({"w1:p1": ("claude", self.sid, self.cwd)}).get("w1:p1", [])]


@pytest.fixture
def chat(tmp_path):
    return Chat(tmp_path)


def test_a_command_left_running_until_it_ends(chat):
    chat.call("c1", "Bash", command="npm test -- --watch", description="Run the tests", run_in_background=True)
    assert chat.runs() == []                                        # it hasn't started yet
    chat.result("c1", backgroundTaskId="b1", stdout="")
    assert chat.runs() == [("command", "Run the tests")]
    chat.call("c2", "Bash", command="ls")
    chat.result("c2", stdout="a b", interrupted=False)
    assert chat.runs() == [("command", "Run the tests")]            # an ordinary command changes nothing
    chat.ended("b1")
    assert chat.runs() == []


def test_helpers_that_are_waited_for_and_that_are_sent_off(chat):
    chat.call("a1", "Agent", description="Look for the bug", prompt="...")
    assert chat.runs() == [("agent", "Look for the bug")]
    chat.result("a1", status="completed", agentId="x1", content=[])
    assert chat.runs() == []
    chat.call("a2", "Agent", description="Read the docs", prompt="...")
    chat.result("a2", isAsync=True, status="async_launched", agentId="x2", description="Read the docs")
    assert chat.runs() == [("agent", "Read the docs")]              # once, not twice
    chat.ended("x2", "failed")
    assert chat.runs() == []


def test_stopped_by_the_agent_and_steps_of_a_helper(chat):
    for i in ("1", "2"):
        chat.call("c" + i, "Bash", command="sleep 9", description="Wait " + i)
        chat.result("c" + i, backgroundTaskId="b" + i)
    chat.call("k", "TaskStop", task_id="b1")
    assert chat.runs() == [("command", "Wait 2")]
    chat.add(type="user", isSidechain=True, message={"content": [{"type": "tool_result", "tool_use_id": "z"}]}, toolUseResult={"backgroundTaskId": "other"})
    assert chat.runs() == [("command", "Wait 2")]


def test_talking_about_a_notification_ends_nothing(chat):
    chat.call("c1", "Bash", command="sleep 9", description="Wait")
    chat.result("c1", backgroundTaskId="b1")
    said = "<task-notification><task-id>b1</task-id><status>completed</status></task-notification>"
    chat.add(type="assistant", message={"content": [{"type": "text", "text": said}]})
    chat.add(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "c9", "content": said}]}, toolUseResult={"stdout": said})
    chat.add(type="user", message={"content": said.replace("<status>completed</status>", "<event>line</event>")})     # news of one that goes on
    assert chat.runs() == [("command", "Wait")]
    chat.add(type="user", message={"content": said})
    assert chat.runs() == []


def test_a_claude_that_was_started_again_runs_nothing_from_before(chat):
    chat.call("c1", "Bash", command="sleep 9", description="Wait")
    chat.result("c1", backgroundTaskId="b1")
    d = chat.home / ".claude" / "sessions"
    d.mkdir()
    began = 1796119200                                              # 2026-12-01 10:00:00 UTC
    (d / "1.json").write_text(json.dumps({"pid": 1, "sessionId": "s1", "startedAt": began * 1000}))
    assert chat.runs() == [("command", "Wait")]
    (d / "2.json").write_text(json.dumps({"pid": 2, "sessionId": "s1", "startedAt": (began + 600) * 1000}))
    assert chat.runs() == []


def test_half_a_line_waits_and_a_long_record_is_read_from_its_end(chat, monkeypatch):
    chat.call("c1", "Bash", command="sleep 9", description="Wait")
    chat.result("c1", backgroundTaskId="b1")
    whole = chat.f.read_bytes()
    chat.f.write_bytes(whole[:-20])
    assert chat.runs() == []
    with open(chat.f, "ab") as fh:
        fh.write(whole[-20:])
    assert chat.runs() == [("command", "Wait")]
    monkeypatch.setattr(running, "TAIL", 120)
    assert running.Watch(chat.home).look({"p": ("claude", "s1", chat.cwd)}) == {}                   # began before what is read


def test_opencodes_helpers_and_other_tools():
    kids = {"children": [{"id": "ses_1", "title": "Check the links", "working": True}, {"id": "ses_2", "title": "Done", "working": False}]}
    got = running.Watch().look({"a": ("opencode", "s", "/x"), "b": ("codex", "s", "/x"), "c": ("opencode", None, "/x")}, helpers=lambda sid: kids)
    assert got == {"a": [{"id": "ses_1", "kind": "agent", "what": "Check the links", "t": None}]}


def test_what_a_reporter_sends_is_checked_and_hides_secrets():
    ok = {"id": "b1", "kind": "command", "what": "API_TOKEN=abcdef123456 " + "x" * 300, "t": 5}
    got = running.clean([ok, {"id": "b2", "kind": "rocket"}, {"id": "../x", "kind": "agent"}, "x", {"id": "b3", "kind": "agent", "what": None, "t": True}])
    assert [j["id"] for j in got] == ["b1", "b3"] and "abcdef" not in got[0]["what"] and len(got[0]["what"]) <= 101 and got[1]["t"] is None
    assert running.clean("x") == [] and len(running.clean([dict(ok, id=f"b{i}") for i in range(50)])) == running.MOST
    pane = {"pane_id": "w1:p1", "agent": "claude", "agent_status": "idle", "running": [ok]}
    assert beacon.clean_machine({"machine": "studio", "panes": [pane]})["panes"][0]["running"][0]["id"] == "b1"
    assert "running" not in beacon.clean_machine({"machine": "studio", "panes": [dict(pane, running=[])]})["panes"][0]


def test_devices_hear_when_a_job_starts_or_ends():
    p = {"pane_id": "w1:p1", "agent_status": "idle"}
    assert appsync.signature([p]) != appsync.signature([dict(p, running=[{"id": "b1", "kind": "command"}])])


def test_the_hub_gathers_them_and_waits_with_finished_for_helpers_only(monkeypatch):
    said = []
    job = {"id": "x", "kind": "agent", "what": "Look", "t": 1.0}
    monkeypatch.setattr(server, "RUNNING", {})
    monkeypatch.setattr(server, "FINISHING", {})
    monkeypatch.setattr(server, "WORKING_SINCE", {})
    monkeypatch.setattr(server.PUSH, "notify_event", lambda *a, **k: said.append(a[:2]))
    monkeypatch.setattr(server, "MACHINES", {"studio": {"t": server.time.time(), "data": {"panes": [{"pane_id": "w1:p1", "running": [job]}, {"pane_id": "w1:p2", "running": [dict(job, kind="command")]}]}}})
    server.running_tick((True, {"result": {"snapshot": {"panes": []}}}))
    assert set(server.RUNNING) == {"studio/w1:p1", "studio/w1:p2"}
    rows = [{"id": "studio/w1:p1"}, {"id": "other"}]
    server.flag_running(rows)
    assert rows[0]["running"] == [job] and "running" not in rows[1]
    for k in ("studio/w1:p1", "studio/w1:p2"):
        server.WORKING_SINCE[k] = 1000
        server.FINISHING[k] = {"t": 1100, "name": "", "workspace": "", "machine": "studio"}
    server.finished_tick(1110)
    assert said == [("finished", "studio/w1:p2")] and "studio/w1:p1" in server.FINISHING                      # a site may run for good
    server.running_tick((False, "herdr is away"))
    assert server.RUNNING                                                                                    # one failed look
    server.RUNNING.clear()
    server.finished_tick(1200)
    assert said[-1] == ("finished", "studio/w1:p1")


def test_pins_stay_in_their_order_on_every_device(tmp_path):
    f = tmp_path / "shared.json"
    s = appsync.Shared(f)
    s.merge({"pinned": {"b": "/b"}}, "phone", 100)
    rev = s.rev
    s.merge({"pinned": {"a": "/a"}}, "tablet", 101)
    s.merge({"pinned": {"b": "/b"}}, "tablet", 102)
    assert s.view()["pin_order"] == ["b", "a"] and s.view()["pinned"] == {"a": "/a", "b": "/b"} and s.rev == rev + 1
    assert appsync.Shared(f).view()["pin_order"] == ["b", "a"]
    s.merge({"pinned": {"b": None}}, "phone", 103)
    assert s.view()["pin_order"] == ["a"]
    for bad in ({"a": 1}, {"a": "x" * 1001}, []):
        with pytest.raises(appsync.SyncError):
            s.merge({"pinned": bad}, "phone", 104)
    assert s.forget("a") and s.view()["pinned"] == {} and appsync.Shared(f).view()["pinned"] == {}
    f.write_text(json.dumps({"cleared": 1, "opened": {}, "hidden": {}, "pinned": "x"}))
    assert appsync.Shared(f).view()["pinned"] == {}
