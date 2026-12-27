"""End (wrap up, then close), Force end (Esc, Ctrl+C, close, stop what is left, two steps with a sign), and a name for one session."""
import json
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import appsync  # noqa: E402
import beacon  # noqa: E402
import ending  # noqa: E402
import manager  # noqa: E402
import server  # noqa: E402


class FakeOps:
    """A made-up computer: a pane whose status follows a script, and processes that die only when told (or never)."""

    def __init__(self, statuses, session="s1", pids=(11, 12), shell=10, stubborn=()):
        self.script, self.sess, self.pids, self.shell, self.stubborn = list(statuses), session, list(pids), shell, set(stubborn)
        self.sent, self.pressed, self.closed, self.signals, self.dead = [], [], False, [], set()
        self.last = statuses[0] if statuses else None

    def status(self, pane):
        if self.closed:
            return None
        if self.script:
            self.last = self.script.pop(0)
        return self.last

    def session(self, pane):
        return self.sess

    def procs(self, pane):
        return {"shell_pid": self.shell, "pids": list(self.pids)}

    def send(self, pane, text):
        self.sent.append(text)
        return True, "ok"

    def keys(self, pane, *keys):
        self.pressed.append(keys)
        return True, "ok"

    def close(self, pane):
        self.closed = True
        return True, "ok"

    def alive(self, pid):
        return pid not in self.dead

    def kill(self, pid, sig):
        self.signals.append((pid, sig))
        if pid not in self.stubborn or sig == signal.SIGKILL:
            self.dead.add(pid)


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def ender():
    c = Clock()
    return ending.Ender(clock=c.now, sleep=c.sleep, spawn=lambda fn: fn()), c           # the background job runs at once


# ---------- End ----------
def test_end_asks_to_wrap_up_waits_until_it_has_worked_and_stopped_then_closes():
    e, _ = ender()
    ops = FakeOps(["idle", "working", "working", "idle", "idle", "idle"])
    ok, msg = e.end("w1:p1", ops)
    assert ok and ops.sent == [ending.WRAP_UP] and ops.closed
    assert e.view()["w1:p1"]["phase"] == "ended"


def test_end_never_closes_an_agent_that_waits_on_a_permission_prompt():
    e, _ = ender()
    ops = FakeOps(["blocked"])
    ok, msg = e.end("w1:p1", ops)
    assert not ok and "permission" in msg and ops.sent == [] and not ops.closed


def test_end_never_types_the_wrap_up_into_a_plain_terminal():
    e, _ = ender()
    ops = FakeOps(["unknown"])
    ok, msg = e.end("w1:p1", ops)
    assert not ok and "plain terminal" in msg and ops.sent == [] and not ops.closed


def test_end_leaves_it_open_if_a_prompt_appears_while_it_wraps_up():
    e, _ = ender()
    ops = FakeOps(["idle", "working", "blocked"])
    assert e.end("w1:p1", ops)[0]
    assert not ops.closed and e.view()["w1:p1"]["phase"].startswith("left open: it asked")


def test_end_gives_up_after_the_limit_and_leaves_the_agent_open():
    e, c = ender()
    ops = FakeOps(["working"])                                             # still working, forever
    assert e.end("w1:p1", ops)[0]
    assert not ops.closed and "still working" in e.view()["w1:p1"]["phase"] and c.t > ending.END_WAIT_S


def test_end_closes_an_idle_agent_that_never_reacted_only_after_a_wait():
    e, c = ender()
    ops = FakeOps(["idle"])                                                # idle all the time: the request may not have gone in
    assert e.end("w1:p1", ops)[0]
    assert ops.closed and c.t >= ending.IGNORED_S


def test_end_is_refused_for_a_missing_pane_and_not_run_twice():
    e, _ = ender()
    assert e.end("w1:p1", FakeOps([None])) == (False, "no such pane on this machine")
    e2 = ending.Ender(clock=Clock().now, sleep=lambda s: None, spawn=lambda fn: None)      # the job never gets to run
    ops = FakeOps(["idle"])
    assert e2.end("w1:p1", ops)[0] and ops.sent == [ending.WRAP_UP]
    ok, msg = e2.end("w1:p1", ops)
    assert ok and "already" in msg and ops.sent == [ending.WRAP_UP]        # not asked twice


# ---------- Force end ----------
def test_the_first_step_only_describes_and_changes_nothing():
    ops = FakeOps(["working"])
    ok, out = ending.run("force_end_agent", {"pane": "w1:p1"}, ops, ending.Ender())
    d = json.loads(out)
    assert ok and d["sign"] and "Force end" in d["what"] and d["status"] == "working"
    assert ops.pressed == [] and not ops.closed and ops.signals == []


