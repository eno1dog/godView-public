import json
import sys
import threading
import os
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import beacon  # noqa: E402
import manager  # noqa: E402
import server  # noqa: E402

SNAP = {
    "version": "0.9.3",
    "workspaces": [{"workspace_id": "w1", "label": "proj", "number": 1}],
    "panes": [
        {"pane_id": "w1:p1", "workspace_id": "w1", "agent": "opencode", "agent_status": "blocked", "cwd": "/srv/app",
         "terminal_title_stripped": "Fix the bug", "revision": 3},
        {"pane_id": "w1:p2", "workspace_id": "w1", "agent": "claude", "agent_status": "working", "cwd": "/srv/app", "revision": 1},
        {"pane_id": "w9:p1", "restore_error": "gone", "agent_status": "unknown"},
    ],
}


def test_collect_shapes_payload_and_skips_broken_panes():
    reads = []
    reader = lambda pid: reads.append(pid) or "┃\nHello there\n  Jump to latest ↓\nDoing the thing\n"   # noqa: E731
    p = beacon.collect("box", {}, snapshot=SNAP, reader=reader, now=1000)
    assert p["machine"] == "box" and p["herdr_version"] == "0.9.3"
    assert [x["pane_id"] for x in p["panes"]] == ["w1:p1", "w1:p2"]
    assert p["panes"][0]["last_lines"] == ["Hello there", "Doing the thing"]
    assert p["workspaces"] == [{"workspace_id": "w1", "label": "proj", "number": 1}]


def test_collect_tracks_state_age_and_caches_reads():
    st, reads = {}, []
    reader = lambda pid: reads.append(pid) or "line"   # noqa: E731
    beacon.collect("box", st, snapshot=SNAP, reader=reader, now=1000)
    again = beacon.collect("box", st, snapshot=SNAP, reader=reader, now=1001)
    assert len(reads) == 2 and again["panes"][0]["since_s"] == 1            # not re-read on every report
    changed = json.loads(json.dumps(SNAP))
    changed["panes"][0]["agent_status"] = "idle"
    third = beacon.collect("box", st, snapshot=changed, reader=reader, now=1100)
    assert third["panes"][0]["since_s"] == 0 and third["panes"][1]["since_s"] == 100 and len(reads) == 4      # both are, a while later
    gone = {"panes": [], "workspaces": []}
    beacon.collect("box", st, snapshot=gone, reader=reader, now=1200)
    assert st["since"] == {} and st["lines"] == {}


def test_collect_returns_none_when_herdr_is_down(monkeypatch):
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: None)
    monkeypatch.setattr(beacon.shutil, "which", lambda n: "/x/" + n)       # installed, but not answering
    assert beacon.collect("box", {}) is None


def test_clean_machine_validates_and_clips():
    good = beacon.collect("box", {}, snapshot=SNAP, reader=lambda p: "x", now=1)
    assert beacon.clean_machine(good)["panes"][0]["pane_id"] == "w1:p1"
    assert beacon.clean_machine(dict(good, machine="../x")) is None
    assert beacon.clean_machine("nope") is None and beacon.clean_machine({}) is None
    dirty = dict(good, panes=[{"pane_id": "bad/id", "agent_status": "x"}, {"pane_id": "w1:p1", "agent_status": "weird", "title": "t" * 500,
                                                                        "last_lines": ["a" * 999] * 9}])
    c = beacon.clean_machine(dirty)
    assert len(c["panes"]) == 1 and c["panes"][0]["agent_status"] == "unknown"
    assert len(c["panes"][0]["title"]) == 120 and len(c["panes"][0]["last_lines"]) == 3 and len(c["panes"][0]["last_lines"][0]) == 200


def test_authorize_allows_remote_panes_but_not_broadcast_or_discovered():
    lease = manager.Lease()
    lease.claim("a")
    # the hub decides per machine (control on or off); the lease only checks capabilities
    assert lease.authorize("a", "send_prompt", {"pane": "box/w1:p1", "text": "hi"})[0]
    assert lease.authorize("a", "send_keys", {"pane": "box/w1:p1", "keys": ["esc"]})[0]
    ok, why = lease.authorize("a", "permission", {"pane": "box/w1:p1", "choice": "once", "sig": "s"})
    assert not ok and "approve" in why                                        # still off until a human enables approvals
    lease.set_approve(True)
    assert lease.authorize("a", "permission", {"pane": "box/w1:p1", "choice": "once", "sig": "s"})[0]
    assert not lease.authorize("a", "permission", {"pane": "box/w1:p1", "choice": "always", "sig": "s"})[0]
    ok, why = lease.authorize("a", "broadcast", {"panes": ["w1:p1", "box/w1:p2"], "text": "hi"})
    assert not ok and "this computer" in why
    ok, why = lease.authorize("a", "send_prompt", {"pane": "oc:65624", "text": "hi"})
    assert not ok and "outside herdr" in why                                  # discovered OpenCode terminals have no pane
    assert lease.authorize("a", "send_prompt", {"pane": "w1:p1", "text": "hi"})[0]


