"""OpenCode discovery, a hub with no herdr of its own, and the opt-in command channel to other machines."""
import json
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import beacon  # noqa: E402
import manager  # noqa: E402
import opencode_scan  # noqa: E402
import server  # noqa: E402

A, B = "a" * 40, "b" * 40


# ---------- opencode_scan ----------
def make_db(path, rows):
    con = sqlite3.connect(path)
    con.execute("create table session (id text, parent_id text, directory text, title text, model text, tokens_input int, "
                "tokens_output int, tokens_reasoning int, time_updated int, time_archived int)")
    con.executemany("insert into session values (?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return path


def ps(*lines):
    return lambda: list(lines)


def test_live_tuis_parses_processes_and_skips_servers_and_herdr_children():
    lines = [
        "  100     1 herdr server",
        "  101   100 opencode --session ses_herdrpane",
        "  200     1 /opt/homebrew/Cellar/opencode/2.2.7/bin/opencode serve --service",
        "  300   299 opencode",
        "  310   299 opencode run fix the thing",
        "  400   299 /usr/bin/python3 other.py",
    ]
    tuis = opencode_scan.live_tuis(ps(*lines), cwd_of=lambda pid: f"/work/{pid}")
    assert [(t["pid"], t["under_herdr"], t["session"]) for t in tuis] == [(101, True, "ses_herdrpane"), (300, False, None)]


def test_discover_matches_by_session_flag_then_by_folder(tmp_path):
    now = 1_000_000_000
    db = make_db(tmp_path / "oc.db", [
        ("ses_a", None, "/work/a", "Fix login", json.dumps({"id": "glm-5.3"}), 100, 20, 5, now - 5_000, None),
        ("ses_b", None, "/work/b", "Older in b", "{}", 1, 1, 1, now - 900_000, None),
        ("ses_b2", None, "/work/b", "Newest in b", "{}", 1, 1, 1, now - 100_000, None),
        ("ses_kid", "ses_a", "/work/a", "subagent", "{}", 1, 1, 1, now - 1_000, None),
        ("ses_gone", None, "/work/c", "archived", "{}", 1, 1, 1, now - 1_000, now),
    ])
    tuis = [{"pid": 11, "cwd": "/work/x", "session": "ses_a", "under_herdr": False},
            {"pid": 12, "cwd": "/work/b", "session": None, "under_herdr": False},
            {"pid": 13, "cwd": "/work/c", "session": None, "under_herdr": False},
            {"pid": 14, "cwd": "/work/a", "session": "ses_tracked", "under_herdr": False},
            {"pid": 15, "cwd": "/work/a", "session": None, "under_herdr": True}]
    found = {d["id"]: d for d in opencode_scan.discover({"ses_tracked"}, db=db, now_ms=now, tuis=tuis, servers=[])}
    assert set(found) == {"oc:11", "oc:12", "oc:13"}                         # tracked and herdr-hosted ones are left alone
    assert found["oc:11"]["title"] == "Fix login" and found["oc:11"]["model"] == "glm-5.3"
    assert found["oc:11"]["tokens"] == 125 and found["oc:11"]["status"] == "working"
    assert found["oc:12"]["title"] == "Newest in b" and found["oc:12"]["status"] == "idle"
    assert found["oc:13"]["title"] == "(new session)" and found["oc:13"]["session"] is None   # archived sessions do not count


def test_session_info_counts_recent_subagents(tmp_path):
    now = 1_000_000_000
    db = make_db(tmp_path / "oc.db", [
        ("ses_a", None, "/w", "Parent", json.dumps({"id": "m"}), 10, 5, 1, now, None),
        ("k1", "ses_a", "/w", "recent kid", "{}", 0, 0, 0, now - 10_000, None),
        ("k2", "ses_a", "/w", "old kid", "{}", 0, 0, 0, now - 500_000, None)])
    info = opencode_scan.session_info(["ses_a", None, "missing"], db=db, now_ms=now)
    assert info == {"ses_a": {"title": "Parent", "model": "m", "updated": now, "tokens": 16, "subagents": 1}}
    assert opencode_scan.session_info([], db=db) == {} and opencode_scan.session_info(["x"], db=tmp_path / "none.db") == {}


# ---------- beacon: payload and executor ----------
SNAP = {"version": "0.9.3", "workspaces": [{"workspace_id": "w1", "label": "proj", "number": 1}],
        "panes": [{"pane_id": "w1:p1", "workspace_id": "w1", "agent": "opencode", "agent_status": "idle", "cwd": "/srv/app",
                   "agent_session": {"value": "ses_a"}, "revision": 1}]}


def test_collect_includes_session_info_discovered_and_control_flag():
    info = {"ses_a": {"title": "Fix login", "model": "glm-5.3", "tokens": 125, "updated": 7, "subagents": 2}}
    found = [{"id": "oc:9", "pid": 9, "cwd": "/w", "title": "T", "model": None, "tokens": 0, "updated": None, "status": "idle", "session": None}]
    seen = {}
    p = beacon.collect("box", {}, snapshot=SNAP, reader=lambda x: "", control=True, sessions=lambda ids: info,
                       discovered=lambda mapped: seen.setdefault("mapped", mapped) and found)
    assert p["control"] is True and p["panes"][0]["session"]["model"] == "glm-5.3" and seen["mapped"] == ["ses_a"]
    c = beacon.clean_machine(p)
    assert c["control"] is True and c["panes"][0]["session"]["subagents"] == 2
    assert c["discovered"][0]["id"] == "oc:9" and c["discovered"][0]["status"] == "idle"


def test_collect_survives_opencode_errors():
    def boom(*a):
        raise RuntimeError("db locked")
    p = beacon.collect("box", {}, snapshot=SNAP, reader=lambda x: "", sessions=boom, discovered=boom)
    assert p["panes"][0]["agent_status"] == "idle" and p["discovered"] == [] and p["control"] is False


class Runner:
    def __init__(self):
        self.calls = []

    def __call__(self, *a):
        self.calls.append(a)
        return True, "ok"


def test_execute_allows_only_message_and_interrupt():
    r = Runner()
    idle = lambda pane: "idle"   # noqa: E731
    assert beacon.execute({"op": "send_prompt", "args": {"pane": "w1:p1", "text": "hi"}}, r, idle) == (True, "ok")
    assert r.calls[-1] == ("pane", "run", "w1:p1", "hi")
    assert beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["esc"]}}, r, idle)[0]
    assert r.calls[-1] == ("pane", "send-keys", "w1:p1", "esc")
    assert beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["alt+x", "shift+tab", "ctrl+o"]}}, r, idle)[0]   # the desk types like a keyboard
    n = len(r.calls)
    for cmd in ({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["f5"]}},
                {"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["esc", "f1"]}},
                {"op": "send_keys", "args": {"pane": "w1:p1", "keys": []}},
                {"op": "workspace_close", "args": {"pane": "w1:p1"}}, {"op": "permission", "args": {"pane": "w1:p1"}},
                {"op": "send_prompt", "args": {"pane": "../x", "text": "hi"}}, {"op": "send_prompt", "args": {"pane": "w1:p1", "text": ""}},
                {"op": "send_prompt", "args": {"pane": "w1:p1", "text": "x" * 20001}}, {"nonsense": 1}, None):
        assert not beacon.execute(cmd, r, idle)[0], cmd
    assert len(r.calls) == n


