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


def test_a_message_for_the_chat_before_is_refused(monkeypatch):
    p = {"pane_id": "w1:p1", "agent": "agy", "agent_session": {"value": B}}
    assert beacon.refuse_chat(p, [p], B) is None and beacon.refuse_chat(p, [p], A) == beacon.WRONG_CHAT
    assert beacon.refuse_chat({"pane_id": "w1:p1", "agent": "agy"}, [], A) == beacon.UNCLEAR_SEND
