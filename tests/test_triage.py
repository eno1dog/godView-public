"""Decide-once triage on the hub: allow all waiting approvals once, each re-checked against the prompt the person saw."""
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "herdr not found on PATH"))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def call(base, method, path, body=None, token=True):
    headers = {"Content-Type": "application/json"}
    if token and method == "POST":
        headers["X-Herdr-Web"] = server.TOKEN
    req = urllib.request.Request(base + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def act(hub, op, args):
    return call(hub, "POST", "/api/action", {"op": op, "args": args})


def audit_ops(tmp_path):
    p = tmp_path / "actions.log"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def pr(sig, summary=None, selected=0, **kw):
    return {"summary": summary or ["Bash command", f"echo {sig}"], "options": ["Allow once", "Allow always", "Reject"],
            "selected": selected, "sig": sig, "axis": "v", "agent": "claude", **kw}


def test_allow_all_once_answers_only_the_confirmed_eligible_approvals(hub, tmp_path, monkeypatch):
    prompts = {"w1:p1": pr("s1"), "w1:p2": pr("s2", selected=2, axis="h"),
               "w1:p3": pr("s3", summary=["Which colour?", "Red", "Blue"], kind="question", agent="question"),
               "w1:p4": pr("s4", selected=None),
               "w1:p5": pr("s5", summary=["Codex asks whether to trust this folder", "Trust this folder?"], labels=["Yes", "No"])}
    sent = []

    def fake_herdr(*a, **k):
        if a[:2] == ("pane", "send-keys"):
            sent.append(a[2:])
            return True, ""
        return False, "unexpected"

    monkeypatch.setattr(server, "read_prompt", lambda pane: prompts.get(pane))
    monkeypatch.setattr(server, "herdr", fake_herdr)
    st, d = act(hub, "permission_all", {"items": [{"pane": p, "sig": prompts[p]["sig"]} for p in prompts]})
    assert st == 200 and d["ok"]
    assert d["result"]["answered"] == ["w1:p1", "w1:p2"]
    assert {x["pane"] for x in d["result"]["failed"]} == {"w1:p3", "w1:p4", "w1:p5"}
    assert all("Allow once and Reject" in x["error"] for x in d["result"]["failed"])
    assert sent == [("w1:p1", "enter"), ("w1:p2", "left", "left", "enter")]
    logs = audit_ops(tmp_path)
    assert [(r["op"], r.get("pane"), r.get("choice")) for r in logs if r["op"] == "permission"] == \
        [("permission", "w1:p1", "once"), ("permission", "w1:p2", "once")]
    summary = [r for r in logs if r["op"] == "permission_all"]
    assert len(summary) == 1 and summary[0]["choice"] == "once" and len(summary[0]["panes"]) == 5


def test_allow_all_never_allows_always_and_rejects_bad_input(hub, monkeypatch):
    sent = []
    monkeypatch.setattr(server, "read_prompt", lambda pane: pr("s1"))
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (sent.append(a) or True, ""))
    good = {"items": [{"pane": "w1:p1", "sig": "s1"}]}
    assert act(hub, "permission_all", dict(good, choice="always"))[0] == 400
    assert act(hub, "permission_all", {"items": []})[0] == 400
    assert act(hub, "permission_all", {"items": [{"pane": "w1:p1", "sig": "s1"}] * 31})[0] == 400
    assert act(hub, "permission_all", {"items": [{"pane": "bad pane", "sig": "s1"}]})[0] == 400
    assert act(hub, "permission_all", {"items": [{"pane": "../w1:p1", "sig": "s1"}]})[0] == 400
    assert act(hub, "permission_all", {"items": [{"pane": "w1:p1"}]})[0] == 400
    assert act(hub, "permission_all", {"items": [{"pane": "w1:p1", "sig": "s1"}], "pane": "w1:p1"})[0] == 200
    assert sent == [("pane", "send-keys", "w1:p1", "enter")]


def test_allow_all_refuses_stale_or_unreadable_prompts_and_answers_nothing(hub, tmp_path, monkeypatch):
    prompts = {"w1:p1": pr("s1"), "w1:p2": pr("s2", selected=None), "w1:p3": None}
    sent = []
    monkeypatch.setattr(server, "read_prompt", lambda pane: prompts.get(pane))
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (sent.append(a) or True, ""))
    st, d = act(hub, "permission_all", {"items": [{"pane": "w1:p1", "sig": "old"},
                                                   {"pane": "w1:p2", "sig": "s2"},
                                                   {"pane": "w1:p3", "sig": "s3"}]})
    assert st == 409 and not d["ok"] and d["result"]["answered"] == []
    by = {x["pane"]: x["error"] for x in d["result"]["failed"]}
    assert "changed" in by["w1:p1"] and "Allow once and Reject" in by["w1:p2"] and "No permission prompt" in by["w1:p3"]
    assert sent == []
    assert [r for r in audit_ops(tmp_path) if r["op"] == "permission"] == []