def test_execute_will_not_type_into_a_blocked_or_missing_pane():
    r = Runner()
    ok, why = beacon.execute({"op": "send_prompt", "args": {"pane": "w1:p1", "text": "hi"}}, r, lambda p: "blocked")
    assert not ok and "permission" in why
    ok, why = beacon.execute({"op": "send_prompt", "args": {"pane": "w1:p1", "text": "hi"}}, r, lambda p: None)
    assert not ok and "no such pane" in why and r.calls == []


# ---------- hub over HTTP ----------
@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    monkeypatch.setattr(server, "AGENT_KEY", A)
    monkeypatch.setattr(server, "BEACON_KEY", B)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "COMMANDS", {})
    monkeypatch.setattr(server, "PENDING", {})
    monkeypatch.setattr(server, "CMD_WAIT_S", 3)
    monkeypatch.setattr(server, "LEASE", manager.Lease())
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "herdr not found on PATH"))   # a hub on a machine without herdr
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def call(base, method, path, key=None, body=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if path == "/api/action":
        headers["X-Herdr-Web"] = server.TOKEN            # what the God View page sends: a human acting
    req = urllib.request.Request(base + path, method=method, headers=headers, data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def push(base, control=True, status="idle", discovered=None, machine="laptop"):
    snap = json.loads(json.dumps(SNAP))
    snap["panes"][0]["agent_status"] = status
    p = beacon.collect(machine, {}, snapshot=snap, reader=lambda x: "tail", control=control,
                       sessions=lambda ids: {"ses_a": {"title": "Fix login", "model": "glm-5.3", "tokens": 125, "updated": 7, "subagents": 1}},
                       discovered=lambda m: discovered or [])
    assert call(base, "POST", "/api/agent/machine", B, p)[0] == 200


def test_hub_without_herdr_still_serves_the_view(hub):
    s, st = call(hub, "GET", "/api/state")
    assert s == 200 and st["panes"] == [] and st["herdr"] is False
    assert call(hub, "GET", "/api/last")[1] == {} and call(hub, "GET", "/api/prompts")[1] == {}
    s, d = call(hub, "GET", "/api/agent/digest", A)
    assert s == 200 and d["agents"] == []
    push(hub)
    s, d = call(hub, "GET", "/api/agent/digest", A)
    assert [a["id"] for a in d["agents"]] == ["laptop/w1:p1"]
    a = d["agents"][0]
    assert a["model"] == "glm-5.3" and a["tokens"] == 125 and a["subagents_active"] == 1 and a["name"] == "Fix login"


def test_discovered_opencode_terminals_are_listed_view_only(hub):
    found = [{"id": "oc:9", "pid": 9, "cwd": "/w/Aifter", "title": "(new session)", "model": None, "tokens": 0, "updated": None,
              "status": "idle", "session": None}]
    push(hub, discovered=found)
    s, m = call(hub, "GET", "/api/machines")
    assert m["machines"][0]["discovered"][0]["id"] == "oc:9" and m["machines"][0]["control"] is True
    s, d = call(hub, "GET", "/api/agent/digest", A)
    disc = next(a for a in d["agents"] if a["id"] == "laptop/oc:9")
    assert disc["readonly"] and disc["workspace"] == "laptop / discovered" and disc["tool"] == "opencode"


def test_a_discovered_session_that_is_already_a_pane_shows_once(hub):
    found = [{"id": "oc:sAAAA1111", "pid": 900, "cwd": "/srv/app", "title": "Fix login", "model": None, "tokens": 0,
              "updated": 7, "status": "working", "session": "ses_a"}]           # the very session the pane runs
    push(hub, discovered=found)
    s, d = call(hub, "GET", "/api/agent/digest", A)
    assert [a["id"] for a in d["agents"]] == ["laptop/w1:p1"]                     # the pane only, not a view-only twin


def test_commands_are_gated_by_control_flag_and_state(hub):
    msg = {"op": "send_prompt", "args": {"pane": "laptop/w1:p1", "text": "hi"}}
    assert call(hub, "POST", "/api/action", None, msg)[1]["error"] == "unknown machine"
    push(hub, control=False)
    s, r = call(hub, "POST", "/api/action", None, msg)
    assert s == 403 and "--allow-control" in r["error"]
    push(hub, control=True, status="blocked")
    s, r = call(hub, "POST", "/api/action", None, msg)
    assert s == 409 and r.get("blocked")
    push(hub, control=True)
    assert call(hub, "POST", "/api/action", None, {"op": "send_prompt", "args": {"pane": "laptop/w9:p9", "text": "x"}})[0] == 404
    assert call(hub, "POST", "/api/action", None, {"op": "send_keys", "args": {"pane": "laptop/w1:p1", "keys": ["f5"]}})[0] == 400
    assert call(hub, "POST", "/api/action", None, {"op": "permission", "args": {"pane": "laptop/w1:p1", "choice": "always", "sig": "s"}})[0] == 400
    assert call(hub, "POST", "/api/action", None, {"op": "permission", "args": {"pane": "laptop/w1:p1", "choice": "once", "sig": "s"}})[0] == 409   # idle: nothing to answer
    assert call(hub, "POST", "/api/action", None, {"op": "broadcast", "args": {"panes": ["laptop/w1:p1"], "text": "x"}})[0] == 400
    assert call(hub, "POST", "/api/action", None, {"op": "workspace_close", "args": {"pane": "laptop/w1:p1"}})[0] == 400
    s, r = call(hub, "POST", "/api/action", None, {"op": "send_prompt", "args": {"pane": "oc:65624", "text": "x"}})
    assert s == 400 and "outside herdr" in r["error"]
    server.MACHINES["laptop"]["t"] -= server.STALE_S + 5
    assert call(hub, "POST", "/api/action", None, msg)[0] == 409


def test_command_round_trip_through_the_beacon_key(hub):
    push(hub)
    out = {}
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), call(
        hub, "POST", "/api/action", None, {"op": "send_prompt", "args": {"pane": "laptop/w1:p1", "text": "status please"}}))))
    t.start()
    cmds = []
    for _ in range(50):
        cmds = call(hub, "GET", "/api/agent/commands?machine=laptop", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    assert [(c["op"], c["args"]) for c in cmds] == [("send_prompt", {"pane": "w1:p1", "text": "status please"})]
    assert call(hub, "GET", "/api/agent/commands?machine=laptop", B)[1]["commands"] == []        # delivered once
    assert call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": "done"})[1]["ok"]
    t.join(5)
    assert out["s"] == 200 and out["r"] == {"ok": True, "result": "done"}
    assert not call(hub, "POST", "/api/agent/command-result", B, {"id": "nope", "ok": True})[1]["ok"]


def test_unanswered_command_is_cancelled_not_left_to_run_later(hub):
    push(hub)
    s, r = call(hub, "POST", "/api/action", None, {"op": "send_keys", "args": {"pane": "laptop/w1:p1", "keys": ["esc"]}})
    assert s == 504 and "cancelled" in r["error"]
    assert call(hub, "GET", "/api/agent/commands?machine=laptop", B)[1]["commands"] == []


def test_beacon_key_scope_covers_commands_but_nothing_else(hub):
    assert call(hub, "GET", "/api/agent/commands?machine=laptop", B)[0] == 200
    assert call(hub, "GET", "/api/agent/commands?machine=laptop", None)[0] == 401
    assert call(hub, "GET", "/api/agent/commands?machine=..%2Fx", B)[0] == 400
    for path in ("/api/agent/digest", "/api/agent/lease", "/api/agent/controller", "/api/agent/git"):
        assert call(hub, "GET", path, B)[0] == 401
    assert call(hub, "POST", "/api/agent/claim", B, {"name": "x"})[0] == 403
    assert call(hub, "POST", "/api/agent/act", B, {"name": "x", "op": "send_prompt", "args": {}})[0] == 403
    assert call(hub, "POST", "/api/agent/runner", B, {})[0] == 403


def test_local_discovered_terminals_are_readonly_in_the_digest(hub, monkeypatch):
    found = [{"id": "oc:77", "pid": 77, "cwd": "/w/Aifter", "title": "Aifter work", "model": "glm-5.3", "tokens": 9, "updated": 5, "status": "idle"}]
    monkeypatch.setattr(server, "discovered_local", lambda: found)
    s, d = call(hub, "GET", "/api/agent/digest", A)
    a = next(x for x in d["agents"] if x["id"] == "oc:77")
    assert a["readonly"] and a["machine"] is None and a["workspace"] == "discovered (outside herdr)" and a["model"] == "glm-5.3"
    assert call(hub, "POST", "/api/agent/claim", A, {"name": "mgr"})[0] == 200
    s, r = call(hub, "POST", "/api/agent/act", A, {"name": "mgr", "op": "send_prompt", "args": {"pane": "oc:77", "text": "hi"}})
    assert s == 403 and "outside herdr" in r["error"]


def test_machine_without_herdr_still_reports_opencode_terminals(monkeypatch):
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: None)
    monkeypatch.setattr(beacon.shutil, "which", lambda name: None)                    # herdr is not installed on this machine
    found = [{"id": "oc:5", "pid": 5, "cwd": "/Users/x/proj", "title": "T", "model": "m", "tokens": 3, "updated": 1, "status": "idle", "session": None}]
    p = beacon.collect("studio", {}, sessions=lambda ids: {}, discovered=lambda mapped: found)
    assert p["panes"] == [] and p["workspaces"] == [] and p["discovered"][0]["id"] == "oc:5" and p["herdr_version"] == ""
    assert beacon.clean_machine(p)["discovered"][0]["cwd"] == "/Users/x/proj"


