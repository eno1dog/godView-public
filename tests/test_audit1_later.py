"""Audit 1: later tasks remember which chat they belong to, including uncertain sessions from remote reporters."""
import time

import pytest

import beacon
import later
import server


def test_beacon_collect_and_clean_machine_keep_session_unclear():
    snap = {"panes": [{"pane_id": "w1:p1", "agent": "claude", "agent_status": "working", "cwd": "/work/a", "session_unclear": True}],
            "workspaces": []}
    p = beacon.collect("box", {}, snapshot=snap, reader=lambda p: "", now=1000, sessions=lambda ids: {}, discovered=lambda m: [],
                       past=lambda ids: [], pane_sessions=lambda ps: {})
    assert p["panes"][0]["session_unclear"] is True
    assert beacon.clean_machine(p)["panes"][0]["session_unclear"] is True
    clear = {"machine": "box", "panes": [{"pane_id": "w1:p1", "agent": "claude", "agent_status": "idle", "session_unclear": False}]}
    assert "session_unclear" not in beacon.clean_machine(clear)["panes"][0]


def test_later_look_marks_unclear_remote_sessions_unknown_and_clips_ids(monkeypatch):
    now = time.time()
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "herdr is not running"))
    panes = [{"pane_id": "w1:p1", "agent": "claude", "agent_status": "idle", "cwd": "/work/a", "session_id": "s" * 120, "session_unclear": True},
             {"pane_id": "w1:p2", "agent": "claude", "agent_status": "idle", "cwd": "/work/a", "session_id": "t" * 120}]
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": now, "data": {"control": True, "panes": panes}}})
    rows, reporting = server.later_look()
    assert rows["box/w1:p1"][0] == "unknown" and rows["box/w1:p1"][2] == "s" * 80
    assert rows["box/w1:p2"][0] == "idle" and rows["box/w1:p2"][2] == "t" * 80
    assert reporting == {"box"}


def test_later_send_rechecks_the_chat_before_typing_and_tells_the_reporter(monkeypatch):
    typed = []
    monkeypatch.setattr(server, "_pane_status", lambda pane: "idle")
    monkeypatch.setattr(server, "wrong_chat", lambda pane, sid: "another chat is there" if sid == "old" else None)
    monkeypatch.setattr(server, "type_line", lambda *a: typed.append(a) or (True, ""))
    assert server.later_send("w1:p1", "go", "old") is False and typed == []
    assert server.later_send("w1:p1", "go", "now") is True and typed == [("w1:p1", "go")]
    queued = []
    monkeypatch.setattr(server, "enqueue_command", lambda m, op, a: queued.append((m, op, a)) or "c1")
    monkeypatch.setattr(server, "await_command", lambda *a: ({"ok": True, "result": ""}, False))
    assert server.later_send("box/w1:p1", "one", "sess-a") is True
    assert server.later_send("box/w1:p1", "two") is True
    assert queued == [("box", "send_prompt", {"pane": "w1:p1", "text": "one", "session": "sess-a"}),
                      ("box", "send_prompt", {"pane": "w1:p1", "text": "two"})]


def test_later_tick_hands_the_tasks_session_to_later_send(tmp_path, monkeypatch):
    q = later.Later(tmp_path / "later.json")
    monkeypatch.setattr(server, "LATER", q)
    q.add("box/w1:p1", "/work/a", "go", "t1", 0, "sess-a")
    sent = []
    monkeypatch.setattr(server, "later_send", lambda pane, text, sid="": sent.append((pane, text, sid)) or True)
    assert server.later_tick(now=100, rows={"box/w1:p1": ("idle", "/work/a", "sess-a")}) is True
    assert sent == [("box/w1:p1", "go", "sess-a")]
