"""Chats of Antigravity, Copilot and Pi: read from their own files, and only when it is certain which one a terminal shows."""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import beacon  # noqa: E402
import otherchats  # noqa: E402
import proof  # noqa: E402
import transcripts  # noqa: E402

A, B = "0a000001-0000-4000-8000-000000000000", "0a000002-0000-4000-8000-000000000000"
T = "2026-12-29T18:37:42.388Z"


def put(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def agy(home, sid=A, said="fix the shop"):
    put(home / otherchats.AGY / "brain" / sid / ".system_generated/logs/transcript_full.jsonl", [
        {"step_index": 0, "type": "USER_INPUT", "created_at": T, "content": f"<USER_REQUEST>\n{said}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": T, "thinking": "hidden", "tool_calls": [{"name": "edit_file", "args": {"Path": "/w/a.py", "Target": "x"}}, {"name": "run_command", "args": {"CommandLine": "pytest -q"}}]},
        {"step_index": 2, "type": "GENERIC", "created_at": T, "content": "OUTPUT password=hunter2"},
        {"step_index": 3, "type": "PLANNER_RESPONSE", "created_at": T, "content": "done"}])


def words(r):
    return [(m["role"], [x.get("text") or (x["name"], x["summary"], x.get("bad")) for x in m["items"]]) for m in r["messages"]]


def test_antigravity(tmp_path):
    agy(tmp_path)
    r = transcripts.read("agy", A, "/w", home=tmp_path)
    assert words(r) == [("user", ["fix the shop"]), ("assistant", [("edit_file", "/w/a.py", None), ("run_command", "pytest -q", None), "done"])] and r["session"] == A
    assert "OUTPUT" not in json.dumps(r) and "hidden" not in json.dumps(r) and proof.look(r["messages"])["kind"] == "unclear"      # its file doesn't say how a step ended
    assert transcripts.read("agy", A, "/w", since=r["next"], home=tmp_path)["messages"] == []


def test_copilot(tmp_path):
    put(tmp_path / otherchats.COPILOT / A / "events.jsonl", [
        {"type": "system.message", "timestamp": T, "data": {"role": "system", "content": "SYSTEM"}},
        {"type": "user.message", "id": "u", "timestamp": T, "data": {"content": "go", "transformedContent": "HIDDEN go"}},
        {"type": "assistant.message", "id": "m", "timestamp": T, "data": {"content": "", "reasoningText": "HIDDEN", "toolRequests": [{"toolCallId": "c", "name": "bash"}]}},
        {"type": "tool.execution_start", "timestamp": T, "data": {"toolCallId": "c", "toolName": "bash", "arguments": {"command": "make", "description": "d"}}},
        {"type": "tool.execution_complete", "timestamp": T, "data": {"toolCallId": "c", "success": True, "shellExecution": {"exitCode": 2}, "result": {"content": "OUTPUT"}}},
        {"type": "assistant.message", "id": "n", "timestamp": T, "data": {"content": "it failed"}}, {"type": "odd"}, {"type": "user.message", "data": None}])
    r = transcripts.read("copilot", A, "", home=tmp_path)
    assert words(r) == [("user", ["go"]), ("assistant", [("bash", "make", True), "it failed"])] and not any(x in json.dumps(r) for x in ("HIDDEN", "SYSTEM", "OUTPUT"))


def test_pi(tmp_path):
    put(tmp_path / otherchats.PI / "--w--" / f"2026-12-05T20-40-58-297Z_{A}.jsonl", [
        {"type": "session", "id": A, "cwd": "/w"}, {"type": "message", "id": "s", "timestamp": T, "message": {"role": "system", "content": "SYSTEM"}},
        {"type": "message", "id": "u", "timestamp": T, "message": {"role": "user", "content": [{"type": "text", "text": "go"}]}},
        {"type": "message", "id": "a", "timestamp": T, "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "HIDDEN"}, {"type": "toolCall", "id": "c", "name": "bash", "arguments": {"command": "ls"}}]}},
        {"type": "message", "id": "t", "timestamp": T, "message": {"role": "toolResult", "toolCallId": "c", "isError": False, "content": [{"type": "text", "text": "OUTPUT"}]}}])
    r = transcripts.read("pi", A, "", home=tmp_path)
    assert words(r) == [("user", ["go"]), ("assistant", [("bash", "ls", False)])] and not any(x in json.dumps(r) for x in ("HIDDEN", "SYSTEM", "OUTPUT"))
    for value in (A, f"/h/.pi/agent/sessions/--w--/2026-12-05T20-40-58-297Z_{A}.jsonl"):
        assert otherchats.pi_id([{"agent": "pi", "agent_session": {"value": value}}])[0]["agent_session"]["value"] == A


@pytest.mark.parametrize("sid", [None, "", "..", "../x", "a/b", "*", B])
def test_no_id_is_never_another_chat(tmp_path, sid):
    agy(tmp_path)
    for tool in otherchats.TOOLS:
        assert otherchats.file(tool, sid, tmp_path) is None and transcripts.read(tool, sid, "/w", home=tmp_path)["error"]


def test_two_in_one_folder_each_show_their_own(tmp_path):
    otherchats.SEEN.clear()
    at = os.path.realpath(tmp_path / otherchats.AGY / "presence")
    held = {1: [f"{at}/{A}.lock", "/w/b.lock"], 2: [f"{at}/{B}.lock"], 3: [], 4: [f"{at}/{A}.lock", f"{at}/{B}.lock"], 5: None}
    panes = [{"pane_id": f"w1:p{i}", "agent": "agy", "cwd": "/w"} for i in held]
    look = lambda now: [(p.get("agent_session") or {}).get("value") for p in otherchats.on_screen([dict(p) for p in panes], lambda pane: [int(pane[-1])], tmp_path, held.get, now)]   # noqa: E731
    assert look(100) == [A, B, None, None, None]                     # nothing said yet, two at once, unreadable: no chat
    held[1] = [f"{at}/{B}.lock"]
    assert look(104)[0] == B                                         # /clear or another chat picked
    d = tmp_path / otherchats.COPILOT / A
    d.mkdir(parents=True)
    (d / "inuse.7.lock").touch()
    got = otherchats.on_screen([{"pane_id": "w2:p7", "agent": "copilot"}, {"pane_id": "w2:p8", "agent": "copilot"}], lambda pane: [int(pane[-1])], tmp_path, held.get)
    assert got[0]["agent_session"]["value"] == A and "agent_session" not in got[1]
    (d / "inuse.7.lock").unlink()                                    # /clear: the lock moves on, herdr still names the chat before
    (tmp_path / otherchats.COPILOT / B).mkdir()
    (tmp_path / otherchats.COPILOT / B / "inuse.7.lock").touch()
    told = lambda pane: {"pane_id": pane, "agent": "copilot", "agent_session": {"value": A}}                    # noqa: E731
    otherchats.SEEN.clear()
    got = otherchats.on_screen([told("w2:p7"), told("w2:p8")], lambda pane: [int(pane[-1])], tmp_path, held.get)
    assert got[0]["agent_session"]["value"] == B and "agent_session" not in got[1]


def test_a_message_for_the_chat_before_is_refused(monkeypatch):
    p = {"pane_id": "w1:p1", "agent": "agy", "agent_session": {"value": B}}
    assert beacon.refuse_chat(p, [p], B) is None and beacon.refuse_chat(p, [p], A) == beacon.WRONG_CHAT
    assert beacon.refuse_chat({"pane_id": "w1:p1", "agent": "agy"}, [], A) == beacon.UNCLEAR_SEND


def test_past_chats_and_never_one_that_is_open(tmp_path, monkeypatch):
    import sqlite3
    agy(tmp_path)
    agy(tmp_path, B)
    con = sqlite3.connect(tmp_path / otherchats.AGY / "conversation_summaries.db")
    con.execute("create table conversation_summaries (conversation_id, title, workspace_uris, step_count, parent_conversation_id, last_modified_time)")
    con.executemany("insert into conversation_summaries values (?,?,?,?,?,?)", [(A, "Fix the shop", '["file:///w/my%20shop"]', 4, "", "2"), (B, "Two", '["file:///a","file:///b"]', 4, "", "1"), ("x; rm", "", '["file:///a"]', 4, "", "0")])
    con.commit()
    con.close()
    C = "0a000003-0000-4000-8000-000000000000"
    put(tmp_path / otherchats.PI / "--w--" / f"2026-12-05T20-40-58-297Z_{C}.jsonl", [{"type": "session", "id": C, "cwd": "/w"}, {"type": "message", "id": "u", "timestamp": T, "message": {"role": "user", "content": "hello  there"}}])
    later = __import__("time").time() + 200
    got = {x["id"]: (x["tool"], x["title"], x["cwd"]) for x in otherchats.past((), tmp_path, later)}
    assert got == {A: ("agy", "Fix the shop", "/w/my shop"), C: ("pi", "hello there", "/w")}
    assert not otherchats.past((), tmp_path) and [x["id"] for x in otherchats.past({A}, tmp_path, later)] == [C]      # just written to; running
    assert {x["tool"] for x in beacon._clean_past(otherchats.past((), tmp_path, later))} == {"agy", "pi"}
    def gone(*a, **k):
        raise OSError
    assert otherchats.open_now("agy", A, tmp_path) is False
    lock = tmp_path / otherchats.AGY / "presence" / f"{A}.lock"
    lock.parent.mkdir()
    with open(lock, "w"):
        assert otherchats.open_now("agy", A, tmp_path) is True
    assert otherchats.open_now("agy", A, tmp_path) is False and otherchats.open_now("agy", A, tmp_path, run=gone) is None
    ran = []
    herdr = lambda *a: ran.append(a) or {"result": {"panes": [], "root_pane": {"pane_id": "w1:p1"}}}      # noqa: E731
    rec = lambda skip: [{"id": A, "title": "Fix", "cwd": str(tmp_path), "updated": 1, "tool": "agy"}]      # noqa: E731
    for state, ok in ((True, False), (None, False), (False, True)):
        ran.clear()
        monkeypatch.setattr(otherchats, "open_now", lambda *a, state=state: state)
        assert beacon.resume_session(A, herdr, rec, lambda s: None)[0] is ok and (("pane", "run", "w1:p1", f"agy --conversation {A}") in ran) is ok


def test_every_way_to_resume_knows_the_same_tools():
    import gvtools
    import spinup
    assert set(beacon.RESUME) == set(spinup.RESUME_ARGS) == set(gvtools.RESUME)
    for tool in ("agy", "pi", "copilot", "qwen", "grok", "kimi"):
        assert beacon.RESUME[tool].format(A) == gvtools.resume_command({"tool": tool, "id": A}) == " ".join([tool, *spinup.RESUME_ARGS[tool](A)])


def test_the_hub_and_gv_never_open_an_open_chat(tmp_path, monkeypatch):
    import subprocess

    import gvtools
    import spinup
    ran = []
    monkeypatch.setattr(spinup.time, "sleep", lambda s: None)
    monkeypatch.setattr(spinup, "herdr", lambda *a: ran.append(a) or {"result": {"agents": [], "workspace": {"workspace_id": "w1"}, "root_pane": {"pane_id": "w1:p1"}}})
    for state in (True, None):
        monkeypatch.setattr(otherchats, "open_now", lambda *a, state=state: state)
        with pytest.raises(spinup.SpinupError, match="open"):
            spinup.resume(A, str(tmp_path), "t", "agy")
    assert not ran
    monkeypatch.setattr(otherchats, "open_now", lambda *a: False)
    spinup.resume(A, str(tmp_path), "t", "agy")
    assert ran[-1][-3:] == ("--", "--conversation", A)
    monkeypatch.setattr(gvtools, "LOGIN_SHELL", "/bin/sh")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "herdr").write_text('#!/bin/sh\necho "$@" >> "$HOME/ran"\necho \'{"result":{"workspace":{"workspace_id":"w7"}}}\'\n')
    (bin_ / "herdr").chmod(0o755)
    argv = gvtools.resume_argv({"tool": "agy", "id": A, "cwd": str(tmp_path), "title": "t"})
    go = lambda: subprocess.run([argv[0], "-c", argv[2]], capture_output=True, text=True, timeout=30, env={"HOME": str(tmp_path), "PATH": f"{bin_}:{os.environ['PATH']}"})      # noqa: E731
    lock = tmp_path / otherchats.AGY / "presence" / f"{A}.lock"
    lock.parent.mkdir(parents=True)
    with open(lock, "w"):
        r = go()
        assert r.returncode == 1 and "open" in r.stderr and not (tmp_path / "ran").exists()
    if __import__("shutil").which("lsof"):
        r = go()
        assert r.stdout.strip() == "w7" and f"agy --conversation {A}" in (tmp_path / "ran").read_text()


def test_qwen_and_grok_name_their_own_process(tmp_path):
    def put(path, *rows):
        f = tmp_path / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(json.dumps(r) for r in rows))
        return f
    say = lambda who, *parts, **more: {"type": who, "uuid": "u1", "timestamp": "2026-12-31T10:00:00Z", "message": {"parts": list(parts)}, **more}     # noqa: E731
    put(f".qwen/projects/-x/chats/{A}.jsonl", say("user", {"text": "make it"}, provenance="real_user"), say("user", {"text": "<system-reminder>"}, provenance="system"),
        say("assistant", {"text": "hm", "thought": True}, {"functionCall": {"id": "c1", "name": "run_shell_command", "args": {"command": "make"}}}),
        say("tool_result", toolCallResult={"callId": "c1", "status": "success", "resultDisplay": {"type": "shell_result", "exitCode": 2}}),
        say("tool_result", toolCallResult={"callId": "c2", "status": "success", "resultDisplay": {"type": "shell_result", "exitCode": None}}), say("assistant", {"text": "done"}))
    up = lambda kind, **u: {"timestamp": 1798700000, "params": {"update": {"sessionUpdate": kind, **u}, "_meta": {"eventId": "e1"}}}                     # noqa: E731
    put(f".grok/sessions/%2Fx/{A}/updates.jsonl", up("user_message_chunk", content={"text": "make it"}), up("tool_call", toolCallId="c1", title="run_terminal_command", rawInput={"command": "make"}),
        up("tool_call_update", toolCallId="c1", status="completed", rawOutput={"type": "Bash", "exit_code": 2}), up("tool_call_update", toolCallId="c2", status="completed", rawOutput={"type": "Bash"}),
        up("agent_message_chunk", content={"text": "done"}), up("turn_completed"))
    for tool in ("qwen", "grok"):
        got = [x for line in otherchats.file(tool, A, tmp_path).read_text().splitlines() for x in otherchats.PARSERS[tool](json.loads(line))]
        assert [(x[1], x[3].get("text") or x[3].get("summary") or x[3]["call"]) for x in got] == [("user", "make it"), ("assistant", "make"), ("ended", "c1"), ("assistant", "done")], tool
        assert got[2][3]["bad"] is True and got[0][2]

    def shown(tool, pid):
        otherchats.SEEN.clear()
        p = otherchats.on_screen([{"pane_id": "w1:p1", "agent": tool, "agent_session": {"value": "what-herdr-says"}}], lambda pane: [pid], tmp_path)[0]
        return (p.get("agent_session") or {}).get("value")
    was = put(f".qwen/projects/-x/chats/{A}.runtime.json", {"pid": 7, "session_id": A})
    put(f".qwen/projects/-x/chats/{B}.runtime.json", {"pid": 8, "session_id": B})
    assert shown("qwen", 7) == A and shown("qwen", 8) == B and shown("qwen", 9) is None
    was.unlink()
    assert shown("qwen", 7) is None
    put(".grok/active_sessions.json", [{"pid": 7, "session_id": A}, {"pid": 8, "session_id": B}])
    assert shown("grok", 7) == A and shown("grok", 8) == B
    put(".grok/active_sessions.json", [{"pid": 7, "session_id": A}, {"pid": 7, "session_id": B}])
    assert shown("grok", 7) is None                                  # two open chats in one Grok: it can't be told which is on screen