def test_installed_but_unresponsive_herdr_reports_nothing_rather_than_empty(monkeypatch):
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: None)
    monkeypatch.setattr(beacon.shutil, "which", lambda name: "/usr/local/bin/herdr")
    assert beacon.collect("studio", {}, sessions=lambda ids: {}, discovered=lambda mapped: []) is None


def test_live_servers_finds_only_opencode_serve():
    lines = ["  10     1 /opt/homebrew/bin/opencode serve --port 0", "  11     1 opencode", "  12     1 opencode run hi", "  13 1 python3 serve"]
    assert opencode_scan.live_servers(ps(*lines)) == [10]


def test_server_hosted_sessions_are_reported_by_recent_activity(tmp_path):
    now = 1_000_000_000
    db = make_db(tmp_path / "oc.db", [
        ("ses_new", None, "/w/a", "Fresh work", json.dumps({"id": "m1"}), 10, 5, 1, now - 20_000, None),
        ("ses_mid", None, "/w/b", "Ten minutes ago", "{}", 1, 1, 1, now - 600_000, None),
        ("ses_old", None, "/w/c", "Yesterday", "{}", 1, 1, 1, now - 86_400_000, None),
        ("ses_kid", "ses_new", "/w/a", "subagent", "{}", 1, 1, 1, now - 1_000, None),
        ("ses_arch", None, "/w/d", "archived", "{}", 1, 1, 1, now - 1_000, now),
        ("ses_herdr", None, "/w/e", "tracked by herdr", "{}", 1, 1, 1, now - 1_000, None)])
    found = {d["session"]: d for d in opencode_scan.discover({"ses_herdr"}, db=db, now_ms=now, tuis=[], servers=[900])}
    assert set(found) == {"ses_new", "ses_mid"}                                        # old, archived, child and herdr-tracked are excluded
    assert found["ses_new"]["status"] == "working" and found["ses_new"]["model"] == "m1"
    assert found["ses_new"]["id"].startswith("oc:s") and found["ses_new"]["cwd"] == "/w/a" and found["ses_mid"]["status"] == "idle"
    assert opencode_scan.discover(set(), db=db, now_ms=now, tuis=[], servers=[]) == []   # no server and no terminal: the database is not even opened
    assert opencode_scan.discover(set(), db=tmp_path / "missing.db", now_ms=now, tuis=[], servers=[900]) == []


def test_server_sessions_do_not_duplicate_a_matched_terminal(tmp_path):
    now = 1_000_000_000
    db = make_db(tmp_path / "oc.db", [("ses_a", None, "/w/a", "Mine", "{}", 1, 1, 1, now - 5_000, None)])
    tuis = [{"pid": 7, "cwd": "/w/a", "session": "ses_a", "under_herdr": False}]
    found = opencode_scan.discover(set(), db=db, now_ms=now, tuis=tuis, servers=[900])
    assert [d["id"] for d in found] == ["oc:7"]


def test_server_sessions_do_not_duplicate_a_herdr_pane_terminal(tmp_path):
    now = 1_000_000_000
    db = make_db(tmp_path / "oc.db", [
        ("ses_a", None, "/w/a", "Behind a pane", "{}", 1, 1, 1, now - 5_000, None),
        ("ses_b", None, "/w/b", "Outside herdr", "{}", 1, 1, 1, now - 5_000, None)])
    tuis = [{"pid": 7, "cwd": "/w/a", "session": "ses_a", "under_herdr": True},     # herdr's own pane, too new for its snapshot
            {"pid": 8, "cwd": "/w/a", "session": None, "under_herdr": True}]        # some installs pass no --session at all
    found = opencode_scan.discover(set(), db=db, now_ms=now, tuis=tuis, servers=[900])
    assert [d["session"] for d in found] == ["ses_b"]          # the pane's session never also shows as a view-only twin