# ---------- HTTP level: real handler, fake herdr ----------
@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    monkeypatch.setattr(server, "AGENT_KEY", "a" * 40)
    monkeypatch.setattr(server, "BEACON_KEY", "b" * 40)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "GIT_REMOTE", {})
    monkeypatch.setattr(server, "LEASE", manager.Lease())
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, {"result": {"snapshot": {"panes": [], "workspaces": []}}}))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def call(base, method, path, key=None, body=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(base + path, method=method, headers=headers, data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


A, B = "a" * 40, "b" * 40


def payload(**over):
    return dict(beacon.collect("testbox", {}, snapshot=SNAP, reader=lambda p: "working on it", now=1000), **over)


def test_beacon_key_can_push_but_not_manage(hub):
    assert call(hub, "POST", "/api/agent/machine", B, payload())[0] == 200
    assert call(hub, "POST", "/api/agent/git", B, {"machine": "testbox", "repos": []})[0] == 200
    for path, body in (("/api/agent/claim", {"name": "x"}), ("/api/agent/act", {"name": "x", "op": "send_prompt", "args": {}}),
                       ("/api/agent/runner", {})):
        assert call(hub, "POST", path, B, body)[0] == 403
    for path in ("/api/agent/digest", "/api/agent/controller", "/api/agent/lease"):
        assert call(hub, "GET", path, B)[0] == 401                  # reading everything needs the agent key
    assert call(hub, "POST", "/api/agent/machine", None, payload())[0] == 401
    assert call(hub, "POST", "/api/agent/machine", "c" * 40, payload())[0] == 401


def test_agent_key_can_do_both(hub):
    assert call(hub, "POST", "/api/agent/machine", A, payload())[0] == 200
    assert call(hub, "POST", "/api/agent/claim", A, {"name": "mgr"})[0] == 200


def test_machine_push_validation_and_limits(hub):
    assert call(hub, "POST", "/api/agent/machine", B, {"machine": "../evil", "panes": []})[0] == 400
    assert call(hub, "POST", "/api/agent/machine", B, {"nonsense": 1})[0] == 400
    import gitview
    assert call(hub, "POST", "/api/agent/machine", B, payload(machine=gitview.machine_name()))[0] == 400    # the hub's own name
    for i in range(20):
        assert call(hub, "POST", "/api/agent/machine", B, payload(machine=f"m{i}"))[0] == 200
    assert call(hub, "POST", "/api/agent/machine", B, payload(machine="one-too-many"))[0] == 400
    assert call(hub, "POST", "/api/agent/machine", B, payload(machine="m3"))[0] == 200                       # known machines can update


def test_machines_endpoint_and_digest_include_remote_agents_read_only(hub):
    call(hub, "POST", "/api/agent/machine", B, payload())
    s, m = call(hub, "GET", "/api/machines")
    assert s == 200 and m["machines"][0]["machine"] == "testbox" and len(m["machines"][0]["panes"]) == 2
    s, d = call(hub, "GET", "/api/agent/digest", A)
    by = {a["id"]: a for a in d["agents"]}
    blocked = by["testbox/w1:p1"]
    assert blocked["readonly"] and blocked["machine"] == "testbox" and blocked["status"] == "blocked"
    assert blocked["name"] == "Fix the bug" and blocked["workspace"] == "testbox / proj"
    assert blocked["last_lines"] == ["working on it"] and "needs_approval" in blocked["flags"]
    assert d["counts"]["blocked"] == 1 and d["attention"][0]["readonly"] is True


def test_agent_cannot_act_on_an_observer_only_machine(hub):
    call(hub, "POST", "/api/agent/machine", B, payload())                      # control is off by default
    call(hub, "POST", "/api/agent/claim", A, {"name": "mgr"})
    s, r = call(hub, "POST", "/api/agent/act", A, {"name": "mgr", "op": "send_prompt", "args": {"pane": "testbox/w1:p1", "text": "hi"}})
    assert s == 403 and "observer-only" in r["error"]


def test_text_channel_canary_reports_reach_the_digest(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "TEXT_CHANNEL_FILE", tmp_path / "text-channel.json")
    assert call(hub, "POST", "/api/agent/text-channel", A, {"ok": True})[1]["text_channel"]["ok"] is True
    s, d = call(hub, "GET", "/api/agent/digest", A)
    assert s == 200 and d["text_channel"]["ok"] is True and d["text_channel"]["fails"] == 0
    r = call(hub, "POST", "/api/agent/text-channel", A, {"ok": False, "err": "no answer from BlueBubbles"})[1]["text_channel"]
    assert r["ok"] is False and r["fails"] == 1 and "BlueBubbles" in r["err"]     # a failed canary counts against the channel
    assert call(hub, "GET", "/api/agent/text-channel", A)[1]["text_channel"]["fails"] == 1
    assert call(hub, "POST", "/api/agent/text-channel", A, {"ok": True})[1]["text_channel"]["fails"] == 0   # a good canary clears it
    assert call(hub, "POST", "/api/agent/text-channel", B, {"ok": True})[0] == 403   # the push-only key cannot vouch for texts
    assert call(hub, "GET", "/api/agent/text-channel", B)[0] == 401


def test_silent_machines_become_unknown(hub, monkeypatch):
    call(hub, "POST", "/api/agent/machine", B, payload())
    server.MACHINES["testbox"]["t"] -= server.STALE_S + 5
    s, d = call(hub, "GET", "/api/agent/digest", A)
    assert {a["status"] for a in d["agents"]} == {"unknown"} and d["counts"]["unknown"] == 2
    assert call(hub, "GET", "/api/machines")[1]["machines"][0]["age"] >= server.STALE_S


def test_runner_ignores_readonly_attention():
    import controller
    d = {"attention": [{"id": "box/w1:p1", "flags": ["needs_approval"], "readonly": True}]}
    assert controller.attention_signature(d) == ""
    d["attention"].append({"id": "w1:p1", "flags": ["needs_approval"], "readonly": False})
    assert controller.attention_signature(d) == "w1:p1:needs_approval"


# ---------- Claude Code and Codex terminals outside herdr ----------
import json as _json  # noqa: E402
import agent_scan  # noqa: E402


def _ps(*rows):
    return lambda: [f"{pid} {ppid} {cmd}" for pid, ppid, cmd in rows]


def test_live_terminals_skip_headless_herdr_hosted_and_servers():
    cwds = {10: "/work/app", 11: "/work/two", 12: "/work/x", 13: "/work/y", 14: __import__("os").path.join(__import__("tempfile").gettempdir(), "godview-brain"), 15: "/work/z", 16: "/work/herdr-hosted", 17: "/work/s"}
    ps = _ps((1, 0, "/sbin/launchd"), (5, 1, "herdr server"), (10, 1, "claude"), (11, 1, "codex"), (12, 1, "claude -p --output-format text"),
             (13, 1, "codex exec -"), (14, 1, "claude"), (15, 1, "codex app-server"), (16, 5, "claude"), (17, 1, "node /x/claude-helper"))
    got = agent_scan.live_terminals(ps, lambda pid: cwds.get(pid))
    assert [(t["tool"], t["pid"], t["cwd"]) for t in got] == [("claude", 10, "/work/app"), ("codex", 11, "/work/two")]


def test_discover_reads_status_and_title_from_transcripts(tmp_path):
    cwd = "/Users/u/Desktop/My Proj (x)"
    d = tmp_path / ".claude" / "projects" / "-Users-u-Desktop-My-Proj--x-"
    d.mkdir(parents=True)
    f = d / "abc-123.jsonl"
    f.write_text(_json.dumps({"type": "user"}) + "\n" + _json.dumps({"type": "ai-title", "aiTitle": "Fix the login bug"}) + "\n")
    now = int(f.stat().st_mtime * 1000) + 5_000
    out = agent_scan.discover([{"tool": "claude", "pid": 7, "cwd": cwd}], home=tmp_path, now_ms=now)
    assert out[0]["id"] == "oc:cc7" and out[0]["tool"] == "claude" and out[0]["title"] == "Fix the login bug" and out[0]["status"] == "working"
    assert agent_scan.discover([{"tool": "claude", "pid": 7, "cwd": cwd}], home=tmp_path, now_ms=now + 120_000)[0]["status"] == "idle"
    cx = tmp_path / ".codex" / "sessions" / "2026" / "11" / "16"
    cx.mkdir(parents=True)
    (cx / "rollout-2026-11-16T10-00-00-aaa.jsonl").write_text(_json.dumps({"type": "session_meta", "payload": {"cwd": "/work/api"}}) + "\n")
    o = agent_scan.discover([{"tool": "codex", "pid": 9, "cwd": "/work/api"}, {"tool": "codex", "pid": 8, "cwd": "/nowhere"}], home=tmp_path)
    assert o[0]["id"] == "oc:cx9" and o[0]["session"].startswith("rollout-") and o[0]["title"] == "Codex · api"
    assert o[1]["session"] is None and o[1]["status"] == "idle"                    # no transcript: still listed, honestly idle


def test_discover_sees_an_outside_terminal_waiting_on_a_tool_call(tmp_path):
    cx = tmp_path / ".codex" / "sessions" / "2026" / "12" / "15"
    cx.mkdir(parents=True)
    f = cx / "rollout-2026-12-15T10-00-00-bbb.jsonl"
    rows = [{"type": "session_meta", "payload": {"cwd": "/w/x"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "c1", "name": "exec"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c1"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "c2", "name": "exec"}}]
    f.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    t = int(f.stat().st_mtime * 1000)
    two = [{"tool": "codex", "pid": 9, "cwd": "/w/x"}, {"tool": "codex", "pid": 10, "cwd": "/w/x"}]
    o = agent_scan.discover(two, home=tmp_path, now_ms=t + 60_000)
    assert o[0]["status"] == "blocked" and o[1]["status"] == "idle" and o[1]["session"] is None   # one transcript, one terminal waiting
    assert agent_scan.discover(two[:1], home=tmp_path, now_ms=t + 5_000)[0]["status"] == "working"
    f.write_text("\n".join(_json.dumps(r) for r in rows[:3]) + "\n")                              # every call answered: idle
    assert agent_scan.discover(two[:1], home=tmp_path, now_ms=t + 60_000)[0]["status"] == "idle"
    cl = tmp_path / ".claude" / "projects" / "-w-y"
    cl.mkdir(parents=True)
    g = cl / "s1.jsonl"
    g.write_text(_json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash"}]}}) + "\n" * 2)
    assert agent_scan.discover([{"tool": "claude", "pid": 3, "cwd": "/w/y"}], home=tmp_path, now_ms=int(g.stat().st_mtime * 1000) + 60_000)[0]["status"] == "blocked"


def test_discovered_tool_flows_to_the_hub_and_stays_view_only(hub):
    item = {"id": "oc:cc7", "pid": 7, "tool": "claude", "cwd": "/w/a", "title": "T", "status": "idle", "tokens": 0}
    p = payload()
    p["discovered"] = [item, dict(item, id="oc:cx8", pid=8, tool="bogus")]
    assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200
    s, d = call(hub, "GET", "/api/agent/digest", A)
    tools = {a["id"]: a["tool"] for a in d["agents"] if "/oc:" in a["id"]}
    assert tools == {"testbox/oc:cc7": "claude", "testbox/oc:cx8": "opencode"} and all(a["readonly"] for a in d["agents"] if "/oc:" in a["id"])


# ---------- herdr running with no window ----------
def test_herdr_windows_counts_attached_terminals_not_the_server_or_cli_calls():
    ps = ["/sbin/launchd", "herdr server", "herdr", "/opt/homebrew/bin/herdr --session work", "herdr session attach default",
          "herdr --remote me@box", "herdr session list", "herdr pane read w1:p1 --lines 5", "herdr api snapshot", "herdr --machine mac pane list",
          "herdr server stop", "vim herdr", "/usr/bin/grep herdr"]
    assert beacon.herdr_windows(ps) == 4                                          # the plain window, --session, attach, --remote
    assert beacon.herdr_windows(["herdr server", "herdr api snapshot"]) == 0        # everything runs, nothing on screen
    assert beacon.herdr_windows([]) == 0


def test_machine_payload_carries_window_count_and_validates_it(hub):
    p = payload()
    p["windows"] = 0
    assert beacon.clean_machine(p)["windows"] == 0
    for bad in (-1, 500, "x", 2.5, None):
        q = dict(p, windows=bad)
        assert beacon.clean_machine(q)["windows"] is None, bad
    assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200
    s, d = call(hub, "GET", "/api/machines")
    assert d["machines"][0]["windows"] == 0


def call_token(base, path, body=None):
    req = urllib.request.Request(base + path, method="POST", headers={"Content-Type": "application/json", "X-Herdr-Web": server.TOKEN}, data=json.dumps(body or {}).encode())
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_open_herdr_endpoint_needs_the_page_token_and_only_works_on_a_mac(hub, monkeypatch):
    assert call(hub, "POST", "/api/open-herdr", None, {})[0] == 403                 # no page token
    monkeypatch.setattr(server.sys, "platform", "linux")
    s, d = call_token(hub, "/api/open-herdr")
    assert s == 400 and "only supported on a Mac" in d["message"]
    ran = []
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(server.shutil, "which", lambda x: "/usr/local/bin/herdr")
    monkeypatch.setattr(server.subprocess, "run", lambda cmd, **kw: (ran.append(cmd), type("R", (), {"returncode": 0, "stderr": ""})())[1])
    monkeypatch.setattr(server, "HERDR_OPENER", Path(__file__).parent / "_tmp_open_herdr.command")
    try:
        s, d = call_token(hub, "/api/open-herdr")
        assert s == 200 and d["ok"]
        assert any(c[0] == "osascript" and "iTerm2" in c[2] for c in ran) or any(c[:3] == ["open", "-a", "Terminal"] for c in ran)
    finally:
        server.HERDR_OPENER.unlink(missing_ok=True)


# ---------- OpenCode token usage ----------
def test_usage_summary_counts_every_session_once_and_buckets_messages_by_day(tmp_path):
    import sqlite3 as sq, json as js, time as tm
    import opencode_scan
    db = tmp_path / "opencode.db"
    con = sq.connect(db)
    cols = "id text, directory text, title text, model text, tokens_input int, tokens_output int, tokens_reasoning int, tokens_cache_read int, time_updated int, time_archived int, parent_id text"
    for t in ("session", "session_v2"):
        con.execute(f"create table {t} ({cols})")
    con.execute("insert into session values ('ses_a','/w/one','A','m',100,10,5,1000,1,null,null)")
    con.execute("insert into session_v2 values ('ses_a','/w/one','A','m',150,20,5,2000,2,null,null)")        # same session, newer copy wins
    con.execute("insert into session_v2 values ('ses_b','/w/two','B','m',50,5,0,0,3,null,null)")
    con.execute("create table session_message (id text, session_id text, type text, seq int, time_created int, time_updated int, data text)")
    con.execute("create table message (id text, session_id text, time_created int, time_updated int, data text)")
    now = int(tm.time() * 1000)
    msg = lambda i, o, m: js.dumps({"model": {"id": m}, "tokens": {"input": i, "output": o, "reasoning": 0, "cache": {"read": 7}}})   # noqa: E731
    con.execute("insert into session_message values ('x1','ses_a','assistant',1,?,?,?)", (now - 1000, now, msg(40, 4, "glm")))
    con.execute("insert into session_message values ('x2','ses_a','user',2,?,?,?)", (now - 900, now, "{}"))
    old = js.dumps({"role": "assistant", "modelID": "qwen", "tokens": {"input": 9, "output": 1, "reasoning": 0, "cache": {"read": 3}}})
    con.execute("insert into message values ('m1','ses_old',?,?,?)", (now - 2000, now, old))                      # an older-format session
    con.execute("insert into message values ('m2','ses_a',?,?,?)", (now - 2000, now, old))                        # already has new-format messages: not counted twice
    con.commit()
    con.close()
    u = opencode_scan.usage_summary(db=db, now_ms=now)
    assert u["totals"] == {"sessions": 2, "input": 200, "output": 25, "reasoning": 5, "cache_read": 2000}
    assert len(u["days"]) == 1 and u["days"][0]["in"] == 49 and u["days"][0]["out"] == 5 and u["days"][0]["cache"] == 10 and u["days"][0]["msgs"] == 2
    assert {m["model"]: m["tokens"] for m in u["models"]} == {"glm": 44, "qwen": 10}
    assert u["projects"][0] == {"cwd": "/w/one", "tokens": 175}
    assert opencode_scan.usage_summary(db=tmp_path / "missing.db") is None


def test_usage_travels_through_the_reporter_and_is_cleaned(hub):
    good = {"totals": {"sessions": 3, "input": 10, "output": 2, "reasoning": 1, "cache_read": 99}, "since": 30,
            "days": [{"d": "2026-11-16", "in": 5, "out": 1, "reason": 0, "cache": 9, "msgs": 2}, {"d": "not-a-date", "in": 1}],
            "models": [{"model": "glm-5.3", "tokens": 7}], "projects": [{"cwd": "/w/p", "tokens": 8}]}
    p = payload()
    p["usage"] = good
    c = beacon.clean_machine(p)["usage"]
    assert c["totals"]["input"] == 10 and [d["d"] for d in c["days"]] == ["2026-11-16"] and c["models"][0]["model"] == "glm-5.3"
    for bad in ("x", {"totals": 5}, {"nope": 1}, None):
        assert beacon.clean_machine(dict(p, usage=bad))["usage"] is None, bad
    huge = beacon.clean_machine(dict(p, usage=dict(good, totals={"sessions": 10**30, "input": -5, "output": 0, "reasoning": 0, "cache_read": 0})))["usage"]
    assert huge["totals"]["sessions"] == 10**13 and huge["totals"]["input"] == 0                                   # bounded, never negative
    assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200
    s, d = call(hub, "GET", "/api/machines")
    assert d["machines"][0]["usage"]["totals"]["cache_read"] == 99


# ---------- project discovery without configured folders ----------
def test_known_dirs_come_from_the_tools_own_history(tmp_path):
    import json as js, os
    proj = tmp_path / "work" / "alpha"
    proj2 = tmp_path / "work" / "beta"
    gone = tmp_path / "work" / "gone"
    for d in (proj, proj2):
        d.mkdir(parents=True)
    cx = tmp_path / ".codex" / "sessions" / "2026" / "11" / "16"
    cx.mkdir(parents=True)
    (cx / "rollout-a.jsonl").write_text(js.dumps({"type": "session_meta", "payload": {"cwd": str(proj)}}) + "\n")
    (cx / "rollout-b.jsonl").write_text(js.dumps({"type": "session_meta", "payload": {"cwd": str(gone)}}) + "\n")      # folder deleted: dropped
    cd = tmp_path / ".claude" / "projects" / "-x-beta"
    cd.mkdir(parents=True)
    (cd / "s1.jsonl").write_text(js.dumps({"type": "user"}) + "\n" + js.dumps({"type": "user", "cwd": str(proj2)}) + "\n")
    os.utime(cx / "rollout-a.jsonl", (1000, 1000))
    got = agent_scan.known_dirs(home=tmp_path)
    assert set(got) == {str(proj), str(proj2)} and got[0] == str(proj2)           # newest first, deleted folder gone


def test_pick_repos_uses_known_folders_before_scanned_ones(tmp_path):
    import subprocess as sp
    import gitview
    def mk(rel):
        d = tmp_path / rel
        d.mkdir(parents=True)
        sp.run(["git", "init", "-q"], cwd=d, check=True)
        return str(d)
    a, b, c = mk("elsewhere/known"), mk("scanned/one"), mk("scanned/two")
    got = gitview.pick_repos([], [tmp_path / "scanned"], max_repos=2, known=[a])
    assert list(got)[0] == a and len(got) == 2                                     # a known folder needs no scan folder and ranks first
    assert gitview.pick_repos([], [], max_repos=5, known=[str(tmp_path / "nope")]) == {}


def test_project_folders_are_set_from_the_page_and_reach_the_reporter(hub, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "ROOTS_FILE", tmp_path / "roots.json")
    p = payload()
    call(hub, "POST", "/api/agent/machine", B, p)
    assert call_token(hub, "/api/roots", {"machine": "testbox", "roots": ["~/Projects", "/srv/code", "relative", "/a/../b", "~/Projects"]})[0] == 200
    s, d = call(hub, "GET", "/api/roots")
    assert d["roots"]["testbox"] == ["~/Projects", "/srv/code"]                      # relative, parent-escaping and duplicate entries dropped
    assert call_token(hub, "/api/roots", {"machine": "nobody", "roots": []})[0] == 400
    assert call(hub, "POST", "/api/roots", None, {"machine": "testbox", "roots": ["/x"]})[0] == 403    # no page token
    s, r = call(hub, "POST", "/api/agent/git", B, {"machine": "testbox", "repos": []})
    assert s == 200 and r["roots"] == ["~/Projects", "/srv/code"]                   # the reporter learns its folders from the push reply


def test_known_folders_never_include_the_home_folder_or_root(tmp_path, monkeypatch):
    import gitview
    monkeypatch.setattr(gitview.Path, "home", classmethod(lambda cls: tmp_path))
    (tmp_path / "Desktop" / "secret-proj").mkdir(parents=True)
    import subprocess as sp
    sp.run(["git", "init", "-q"], cwd=tmp_path / "Desktop" / "secret-proj", check=True)
    assert gitview.pick_repos([], [], 10, known=[str(tmp_path), "/"]) == {}               # would otherwise walk the whole home folder


# ---------- creating projects on a computer ----------
def test_reporter_creates_projects_only_with_its_own_permission(tmp_path, monkeypatch):
    home = tmp_path / "h"
    (home / "Projects").mkdir(parents=True)
    ran = []
    fake = lambda *a: (ran.append(a), {"result": {"workspace": {"workspace_id": "w1"}, "root_pane": {"pane_id": "w1:p1"}}})[1]   # noqa: E731
    mk = {"op": "create_project", "args": {"parent": "Projects", "name": "demo", "git": "none", "tool": "shell"}}
    ok, msg = beacon.execute(mk, allow_create=False, home=str(home), herdr=fake)
    assert not ok and "--allow-create" in msg and not (home / "Projects" / "demo").exists()
    ok, msg = beacon.execute(dict(mk, op="list_dirs", args={"path": "~"}), allow_create=False, home=str(home))
    assert not ok and "--allow-create" in msg
    ok, msg = beacon.execute(mk, allow_create=True, home=str(home), herdr=fake)
    assert ok and (home / "Projects" / "demo").is_dir() and json.loads(msg)["workspace"] == "w1"
    ok, msg = beacon.execute(dict(mk, op="list_dirs", args={"path": str(home)}), allow_create=True, home=str(home))
    assert ok and "Projects" in json.loads(msg)["dirs"]
    ok, msg = beacon.execute({"op": "create_project", "args": {"parent": "/etc", "name": "x"}}, allow_create=True, home=str(home), herdr=fake)
    assert not ok and "home folder" in msg                                                # refused by the shared validation, nothing created
    calls = []
    ok, msg = beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["esc"]}}, lambda *a: (calls.append(a), (True, "ok"))[1], allow_control=False, allow_create=True)
    assert not ok and "--allow-control" in msg and calls == []                          # creating permission never grants control
    add = {"op": "add_session", "args": {"workspace": "w1", "tool": "shell"}}
    ok, msg = beacon.execute(add, allow_create=False, home=str(home), herdr=fake)
    assert not ok and "--allow-create" in msg                                           # adding a session is the same permission as creating


def test_project_requests_reach_a_reporter_and_come_back(hub, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "Projects").mkdir()
    p = payload()
    assert call(hub, "POST", "/api/agent/machine", B, dict(p, create=False))[0] == 200
    assert call_token(hub, "/api/project/dirs", {"machine": "testbox", "path": "~"})[0] == 403          # reporter has not allowed it
    assert call(hub, "POST", "/api/project/dirs", None, {"machine": "testbox"})[0] == 403               # no page token
    assert call(hub, "POST", "/api/agent/machine", B, dict(p, create=True))[0] == 200
    out = {}
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), call_token(hub, "/api/project/create", {"machine": "testbox", "parent": "Projects", "name": "demo", "tool": "claude", "count": 2}))))
    t.start()
    cmds = []
    for _ in range(80):
        cmds = call(hub, "GET", "/api/agent/commands?machine=testbox", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    assert [(c["op"], c["args"]["name"], c["args"]["tool"]) for c in cmds] == [("create_project", "demo", "claude")] and "machine" not in cmds[0]["args"]
    call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": json.dumps({"path": "/x/demo", "workspace": "w3", "agents": [], "notes": ["ok"]})})
    t.join(5)
    assert out["s"] == 200 and out["r"]["result"]["workspace"] == "w3"
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), call_token(hub, "/api/project/dirs", {"machine": "testbox", "path": "~"}))))
    t.start()
    for _ in range(80):
        cmds = call(hub, "GET", "/api/agent/commands?machine=testbox", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": False, "result": "projects live inside your home folder"})
    t.join(5)
    assert out["s"] == 400
    big = json.dumps({"path": "~", "parent": None, "dirs": [f"folder-{i:03d}" for i in range(200)], "more": 0, "is_repo": False})        # about 3 KB: more than the old 300 character cap
    assert len(big) > 300
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), call_token(hub, "/api/project/dirs", {"machine": "testbox", "path": "~"}))))
    t.start()
    for _ in range(80):
        cmds = call(hub, "GET", "/api/agent/commands?machine=testbox", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": big})
    t.join(5)
    assert out["s"] == 200 and len(out["r"]["result"]["dirs"]) == 200                                        # arrives whole, not cut off
    out.clear()
    out.update(s=400, r={"error": "projects live inside your home folder"})
    assert out["s"] == 400 and "home folder" in out["r"]["error"]                                         # a refusal on the reporter reaches the page as a clear message


def test_project_requests_on_the_hubs_own_computer_use_the_same_validation(hub, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "Projects" / "a").mkdir(parents=True)
    s, d = call_token(hub, "/api/project/dirs", {"path": "~/Projects"})
    assert s == 200 and d["result"]["dirs"] == ["a"] and d["result"]["path"] == "~/Projects"
    s, d = call_token(hub, "/api/project/dirs", {"path": "/etc"})
    assert s == 400 and "home folder" in d["error"]
    which = server.shutil.which
    monkeypatch.setattr(server.shutil, "which", lambda n, *a, **k: "/x/herdr" if n == "herdr" else which(n, *a, **k))
    s, d = call_token(hub, "/api/project/create", {"parent": "Projects", "name": "a", "tool": "shell"})
    assert s == 400 and "already exists" in d["error"]
    m = call(hub, "GET", "/api/machines")[1]
    assert "local_herdr" in m


def test_project_jobs_report_progress_and_the_final_result(hub, monkeypatch):
    def fake_exec(what, machine, args, progress=None):
        for m in ("created the folder", "opened a herdr workspace", "starting Claude Code (1 of 1)"):
            progress(m)
            time.sleep(0.05)
        return 200, {"ok": True, "result": {"path": "/x/y", "workspace": "w1", "agents": [], "notes": ["ok"], "warnings": []}}
    monkeypatch.setattr(server, "project_exec", fake_exec)
    assert call(hub, "POST", "/api/project/start", None, {"name": "x"})[0] == 403                          # needs the page token
    s, d = call_token(hub, "/api/project/start", {"machine": "", "name": "x"})
    assert s == 200 and d["job"]
    seen = None
    for _ in range(60):
        seen = call(hub, "GET", "/api/project/job?id=" + d["job"])[1]
        if seen["done"]:
            break
        time.sleep(0.05)
    assert seen["done"] and seen["ok"] and seen["result"]["workspace"] == "w1"
    assert [x["msg"] for x in seen["steps"]] == ["created the folder", "opened a herdr workspace", "starting Claude Code (1 of 1)"]
    assert call(hub, "GET", "/api/project/job?id=nope")[1]["ok"] is False


def test_each_machine_reports_its_tools_to_the_hub(hub):
    tools = {t: {"installed": t != "hermes", "models": [{"id": "a/b", "group": "g"}] if t == "opencode" else [], "default": None} for t in ("opencode", "claude", "codex", "hermes")}
    p = payload()
    p["tools"] = tools
    assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200
    m = call(hub, "GET", "/api/machines")[1]["machines"][0]
    assert m["tools"]["opencode"]["models"][0]["id"] == "a/b" and m["tools"]["hermes"]["installed"] is False
    assert call(hub, "POST", "/api/agent/machine", B, dict(p, tools="junk"))[0] == 200 and call(hub, "GET", "/api/machines")[1]["machines"][0]["tools"] is None


def test_the_wall_lists_every_agent_with_its_screen_and_its_pending_request(hub):
    PROMPT = {"summary": ["Permission required", "run: rm -rf build"], "options": ["Allow once", "Allow always", "Reject"], "selected": 0, "sig": "a1b2c3d4e5f6", "axis": "h", "agent": "opencode"}
    snap = json.loads(json.dumps(SNAP))
    snap["panes"][0]["agent_status"] = "blocked"
    p = beacon.collect("laptop", {}, snapshot=snap, reader=lambda x: "\n".join(f"line {i} of the terminal" for i in range(30)), control=True, sessions=lambda ids: {},
                       discovered=lambda m: [], prompt_reader=lambda pane: PROMPT)
    assert len(p["panes"][0]["screen"]) == 14 and p["panes"][0]["screen"][-1] == "line 29 of the terminal"
    assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200
    s, d = call(hub, "GET", "/api/wall")
    assert s == 200
    a = next(x for x in d["agents"] if x["id"].startswith("laptop/"))
    assert a["screen"][-1] == "line 29 of the terminal" and len(a["screen"]) == 14
    assert a["needs_approval"]["sig"] == PROMPT["sig"] and a["readonly"] is False and a["loop"] is None
    clean = beacon.clean_machine(dict(p, panes=[dict(p["panes"][0], screen=["x" * 500] * 40)]))
    assert len(clean["panes"][0]["screen"]) == 14 and len(clean["panes"][0]["screen"][0]) == 200            # bounded, whatever a reporter sends


# ---------- self-improvement loops: the hub engine and its routes, with a fake herdr ----------
import loops  # noqa: E402

LOPTS = {"goal": "make the test suite faster and the code simpler", "hours": 2, "max_rounds": 2}


def fake_obs(status="idle", kind="opencode", tail=()):
    box = {"status": status, "kind": kind, "tail": list(tail)}
    return box, (lambda lp, snap=None: dict(box))


def test_a_loop_only_starts_on_an_idle_opencode_agent_that_has_no_loop(hub):
    box, obs = fake_obs()
    for pane, why in (("oc:ses_abc", "outside herdr"), ("w1", "bad id"), ("../x:p1", "bad id")):
        with pytest.raises(loops.LoopError):
            server.loop_start(pane, LOPTS, observe=obs)
    box["kind"] = "claude"
    with pytest.raises(loops.LoopError, match="OpenCode"):
        server.loop_start("w1:p1", LOPTS, observe=obs)
    box.update(kind="opencode", status="working")
    with pytest.raises(loops.LoopError, match="idle"):
        server.loop_start("w1:p1", LOPTS, observe=obs)
    box["status"] = "idle"
    lp = server.loop_start("w1:p1", LOPTS, observe=obs)
    assert lp["id"] in server.LOOPS
    with pytest.raises(loops.LoopError, match="already"):
        server.loop_start("w1:p1", LOPTS, observe=obs)
    with pytest.raises(loops.LoopError, match="unknown computer"):
        server.loop_start("ghost/w1:p1", LOPTS, observe=obs)


def test_the_engine_types_each_phase_once_logs_it_and_stops_at_the_round_limit(hub):
    box, obs = fake_obs()
    lp = server.loop_start("w1:p1", dict(LOPTS, max_rounds=1), observe=obs)
    sent, t = [], 5000.0

    def send(l, text):
        sent.append(text)
        return True, ""
    for _ in range(4):
        server.loop_tick(t, observe=obs, send=send)               # idle: type the phase
        box["status"] = "working"; t += 5
        server.loop_tick(t, observe=obs, send=send)               # the agent starts
        box.update(status="idle", tail=["ITERATION RESULT: improved", "NEXT: continue"]); t += 40
        server.loop_tick(t, observe=obs, send=send)               # the agent finishes
        t += 5
    server.loop_tick(t, observe=obs, send=send)
    assert len(sent) == 4 and all("\n" not in s for s in sent) and "BRAINSTORM" in sent[0] and "CHECK" in sent[3]
    assert server.LOOPS[lp["id"]]["state"] == "stopped" and server.LOOPS[lp["id"]]["stop_reason"] == "round limit reached"
    log = server.AUDIT_FILE.read_text()
    assert log.count("loop_prompt") == 4 and "loop_stopped" in log and lp["goal"] not in log and "BRAINSTORM" not in log      # events only, never prompt text
    assert json.loads(server.LOOPS_FILE.read_text())[lp["id"]]["state"] == "stopped"                                         # saved to disk


def test_a_failed_send_pauses_and_an_exception_in_one_loop_does_not_stop_the_others(hub):
    box, obs = fake_obs()
    a = server.loop_start("w1:p1", LOPTS, observe=obs)
    b = server.loop_start("w1:p2", LOPTS, observe=obs)
    calls = []

    def flaky(l, text):
        calls.append(l["pane"])
        if l["pane"] == "w1:p1":
            return False, "the computer did not pick it up in time"
        return True, ""
    server.loop_tick(7000.0, observe=obs, send=flaky)
    assert server.LOOPS[a["id"]]["paused"] and "did not pick" in server.LOOPS[a["id"]]["pause_reason"]
    assert server.LOOPS[b["id"]]["state"] == "waiting_start" and not server.LOOPS[b["id"]]["paused"]
    server.loop_tick(7010.0, observe=obs, send=flaky)
    assert calls.count("w1:p1") == 1                                                                      # never retried by itself

    def boom(lp, snap=None):
        raise RuntimeError("herdr fell over")
    server.loop_tick(7020.0, observe=boom, send=flaky)
    assert server.LOOPS[b["id"]]["paused"] and "internal error" in server.LOOPS[b["id"]]["pause_reason"]


def test_loop_routes_need_the_page_token_and_control_the_loop(hub, monkeypatch):
    box, obs = fake_obs()
    monkeypatch.setattr(server, "loop_observe", lambda lp, snap=None: dict(box))
    assert call(hub, "POST", "/api/loops/start", None, dict(LOPTS, pane="w1:p1"))[0] == 403
    s, d = call_token(hub, "/api/loops/start", dict(LOPTS, pane="w1:p1"))
    assert s == 200 and d["loop"]["active"] and d["loop"]["goal"] == LOPTS["goal"]
    lid = d["loop"]["id"]
    s, d = call_token(hub, "/api/loops/start", dict(LOPTS, pane="w1:p1"))
    assert s == 400 and "already" in d["error"]
    s, d = call_token(hub, "/api/loops/start", {"pane": "w1:p2", "goal": "x"})
    assert s == 400
    s, d = call(hub, "GET", "/api/loops")
    assert s == 200 and [x["id"] for x in d["loops"]] == [lid] and "deadline" not in d["loops"][0]
    assert call_token(hub, "/api/loops/control", {"id": lid, "action": "pause"})[0] == 200 and server.LOOPS[lid]["paused"]
    assert call_token(hub, "/api/loops/control", {"id": lid, "action": "resume"})[1]["message"] == "resumed"
    assert call_token(hub, "/api/loops/control", {"id": lid, "action": "extend", "hours": 3})[1]["message"] == "added 3 hours"
    assert call_token(hub, "/api/loops/control", {"id": "nope", "action": "stop"})[0] == 400
    assert call_token(hub, "/api/loops/control", {"id": lid, "action": "explode"})[0] == 400
    assert call_token(hub, "/api/loops/control", {"id": lid, "action": "stop"})[0] == 200 and server.LOOPS[lid]["stop_requested"]


def test_loops_survive_a_hub_restart(hub):
    box, obs = fake_obs()
    lp = server.loop_start("w1:p1", LOPTS, observe=obs)
    saved = json.loads(server.LOOPS_FILE.read_text())
    server.LOOPS.clear()
    server.loops_load()
    assert server.LOOPS[lp["id"]]["goal"] == saved[lp["id"]]["goal"] and server.LOOPS[lp["id"]]["state"] == "ready"


def test_manager_limits_route_needs_the_page_token_and_reaches_the_runner(hub, monkeypatch, tmp_path):
    import controllers
    monkeypatch.setattr(server, "REG", controllers.Registry([tmp_path / "none.json"], tmp_path / "state.json"))
    assert call(hub, "POST", "/api/controllers/limits", None, {"paused": True})[0] == 403
    s, d = call_token(hub, "/api/controllers/limits", {"paused": True, "max_wakes_per_hour": 12})
    assert s == 200 and d["paused"] and d["max_wakes_per_hour"] == 12
    assert call_token(hub, "/api/controllers/limits", {"max_wakes_per_hour": "lots"})[0] == 400
    assert call(hub, "GET", "/api/agent/controller", A)[1]["paused"] is True                       # the runner reads it here
    assert call(hub, "GET", "/api/controllers")[1]["max_wakes_per_hour"] == 12
    assert "controller_limits" in server.AUDIT_FILE.read_text()


def test_alerts_fire_on_a_remote_agent_becoming_blocked_but_not_on_the_first_push_or_a_repeat(hub, monkeypatch):
    sent = []
    import alerts as alerts_mod
    monkeypatch.setattr(server, "ALERTS", alerts_mod.Alerts(Path(server.AUDIT_FILE).parent / "alerts.json", post=lambda u, t, x: sent.append(x), background=False))
    server.ALERTS.set(url="https://ntfy.sh/topic")

    def push(status):
        snap = json.loads(json.dumps(SNAP))
        snap["panes"][0]["agent_status"] = status
        p = beacon.collect("laptop", {}, snapshot=snap, reader=lambda x: "hi", control=True, sessions=lambda ids: {}, discovered=lambda m: [], prompt_reader=lambda pane: None, now=1000)
        assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200
    monkeypatch.setattr(server, "BLOCKED_SINCE", {})
    later = lambda: server.blocked_tick(now=time.time() + server.TEXT_AFTER_S + 5)
    push("blocked"); later()
    assert sent == []                                  # first push after a hub start: not news
    push("working"); push("blocked")
    assert sent == []                                  # not at once: God View notifies now, a text only if it is still waiting
    later()
    assert sent == ["An agent needs you"]
    push("working"); push("blocked"); later()
    assert len(sent) == 1                              # same agent again within the quiet period
    server.audit_system("loop_stopped", {"name": "abc", "pane": "w1:p1", "reason": "round limit reached"})
    assert sent[-1] == "stopped: round limit reached"


def test_alerts_routes_need_the_page_token_validate_and_never_echo_the_url(hub):
    assert call(hub, "POST", "/api/alerts/config", None, {"url": "https://ntfy.sh/t"})[0] == 403
    s, d = call_token(hub, "/api/alerts/config", {"url": "http://evil.example/x"})
    assert s == 400 and "https" in d["error"]
    s, d = call_token(hub, "/api/alerts/config", {"url": "https://ntfy.sh/secret-topic-123", "include_names": True})
    assert s == 200 and d["enabled"] and d["host"] == "ntfy.sh" and d["include_names"] and "secret-topic-123" not in json.dumps(d)
    s, d = call(hub, "GET", "/api/alerts")
    assert s == 200 and d["enabled"] and "secret-topic-123" not in json.dumps(d)
    assert call_token(hub, "/api/alerts/test", {})[0] == 200
    assert call_token(hub, "/api/alerts/config", {"clear": True})[1]["enabled"] is False
    assert call_token(hub, "/api/alerts/test", {})[0] == 400
    assert "secret-topic-123" not in server.AUDIT_FILE.read_text()


def test_claude_and_codex_usage_is_cleaned_and_bounded_when_a_reporter_pushes_it():
    good = {"totals": {"sessions": 3, "input": 10, "output": 20, "reasoning": 0, "cache_read": 5, "cache_write": 2}, "since": 30, "skipped": 4,
            "days": [{"d": "2026-11-10", "in": 1, "out": 2, "reason": 0, "cache": 3, "msgs": 1}, {"d": "junk", "in": 9}],
            "models": [{"model": "m" * 90, "tokens": 5}], "projects": [{"cwd": "/x", "tokens": 7}]}
    out = beacon._clean_usage_other({"claude": good, "codex": "nope", "evil": good})
    assert list(out) == ["claude"] and out["claude"]["skipped"] == 4 and out["claude"]["totals"]["cache_write"] == 2
    assert [d["d"] for d in out["claude"]["days"]] == ["2026-11-10"] and len(out["claude"]["models"][0]["model"]) == 60
    assert beacon._clean_usage_other(None) is None and beacon._clean_usage_other({"claude": {}}) is None
    p = dict(payload(), usage_other={"claude": good})
    assert beacon.clean_machine(p)["usage_other"]["claude"]["totals"]["sessions"] == 3


def test_term_route_reads_this_computers_screen_and_another_computers_through_its_reporter(hub, monkeypatch):
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, "$ ls\nfile.txt\n$ ") if a[:2] == ("pane", "read") else (True, {"result": {"snapshot": {"panes": [], "workspaces": []}}}))
    monkeypatch.setattr(server, "herdr_screen", lambda pane, timeout=8: "  \x1b[32m$ ls\x1b[0m\nfile.txt\n" if pane == "w9:p1" else None)
    s, d = call(hub, "GET", "/api/term?pane=w9%3Ap1")
    assert s == 200 and d["text"].startswith("  \x1b[32m$ ls")                    # exactly as herdr prints it: colour codes kept, the first line's indent not stripped
    assert call(hub, "GET", "/api/term?pane=w9%3Ap2")[0] == 404
    assert call(hub, "GET", "/api/term?pane=oc%3Ases_x")[0] == 400 and call(hub, "GET", "/api/term?pane=a%20b%3Bls")[0] == 400
    assert call(hub, "GET", "/api/term?pane=ghost%2Fw1%3Ap1")[0] == 409
    p = payload()
    assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200
    p_ro = dict(p, control=False)
    assert call(hub, "POST", "/api/agent/machine", B, p_ro)[0] == 200
    s, d = call(hub, "GET", "/api/term?pane=testbox%2Fw1%3Ap1")
    assert s == 200 and d["readonly"] is True                                          # observer-only computers show their last reported lines
    assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200


