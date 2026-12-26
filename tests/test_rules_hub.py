"""Standing approvals on the hub: /api/rules, automatic "Allow once" answering, audit, and the row note."""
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
    monkeypatch.setattr(server, "RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "RULES_FIRED", {})
    monkeypatch.setattr(server, "RULES_TRIED", {})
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


def audit_ops(tmp_path):
    p = tmp_path / "actions.log"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def pr(summary, selected=0, **kw):
    return {"summary": summary, "options": ["Allow once", "Allow always", "Reject"], "selected": selected,
            "sig": "sig-1", "axis": "v", "agent": "claude", **kw}


# ---------- /api/rules ----------
def test_rules_api_add_list_remove_and_audit(hub, tmp_path):
    st, d = call(hub, "GET", "/api/rules")
    assert st == 200 and d["ok"] and d["rules"] == [] and "projects" in d and "now" in d
    assert call(hub, "POST", "/api/rules", {"op": "add", "project": "app", "request": "run: ls"}, token=False)[0] == 403
    assert call(hub, "POST", "/api/rules", {"op": "bogus"})[0] == 400
    assert call(hub, "POST", "/api/rules", {"op": "add", "project": "a/b", "request": "run: ls"})[0] == 400
    st, d = call(hub, "POST", "/api/rules", {"op": "add", "project": "app", "request": "run: ls"})
    assert st == 200 and d["ok"] and d["rule"]["project"] == "app" and d["rule"]["request"] == "run: ls"
    assert [x["id"] for x in d["rules"]] == [d["rule"]["id"]]
    assert call(hub, "POST", "/api/rules", {"op": "add", "project": "app", "request": "run: ls"})[0] == 400   # duplicate
    st, d2 = call(hub, "GET", "/api/rules")
    assert len(d2["rules"]) == 1 and d2["rules"][0]["hits"] == 0
    rid = d["rule"]["id"]
    assert call(hub, "POST", "/api/rules", {"op": "remove", "id": "deadbeef"})[0] == 404
    st, d = call(hub, "POST", "/api/rules", {"op": "remove", "id": rid})
    assert st == 200 and d["ok"] and d["removed"]["id"] == rid and d["rules"] == []
    ops = [(r["op"], r.get("project"), r.get("rule")) for r in audit_ops(tmp_path)]
    assert ("rule_add", "app", rid) in ops and ("rule_remove", "app", rid) in ops


def test_rules_projects_include_open_projects_and_agent_folders(hub, monkeypatch):
    monkeypatch.setattr(server, "digest_now", lambda: {"agents": [{"cwd": "/Users/me/Projects/alpha"}, {"cwd": "/Users/me"}]})
    monkeypatch.setattr(server, "projects_now", lambda: [{"name": "beta"}, {"name": "alpha"}])
    st, d = call(hub, "GET", "/api/rules")
    assert st == 200 and d["projects"] == ["alpha", "beta"]


# ---------- rule_tick: local panes ----------
def local_snap(*panes):
    return True, {"result": {"snapshot": {"panes": list(panes)}}}


def local_pane(pid="w1:p1", cwd="/Users/me/app", status="blocked"):
    return {"pane_id": pid, "agent_status": status, "cwd": cwd}


def install_local(monkeypatch, prompt, snap=None, send_ok=True):
    sends = []

    def fake_herdr(*a, **k):
        if a[:2] == ("api", "snapshot"):
            return snap if snap is not None else local_snap(local_pane())
        if a[:2] == ("pane", "send-keys"):
            sends.append(a[2:])
            return (True, "") if send_ok else (False, "not today")
        return False, "unexpected call"

    monkeypatch.setattr(server, "herdr", fake_herdr)
    monkeypatch.setattr(server, "read_prompt", lambda pid: prompt)
    return sends


def test_local_rule_answers_once_and_is_audited_and_counted(hub, tmp_path, monkeypatch):
    server.rules_add("app", "echo hi", now=100)
    prompt = pr(["Do you want to proceed?", "Bash command", "echo hi"])
    sends = install_local(monkeypatch, prompt)
    assert server.rule_tick(now=1000) == 1
    assert sends == [("w1:p1", "enter")]                                  # option 0 = Allow once, never always
    rs = server.rules_list()
    assert rs[0]["hits"] == 1 and rs[0]["last"] == 1000.0
    assert server.RULES_FIRED["w1:p1"]["request"] == "echo hi" and server.RULES_FIRED["w1:p1"]["rule"] == rs[0]["id"]
    fired = [r for r in audit_ops(tmp_path) if r["op"] == "rule_fired"]
    assert len(fired) == 1 and fired[0]["actor"] == "hub" and fired[0]["choice"] == "once"
    assert fired[0]["pane"] == "w1:p1" and fired[0]["project"] == "app" and fired[0]["name"] == rs[0]["id"]


def test_same_prompt_is_never_answered_twice_but_a_new_one_fires_again(hub, monkeypatch):
    server.rules_add("app", "echo hi", now=100)
    prompt = pr(["Bash command", "echo hi"])
    sends = install_local(monkeypatch, prompt)
    assert server.rule_tick(now=1000) == 1
    assert server.rule_tick(now=1002) == 0                                # still the same prompt: no second Enter
    assert len(sends) == 1
    install_local(monkeypatch, None, snap=local_snap())                   # prompt gone: forget the attempt
    assert server.rule_tick(now=1004) == 0 and "w1:p1" not in server.RULES_TRIED
    install_local(monkeypatch, prompt)
    assert server.rule_tick(now=1006) == 1                                # shown again later: answer it again
    assert server.rules_list()[0]["hits"] == 2


def test_a_failed_send_is_not_counted_and_is_tried_again(hub, monkeypatch):
    server.rules_add("app", "echo hi", now=100)
    prompt = pr(["Bash command", "echo hi"])
    sends = install_local(monkeypatch, prompt, send_ok=False)
    assert server.rule_tick(now=1000) == 0
    assert server.rules_list()[0]["hits"] == 0 and "w1:p1" not in server.RULES_FIRED
    assert "w1:p1" not in server.RULES_TRIED
    assert server.HEALTH["tasks"]["rules_fire"]["ok"] is False
    again = install_local(monkeypatch, prompt, send_ok=True)
    assert server.rule_tick(now=1002) == 1 and len(sends) == 1 and again == [("w1:p1", "enter")]


def test_local_rules_never_touch_questions_trust_unreadable_or_other_projects(hub, monkeypatch):
    cases = [
        (pr(["Which colour?", "Red", "Blue"], kind="question", agent="question"), "/Users/me/app", "Red"),
        (pr(["Codex asks whether to trust this folder", "Trust this folder?"], labels=["Yes", "No"]), "/Users/me/app", "Trust this folder?"),
        (pr(["Bash command", "echo hi"], selected=None), "/Users/me/app", "echo hi"),
        (pr(["Bash command", "echo hi"]), "/Users/me/other", "echo hi"),
        (pr(["Bash command", "echo different"]), "/Users/me/app", "echo hi"),
        (pr(["Bash command", "echo hi"]), "/Users/me/echo hi-ish", "echo hi"),
    ]
    for prompt, cwd, request in cases:
        for r in server.rules_list():
            server.rules_remove(r["id"])
        server.rules_add("app", request)
        calls = []
        monkeypatch.setattr(server, "herdr", lambda *a, **k: calls.append(a) or (True, "") if a[:2] == ("pane", "send-keys")
                            else (local_snap(local_pane(cwd=cwd)) if a[:2] == ("api", "snapshot") else (False, "")))
        monkeypatch.setattr(server, "read_prompt", lambda pid: prompt)
        assert server.rule_tick(now=1000) == 0, (prompt, cwd)
        assert calls == [] and server.rules_list()[0]["hits"] == 0


def test_prompts_that_do_not_offer_allow_once_are_left_alone(hub, monkeypatch):
    server.rules_add("app", "echo hi")
    prompt = pr(["echo hi"], options=["Allow always", "Reject"])
    sends = install_local(monkeypatch, prompt)
    assert server.rule_tick(now=1000) == 0 and sends == []


def test_no_rules_means_no_prompts_are_read_at_all(hub, monkeypatch):
    calls = []
    monkeypatch.setattr(server, "herdr", lambda *a, **k: calls.append(a) or (True, ""))
    assert server.rule_tick(now=1000) == 0 and calls == []
    assert server.RULES_TRIED == {}


def test_unblocked_panes_are_not_read(hub, monkeypatch):
    server.rules_add("app", "echo hi")
    seen = []

    def fake_herdr(*a, **k):
        if a[:2] == ("api", "snapshot"):
            return local_snap(local_pane(status="working"))
        seen.append(a)
        return False, ""

    monkeypatch.setattr(server, "herdr", fake_herdr)
    monkeypatch.setattr(server, "read_prompt", lambda pid: seen.append(("read", pid)) or pr(["echo hi"]))
    assert server.rule_tick(now=1000) == 0 and seen == []


# ---------- rule_tick: other machines ----------
def test_remote_rule_sends_a_once_permission_command_for_the_exact_prompt(hub, monkeypatch):
    server.rules_add("app", "echo hi")
    now = time.time()
    prompt = pr(["Bash command", "echo hi"], sig="remote-sig")
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": now, "data": {"control": True, "panes": [
        {"pane_id": "w1:p1", "agent_status": "blocked", "cwd": "/Users/me/app", "prompt": prompt}]}}})
    sent = []

    def fake_enqueue(machine, op, args):
        sent.append((machine, op, args))
        return "cid1"

    monkeypatch.setattr(server, "enqueue_command", fake_enqueue)
    monkeypatch.setattr(server, "await_command", lambda cid, machine, wait: ({"ok": True, "result": "sent"}, False))
    assert server.rule_tick(now=now) == 1
    assert sent == [("box", "permission", {"pane": "w1:p1", "choice": "once", "sig": "remote-sig"})]
    assert server.RULES_FIRED["box/w1:p1"]["request"] == "echo hi"
    assert server.rule_tick(now=now + 1) == 0 and len(sent) == 1        # not queued twice
    assert server.rules_list()[0]["hits"] == 1