def test_pane_sessions_matches_opencode_panes_by_title_then_folder_without_duplicates(tmp_path):
    now = 1_000_000_000
    db = make_db(tmp_path / "oc.db", [
        ("ses_title", None, "/w/a", "Fix login", "{}", 0, 0, 0, now - 5_000, None),
        ("ses_newer", None, "/w/a", "Other work", "{}", 0, 0, 0, now - 1_000, None),
        ("ses_b", None, "/w/b", "B work", "{}", 0, 0, 0, now - 2_000, None),
        ("ses_child", "ses_title", "/w/a", "sub", "{}", 0, 0, 0, now, None),
        ("ses_arch", None, "/w/a", "old", "{}", 0, 0, 0, now, now),
        ("ses_set", None, "/w/c", "Set", "{}", 0, 0, 0, now, None)])
    panes = [
        {"pane_id": "w1:p1", "agent": "opencode", "cwd": "/w/a", "terminal_title_stripped": "OC | Fix login"},
        {"pane_id": "w1:p2", "agent": "opencode", "cwd": "/w/a", "terminal_title_stripped": "OC | unknown"},
        {"pane_id": "w1:p3", "agent": "opencode", "cwd": "/w/b", "terminal_title_stripped": "OC | Fix login"},
        {"pane_id": "w1:p4", "agent": "opencode", "cwd": "/w/z", "terminal_title_stripped": "OC | Missing"},
        {"pane_id": "w1:p5", "agent": "opencode", "cwd": "/w/c", "agent_session": {"value": "ses_set"}},
        {"pane_id": "w1:p6", "agent": "claude", "cwd": "/w/a", "terminal_title_stripped": "Fix login"},
        {"pane_id": "w1:p7", "agent": "opencode", "cwd": "/w/a", "terminal_title_stripped": "OC | Fix login"}]
    m = opencode_scan.pane_sessions(panes, db=db)
    assert m["w1:p1"] == "ses_title"                      # exact title in the same folder wins over a newer session
    assert m["w1:p2"] == "ses_newer"                      # fallback: newest unclaimed top-level session in the folder
    assert m["w1:p3"] == "ses_b"                          # a same-title session in another folder is never borrowed
    assert "w1:p4" not in m and "w1:p6" not in m         # unknown folder, and non-OpenCode panes are ignored
    assert m["w1:p5"] == "ses_set"                        # herdr's own agent_session is kept
    assert "w1:p7" not in m and len(set(m.values())) == len(m)     # no session is handed to two panes
    assert opencode_scan.pane_sessions(panes, db=tmp_path / "missing.db") == {"w1:p5": "ses_set"}


def test_collect_resolves_opencode_pane_sessions_when_herdr_has_none():
    snap = {"panes": [{"pane_id": "w1:p1", "workspace_id": "w1", "agent": "opencode", "agent_status": "idle",
                       "cwd": "/w/a", "terminal_title_stripped": "OC | Fix login", "revision": 1}],
            "workspaces": [], "version": "x"}
    seen = []
    p = beacon.collect("box", {}, snapshot=snap, reader=lambda x: "", now=1000, sessions=lambda ids: seen.append(ids) or {},
                       discovered=lambda ids: [], pane_sessions=lambda ps: {"w1:p1": "ses_a"})
    assert p["panes"][0]["session_id"] == "ses_a" and seen == [["ses_a"]]


def test_reporter_reads_opencode_pane_chat_from_the_session_database(tmp_path, monkeypatch):
    now = int(time.time() * 1000)
    db = make_db(tmp_path / "oc.db", [("ses_title", None, "/w/a", "Fix login", "{}", 0, 0, 0, now - 5_000, None)])
    con = sqlite3.connect(db)
    con.execute("create table session_message (id text, session_id text, type text, seq int, time_created int, data text)")
    con.executemany("insert into session_message values (?,?,?,?,?,?)", [
        ("u1", "ses_title", "user", 1, now - 2_000, json.dumps({"text": "please run the tests"})),
        ("a1", "ses_title", "assistant", 2, now - 1_000, json.dumps({"text": "tests pass"}))])
    con.commit(); con.close()
    monkeypatch.setattr(opencode_scan, "find_db", lambda: db)
    monkeypatch.setattr(beacon, "_scan", lambda: opencode_scan)
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: {"panes": [
        {"pane_id": "w1:p1", "agent": "opencode", "cwd": "/w/a", "terminal_title_stripped": "OC | Fix login"}],
        "workspaces": [], "version": "x"})
    ok, txt = beacon.execute({"op": "read_chat", "args": {"pane": "w1:p1"}}, Runner(), lambda p: "idle")
    d = json.loads(txt)
    assert ok and d["tool"] == "opencode" and d["session"] == "ses_title" and d["replace"] is True
    assert [m["role"] for m in d["messages"]] == ["user", "assistant"]
    assert d["messages"][0]["items"][0]["text"] == "please run the tests" and d["messages"][1]["items"][0]["text"] == "tests pass"
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: {"panes": [
        {"pane_id": "w1:p2", "agent": "opencode", "cwd": "/w/none", "terminal_title_stripped": "OC | Nope"}],
        "workspaces": [], "version": "x"})
    ok, txt = beacon.execute({"op": "read_chat", "args": {"pane": "w1:p2"}}, Runner(), lambda p: "idle")
    assert ok and "no OpenCode session" in json.loads(txt)["error"]


def test_clean_machine_keeps_distinct_discovered_ids():
    p = {"machine": "m", "panes": [], "workspaces": [], "control": False, "discovered": [
        {"id": "oc:sABCD1234", "pid": 900, "cwd": "/a", "title": "x", "status": "idle"},
        {"id": "oc:sEFGH5678", "pid": 900, "cwd": "/b", "title": "y", "status": "working"},
        {"id": "bad id!", "pid": 77, "cwd": "/c", "title": "z", "status": "idle"}]}
    ids = [d["id"] for d in beacon.clean_machine(p)["discovered"]]
    assert ids == ["oc:sABCD1234", "oc:sEFGH5678", "oc:77"]


def make_db_v2_only(path, rows):
    con = sqlite3.connect(path)
    con.execute("create table session_v2 (id text, parent_id text, directory text, title text, model text, tokens_input int, "
                "tokens_output int, tokens_reasoning int, time_updated int, time_archived int, time_busy int, time_idle int)")
    con.executemany("insert into session_v2 values (?,?,?,?,?,?,?,?,?,?,0,0)", rows)
    con.commit()
    con.close()
    return path


def test_newer_opencode_session_v2_table_is_read(tmp_path):
    now = 1_000_000_000
    db = make_db_v2_only(tmp_path / "v2.db", [("ses_v2", None, "/w/v2", "On the new schema", json.dumps({"id": "gpt"}), 7, 3, 0, now - 5_000, None)])
    found = opencode_scan.discover(set(), db=db, now_ms=now, tuis=[], servers=[1])
    assert [(d["title"], d["model"], d["tokens"], d["status"]) for d in found] == [("On the new schema", "gpt", 10, "working")]
    info = opencode_scan.session_info(["ses_v2"], db=db, now_ms=now)
    assert info["ses_v2"]["title"] == "On the new schema" and info["ses_v2"]["tokens"] == 10
    tui = [{"pid": 4, "cwd": "/w/v2", "session": None, "under_herdr": False}]
    assert opencode_scan.discover(set(), db=db, now_ms=now, tuis=tui, servers=[])[0]["title"] == "On the new schema"