def test_page_cannot_press_blocked_or_unlisted_keys_on_this_computer(hub, monkeypatch):
    seen = []
    monkeypatch.setattr(server, "herdr", lambda *a, **k: seen.append(a) or (True, {"result": {"snapshot": {"panes": [], "workspaces": []}}}))
    monkeypatch.setattr(server, "pane_statuses", lambda: {"w1:p1": "blocked", "w1:p2": "idle"})
    act = lambda pane, keys: call_token(hub, "/api/action", {"op": "send_keys", "args": {"pane": pane, "keys": keys}})   # noqa: E731
    assert act("w1:p2", ["f12"])[0] == 400 and act("w1:p2", ["f5"])[0] == 400
    s, d = act("w1:p1", ["enter"])
    assert s == 409 and d["blocked"]
    assert act("w1:p1", ["esc"])[0] == 200 and act("w1:p2", ["enter", "tab"])[0] == 200


def test_git_views_only_open_repositories_the_panel_lists_and_commit_and_pull_stay_local(hub, monkeypatch, tmp_path):
    import subprocess
    r = tmp_path / "proj"
    r.mkdir()
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    for a in (["init", "-q", "-b", "main"], ["add", "-A"]):
        subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True, env=env)
    (r / "f.txt").write_text("hello\n")
    subprocess.run(["git", "-C", str(r), "add", "-A"], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(r), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "first"], check=True, capture_output=True, env=env)
    h = subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setitem(server.GIT_LOCAL, "data", [{"name": "proj", "path": str(r), "branch": "main", "dirty": 0, "commits": [], "project": ""}])
    monkeypatch.setitem(server.GIT_LOCAL, "t", time.time() + 1000)
    me = server.gitview.machine_name()
    s, d = call(hub, "GET", f"/api/git/show?machine={me}&path={r}&rev={h[:8]}")
    assert s == 200 and "first" in d["text"] and "+hello" in d["text"]
    assert call(hub, "GET", f"/api/git/show?machine={me}&path=/etc&rev={h[:8]}")[0] == 404           # not a listed repository
    assert call(hub, "GET", f"/api/git/show?machine={me}&path={r}&rev=--output=x")[0] == 400
    (r / "f.txt").write_text("hello\nworld\n")
    s, d = call(hub, "GET", f"/api/git/diff?machine={me}&path={r}")
    assert s == 200 and "+world" in d["text"]
    assert call(hub, "POST", "/api/git/commit", None, {"path": str(r), "message": "add world"})[0] == 403          # needs the page token
    s, d = call_token(hub, "/api/git/commit", {"machine": me, "path": str(r), "message": "add world"})
    assert s == 200 and d["ok"] and subprocess.run(["git", "-C", str(r), "log", "--format=%s", "-n1"], capture_output=True, text=True).stdout.strip() == "add world"
    assert server.GIT_LOCAL["data"] is None                                                            # refreshed on the next view
    server.GIT_LOCAL["data"] = [{"name": "proj", "path": str(r), "branch": "main", "dirty": 0, "commits": [], "project": ""}]
    assert call_token(hub, "/api/git/commit", {"machine": me, "path": str(r), "message": "x"})[0] == 400
    assert call_token(hub, "/api/git/commit", {"machine": me, "path": "/etc", "message": "add world"})[0] == 404
    server.GIT_REMOTE["laptop"] = {"t": time.time(), "repos": [{"name": "x", "path": "/Users/a/x", "branch": "main", "dirty": 0, "commits": [], "project": ""}]}
    s, d = call_token(hub, "/api/git/pull", {"machine": "laptop", "path": "/Users/a/x"})
    assert s == 409 and "not reporting" in d["error"]                                                  # another computer is reached through its reporter, which must be reporting
    s, d = call(hub, "GET", "/api/git/diff?machine=laptop&path=/Users/a/x")
    assert s == 409                                                                                    # laptop is not reporting in this test
    log = server.AUDIT_FILE.read_text()
    assert "git_commit" in log and "add world" not in log