def test_allow_all_remote_queues_once_only_and_checks_each_prompt(hub, tmp_path, monkeypatch):
    now = time.time()
    prompts = {"w1:p1": pr("r1"), "w1:p2": pr("r2", summary=["Which?", "A", "B"], kind="question", labels=["A", "B"]),
               "w1:p3": pr("r3")}
    panes = [{"pane_id": "w1:p1", "agent_status": "blocked", "prompt": prompts["w1:p1"]},
             {"pane_id": "w1:p2", "agent_status": "blocked", "prompt": prompts["w1:p2"]},
             {"pane_id": "w1:p3", "agent_status": "blocked", "prompt": prompts["w1:p3"]}]
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": now, "data": {"control": True, "panes": panes}},
                                             "eye": {"t": now, "data": {"control": False, "panes": panes}}})
    queued = []

    def fake_enqueue(machine, op, args):
        queued.append((machine, op, args))
        return f"cid{len(queued)}"

    monkeypatch.setattr(server, "enqueue_command", fake_enqueue)
    monkeypatch.setattr(server, "await_command", lambda cid, machine, wait: ({"ok": True, "result": "ok"}, False))
    st, d = act(hub, "permission_all", {"items": [{"pane": "box/w1:p1", "sig": "r1"},
                                                   {"pane": "box/w1:p2", "sig": "r2"},
                                                   {"pane": "box/w1:p3", "sig": "stale"},
                                                   {"pane": "eye/w1:p1", "sig": "r1"}]})
    assert st == 200 and d["ok"]
    assert d["result"]["answered"] == ["box/w1:p1"]
    assert queued == [("box", "permission", {"pane": "w1:p1", "choice": "once", "sig": "r1"})]
    by = {x["pane"]: x["error"] for x in d["result"]["failed"]}
    assert set(by) == {"box/w1:p2", "box/w1:p3", "eye/w1:p1"}
    assert "changed" in by["box/w1:p3"] and "observer-only" in by["eye/w1:p1"]
    logs = audit_ops(tmp_path)
    assert [(r["op"], r.get("pane"), r.get("choice")) for r in logs if r["op"] == "permission"] == \
        [("permission", "box/w1:p1", "once")]


def test_allow_all_remote_failure_is_reported_per_pane(hub, monkeypatch):
    now = time.time()
    prompt = pr("r1")
    panes = [{"pane_id": "w1:p1", "agent_status": "blocked", "prompt": prompt},
             {"pane_id": "w1:p2", "agent_status": "blocked", "prompt": pr("r2")}]
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": now, "data": {"control": True, "panes": panes}}})
    monkeypatch.setattr(server, "enqueue_command", lambda machine, op, args: "cid")
    monkeypatch.setattr(server, "await_command", lambda cid, machine, wait: ({"ok": False, "result": "prompt changed"}, False))
    st, d = act(hub, "permission_all", {"items": [{"pane": "box/w1:p1", "sig": "r1"}, {"pane": "box/w1:p2", "sig": "r2"}]})
    assert st == 409 and d["result"]["answered"] == [] and len(d["result"]["failed"]) == 2
    assert all(x["error"] == "prompt changed" for x in d["result"]["failed"])


def test_allow_all_leaves_what_could_do_harm(hub, monkeypatch):
    now = time.time()
    prompts = {"w1:p1": pr("s1"), "w1:p2": pr("s2", summary=["Bash command", "rm -rf build"])}
    far = [{"pane_id": "w1:p1", "agent_status": "blocked", "prompt": pr("r1", summary=["Bash command", "git push origin main"])}]
    sent = []
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": now, "data": {"control": True, "panes": far}}})
    monkeypatch.setattr(server, "enqueue_command", lambda *a: pytest.fail("queued"))
    monkeypatch.setattr(server, "read_prompt", lambda pane: prompts.get(pane))
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (sent.append(a) or True, ""))
    st, d = act(hub, "permission_all", {"items": [{"pane": "w1:p1", "sig": "s1"}, {"pane": "w1:p2", "sig": "s2"}, {"pane": "box/w1:p1", "sig": "r1"}]})
    assert st == 200 and d["result"]["answered"] == ["w1:p1"] and len(sent) == 1
    assert [x["pane"] for x in d["result"]["failed"]] == ["w1:p2", "box/w1:p1"] and all("by itself" in x["error"] for x in d["result"]["failed"])


def test_a_message_sent_from_anywhere_empties_its_draft(hub, monkeypatch):
    monkeypatch.setattr(server, "SHARED", server.appsync.Shared())
    monkeypatch.setattr(server, "blocked_guard", lambda *a: False)
    monkeypatch.setattr(server, "pane_statuses", dict)
    monkeypatch.setattr(server, "type_line", lambda pane, text, run=None: (text != "fail", ""))
    server.SHARED.merge({"drafts": {"w1:p1": "hello", "w1:p2": "fail"}}, "tablet", time.time() - 5)
    assert act(hub, "send_prompt", {"pane": "w1:p1", "text": "hello"})[0] == 200
    assert act(hub, "send_prompt", {"pane": "w1:p2", "text": "fail"})[0] == 502
    assert {k: v["text"] for k, v in server.SHARED.view()["drafts"].items()} == {"w1:p1": "", "w1:p2": "fail"}