def test_remote_rule_failure_is_retried_and_not_counted(hub, monkeypatch):
    server.rules_add("app", "echo hi")
    now = time.time()
    prompt = pr(["Bash command", "echo hi"], sig="remote-sig")
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": now, "data": {"control": True, "panes": [
        {"pane_id": "w1:p1", "agent_status": "blocked", "cwd": "/Users/me/app", "prompt": prompt}]}}})
    sent = []
    answers = [{"ok": False, "result": "prompt changed"}, {"ok": True}]

    def fake_enqueue(machine, op, args):
        sent.append((machine, op, args))
        return f"cid{len(sent)}"

    monkeypatch.setattr(server, "enqueue_command", fake_enqueue)
    monkeypatch.setattr(server, "await_command", lambda cid, machine, wait: (answers.pop(0), False))
    assert server.rule_tick(now=now) == 0 and server.rules_list()[0]["hits"] == 0
    assert "box/w1:p1" not in server.RULES_TRIED
    assert server.rule_tick(now=now + 1) == 1 and len(sent) == 2
    assert server.rules_list()[0]["hits"] == 1 and "box/w1:p1" in server.RULES_FIRED


def test_remote_rule_skips_uncontrolled_stale_or_unreadable_machines(hub, monkeypatch):
    server.rules_add("app", "echo hi")
    now = time.time()
    prompt = pr(["Bash command", "echo hi"])
    pane = {"pane_id": "w1:p1", "agent_status": "blocked", "cwd": "/Users/me/app", "prompt": prompt}
    sent = []
    monkeypatch.setattr(server, "enqueue_command", lambda *a: sent.append(a) or "cid")
    monkeypatch.setattr(server, "await_command", lambda *a: ({"ok": True}, False))
    for rec in (
        {"t": now, "data": {"control": False, "panes": [pane]}},
        {"t": now - server.STALE_S - 10, "data": {"control": True, "panes": [pane]}},
        {"t": now, "data": {"control": True, "panes": [dict(pane, prompt=None)]}},
        {"t": now, "data": {"control": True, "panes": [dict(pane, prompt=dict(prompt, selected=None))]}},
        {"t": now, "data": {"control": True, "panes": [dict(pane, prompt=dict(prompt, kind="question"))]}},
    ):
        monkeypatch.setattr(server, "MACHINES", {"box": rec})
        assert server.rule_tick(now=now) == 0
    assert sent == []