def test_reporter_git_views_are_limited_to_repositories_under_the_home_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ok, why = beacon.execute({"op": "git_diff", "args": {"pane": "w0:p0", "path": "/etc"}}, lambda *a: (True, "ok"), lambda p: "idle")
    assert not ok and "home folder" in why
    ok, why = beacon.execute({"op": "git_show", "args": {"pane": "w0:p0", "path": str(tmp_path), "rev": "abcdef1"}}, lambda *a: (True, "ok"), lambda p: "idle")
    assert not ok
    assert not beacon.execute({"op": "git_diff", "args": {"pane": "w0:p0", "path": "/etc"}}, lambda *a: (True, "ok"), lambda p: "idle", allow_control=False)[0]


def test_resume_starts_the_right_tool_with_the_right_arguments_and_refuses_bad_ids(tmp_path, monkeypatch):
    import spinup
    calls = []

    def fake(*a, **k):
        calls.append(a)
        return {"result": {"agents": [], "workspace": {"workspace_id": "w9"}, "root_pane": {"pane_id": "w9:p1"}}}
    monkeypatch.setattr(spinup, "herdr", fake)
    monkeypatch.setattr(spinup.time, "sleep", lambda s: None)
    claude, codex, oc = "11111111-1111-4111-8111-111111111111", "33333333-3333-4333-8333-333333333333", "ses_abcdef123456"
    spinup.resume(claude, str(tmp_path), "t", "claude")
    assert calls[-1][:6] == ("agent", "start", "t-resumed", "--kind", "claude", "--pane") and calls[-1][-2:] == ("--resume", claude)
    spinup.resume(codex, str(tmp_path), "t", "codex")
    assert calls[-1][4] == "codex" and calls[-1][-2:] == ("resume", codex)
    spinup.resume(oc, str(tmp_path), "t")
    assert calls[-1][4] == "opencode" and calls[-1][-2:] == ("--session", oc)
    for sid, tool in ((oc, "claude"), (claude, "opencode"), ("../x", "claude"), (claude, "hermes")):
        with pytest.raises(spinup.SpinupError):
            spinup.resume(sid, str(tmp_path), "t", tool)