def test_both_tables_are_merged_keeping_the_newest_copy_per_session(tmp_path):
    now = 1_000_000_000
    old = make_db(tmp_path / "both.db", [("ses_a", None, "/w/a", "old title", "{}", 1, 1, 1, now - 500_000, None),
                                         ("ses_only_old", None, "/w/o", "only in session", "{}", 1, 1, 1, now - 1_000, None)])
    con = sqlite3.connect(old)
    con.execute("create table session_v2 (id text, parent_id text, directory text, title text, model text, tokens_input int, "
                "tokens_output int, tokens_reasoning int, time_updated int, time_archived int)")
    con.execute("insert into session_v2 values ('ses_a', null, '/w/a', 'newer title', '{}', 1, 1, 1, ?, null)", (now - 2_000,))
    con.commit()
    con.close()
    info = opencode_scan.session_info(["ses_a", "ses_only_old"], db=old, now_ms=now)
    assert info["ses_a"]["title"] == "newer title" and info["ses_only_old"]["title"] == "only in session"


def test_unknown_schema_is_skipped_quietly(tmp_path):
    con = sqlite3.connect(tmp_path / "odd.db")
    con.execute("create table session_v2 (identifier text, name text)")
    con.commit()
    con.close()
    assert opencode_scan.discover(set(), db=tmp_path / "odd.db", now_ms=1, tuis=[], servers=[1]) == []
    assert opencode_scan.session_info(["x"], db=tmp_path / "odd.db") == {}


# ---------- remote permission approvals ----------
import prompts  # noqa: E402

PROMPT = {"summary": ["Permission required", "run: rm -rf build"], "options": ["Allow once", "Allow always", "Reject"],
          "selected": 0, "sig": "a1b2c3d4e5f6", "axis": "h", "agent": "opencode"}


def blocked_payload(machine="laptop", control=True, prompt=PROMPT):
    snap = json.loads(json.dumps(SNAP))
    snap["panes"][0]["agent_status"] = "blocked"
    return beacon.collect(machine, {}, snapshot=snap, reader=lambda x: "tail", control=control, sessions=lambda ids: {},
                          discovered=lambda m: [], prompt_reader=lambda pane: prompt)


def test_keys_for_choice_moves_the_highlight_then_confirms():
    assert prompts.keys_for_choice(PROMPT, "once") == (["enter"], None)
    assert prompts.keys_for_choice(PROMPT, "reject") == (["right", "right", "enter"], None)
    assert prompts.keys_for_choice(dict(PROMPT, axis="v", selected=2), "once") == (["up", "up", "enter"], None)
    keys, why = prompts.keys_for_choice(dict(PROMPT, selected=None), "once")
    assert keys is None and "highlighted" in why
    assert prompts.keys_for_choice(PROMPT, "bogus")[0] is None


def test_beacon_reports_the_prompt_only_for_blocked_panes_and_validates_it():
    p = blocked_payload()
    assert p["panes"][0]["prompt"]["sig"] == "a1b2c3d4e5f6"
    assert beacon.clean_machine(p)["panes"][0]["prompt"]["options"] == ["Allow once", "Allow always", "Reject"]
    idle = beacon.collect("laptop", {}, snapshot=SNAP, reader=lambda x: "", sessions=lambda ids: {}, discovered=lambda m: [], prompt_reader=lambda pane: PROMPT)
    assert "prompt" not in idle["panes"][0]
    bad = json.loads(json.dumps(p))
    bad["panes"][0]["prompt"]["sig"] = "not-a-sig"
    assert "prompt" not in beacon.clean_machine(bad)["panes"][0]
    broken = beacon.collect("laptop", {}, snapshot=dict(SNAP, panes=[dict(SNAP["panes"][0], agent_status="blocked")]), reader=lambda x: "",
                            sessions=lambda ids: {}, discovered=lambda m: [], prompt_reader=lambda pane: 1 / 0)
    assert "prompt" not in broken["panes"][0]                                  # a failing parser never stops status reporting


def test_execute_permission_checks_the_screen_again_and_never_allows_always():
    r = Runner()
    cmd = lambda **kw: {"op": "permission", "args": dict({"pane": "w1:p1", "choice": "reject", "sig": PROMPT["sig"]}, **kw)}   # noqa: E731
    moved = lambda pane: dict(PROMPT, selected=2 if r.calls else 0)       # noqa: E731    the highlight follows the arrow keys
    assert beacon.execute(cmd(), r, None, moved) == (True, "ok")
    assert r.calls == [("pane", "send-keys", "w1:p1", "right", "right"), ("pane", "send-keys", "w1:p1", "enter")]
    stuck = Runner()
    assert not beacon.execute(cmd(), stuck, None, lambda pane: PROMPT)[0]                          # never confirms Allow for a Reject
    assert all("enter" not in c for c in stuck.calls)
    n = len(r.calls)
    ok, why = beacon.execute(cmd(sig="000000000000"), r, None, lambda pane: PROMPT)
    assert not ok and "changed" in why
    ok, why = beacon.execute(cmd(), r, None, lambda pane: None)
    assert not ok and "No permission prompt" in why
    assert not beacon.execute(cmd(choice="always"), r, None, lambda pane: PROMPT)[0]
    assert not beacon.execute(cmd(choice="once", sig=5), r, None, lambda pane: PROMPT)[0]
    assert not beacon.execute(cmd(pane="../x"), r, None, lambda pane: PROMPT)[0]
    assert len(r.calls) == n


def test_hub_offers_remote_prompts_only_for_control_enabled_fresh_machines(hub):
    assert call(hub, "POST", "/api/agent/machine", B, blocked_payload(control=False))[0] == 200
    assert call(hub, "GET", "/api/prompts")[1] == {}
    assert call(hub, "POST", "/api/agent/machine", B, blocked_payload(control=True))[0] == 200
    pr = call(hub, "GET", "/api/prompts")[1]
    assert list(pr) == ["laptop/w1:p1"] and pr["laptop/w1:p1"]["sig"] == PROMPT["sig"] and pr["laptop/w1:p1"]["remote"]
    server.MACHINES["laptop"]["t"] -= server.STALE_S + 5
    assert call(hub, "GET", "/api/prompts")[1] == {}