def test_the_second_step_presses_the_keys_closes_and_stops_what_is_left():
    ops = FakeOps(["working"], stubborn=(11,))                             # pid 11 ignores SIGTERM
    sign = json.loads(ending.run("force_end_agent", {"pane": "w1:p1"}, ops, ending.Ender())[1])["sign"]
    ok, msg = ending.force("w1:p1", sign, ops, sleep=lambda s: None)
    assert ok, msg
    assert ops.pressed == [("esc",), ("esc",), ("ctrl+c",), ("ctrl+c",)] and ops.closed
    assert (11, signal.SIGTERM) in ops.signals and (11, signal.SIGKILL) in ops.signals   # asked nicely first, then not
    assert (12, signal.SIGKILL) not in ops.signals                                       # it went at once
    assert {10, 11, 12} <= ops.dead


def test_a_sign_from_one_agent_cannot_end_whatever_took_its_place():
    ops = FakeOps(["working"])
    sign = json.loads(ending.run("force_end_agent", {"pane": "w1:p1"}, ops, ending.Ender())[1])["sign"]
    other = FakeOps(["working"], session="a different session", pids=(21,))       # the pane id was reused
    ok, msg = ending.force("w1:p1", sign, other, sleep=lambda s: None)
    assert not ok and "something else" in msg and other.pressed == [] and not other.closed and other.signals == []
    ok, msg = ending.force("w1:p1", "", ops, sleep=lambda s: None)
    assert not ok and "first" in msg and ops.pressed == []


def test_force_never_signals_pid_one_or_this_process():
    import os
    ops = FakeOps(["working"], pids=(1, os.getpid(), 33), shell=0)
    sign = json.loads(ending.run("force_end_agent", {"pane": "w1:p1"}, ops, ending.Ender())[1])["sign"]
    ok, _ = ending.force("w1:p1", sign, ops, sleep=lambda s: None)
    assert ok and {p for p, _ in ops.signals} <= {33}


def test_force_reports_a_process_that_will_not_die():
    class Immortal(FakeOps):
        def kill(self, pid, sig):
            self.signals.append((pid, sig))
    ops = Immortal(["working"], pids=(40,))
    sign = json.loads(ending.run("force_end_agent", {"pane": "w1:p1"}, ops, ending.Ender())[1])["sign"]
    ok, msg = ending.force("w1:p1", sign, ops, sleep=lambda s: None)
    assert not ok and "40" in msg


# ---------- through the reporter ----------
def test_the_reporter_runs_both_ops_and_keeps_asking_for_control():
    ops = FakeOps(["idle", "working", "idle", "idle"])
    e = beacon.ENDER
    beacon.ENDER = ending.Ender(clock=Clock().now, sleep=lambda s: None, spawn=lambda fn: fn())
    try:
        ok, _ = beacon.execute({"op": "end_agent", "args": {"pane": "w1:p1"}}, status_of=lambda p: "idle", ops=ops)
        assert ok and ops.closed
        assert beacon.execute({"op": "end_agent", "args": {"pane": "w1:p1"}}, status_of=lambda p: "idle", allow_control=False, ops=ops)[0] is False
        assert beacon.execute({"op": "end_agent", "args": {"pane": "bad pane!"}}, ops=ops) == (False, "bad pane id")
    finally:
        beacon.ENDER = e


def test_naming_one_session_does_not_rename_its_workspace_and_only_checks_the_pane():
    calls = []
    runner = lambda *a: calls.append(a) or (True, "ok")                       # noqa: E731
    assert beacon.execute({"op": "rename_session", "args": {"pane": "w1:p2", "label": "app"}}, runner, lambda p: "idle") == (True, "named")
    assert calls == []                                                         # herdr's workspace label is left alone
    assert beacon.execute({"op": "rename_session", "args": {"pane": "w1:p2", "label": "app"}}, runner, lambda p: None)[0] is False


def test_assistants_need_the_close_permission_for_both_ends():
    assert manager.OP_CAP["end_agent"] == "close" and manager.OP_CAP["force_end_agent"] == "close"


def test_the_bundles_for_other_computers_carry_the_new_module():
    text = (Path(__file__).parent.parent / "godctl").read_text()
    assert text.count('"ending.py"') == 3


# ---------- names, and what is kept about a pane ----------
def test_two_sessions_in_one_workspace_keep_two_names():
    named = {"w1R": "Godview private", "w1R:p2": "End button"}
    assert manager.given_name("Godview private", "/x/godView-private", None, "w1R", named, "w1R:p2") == "End button"
    assert manager.given_name("Godview private", "/x/godView-private", None, "w1R", named, "w1R:p1") == "Godview private"
    assert manager.given_name("Godview private", "/x/godView-private", None, "w1R", {"w1R": "Godview private"}) == "Godview private"