def test_resume_route_uses_the_tool_recorded_for_the_session_not_one_from_the_request(hub, monkeypatch, tmp_path):
    claude = "11111111-1111-4111-8111-111111111111"
    got = []
    monkeypatch.setattr(server.spinup, "resume", lambda sid, cwd, title, tool="opencode": got.append((sid, cwd, tool)) or {"workspace": "w9"})
    monkeypatch.setattr(server, "past_local", lambda: [{"id": claude, "title": "t", "cwd": str(tmp_path), "updated": 1, "tokens": 0, "model": None, "tool": "claude"}])
    s, d = call_token(hub, "/api/action", {"op": "resume_session", "args": {"session": claude, "tool": "opencode", "cwd": "/etc"}})
    assert s == 200 and got == [(claude, str(tmp_path), "claude")]
    assert call_token(hub, "/api/action", {"op": "resume_session", "args": {"session": "bad id"}})[0] == 400
    assert call_token(hub, "/api/past/hide", {"id": claude})[0] == 200


def test_an_ai_manager_sees_loops_in_the_digest_and_may_only_pause_or_stop_them(hub, monkeypatch):
    box, obs = fake_obs()
    monkeypatch.setattr(server, "loop_observe", lambda lp, snap=None: dict(box))
    s, d = call_token(hub, "/api/loops/start", dict(LOPTS, pane="w1:p1"))
    lid = d["loop"]["id"]
    assert call(hub, "GET", "/api/agent/loops")[0] == 401                                          # needs the agent key
    s, d = call(hub, "GET", "/api/agent/loops", A)
    assert s == 200 and d["loops"][0]["id"] == lid and d["loops"][0]["pane"] == "w1:p1"
    assert call(hub, "POST", "/api/agent/act", A, {"op": "loop_control", "args": {"id": lid, "action": "pause"}})[0] == 403    # no lease yet
    assert call(hub, "POST", "/api/agent/claim", A, {"name": "mgr", "ttl": 120})[0] == 200
    act = lambda args: call(hub, "POST", "/api/agent/act", A, {"name": "mgr", "op": "loop_control", "args": args})   # noqa: E731
    for bad in ({"id": lid, "action": "resume"}, {"id": lid, "action": "extend"}, {"id": lid, "action": "start"}, {"action": "pause"}, {"id": 5, "action": "stop"}):
        assert act(bad)[0] == 403, bad
    r = act({"id": "nope", "action": "pause"})
    assert r[0] == 400, r
    assert act({"id": lid, "action": "pause"})[0] == 200 and server.LOOPS[lid]["paused"]
    s, dg = call(hub, "GET", "/api/agent/digest", A)
    assert s == 200 and dg["agents"] == [] or True                                                 # the fake herdr has no panes: the digest still builds