def test_past_chats_of_copilot_qwen_and_grok_and_whether_one_is_open(tmp_path, monkeypatch):
    import subprocess

    import gvtools

    def put(path, text):
        f = tmp_path / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if isinstance(text, str) else json.dumps(text))
        return f
    put(f".qwen/projects/-w/chats/{A}.jsonl", {"type": "user", "uuid": "u", "cwd": "/w", "message": {"parts": [{"text": "fix  it"}]}})
    put(f".grok/sessions/%2Fw/{B}/updates.jsonl", "")
    put(f".grok/sessions/%2Fw/{B}/summary.json", {"info": {"id": B, "cwd": "/w"}, "generated_title": "Fix it", "num_messages": 2})
    C, D = "0a000003-0000-4000-8000-000000000000", "0a000004-0000-4000-8000-000000000000"
    put(f".grok/sessions/%2Fw/{D}/updates.jsonl", "")
    put(f".grok/sessions/%2Fw/{D}/summary.json", {"info": {"id": D, "cwd": "/w"}, "generated_title": "A helper", "num_messages": 2, "parent_session_id": B})
    put(f".copilot/session-state/{C}/events.jsonl", "")
    put(f".copilot/session-state/{C}/workspace.yaml", f"id: {C}\ncwd: /w\nname: fix it\n")
    later = __import__("time").time() + 200
    assert {x["id"]: (x["tool"], x["title"], x["cwd"]) for x in otherchats.past((), tmp_path, later)} == {A: ("qwen", "fix it", "/w"), B: ("grok", "Fix it", "/w"), C: ("copilot", "fix it", "/w")}

    gone = subprocess.Popen(["true"])
    gone.wait()
    record = {"qwen": (A, lambda pid: put(f".qwen/projects/-w/chats/{A}.runtime.json", {"pid": pid, "session_id": A})),
              "grok": (B, lambda pid: put(".grok/active_sessions.json", [{"pid": pid, "session_id": B}, {"pid": os.getpid(), "session_id": D}])),
              "copilot": (C, lambda pid: put(f".copilot/session-state/{C}/inuse.{pid}.lock", ""))}

    def gv(tool, sid):
        r = subprocess.run([sys.executable, "-c", gvtools.OPEN_CHECK, tool, sid], capture_output=True, text=True, timeout=30, env={"HOME": str(tmp_path)})
        return r.returncode != 0
    for tool, (sid, write) in record.items():
        assert otherchats.open_now(tool, sid, tmp_path) is False and not gv(tool, sid), tool
        write(gone.pid)                                              # it ended without tidying up
        assert otherchats.open_now(tool, sid, tmp_path) is False and not gv(tool, sid), tool
        write(os.getpid())
        assert otherchats.open_now(tool, sid, tmp_path) is True and gv(tool, sid), tool
    put(".grok/active_sessions.json", "{half")
    assert otherchats.open_now("grok", B, tmp_path) is None and gv("grok", B)
    for tool, (sid, _) in record.items():
        assert "OPEN" not in gvtools.resume_argv({"tool": tool, "id": sid, "cwd": "/w"})[-1] and "open in a terminal" in gvtools.resume_argv({"tool": tool, "id": sid, "cwd": "/w"})[-1]