def test_a_name_given_to_a_pane_shows_in_the_agent_list():
    panes = [{"pane_id": "w1R:p1", "workspace_id": "w1R", "agent": "claude", "agent_status": "idle", "cwd": "/x/y"},
             {"pane_id": "w1R:p2", "workspace_id": "w1R", "agent": "claude", "agent_status": "idle", "cwd": "/x/y"}]
    d = manager.build_digest(panes=panes, ws_labels={"w1R": "Project"}, sessions={}, pane_sessions={}, last={}, prompts={}, since={}, now=1.0, now_ms=1000,
                             last_seq=0, named={"w1R:p2": "second one"})
    given = {a["id"]: a["given"] for a in d["agents"]}
    assert given == {"w1R:p1": "Project", "w1R:p2": "second one"}


def test_forgetting_a_pane_clears_what_was_kept_about_it(tmp_path):
    s = appsync.Shared(tmp_path / "shared.json")
    s.merge({"hidden": {"w1:p1": "/proj"}, "opened": {"w1:p1": 100.0}, "snoozed": {"w1:p1": {"until": 100.0 + 3600, "folder": "/proj"}}}, None, 100.0)
    s.merge({"hidden": {"w1:p2": "/other"}}, None, 100.0)
    assert s.forget("w1:p1") is True and s.forget("w1:p1") is False
    v = s.view()
    assert "w1:p1" not in v["hidden"] and "w1:p1" not in v["opened"] and "w1:p1" not in v["snoozed"] and "w1:p2" in v["hidden"]
    n = appsync.Named(tmp_path / "names.json")
    n.set("w1:p1", "mine")
    assert n.forget("w1:p1") and n.view() == {} and appsync.Named(tmp_path / "names.json").view() == {}


def test_the_hub_flags_an_agent_that_is_ending_until_it_is_gone():
    server.ENDING.clear()
    server.ENDING["w1:p1"] = 1000.0
    agents = [{"id": "w1:p1", "flags": []}, {"id": "w1:p2", "flags": []}]
    server.flag_ending(agents, 1100.0)
    assert agents[0]["flags"] == ["ending"] and agents[1]["flags"] == []
    server.flag_ending([{"id": "w1:p2", "flags": []}], 1101.0)                 # the pane is gone: no longer remembered
    assert "w1:p1" not in server.ENDING
    server.ENDING["w1:p2"] = 1000.0
    server.flag_ending([{"id": "w1:p2", "flags": []}], 1000.0 + server.ENDING_S + 1)
    assert not server.ENDING


# ---------- over HTTP, through the hub ----------
import json as _json  # noqa: E402
import threading  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

import pytest  # noqa: E402