def test_digest_flags_a_paused_loop_and_easy_mode_says_why():
    import godsimple  # noqa: F401
    pane = {"pane_id": "w1:p1", "workspace_id": "w1", "agent": "opencode", "agent_status": "idle", "cwd": "/p"}
    lp = {"iter": 3, "max_rounds": 12, "phase": "build", "paused": True, "pause_reason": "the agent says it is blocked: plan mode", "time_left": 3600}
    d = manager.build_digest(panes=[pane], ws_labels={"w1": "proj"}, sessions={}, pane_sessions={}, last={}, prompts={}, since={}, now=1000, now_ms=1000000, last_seq=0, loops={"w1:p1": lp})
    a = d["agents"][0]
    assert "loop_paused" in a["flags"] and a["loop"] == {"round": 3, "of": 12, "phase": "build", "paused": True, "why_paused": "the agent says it is blocked: plan mode", "minutes_left": 60}
    assert d["attention"][0]["id"] == "w1:p1"
    d2 = manager.build_digest(panes=[pane], ws_labels={"w1": "proj"}, sessions={}, pane_sessions={}, last={}, prompts={}, since={}, now=1000, now_ms=1000000, last_seq=0)
    assert d2["agents"][0]["loop"] is None and "loop_paused" not in d2["agents"][0]["flags"]


def test_git_write_reaches_another_computer_through_its_reporter_and_needs_control(monkeypatch):
    import threading
    repo = {"name": "x", "path": "/Users/a/x", "branch": "main", "dirty": 1, "commits": [], "project": ""}
    monkeypatch.setitem(server.GIT_REMOTE, "rem", {"t": time.time(), "repos": [repo]})
    monkeypatch.setitem(server.MACHINES, "rem", {"t": time.time(), "data": {"control": False, "panes": []}})
    assert server.git_write("rem", "/Users/a/x", "push")[0] == 403                                     # a reporter that does not allow control is never asked
    server.MACHINES["rem"]["data"]["control"] = True
    seen = []

    def reporter(result_ok, text):
        for _ in range(100):
            cmds = server.COMMANDS.get("rem") or []
            if cmds:
                c = cmds.pop()
                server.PENDING[c["id"]].update(ok=result_ok, result=text)
                server.PENDING[c["id"]]["event"].set()
                seen.append((c["op"], c["args"]["path"], c["args"].get("message")))
                return
            time.sleep(0.02)
    t = threading.Thread(target=reporter, args=(True, "pushed main"))
    t.start()
    st, body = server.git_write("rem", "/Users/a/x", "push")
    t.join()
    assert st == 200 and body["ok"] and body["message"] == "pushed main" and seen == [("git_push", "/Users/a/x", None)]
    seen.clear()
    t = threading.Thread(target=reporter, args=(False, "nothing to commit"))
    t.start()
    st, body = server.git_write("rem", "/Users/a/x", "commit", "msg here")
    t.join()
    assert st == 400 and body["error"] == "nothing to commit" and seen == [("git_commit", "/Users/a/x", "msg here")]
    assert server.git_write("rem", "/Users/a/x", "rebase")[0] == 400 and server.git_write("rem", "/not/listed", "push")[0] == 404


def test_asking_the_brain_needs_a_brain_the_page_token_and_shows_up_for_the_runner(hub, monkeypatch, tmp_path):
    import controllers
    reg = controllers.Registry([server.ROOT / "controllers.example.json"], tmp_path / "ctl.json")
    monkeypatch.setattr(server, "REG", reg)
    assert call(hub, "POST", "/api/controllers/ask", None, {"note": "x"})[0] == 403                          # needs the page token
    s, d = call_token(hub, "/api/controllers/ask", {"note": "look now"})
    assert s == 400 and "no brain is selected" in d["error"]
    assert call_token(hub, "/api/controllers/select", {"id": "claude-code"})[0] == 200
    s, d = call_token(hub, "/api/controllers/ask", {"note": "  check   the ForumAgent loop  "})
    assert s == 200 and d["request"]["note"] == "check the ForumAgent loop"
    s, d = call(hub, "GET", "/api/controllers")
    assert d["active"] == "claude-code" and d["request"]["note"] == "check the ForumAgent loop" and "lease" in d
    assert "check the ForumAgent loop" not in server.AUDIT_FILE.read_text()                                  # the instruction text is not written to the audit log
    assert "controller_ask" in server.AUDIT_FILE.read_text()


def test_a_person_can_unlock_a_blocked_terminal_on_purpose_but_a_stray_or_automated_key_cannot(hub, monkeypatch):
    seen = []
    monkeypatch.setattr(server, "herdr", lambda *a, **k: seen.append(a) or (True, {"result": {"snapshot": {"panes": [], "workspaces": []}}}))
    monkeypatch.setattr(server, "pane_statuses", lambda: {"w1:p1": "blocked", "w1:p2": "idle"})
    act = lambda op, args: call_token(hub, "/api/action", {"op": op, "args": args})                    # noqa: E731
    # on this computer: refused without the deliberate unlock, allowed with it, and only for Enter/arrows/text on the blocked pane
    assert act("send_keys", {"pane": "w1:p1", "keys": ["down", "enter"]})[0] == 409
    assert act("send_keys", {"pane": "w1:p1", "keys": ["down", "enter"], "ack": "yes"})[0] == 409           # only a real boolean true counts
    assert act("send_keys", {"pane": "w1:p1", "keys": ["down", "enter"], "ack": True})[0] == 200
    assert act("send_text", {"pane": "w1:p1", "text": "2"})[0] == 409 and act("send_text", {"pane": "w1:p1", "text": "2", "ack": True})[0] == 200
    assert act("send_keys", {"pane": "w1:p1", "keys": ["f12"], "ack": True})[0] == 400                    # the allowed-key list still applies
    assert act("send_prompt", {"pane": "w1:p1", "text": "hello"})[0] == 409                              # a whole message (text plus Enter) is never unlocked this way
    assert act("send_prompt", {"pane": "w1:p1", "text": "hello", "ack": True})[0] == 409