def test_remote_approval_round_trip_and_hub_side_checks(hub):
    call(hub, "POST", "/api/agent/machine", B, blocked_payload())
    act = lambda **kw: call(hub, "POST", "/api/action", None, {"op": "permission", "args": dict({"pane": "laptop/w1:p1", "choice": "reject", "sig": PROMPT["sig"]}, **kw)})   # noqa: E731
    assert act(choice="always")[0] == 400
    s, r = act(sig="000000000000")
    assert s == 409 and "changed" in r["error"]
    out = {}
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), act())))
    t.start()
    cmds = []
    for _ in range(60):
        cmds = call(hub, "GET", "/api/agent/commands?machine=laptop", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    assert [(c["op"], c["args"]) for c in cmds] == [("permission", {"pane": "w1:p1", "choice": "reject", "sig": PROMPT["sig"]})]
    call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": "ok"})
    t.join(5)
    assert out["s"] == 200 and out["r"]["ok"]


def test_manager_sees_and_answers_remote_approvals_only_with_the_approve_capability(hub):
    call(hub, "POST", "/api/agent/machine", B, blocked_payload())
    s, d = call(hub, "GET", "/api/agent/digest", A)
    a = d["agents"][0]
    assert a["readonly"] is False and a["needs_approval"]["sig"] == PROMPT["sig"] and d["attention"][0]["readonly"] is False
    call(hub, "POST", "/api/agent/claim", A, {"name": "mgr"})
    ans = {"name": "mgr", "op": "permission", "args": {"pane": "laptop/w1:p1", "choice": "reject", "sig": PROMPT["sig"]}}
    s, r = call(hub, "POST", "/api/agent/act", A, ans)
    assert s == 403 and "approve" in r["error"]                                # a human has not enabled approvals
    server.LEASE.set_approve(True)
    s, r = call(hub, "POST", "/api/agent/act", A, dict(ans, args=dict(ans["args"], choice="always")))
    assert s == 403
    s, r = call(hub, "POST", "/api/agent/act", A, dict(ans, args=dict(ans["args"], sig="000000000000")))
    assert s == 409                                                            # reaches the hub's own check, which refuses a stale prompt


def test_default_runner_reports_ok_when_herdr_prints_nothing(monkeypatch):
    monkeypatch.setattr(beacon, "_herdr", lambda *a, timeout=10: "")            # send-keys succeeds silently
    assert beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["esc"]}}) == (True, "ok")
    monkeypatch.setattr(beacon, "_herdr", lambda *a, timeout=10: None)          # herdr really failed
    assert beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["esc"]}}) == (False, "herdr failed")


def test_closing_an_agent_is_allowed_only_with_control_and_only_for_real_panes():
    r = Runner()
    ok = beacon.execute({"op": "close_pane", "args": {"pane": "w1:p1"}}, r, lambda pane: "idle")
    assert ok == (True, "ok") and r.calls[-1] == ("pane", "close", "w1:p1")
    assert beacon.execute({"op": "close_pane", "args": {"pane": "w1:p1"}}, r, lambda pane: None) == (False, "no such pane on this machine")
    assert not beacon.execute({"op": "close_pane", "args": {"pane": "w1:p1"}}, r, lambda pane: "idle", allow_control=False)[0]


def test_live_terminal_keys_and_text_work_on_idle_panes_and_never_on_a_blocked_agent():
    r = Runner()
    idle, blocked = (lambda p: "idle"), (lambda p: "blocked")
    assert beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["enter"]}}, r, idle)[0] and r.calls[-1] == ("pane", "send-keys", "w1:p1", "enter")
    assert beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["up", "ctrl+d"]}}, r, idle)[0]
    assert beacon.execute({"op": "send_text", "args": {"pane": "w1:p1", "text": "ls -la"}}, r, idle)[0] and r.calls[-1] == ("pane", "send-text", "w1:p1", "ls -la")
    n = len(r.calls)
    assert not beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["enter"]}}, r, blocked)[0]       # Enter could approve a request nobody read
    assert not beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["down"]}}, r, blocked)[0]
    assert not beacon.execute({"op": "send_text", "args": {"pane": "w1:p1", "text": "y"}}, r, blocked)[0]
    assert beacon.execute({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["esc"]}}, r, blocked)[0]              # interrupting stays possible
    for bad in ({"keys": ["f12"]}, {"keys": ["f5"]}, {"keys": ["a"] * 13}, {"text": ""}, {"text": "x" * 2001}):
        op = "send_text" if "text" in bad else "send_keys"
        assert not beacon.execute({"op": op, "args": {"pane": "w1:p1", **bad}}, r, idle)[0], bad
    assert len(r.calls) == n + 1


def test_read_screen_returns_the_visible_text_and_is_bounded(monkeypatch):
    monkeypatch.setattr(beacon, "_herdr", lambda *a, **k: "x" * 50000)
    ok, txt = beacon.execute({"op": "read_screen", "args": {"pane": "w1:p1"}}, Runner(), lambda p: "idle")
    assert ok and len(txt) == 40000
    monkeypatch.setattr(beacon, "_herdr", lambda *a, **k: None)
    assert beacon.execute({"op": "read_screen", "args": {"pane": "w1:p1"}}, Runner(), lambda p: "idle")[0] is False


def test_interrupt_sends_esc_once_or_twice_for_opencode():
    import godclient
    sent = []

    class C(godclient.Client):
        def __init__(self):
            pass

        def act(self, op, args):
            sent.append((op, args))
            return {"ok": True}

    C().interrupt("w1:p1")
    C().interrupt("w1:p1", double=True)
    esc = ("send_keys", {"pane": "w1:p1", "keys": ["esc"]})
    assert sent == [esc, esc, esc]                      # one press, then two separate presses (never both keys in one command)


# ---------- subagents ----------
def make_v2_db(path):
    con = sqlite3.connect(path)
    con.execute("create table session_v2 (id text, parent_id text, directory text, title text, model text, tokens_input int, tokens_output int, "
                "tokens_reasoning int, time_updated int, time_archived int)")
    con.execute("create table session_message (id text, session_id text, type text, seq int, time_created int, time_updated int, data text)")
    now = int(time.time() * 1000)
    con.executemany("insert into session_v2 values (?,?,?,?,?,?,?,?,?,?)", [
        ("p1", None, "/x", "parent", '{"id":"m"}', 0, 0, 0, now, None),
        ("c1", "p1", "/x", "brainstorm (bugs)", '{"id":"glm-5.3"}', 0, 0, 0, now - 5_000, None),
        ("c2", "p1", "/x", "brainstorm (data)", '{"id":"glm-5.3"}', 0, 0, 0, now - 600_000, None)])
    user = {"content": [{"type": "text", "text": "Find bugs in web.py"}]}
    asst = {"content": [{"type": "reasoning", "text": "thinking about the router"},
                        {"type": "tool", "name": "read", "state": {"status": "completed", "input": {"path": "/x/web.py"}, "output": "SECRET OUTPUT"}},
                        {"type": "text", "text": "Found a bug with key sk-abcdefghijklmnop1234"}]}
    con.executemany("insert into session_message values (?,?,?,?,?,?,?)", [
        ("u1", "c1", "user", 1, now, now, json.dumps(user)), ("a1", "c1", "assistant", 2, now, now, json.dumps(asst))])
    con.commit()
    con.close()
    return path