# ---------- the note on the row ----------
def test_rules_annotate_marks_the_agent_for_five_minutes():
    now = 5000.0
    server.RULES_FIRED.clear()
    server.RULES_FIRED["w1:p1"] = {"request": "echo hi", "project": "app", "rule": "abcd1234", "t": now}
    agents = [{"id": "w1:p1"}, {"id": "w1:p2"}]
    server.rules_annotate(agents, now=now + 10)
    assert agents[0]["rule_fired"] == {"request": "echo hi", "project": "app", "rule": "abcd1234", "t": now}
    assert "rule_fired" not in agents[1]
    fresh = [{"id": "w1:p1"}]
    server.rules_annotate(fresh, now=now + server.RULE_NOTE_S + 1)
    assert "rule_fired" not in fresh[0] and "w1:p1" not in server.RULES_FIRED


def test_digest_now_includes_rule_fired_and_wall_exposes_it(hub, monkeypatch):
    now = time.time()
    server.RULES_FIRED["box/w1:p1"] = {"request": "echo hi", "project": "app", "rule": "abcd1234", "t": now}
    monkeypatch.setattr(server, "remote_panes", lambda now: ([], {}, {}, {}, {}, {}))
    monkeypatch.setattr(server.manager, "build_digest", lambda **k: {"agents": [{"id": "box/w1:p1", "workspace": "box / app"}],
                                                                     "counts": {}, "attention": [], "now": now})
    d = server.digest_now()
    assert d["agents"][0]["rule_fired"]["request"] == "echo hi"
    monkeypatch.setattr(server, "digest_now", lambda: d)
    st, wall = call(hub, "GET", "/api/wall")
    assert st == 200 and wall["agents"][0]["rule_fired"]["rule"] == "abcd1234"

def test_api_prompts_offers_exact_rule_requests_and_cwd_project(hub, monkeypatch):
    prompt = pr(["→ Read rag/.env", "Path: rag/.env"])
    install_local(monkeypatch, prompt)
    st, d = call(hub, "GET", "/api/prompts")
    assert st == 200 and list(d) == ["w1:p1"]
    p = d["w1:p1"]
    assert p["rule_project"] == "app"
    assert p["rule_requests"] == ["→ Read rag/.env", "Read rag/.env", "Path: rag/.env", "rag/.env"]
    # an unreadable highlight is never offered as a rule
    install_local(monkeypatch, pr(["run: ls"], selected=None))
    st, d = call(hub, "GET", "/api/prompts")
    assert st == 200 and d["w1:p1"]["rule_requests"] == []