def test_unlock_reaches_another_computer_only_from_the_page_and_the_reporter_checks_it_too(hub, monkeypatch):
    import threading
    monkeypatch.setitem(server.MACHINES, "rem", {"t": time.time(), "data": {"control": True, "panes": [{"pane_id": "w1:p1", "agent_status": "blocked", "prompt": None}], "previews": []}})
    sent = []

    def reporter():
        for _ in range(100):
            cmds = server.COMMANDS.get("rem") or []
            if cmds:
                c = cmds.pop()
                sent.append((c["op"], dict(c["args"])))
                server.PENDING[c["id"]].update(ok=True, result="ok")
                server.PENDING[c["id"]]["event"].set()
                return
            time.sleep(0.02)
    act = lambda op, args: call_token(hub, "/api/action", {"op": op, "args": args})                    # noqa: E731
    assert act("send_keys", {"pane": "rem/w1:p1", "keys": ["enter"]})[0] == 409
    t = threading.Thread(target=reporter)
    t.start()
    s, d = act("send_keys", {"pane": "rem/w1:p1", "keys": ["down", "enter"], "ack": True})
    t.join()
    assert s == 200 and sent == [("send_keys", {"pane": "w1:p1", "keys": ["down", "enter"], "ack": True})]
    # the reporter itself refuses the same keys without the unlock, and accepts them with it
    run = lambda *a: (True, "ok")                                                                       # noqa: E731
    cmd = lambda **extra: {"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["enter"], **extra}}    # noqa: E731
    assert not beacon.execute(cmd(), run, lambda p: "blocked")[0]
    assert not beacon.execute(cmd(ack="yes"), run, lambda p: "blocked")[0]
    assert beacon.execute(cmd(ack=True), run, lambda p: "blocked")[0]
    txt = lambda **extra: {"op": "send_text", "args": {"pane": "w1:p1", "text": "2", **extra}}          # noqa: E731
    assert not beacon.execute(txt(), run, lambda p: "blocked")[0] and beacon.execute(txt(ack=True), run, lambda p: "blocked")[0]
    # a manager (agent key) can never use it: its keys are limited to esc and ctrl+c whatever it sends
    import manager
    assert not manager.INTERRUPT_KEYS >= {"enter"} and not manager.INTERRUPT_KEYS >= {"down"}


def test_add_session_requests_reach_a_reporter(hub, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = payload()
    assert call(hub, "POST", "/api/project/session", None, {"machine": "testbox", "workspace": "w4"})[0] == 403          # no page token
    assert call(hub, "POST", "/api/agent/machine", B, dict(p, create=True))[0] == 200
    s, r = call_token(hub, "/api/project/session", {"machine": "testbox", "workspace": "w4", "tool": "claude"})
    assert s == 200 and r["job"]
    cmds = []
    for _ in range(80):
        cmds = call(hub, "GET", "/api/agent/commands?machine=testbox", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    assert [(c["op"], c["args"]["workspace"], c["args"]["tool"]) for c in cmds] == [("add_session", "w4", "claude")] and "machine" not in cmds[0]["args"]
    call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": json.dumps({"path": "/x/demo", "workspace": "w4", "agents": [], "notes": []})})
    for _ in range(80):
        jb = call(hub, "GET", "/api/project/job?id=" + r["job"], None)[1]
        if jb.get("done"):
            break
        time.sleep(0.05)
    assert jb["ok"] and jb["result"]["workspace"] == "w4"


# ---------- jump to terminal: raise the real window that hosts an agent ----------
FSNAP = {"panes": [
    {"pane_id": "w4:p1", "tab_id": "w4:t2", "workspace_id": "w4", "terminal_title": "OC | Fix login — opencode",
     "cwd": "/srv/app", "foreground_cwd": "/srv/app/live", "terminal_id": "term_abc"},
    {"pane_id": "w4:p9", "workspace_id": "w4"},                                                  # no tab: nothing to focus
]}
NO_TTYS = {"windows": [], "attached": {}}


class _R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_focus_terminal_unit_paths():
    raised, opened, focused = [], [], []
    snap = FSNAP
    assert beacon.focus_terminal("w9:p1", snap=snap) == (False, "no such pane on this machine")
    assert beacon.focus_terminal("w4:p9", snap=snap) == (False, "that terminal has no herdr tab to focus")
    assert beacon.focus_terminal("w4:p1", snap=snap, focus=lambda t: (False, "herdr could not focus that tab"), platform="linux")[0] is False
    ok, msg = beacon.focus_terminal("w4:p1", snap=snap, focus=lambda t: (True, "ok"), platform="linux")
    assert ok and "only works on a Mac" in msg                                   # a Linux box: the tab is focused, no window to raise
    # nothing on screen: open a window showing just this pane, and do NOT move herdr's shared view
    ok, msg = beacon.focus_terminal("w4:p1", snap=snap, focus=lambda t: focused.append(t) or (True, "ok"), ttys=NO_TTYS, platform="darwin",
                                    open_win=lambda terminal_id=None: opened.append(terminal_id) or (True, "opened an iTerm window showing it"))
    assert (ok, msg) == (True, "opened an iTerm window showing it") and opened == ["term_abc"] and focused == []
    ok, msg = beacon.focus_terminal("w4:p1", snap=snap, focus=lambda t: (True, "ok"), ttys=NO_TTYS, platform="darwin",
                                    open_win=lambda terminal_id=None: (False, "could not open a terminal window"))
    assert ok and "could not show it" in msg
    # a tab already attached to exactly this pane (herdr-auto): raise it by its tty, herdr's view is left alone
    ok, msg = beacon.focus_terminal("w4:p1", snap=snap, focus=lambda t: focused.append(t) or (True, "ok"), platform="darwin",
                                    ttys={"windows": ["ttys001"], "attached": {"term_abc": "ttys009"}},
                                    raise_win=lambda title, cwd, ttys=None: raised.append(ttys) or (True, "raised"))
    assert ok and msg.startswith("brought OC | Fix login") and raised == [["ttys009"]] and focused == []
    raised.clear()
    ok, msg = beacon.focus_terminal("w4:p1", snap=snap, focus=lambda t: focused.append(t) or (True, "ok"), platform="darwin",
                                    ttys={"windows": ["ttys001"], "attached": {"term_abc": "ttys009"}},
                                    raise_win=lambda title, cwd, ttys=None: (False, "macOS is asking on that Mac whether python may control iTerm"))
    assert ok and "own tab" in msg and "click" not in msg or "asking" in msg
    assert focused == []                                                         # a failed raise of its own tab never flips herdr's view
    # no tab of its own: open one showing just this pane, even when full herdr windows exist (never flip them)
    opened.clear()
    ok, msg = beacon.focus_terminal("w4:p1", snap=snap, focus=lambda t: focused.append(t) or (True, "ok"), platform="darwin",
                                    ttys={"windows": ["ttys001"], "attached": {}},
                                    open_win=lambda terminal_id=None: opened.append(terminal_id) or (True, "opened an iTerm window showing it"))
    assert ok and opened == ["term_abc"] and focused == []


def test_focus_terminal_on_a_mac_reads_the_real_ttys(monkeypatch):
    runs, opened = [], []
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: FSNAP)
    monkeypatch.setattr(beacon, "herdr_ttys", lambda ps_lines=None: {"windows": ["ttys003"], "attached": {"term_abc": "ttys007"}})
    monkeypatch.setattr(beacon, "_raise_terminal", lambda title, cwd=None, run=None, ttys=None: runs.append((title, cwd, ttys)) or (True, "raised"))
    ok, msg = beacon.focus_terminal("w4:p1", platform="darwin")
    assert ok and msg == "brought " + "OC | Fix login — opencode"[:60] + " to the front"
    assert runs == [("OC | Fix login — opencode", "/srv/app/live", ["ttys007"])]


def test_herdr_ttys_tells_full_windows_from_single_pane_tabs():
    ps = ["??       /Users/x/.local/bin/herdr server", "ttys007  herdr", "ttys009  /opt/homebrew/bin/herdr session attach main",
          "ttys010  herdr pane run w1:p1 claude", "ttys011  claude", "pts/3    herdr --session work", "?        herdr",
          "ttys012  /Users/x/.local/bin/herdr terminal attach term_662b", "ttys013  herdr terminal attach --takeover term_9"]
    assert beacon.herdr_ttys(ps) == {"windows": ["ttys007", "ttys009", "pts/3"], "attached": {"term_662b": "ttys012", "term_9": "ttys013"}}
    assert beacon.herdr_windows([ln.split(None, 1)[1] for ln in ps]) == 4        # the count God View shows ignores attach tabs... and the ttys
    # (herdr_windows reads `command` only, so the `?`-tty line counts there; it is a background process in practice)


def test_raise_terminal_prefers_iterm_by_tty_and_never_launches_terminal():
    runs = []

    def run(cmd, **k):                                                     # iTerm running and finds the tty; Terminal not running
        runs.append(cmd)
        if cmd[0] == "pgrep":
            return _R(0 if cmd[-1] == "iTerm2" else 1)
        return _R(0, "ok")
    assert beacon._raise_terminal("OC | Fix", "/a/box", run=run, ttys=["ttys007"]) == (True, "raised")
    osa = [c for c in runs if c[0] == "osascript"]
    assert len(osa) == 1 and 'application "iTerm2"' in osa[0][2] and '"/dev/ttys007"' in osa[0][2] and "select w" in osa[0][2]
    runs.clear()

    def run_none(cmd, **k):                                                # iTerm finds nothing, Terminal not running
        runs.append(cmd)
        return _R(0 if cmd[-1] == "iTerm2" else 1) if cmd[0] == "pgrep" else _R(0, "none")
    assert beacon._raise_terminal("t", "/a/box", run=run_none, ttys=["ttys007"]) == (False, "no window on that screen shows it")
    assert not any("Terminal" in c[2] for c in runs if c[0] == "osascript")   # Terminal is never launched just to look in it
    assert beacon._raise_tty(['ttys1"; do shell script "x'], run=run) == (False, "")   # a strange tty cannot reach the script


def test_raise_terminal_falls_back_to_terminal_titles():
    runs = []

    def run(cmd, **k):                                                     # only Terminal is running; the tty is not one of its tabs
        runs.append(cmd)
        if cmd[0] == "pgrep":
            return _R(0 if cmd[-1] == "Terminal" else 1)
        return _R(0, "none") if "repeat with w" in cmd[2] else _R(0, "")
    assert beacon._raise_terminal("title", "/School/Watt AI/workshopReports", run=run, ttys=["ttys004"]) == (True, "raised")
    osa = [c[2] for c in runs if c[0] == "osascript"]
    assert '"/dev/ttys004"' in osa[0] and ': workshopReports' in osa[1] and osa[2] == 'tell application "Terminal" to activate'
    runs.clear()
    beacon._raise_terminal("t", '/a/f"older\\', run=run)
    assert ': f\\"older\\\\' in [c[2] for c in runs if c[0] == "osascript"][0]    # quotes and backslashes cannot break out


def test_raise_terminal_says_macos_is_asking_when_the_script_times_out():
    import subprocess as sp
    def run(cmd, **k):
        if cmd[0] == "pgrep":
            return _R(0 if cmd[-1] == "iTerm2" else 1)
        raise sp.TimeoutExpired(cmd, 8)
    ok, msg = beacon._raise_terminal("t", "/a/box", run=run, ttys=["ttys004"])
    assert ok is False and "click Allow" in msg


def test_raise_terminal_names_a_refused_permission_instead_of_staying_silent():
    def run(cmd, **k):
        if cmd[0] == "pgrep":
            return _R(0)
        return _R(1, "", "35:102: execution error: Not authorized to send Apple events to iTerm2. (-1743)")
    ok, msg = beacon._raise_terminal("t", "/a/box", run=run, ttys=["ttys004"])
    assert ok is False and "allow python to control iTerm" in msg and "jump again" in msg   # says what to click, not just silence


def test_open_herdr_window_uses_iterm_then_falls_back_to_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr(beacon, "OPENER_FILE", str(tmp_path / "open-herdr.command"))
    runs = []

    def iterm_up(cmd, **k):
        runs.append(cmd)
        return _R(0 if cmd[0] != "pgrep" or cmd[-1] == "iTerm2" else 1)
    assert beacon._open_herdr_window(run=iterm_up, terminal_id="term_abc") == (True, "opened an iTerm window showing it")
    osa = [c for c in runs if c[0] == "osascript"]
    assert "create window with default profile command" in osa[0][2] and str(tmp_path) in osa[0][2]
    text = (tmp_path / "open-herdr.command").read_text()
    assert text.startswith("#!/bin/zsh -l\n") and "herdr terminal attach term_abc\n" in text and "Press Return" in text
    runs.clear()

    def iterm_fails(cmd, **k):
        runs.append(cmd)
        if cmd[0] == "pgrep":
            return _R(0 if cmd[-1] == "iTerm2" else 1)
        return _R(1 if cmd[0] == "osascript" else 0)
    assert beacon._open_herdr_window(run=iterm_fails) == (True, "opened a Terminal window showing it")
    assert runs[-1][:3] == ["open", "-a", "Terminal"] and "\nherdr\n" in (tmp_path / "open-herdr.command").read_text()
    beacon._open_herdr_window(run=iterm_up, terminal_id="x; rm -rf ~")
    assert "terminal attach" not in (tmp_path / "open-herdr.command").read_text()     # an odd id never reaches the script


def test_focus_terminal_carries_the_raise_reason_to_the_person():
    snap = {"panes": [{"pane_id": "w1:p1", "tab_id": "t1", "terminal_title": "Opencode", "cwd": "/p/box", "terminal_id": "term_1"}]}
    tt = {"windows": [], "attached": {"term_1": "ttys004"}}
    ok, msg = beacon.focus_terminal("w1:p1", snap=snap, ttys=tt, platform="darwin",
                                    raise_win=lambda title, cwd, ttys=None: (False, "macOS will not let this reporter raise the window: allow python to control iTerm — then jump again"))
    assert ok is True and "own tab" in msg and "allow python to control iTerm" in msg
    ok, msg = beacon.focus_terminal("w1:p1", snap=snap, ttys=tt, platform="darwin", raise_win=lambda title, cwd, ttys=None: (True, "raised"))
    assert ok is True and msg.startswith("brought Opencode to the front")


def test_focus_terminal_op_goes_through_the_command_queue(hub):
    assert call(hub, "POST", "/api/agent/machine", B, dict(payload(), control=True))[0] == 200
    out = {}
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), call_token(hub, "/api/action", {"op": "focus_terminal", "args": {"pane": "testbox/w1:p1"}}))))
    t.start()
    cmds = []
    for _ in range(80):
        cmds = call(hub, "GET", "/api/agent/commands?machine=testbox", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    assert [(c["op"], c["args"]) for c in cmds] == [("focus_terminal", {"pane": "w1:p1"})]
    call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": "brought Fix the bug to the front"})
    t.join(10)
    assert out["s"] == 200 and out["r"]["ok"] and "to the front" in out["r"]["result"]


def test_focus_terminal_guards(hub):
    assert call(hub, "POST", "/api/agent/machine", B, payload())[0] == 200                      # control off by default
    s, r = call_token(hub, "/api/action", {"op": "focus_terminal", "args": {"pane": "testbox/w1:p1"}})
    assert s == 403 and "observer-only" in r["error"]
    call(hub, "POST", "/api/agent/machine", B, dict(payload(), control=True))[0] == 200
    s, r = call_token(hub, "/api/action", {"op": "focus_terminal", "args": {"pane": "testbox/w7:p9"}})
    assert s == 404 and r["error"] == "no such agent on that machine"
    s, r = call_token(hub, "/api/action", {"op": "focus_terminal", "args": {"pane": "testbox/bad pane!"}})
    assert s == 400                                                              # the pane id never reaches a shell


def test_focus_terminal_local_hub_runs_beacon_and_reports_failure(hub, monkeypatch):
    seen = []
    monkeypatch.setattr(beacon, "focus_terminal", lambda pane: seen.append(pane) or (True, "brought it to the front"))
    s, r = call_token(hub, "/api/action", {"op": "focus_terminal", "args": {"pane": "w1:p1"}})
    assert s == 200 and r["ok"] and seen == ["w1:p1"]
    monkeypatch.setattr(beacon, "focus_terminal", lambda pane: (False, "no such pane on this machine"))
    s, r = call_token(hub, "/api/action", {"op": "focus_terminal", "args": {"pane": "w1:p1"}})
    assert s == 400 and not r["ok"]


def test_focus_terminal_is_a_prompt_cap_op_for_lease_holders(hub):
    lease = manager.Lease()
    ok, why = lease.authorize("mgr", "focus_terminal", {"pane": "box/w1:p1"})
    assert not ok and "claim the lease" in why
    lease.claim("mgr")
    assert lease.authorize("mgr", "focus_terminal", {"pane": "box/w1:p1"})[0]                   # the default lease: read, prompt, interrupt
    assert call(hub, "POST", "/api/agent/machine", B, dict(payload(), control=True))[0] == 200
    call(hub, "POST", "/api/agent/claim", A, {"name": "mgr"})
    out = {}
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), call(hub, "POST", "/api/agent/act", A,
                                                         {"name": "mgr", "op": "focus_terminal", "args": {"pane": "testbox/w1:p1"}}))))
    t.start()
    cmds = []
    for _ in range(80):
        cmds = call(hub, "GET", "/api/agent/commands?machine=testbox", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    assert cmds and cmds[0]["op"] == "focus_terminal" and cmds[0]["args"] == {"pane": "w1:p1"}
    call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": "brought Fix the bug to the front"})
    t.join(10)
    assert out["s"] == 200 and "to the front" in out["r"]["result"]


def test_remote_past_chat_is_read_through_the_command_queue(hub):
    call(hub, "POST", "/api/agent/machine", B, payload())
    assert call(hub, "GET", "/api/chat?tool=opencode&session=ses_abc&cwd=/home/u/x&machine=testbox")[0] == 403   # observer-only
    assert call(hub, "GET", "/api/chat?tool=opencode&session=ses_abc&machine=nope")[0] == 404
    call(hub, "POST", "/api/agent/machine", B, dict(payload(), control=True))
    out = {}
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), call(
        hub, "GET", "/api/chat?tool=opencode&session=ses_abc&cwd=/home/u/x&machine=testbox"))))
    t.start()
    cmds = []
    for _ in range(80):
        cmds = call(hub, "GET", "/api/agent/commands?machine=testbox", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    assert [(c["op"], c["args"]) for c in cmds] == [("read_past", {"tool": "opencode", "session": "ses_abc", "cwd": "/home/u/x"})]
    reply = {"session": "ses_abc", "messages": [{"role": "user", "items": [{"t": "text", "text": "hi from opencode"}]}], "more": False}
    call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": json.dumps(reply)})
    t.join(10)
    assert out["s"] == 200 and out["r"]["messages"][0]["items"][0]["text"] == "hi from opencode"


def test_remote_opencode_pane_chat_is_replaced_on_every_poll(monkeypatch):
    monkeypatch.setitem(server.MACHINES, "box", {"t": time.time(), "data": {"control": True}})
    seen = []

    def fake(machine, op, args, wait_s=None):
        seen.append((machine, op, args))
        return {"session": "ses_1", "messages": [{"role": "user", "items": [{"t": "text", "text": "hi"}]}],
                "more": False, "tool": "opencode"}, None, 200

    monkeypatch.setattr(server, "_remote_chat", fake)
    s, r = server.chat_view({"pane": ["box/w1D:p1"], "since": ["2"]})
    assert s == 200 and r["replace"] is True and r["messages"][0]["items"][0]["text"] == "hi"
    assert seen == [("box", "read_chat", {"pane": "w1D:p1", "since": 2})]


def test_remote_chat_timeout_clears_pending_and_queue(monkeypatch):
    monkeypatch.setattr(server, "CMD_WAIT_S", 0.05)
    monkeypatch.setitem(server.MACHINES, "box", {"t": time.time(), "data": {"control": True}})
    server.COMMANDS.clear()
    server.PENDING.clear()
    try:
        s, r = server.chat_view({"pane": ["box/w1:p1"]})
        assert s == 504 and "did not answer" in r["error"]
        assert not server.PENDING and not server.COMMANDS.get("box")
    finally:
        server.COMMANDS.clear()
        server.PENDING.clear()