def test_subagents_reads_child_sessions_with_task_tools_and_text_but_never_tool_output(tmp_path):
    db = make_v2_db(tmp_path / "o.db")
    out = opencode_scan.subagents("p1", db=db)
    kids = {c["id"]: c for c in out["children"]}
    assert set(kids) == {"c1", "c2"} and out["children"][0]["id"] == "c1"            # newest first
    c1 = kids["c1"]
    assert c1["working"] is True and kids["c2"]["working"] is False
    assert c1["task"] == "Find bugs in web.py" and c1["thought"].startswith("thinking") and "sk-abc" in c1["text"]
    assert c1["tools"] == [{"name": "read", "summary": "/x/web.py", "status": "completed"}]
    assert "SECRET OUTPUT" not in json.dumps(out)
    assert opencode_scan.subagents("nobody", db=db)["children"] == [] and opencode_scan.subagents("p1", db=tmp_path / "missing.db")["children"] == []


def test_subagents_hub_view_masks_credentials_and_reads_other_computers_through_their_reporter(monkeypatch, tmp_path):
    db = make_v2_db(tmp_path / "o.db")
    monkeypatch.setattr(opencode_scan, "find_db", lambda: db)
    server.PANE_SESSIONS["w9:p1"] = "p1"
    st, body = server.subagents_view("w9:p1")
    assert st == 200 and "sk-abc" not in json.dumps(body) and "<redacted>" in body["children"][0]["text"]
    assert server.subagents_view("w8:p1")[1]["children"] == []                       # a pane with no OpenCode session
    assert server.subagents_view("oc:abc")[0] == 400 and server.subagents_view("a b/w1:p1")[0] == 400 and server.subagents_view("ghost/w1:p1")[0] == 409
    # the reporter's op: finds the pane's session from the herdr snapshot and answers with the same shape
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: {"panes": [{"pane_id": "w1:p1", "agent_session": {"value": "p1"}}]})
    ok, txt = beacon.execute({"op": "subagents", "args": {"pane": "w1:p1"}}, Runner(), lambda p: "idle")
    assert ok and [c["id"] for c in json.loads(txt)["children"]] == ["c1", "c2"]
    assert not beacon.execute({"op": "subagents", "args": {"pane": "w1:p1"}}, Runner(), lambda p: "idle", allow_control=False)[0]


def test_remote_git_actions_run_in_a_repository_under_home_and_are_refused_elsewhere(monkeypatch, tmp_path):
    import subprocess
    home = tmp_path / "home"
    repo = home / "proj"
    repo.mkdir(parents=True)
    for a in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["config", "commit.gpgsign", "false"]):
        subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
    (repo / "f").write_text("x")
    monkeypatch.setenv("HOME", str(home))
    ok, msg = beacon.execute({"op": "git_commit", "args": {"pane": "w0:p0", "path": str(repo), "message": "from the God View"}}, Runner(), lambda p: "idle")
    assert ok and "from the God View" in msg
    assert beacon.execute({"op": "git_commit", "args": {"pane": "w0:p0", "path": str(repo), "message": "again"}}, Runner(), lambda p: "idle") == (False, "nothing to commit")
    ok, msg = beacon.execute({"op": "git_push", "args": {"pane": "w0:p0", "path": str(repo)}}, Runner(), lambda p: "idle")
    assert not ok and "origin" in msg                                                 # no remote: refused with a plain reason, nothing forced
    assert beacon.execute({"op": "git_pull", "args": {"pane": "w0:p0", "path": "/etc"}}, Runner(), lambda p: "idle") == (False, "not a repository under the home folder")
    assert not beacon.execute({"op": "git_push", "args": {"pane": "w0:p0", "path": str(repo)}}, Runner(), lambda p: "idle", allow_control=False)[0]


def test_naming_a_session_checks_the_label_and_the_pane_and_leaves_the_workspace_alone():
    r = Runner()
    ok = beacon.execute({"op": "rename_session", "args": {"pane": "w7:p2", "label": "  Ledger   scraper "}}, r, lambda pane: "idle")
    assert ok == (True, "named") and r.calls == []                              # the hub keeps the name per pane; a second session in w7 keeps its own
    assert beacon.clean_label("two\nlines") == "two lines"                       # line breaks fold into spaces
    for bad in ("", "   ", "x" * 61, "\x1b[31mred", None, 5):
        assert beacon.execute({"op": "rename_session", "args": {"pane": "w7:p2", "label": bad}}, r, lambda pane: "idle")[0] is False
    assert beacon.execute({"op": "rename_session", "args": {"pane": "w7:p2", "label": "ok"}}, r, lambda pane: None) == (False, "no such pane on this machine")
    assert not beacon.execute({"op": "rename_session", "args": {"pane": "w7:p2", "label": "ok"}}, r, lambda pane: "idle", allow_control=False)[0]


def test_reporter_wakes_early_when_a_session_changes_and_not_otherwise():
    t = {"now": 0.0}
    clock, sleep = (lambda: t["now"]), (lambda s: t.__setitem__("now", t["now"] + s))
    seq = iter([("a", "working"), ("a", "working"), ("a", "blocked")])
    assert beacon.wait_for_change(10, ("a", "working"), check=lambda: next(seq), sleep=sleep, clock=clock) is True
    assert t["now"] == 3.0                                                        # noticed on the third second, not after ten
    t["now"] = 0.0
    assert beacon.wait_for_change(10, ("a", "idle"), check=lambda: ("a", "idle"), sleep=sleep, clock=clock) is False
    assert t["now"] == 10.0
    t["now"] = 0.0                                                                # herdr not answering: just wait out the round
    assert beacon.wait_for_change(5, ("a", "idle"), check=lambda: None, sleep=sleep, clock=clock) is False


def test_hub_samples_its_own_hardware(monkeypatch):
    import threading
    import server
    stop, calls = threading.Event(), []
    monkeypatch.setattr(server.gitview, "machine_name", lambda: "hubbox")
    server.HW_HIST.pop("hubbox", None)
    fake = {"t": 1000, "chip": "Intel", "cpu": 12.0, "mem_pct": 40.0, "gpu": None}
    monkeypatch.setattr(server.hwstats, "clean", lambda d: d)
    monkeypatch.setattr(server.hwstats, "sample", lambda h: [h["t"], h["cpu"], h["gpu"], h["mem_pct"], None, None])

    def sleep(_):
        calls.append(1)
        fake["t"] += 10
        if len(calls) >= 3:
            stop.set()
    server.local_hw_loop(stop, collect=lambda: dict(fake), sleep=sleep)
    assert server.LOCAL_HW[0]["chip"] == "Intel" and len(server.HW_HIST["hubbox"]) == 3