def test_kimi_shows_the_chat_its_own_process_has_open(tmp_path):
    """Lines and files as Kimi Code 2.12.0 writes them (2027-01-01)."""
    import subprocess

    import gvtools

    def chat(sid, *rows, **state):
        d = tmp_path / ".kimi-code" / "sessions" / "wd_app_1" / f"session_{sid}"
        (d / "agents" / "main").mkdir(parents=True)
        (d / "presence").mkdir()
        (d / "agents" / "main" / "wire.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
        (d / "state.json").write_text(json.dumps({"cwd": "/w", "title": "fix it", "lastPrompt": "fix it", "archived": False, **state}))
        return d / "presence"
    loop = lambda **e: {"type": "context.append_loop_event", "event": e, "time": 1798827388474}      # noqa: E731
    one = chat(A, {"type": "turn.prompt", "input": [{"type": "text", "text": "fix it"}], "origin": {"kind": "user"}, "promptId": "p1", "time": 1798827388474},
               {"type": "context.append_message", "message": {"role": "user", "content": [{"type": "text", "text": "<system-reminder>x</system-reminder>"}]}, "time": 1},
               loop(type="content.part", part={"type": "think", "think": "hm"}),
               loop(type="tool.call", toolCallId="c1", name="Bash", args={"command": "make test"}),
               loop(type="tool.result", toolCallId="c1", result={"output": "no", "isError": True}),
               loop(type="content.part", part={"type": "text", "text": "Done."}))
    two = chat(B, archived=True)
    got = [x for line in otherchats.file("kimi", A, tmp_path).read_text().splitlines() for x in otherchats.PARSERS["kimi"](json.loads(line))]
    assert [(k, who, x["t"]) for k, who, _, x in got] == [("p1", "user", "text"), ("turn", "assistant", "tool"), (None, "ended", "ended"), ("turn", "assistant", "text")]
    assert "make test" in got[1][3]["summary"] and got[2][3]["bad"] is True and got[1][3]["_call"] == got[2][3]["call"]

    def shown(pid):
        otherchats.SEEN.clear()
        pane = {"pane_id": "w1:p1", "agent": "kimi", "agent_session": {"value": "stale"}}
        return otherchats.on_screen([pane], lambda _: [pid], tmp_path)[0].get("agent_session", {}).get("value")
    me = os.getpid()
    assert shown(me) is None                                         # herdr's own word isn't trusted
    mine = one / f"{me}-x.json"
    mine.write_text("{}")
    (two / f"{me}0-x.json").write_text("{}")
    assert shown(me) == A and otherchats.open_now("kimi", A, tmp_path) is True
    (two / f"{me}-y.json").write_text("{}")
    assert shown(me) is None                                         # two chats name it: unclear
    later = __import__("time").time() + 200
    assert [(x["id"], x["tool"], x["title"], x["cwd"]) for x in otherchats.past((), tmp_path, later)] == [(A, "kimi", "fix it", "/w")]
    check = lambda: subprocess.run([sys.executable, "-c", gvtools.OPEN_CHECK, "kimi", A], capture_output=True, timeout=30, env={"HOME": str(tmp_path)}).returncode      # noqa: E731
    assert check() != 0
    mine.unlink()
    gone = subprocess.Popen(["true"])
    gone.wait()
    (one / f"{gone.pid}-x.json").write_text("{}")                    # a crash leaves its file behind
    assert check() == 0 and otherchats.open_now("kimi", A, tmp_path) is False