A, B = "a" * 40, "b" * 40
SNAP = {"version": "0.9.3", "workspaces": [{"workspace_id": "w1", "label": "proj", "number": 1}],
        "panes": [{"pane_id": "w1:p1", "workspace_id": "w1", "agent": "claude", "agent_status": "idle", "cwd": "/srv/app", "agent_session": {"value": "s1"}, "revision": 1},
                  {"pane_id": "w1:p2", "workspace_id": "w1", "agent": "claude", "agent_status": "blocked", "cwd": "/srv/app", "agent_session": {"value": "s2"}, "revision": 1}]}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    monkeypatch.setattr(server, "AGENT_KEY", A)
    monkeypatch.setattr(server, "BEACON_KEY", B)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "COMMANDS", {})
    monkeypatch.setattr(server, "PENDING", {})
    monkeypatch.setattr(server, "CMD_WAIT_S", 5)
    monkeypatch.setattr(server, "LEASE", manager.Lease())
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "herdr not found on PATH"))
    monkeypatch.setattr(server, "SHARED", appsync.Shared(tmp_path / "shared.json"))
    monkeypatch.setattr(server, "NAMED", appsync.Named(tmp_path / "names.json"))
    server.ENDING.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def call(base, method, path, key=None, body=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if path == "/api/action":
        headers["X-Herdr-Web"] = server.TOKEN
    req = urllib.request.Request(base + path, method=method, headers=headers, data=_json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, _json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, _json.loads(e.read() or b"{}")


def push(base):
    p = beacon.collect("laptop", {}, snapshot=_json.loads(_json.dumps(SNAP)), reader=lambda x: "tail", control=True, sessions=lambda ids: {}, discovered=lambda m: [])
    assert call(base, "POST", "/api/agent/machine", B, p)[0] == 200


def settle(cond, secs=3.0):
    """The hub answers first and tidies up a moment later: wait for that, not for luck."""
    import time as _t
    end = _t.time() + secs
    while _t.time() < end and not cond():
        _t.sleep(0.02)
    return cond()


def reporter_answers(base, ok=True, result="done"):
    """Play the reporter: take the one queued command, answer it, return it."""
    got = {}

    def run():
        for _ in range(60):
            cmds = call(base, "GET", "/api/agent/commands?machine=laptop&wait=1", B)[1]["commands"]
            if cmds:
                got["cmd"] = cmds[0]
                call(base, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": ok, "result": result})
                return
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, got


def test_end_reaches_the_reporter_and_clears_what_was_kept_about_the_pane(hub):
    push(hub)
    server.SHARED.merge({"hidden": {"laptop/w1:p1": "/srv/app"}}, None, 100.0)
    server.NAMED.set("laptop/w1:p1", "my name")
    t, got = reporter_answers(hub)
    s, r = call(hub, "POST", "/api/action", None, {"op": "end_agent", "args": {"pane": "laptop/w1:p1"}})
    t.join(10)
    assert s == 200 and r["ok"] and got["cmd"]["op"] == "end_agent" and got["cmd"]["args"] == {"pane": "w1:p1"}
    assert settle(lambda: "laptop/w1:p1" in server.ENDING)
    assert "laptop/w1:p1" not in server.SHARED.view()["hidden"] and "laptop/w1:p1" not in server.NAMED.view()


def test_end_is_refused_at_the_hub_for_an_agent_waiting_on_a_prompt(hub):
    push(hub)
    s, r = call(hub, "POST", "/api/action", None, {"op": "end_agent", "args": {"pane": "laptop/w1:p2"}})
    assert s == 409 and "permission" in r["error"] and not server.ENDING


def test_the_first_step_of_a_force_end_changes_nothing_at_the_hub(hub):
    push(hub)
    server.SHARED.merge({"hidden": {"laptop/w1:p1": "/srv/app"}}, None, 100.0)
    t, got = reporter_answers(hub, result='{"what": "w", "sign": "abc"}')
    s, r = call(hub, "POST", "/api/action", None, {"op": "force_end_agent", "args": {"pane": "laptop/w1:p1"}})
    t.join(10)
    assert s == 200 and got["cmd"]["args"] == {"pane": "w1:p1"} and "laptop/w1:p1" in server.SHARED.view()["hidden"] and not server.ENDING
    t, got = reporter_answers(hub, result="forced it to end")
    s, r = call(hub, "POST", "/api/action", None, {"op": "force_end_agent", "args": {"pane": "laptop/w1:p1", "sign": "abc"}})
    t.join(10)
    assert s == 200 and got["cmd"]["args"] == {"pane": "w1:p1", "sign": "abc"}
    assert settle(lambda: "laptop/w1:p1" in server.ENDING) and "laptop/w1:p1" not in server.SHARED.view()["hidden"]


def test_naming_a_remote_session_is_kept_per_pane_and_shows_in_the_list(hub):
    push(hub)
    t, got = reporter_answers(hub, result="named")
    s, r = call(hub, "POST", "/api/action", None, {"op": "rename_session", "args": {"pane": "laptop/w1:p2", "label": "the end button"}})
    t.join(10)
    assert s == 200 and got["cmd"]["op"] == "rename_session" and settle(lambda: server.NAMED.view() == {"laptop/w1:p2": "the end button"})
    d = call(hub, "GET", "/api/agent/digest", A)[1]
    given = {a["id"]: a["given"] for a in d["agents"]}
    assert given["laptop/w1:p2"] == "the end button" and given["laptop/w1:p1"] != "the end button"       # the other pane in the workspace is untouched


def test_on_the_hubs_own_computer_the_same_ops_run_and_the_same_clean_up_happens(hub, monkeypatch):
    seen = []
    monkeypatch.setattr(server.beacon, "execute", lambda cmd, *a, **k: seen.append(cmd) or (True, "done"))
    server.SHARED.merge({"hidden": {"w9:p1": "/x"}}, None, 100.0)
    s, r = call(hub, "POST", "/api/action", None, {"op": "end_agent", "args": {"pane": "w9:p1"}})
    assert s == 200 and r == {"ok": True, "result": "done"} and seen == [{"op": "end_agent", "args": {"pane": "w9:p1"}}]
    assert settle(lambda: "w9:p1" in server.ENDING) and "w9:p1" not in server.SHARED.view()["hidden"]
    s, r = call(hub, "POST", "/api/action", None, {"op": "rename_session", "args": {"pane": "w9:p2", "label": "second"}})
    assert s == 200 and settle(lambda: server.NAMED.view() == {"w9:p2": "second"})
    monkeypatch.setattr(server.beacon, "execute", lambda cmd, *a, **k: (False, "no such pane on this machine"))
    s, r = call(hub, "POST", "/api/action", None, {"op": "force_end_agent", "args": {"pane": "w9:p3", "sign": "x"}})
    assert s == 409 and "no such pane" in r["error"] and "w9:p3" not in server.ENDING