def test_notes_read_backlog_now_and_newest_progress(tmp_path):
    import beacon
    (tmp_path / "BACKLOG.md").write_text("# Backlog\n\n## Now\n- [ ] wire the API\n- fix login\n\n## Next\n- later thing\n")
    (tmp_path / "PROGRESS.md").write_text("# Progress\n\n## 2026-12-18\n- made the folder picker\n\n## 2026-12-17\n- old\n")
    n = beacon.notes_in(str(tmp_path))
    assert n["now"] == ["• wire the API", "• fix login"] and n["progress"] == ["2026-12-18", "• made the folder picker"] and n["has"]
    assert beacon.notes_in(str(tmp_path / "nope")) == {"now": [], "progress": [], "has": False}
    snap = {"panes": [{"pane_id": "w1:p1", "cwd": str(tmp_path)}]}
    ok, msg = beacon.read_notes("w1:p1", snap)
    assert ok and "wire the API" in msg
    assert beacon.read_notes("w9:p1", snap) == (False, "no such pane on this machine")


def test_hub_keeps_a_state_log_for_timelines(monkeypatch, tmp_path):
    import server
    monkeypatch.setattr(server, "STATE_FILE", tmp_path / "states.json")
    server.STATE_LOG.clear(); server.STATE_EVENTS.clear()
    server.note_states([{"pane": "w1:p1", "from": "idle", "to": "working", "title": "x"}], "mac-studio", now=1000)
    server.note_states([{"pane": "w1:p1", "from": "working", "to": "working"}], "mac-studio", now=1001)       # no change: ignored
    server.note_states([{"pane": "w2:p1", "from": "working", "to": "blocked"}], now=1002)                       # a hub pane
    v = server.timeline_view(now=1003)
    assert v["log"] == {"mac-studio/w1:p1": [[1000, "idle", "working"]], "w2:p1": [[1002, "working", "blocked"]]}
    assert [e["id"] for e in v["events"]] == ["mac-studio/w1:p1", "w2:p1"]
    server.note_states([{"pane": "w1:p1", "from": "working", "to": "idle"}], "mac-studio", now=1000 + 4 * 3600)
    assert server.STATE_LOG["mac-studio/w1:p1"][0][0] == 1000                  # one older change is kept: the strip's start
    server.STATE_LOG.clear(); server.STATE_EVENTS.clear()


def test_send_filter_can_hold_back_a_routine_text(tmp_path, monkeypatch):
    import beacon
    import subprocess
    f = tmp_path / "filter.py"
    f.write_text("import sys\nmsg = sys.stdin.read()\nprint('paused' if 'routine' in msg else 'send')\n")
    patient = lambda cmd, **k: subprocess.run(cmd, **{**k, "timeout": 60})             # the first /usr/bin/python3 on a fresh Mac can take longer than the 3 s it gets
    assert beacon.send_filtered("+1", "a routine notice", helper=str(f), run=patient) is True
    assert beacon.send_filtered("+1", "Ledger needs you", helper=str(f), run=patient) is False

    def slow(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, k["timeout"])
    assert beacon.send_filtered("+1", "a routine notice", helper=str(f), run=slow) is False       # trouble with the filter: it goes out
    monkeypatch.setenv("GODVIEW_SEND_FILTER", str(tmp_path / "missing.py"))
    monkeypatch.setattr(beacon, "SEND_FILTER_DEFAULT", str(tmp_path / "nope.py"))
    assert beacon.send_filter_path() is None and beacon.send_filtered("+1", "routine") is False


def test_a_machines_own_key_only_speaks_for_that_machine(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "BEACON_STRICT", tmp_path / "beacon.strict")
    mine, other = server.beacon_key_for("laptop"), server.beacon_key_for("studio")
    assert server.beacon_machine_of(mine) == "laptop" and server.beacon_machine_of("m1.laptop.0000") is None
    assert server.beacon_machine_of(mine.replace("laptop", "studio")) is None          # renaming the machine in the key breaks it
    assert call(hub, "GET", "/api/agent/commands?machine=laptop", mine)[0] == 200
    assert call(hub, "GET", "/api/agent/commands?machine=studio", mine)[0] == 403        # can't collect another machine's commands
    assert call(hub, "GET", "/api/agent/commands?machine=studio", other)[0] == 200
    assert call(hub, "POST", "/api/agent/git", mine, {"machine": "studio", "repos": []})[0] == 403
    assert call(hub, "POST", "/api/agent/git", mine, {"machine": "laptop", "repos": []})[0] == 200
    assert call(hub, "GET", "/api/agent/digest", mine)[0] == 401                         # still push-only
    assert call(hub, "GET", "/api/agent/commands?machine=studio", B)[0] == 200           # the old shared key still works...
    (tmp_path / "beacon.strict").touch()
    assert call(hub, "GET", "/api/agent/commands?machine=studio", B)[0] == 401           # ...until beacon.strict switches it off
    assert call(hub, "GET", "/api/agent/commands?machine=laptop", mine)[0] == 200


def test_command_results_only_from_the_machine_that_got_the_command(hub):
    server.PENDING["c1"] = {"event": threading.Event(), "ok": None, "result": "", "t": time.time(), "machine": "laptop"}
    assert call(hub, "POST", "/api/agent/command-result", server.beacon_key_for("studio"), {"id": "c1", "ok": True})[0] == 403
    assert call(hub, "POST", "/api/agent/command-result", server.beacon_key_for("laptop"), {"id": "c1", "ok": True})[1]["ok"]


def test_the_brain_key_acts_only_as_a_manager(hub, tmp_path, monkeypatch):
    K = "k" * 40
    monkeypatch.setattr(server, "BRAIN_KEY", K)
    monkeypatch.setattr(server, "BRAIN_STRICT", tmp_path / "brain.strict")
    assert call(hub, "GET", "/api/agent/lease", K)[0] == 200
    assert call(hub, "POST", "/api/agent/claim", K, {"name": "hermes-text"})[0] == 403    # can't pose as an assistant
    assert call(hub, "POST", "/api/agent/start", K, {"name": "ctl-x", "what": "session"})[0] == 403
    assert call(hub, "GET", "/api/agent/commands?machine=laptop", K)[0] == 403
    assert call(hub, "POST", "/api/agent/runner", K, {"state": "paused"})[0] == 200               # its status report carries no name
    assert call(hub, "POST", "/api/agent/runner", K, {"state": "x", "name": "hermes-text"})[0] == 403
    assert call(hub, "POST", "/api/agent/claim", K, {"name": "ctl-claude-studio"})[0] == 200
    assert call(hub, "POST", "/api/agent/release", K, {"name": "ctl-claude-studio"})[0] == 200
    assert call(hub, "POST", "/api/agent/claim", A, {"name": "ctl-old"})[0] == 200        # the agent key may still, until brain.strict
    call(hub, "POST", "/api/agent/release", A, {"name": "ctl-old"})
    (tmp_path / "brain.strict").touch()
    assert call(hub, "POST", "/api/agent/claim", A, {"name": "ctl-old"})[0] == 403
    assert call(hub, "POST", "/api/agent/claim", A, {"name": "hermes-text"})[0] == 200
