"""Foundation resilience: atomic writes, health, bounded queues, action replay, live cwd checks and clear startup errors."""
import errno
import io
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import beacon  # noqa: E402
import manager  # noqa: E402
import server  # noqa: E402
import starts  # noqa: E402

A, B = "a" * 40, "b" * 40


class Req:
    client_address = ("127.0.0.1", 5555)
    headers = {"User-Agent": "TestAgent/1.0", "Referer": "http://127.0.0.1:8787/"}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    monkeypatch.setattr(server, "AGENT_KEY", A)
    monkeypatch.setattr(server, "BEACON_KEY", B)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "GIT_REMOTE", {})
    monkeypatch.setattr(server, "LEASE", manager.Lease())
    monkeypatch.setattr(server, "COMMANDS", {})
    monkeypatch.setattr(server, "PENDING", {})
    monkeypatch.setattr(server, "CMD_READY", {})
    monkeypatch.setattr(server, "ACT_SEEN", {})
    monkeypatch.setattr(server, "HEALTH", {"started": time.time(), "tasks": {}, "loop_errors": {}})
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, {"result": {"snapshot": {"panes": [], "workspaces": []}}}))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def call(base, method, path, key=None, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if token:
        headers["X-Herdr-Web"] = server.TOKEN if token is True else token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, method=method, headers=headers, data=data)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_atomic_write_replaces_content_with_mode_and_no_leftover_temps(tmp_path, monkeypatch):
    p = tmp_path / "nested" / "state.json"
    server.atomic_write_json(p, {"a": 1})
    assert json.loads(p.read_text()) == {"a": 1}
    assert [x.name for x in p.parent.iterdir()] == ["state.json"]

    server.atomic_write_text(p, "secret", mode=0o600)
    assert p.read_text() == "secret" and oct(p.stat().st_mode & 0o777) == "0o600"
    assert [x.name for x in p.parent.iterdir()] == ["state.json"]

    def write(i):
        server.atomic_write_json(p, {"i": i})
    threads = [threading.Thread(target=write, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert isinstance(json.loads(p.read_text()), dict)
    assert [x.name for x in p.parent.iterdir()] == ["state.json"]

    def refuse(a, b):
        raise OSError("replace failed")
    monkeypatch.setattr(server.os, "replace", refuse)
    with pytest.raises(OSError):
        server.atomic_write_text(p, "x")
    assert [x.name for x in p.parent.iterdir()] == ["state.json"]             # failed temp cleaned up


def test_health_tracks_failures_recovery_and_staleness(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(server, "HEALTH", {"started": now, "tasks": {}, "loop_errors": {}})
    rec = server.health_record("sample", True, now=now)
    assert rec["ok"] is True and rec["failures"] == 0 and rec["last_error"] is None
    assert server.health_snapshot(now)["ok"] is True

    server.health_record("sample", False, "herdr snapshot failed", now=now + 1)
    snap = server.health_snapshot(now + 2)
    assert not snap["ok"] and snap["tasks"]["sample"]["failures"] == 1
    assert any("sample" in p and "failed" in p for p in snap["problems"])

    server.health_record("sample", False, "still down", now=now + 3)
    assert server.health_snapshot(now + 4)["tasks"]["sample"]["failures"] == 2
    server.health_record("sample", True, now=now + 5)
    assert server.health_snapshot(now + 6)["ok"] is True
    assert server.health_snapshot(now + 6)["tasks"]["sample"]["failures"] == 0

    stale = now + 5 + server.HEALTH_MAX_AGE["sample"] + 1
    snap = server.health_snapshot(stale)
    assert not snap["ok"] and any("has not run" in p for p in snap["problems"])


def test_healthz_route_reports_ok_and_failures(hub):
    s, d = call(hub, "GET", "/healthz")
    assert s == 200 and d["ok"] is True and "sample" not in d["tasks"]
    server.health_record("sample", False, "boom", now=time.time())
    s, d = call(hub, "GET", "/healthz")
    assert s == 503 and d["ok"] is False and "sample" in "\n".join(d["problems"])


def test_audit_rotation_keeps_valid_lines_and_tail_reads_the_end(tmp_path, monkeypatch):
    path = tmp_path / "actions.log"
    monkeypatch.setattr(server, "AUDIT_FILE", path)
    monkeypatch.setattr(server, "AUDIT_MAX", 800)
    for i in range(40):
        server.audit("send_keys", {"pane": f"w1:p{i}", "keys": ["enter"]}, Req())
    raw = path.read_text().splitlines()
    recs = [json.loads(line) for line in raw]                                # rotation never leaves a torn line
    assert recs and recs[-1]["pane"] == "w1:p39" and len(raw) < 40
    assert [r["pane"] for r in server.audit_tail(3)] == ["w1:p37", "w1:p38", "w1:p39"]

    big = tmp_path / "big.log"
    monkeypatch.setattr(server, "AUDIT_FILE", big)
    with big.open("w") as f:
        for i in range(1500):
            f.write(json.dumps({"op": "x", "i": i, "pad": "p" * 100}) + "\n")
    assert [r["i"] for r in server.audit_tail(3)] == [1497, 1498, 1499]      # reads only the tail of a large log


def test_concurrent_audit_writes_never_interleave(tmp_path, monkeypatch):
    path = tmp_path / "actions.log"
    monkeypatch.setattr(server, "AUDIT_FILE", path)
    def write(n):
        for i in range(15):
            server.audit("send_keys", {"pane": f"w{n}:p{i}", "keys": ["esc"]}, Req())
    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    recs = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(recs) == 60


def test_enqueue_command_bounds_queue_and_cleans_up_waiters(hub, monkeypatch):
    monkeypatch.setattr(server, "CMD_QUEUE_MAX", 3)
    ids = [server.enqueue_command("box", "op", {"i": i}) for i in range(4)]
    q = server.COMMANDS["box"]
    assert len(q) == 3 and [c["args"]["i"] for c in q] == [1, 2, 3]
    dropped = server.PENDING[ids[0]]
    assert dropped["ok"] is False and "full" in dropped["result"] and dropped["event"].is_set()
    rec, still = server.await_command(ids[0], "box", 0.1)
    assert rec is dropped and still is False and ids[0] not in server.PENDING

    cid = ids[-1]
    rec, still = server.await_command(cid, "box", 0.01)
    assert rec is None and still is True and cid not in server.PENDING
    assert cid not in [c["id"] for c in server.COMMANDS["box"]]

    cid2 = server.enqueue_command("box", "ping", {})
    assert server.finish_command(cid2, True, "pong")
    rec, _ = server.await_command(cid2, "box", 1)
    assert rec["ok"] is True and rec["result"] == "pong" and cid2 not in server.PENDING


def test_enqueue_command_validates_size_shape_and_stale_entries(hub, monkeypatch):
    with pytest.raises(ValueError, match="too large"):
        server.enqueue_command("box", "op", {"text": "x" * server.CMD_ARGS_MAX})
    with pytest.raises(ValueError, match="object"):
        server.enqueue_command("box", "op", ["not", "a", "dict"])
    with pytest.raises(ValueError, match="serializable"):
        server.enqueue_command("box", "op", {"bad": object()})

    server.PENDING["old"] = {"event": threading.Event(), "ok": None, "result": "", "t": time.time() - 1000, "machine": "box"}
    server.COMMANDS["box"] = [{"id": "old", "op": "op", "args": {}, "t": 0}]
    cid = server.enqueue_command("box", "fresh", {})
    assert "old" not in server.PENDING and [c["id"] for c in server.COMMANDS["box"]] == [cid]


def test_local_send_prompt_is_idempotent_with_a_request_id(hub, monkeypatch):
    sent = []

    def fake_herdr(*args, **kwargs):
        if args[:2] == ("api", "snapshot"):
            return True, {"result": {"snapshot": {"panes": [], "workspaces": []}}}
        sent.append(args)
        return True, {"result": "ok"}

    monkeypatch.setattr(server, "herdr", fake_herdr)
    body = {"op": "send_prompt", "args": {"pane": "w1:p1", "text": "wrap up"}, "request_id": "task-1"}
    s1, d1 = call(hub, "POST", "/api/action", body=body, token=True)
    s2, d2 = call(hub, "POST", "/api/action", body=body, token=True)
    assert s1 == 200 and d1["ok"] and not d1.get("duplicate")
    assert s2 == 200 and d2["ok"] and d2["duplicate"] is True and d2["result"] == "already sent"
    assert sent == [("pane", "run", "w1:p1", "wrap up")]

    bad = dict(body, request_id="not a valid id")
    s3, d3 = call(hub, "POST", "/api/action", body=bad, token=True)
    assert s3 == 200 and not d3.get("duplicate") and len(sent) == 2           # an unusable id is ignored


def test_remote_send_prompt_replay_is_deduped(hub):
    snap = {"version": "0.9.3", "workspaces": [{"workspace_id": "w1", "label": "proj", "number": 1}],
            "panes": [{"pane_id": "w1:p1", "workspace_id": "w1", "agent": "opencode", "agent_status": "idle",
                       "cwd": "/srv/app", "terminal_title_stripped": "Fix it"}]}
    p = beacon.collect("box", {}, snapshot=snap, reader=lambda pane: "working", control=True, now=1000)
    assert call(hub, "POST", "/api/agent/machine", B, p)[0] == 200
    body = {"op": "send_prompt", "args": {"pane": "box/w1:p1", "text": "wrap up"}, "request_id": "remote-1"}
    out = {}
    t = threading.Thread(target=lambda: out.update(zip(("s", "r"), call(hub, "POST", "/api/action", body=body, token=True))))
    t.start()
    cmds = []
    for _ in range(80):
        cmds = call(hub, "GET", "/api/agent/commands?machine=box", B)[1]["commands"]
        if cmds:
            break
        time.sleep(0.05)
    assert len(cmds) == 1 and cmds[0]["op"] == "send_prompt" and cmds[0]["args"] == {"pane": "w1:p1", "text": "wrap up"}
    assert call(hub, "POST", "/api/agent/command-result", B, {"id": cmds[0]["id"], "ok": True, "result": "sent"})[0] == 200
    t.join(10)
    assert out["s"] == 200 and out["r"]["ok"] and not out["r"].get("duplicate")

    s, d = call(hub, "POST", "/api/action", body=body, token=True)
    assert s == 200 and d["duplicate"] is True
    assert call(hub, "GET", "/api/agent/commands?machine=box", B)[1]["commands"] == []      # nothing queued twice


def test_folders_of_prefers_live_and_reported_foreground_cwds(monkeypatch):
    snap = {"panes": [{"pane_id": "w1:p1", "workspace_id": "w1", "cwd": "/srv/app", "foreground_cwd": "/srv/app/sub"}],
            "workspaces": []}
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, {"result": {"snapshot": snap}}))
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": 1, "data": {"panes": [
        {"pane_id": "w1:p2", "workspace_id": "w1", "cwd": "/home/u/app", "foreground_cwd": "/home/u/app/live"}]}}})
    monkeypatch.setattr(server, "digest_now", lambda: {"agents": [], "counts": {}, "attention": []})
    assert server._folders_of("", ws="w1") == ["/srv/app/sub"]
    assert server._folders_of("box", ws="w1") == ["/home/u/app/live"]
    assert server._folders_of(None, pane="w1:p1") == ["/srv/app/sub"]
    assert server._folders_of(None, pane="box/w1:p2") == ["/home/u/app/live"]

    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "herdr not found"))
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "digest_now", lambda: {"agents": [
        {"id": "w1:p1", "cwd": "/old", "foreground_cwd": "/fg"},
        {"id": "box/w1:p2", "cwd": "/remote"}], "counts": {}, "attention": []})
    assert server._folders_of("", ws="w1") == ["/fg"]
    assert server._folders_of("box", ws="w1") == ["/remote"]
    assert server._folders_of(None, pane="w1:p1") == ["/fg"]


def test_protected_guards_look_at_the_live_foreground_folder(monkeypatch):
    snap = {"panes": [{"pane_id": "w1:p1", "workspace_id": "w1", "cwd": "/Users/l/safe", "foreground_cwd": "/Users/l/godView"}],
            "workspaces": []}
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, {"result": {"snapshot": snap}}))
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "digest_now", lambda: {"agents": [], "counts": {}, "attention": []})
    monkeypatch.setattr(server, "projects_now", lambda: [])
    monkeypatch.setattr(server, "project_exec", lambda *a, **k: pytest.fail("must not start"))
    monkeypatch.setattr(server, "LEDGER", starts.Ledger())
    monkeypatch.setattr(server, "LOOPS", {})
    with pytest.raises(starts.StartError, match="protected"):
        server.start_session("hermes-text", {"machine": "", "workspace": "w1"})
    with pytest.raises(starts.StartError, match="protected"):
        server.start_loop("hermes-text", {"pane": "w1:p1"})


def test_beacon_collects_and_cleans_foreground_cwd():
    snap = {"version": "0.9.3", "workspaces": [], "panes": [
        {"pane_id": "w1:p1", "workspace_id": "w1", "agent": "opencode", "agent_status": "idle",
         "cwd": "/srv/app", "foreground_cwd": "/srv/app/sub", "terminal_title_stripped": "t"},
        {"pane_id": "w1:p2", "workspace_id": "w1", "agent": "claude", "agent_status": "idle",
         "cwd": "/srv/other", "foreground_cwd": "", "terminal_title_stripped": "u"}]}
    p = beacon.collect("box", {}, snapshot=snap, reader=lambda pane: "x", now=1000)
    assert p["panes"][0]["foreground_cwd"] == "/srv/app/sub"
    assert p["panes"][1]["foreground_cwd"] == "/srv/other"                  # falls back to cwd
    dirty = dict(p, panes=[dict(p["panes"][0], foreground_cwd="f" * 400), dict(p["panes"][1]), p["panes"][0]])
    c = beacon.clean_machine(dirty)
    assert c["panes"][0]["foreground_cwd"] == "f" * 200 and c["panes"][1]["foreground_cwd"] == "/srv/other"


def test_read_json_rejects_negative_content_length():
    h = server.Handler.__new__(server.Handler)
    h.path = "/api/action"
    h.headers = {"Content-Length": "-5"}
    h.rfile = io.BytesIO(b"{}")
    h._too_big = 0
    assert server.Handler._read_json(h) is None


def test_login_slot_refuses_before_the_limiter_or_scrypt(monkeypatch):
    class Fake:
        path = "/login"
        client_address = ("127.0.0.1", 1)
        headers = {"Content-Length": "30"}
        rfile = io.BytesIO(b"password=whatever-1234567890")
        _check_password = server.Handler._check_password
        _device_ip = server.Handler._device_ip

        def _next_of(self, p):
            return ""

        def _login_page(self, code=200, error="", nxt=""):
            self.page = (code, error)
            return self.page

    class Lim:
        def __init__(self):
            self.ret, self.calls = (True, 0), []

        def check(self, *a):
            self.calls.append(a)
            return self.ret

    lim = Lim()
    monkeypatch.setattr(server, "LIMITER", lim)
    assert server.LOGIN_SLOTS.acquire(blocking=False)
    try:
        out = server.Handler._login(Fake())
        assert out[0] == 429 and "Another sign-in" in out[1] and lim.calls == []
    finally:
        server.LOGIN_SLOTS.release()

    lim.ret = (False, 30)
    verified = []
    monkeypatch.setattr(server.auth, "verify_password", lambda *a: verified.append(a))
    out = server.Handler._login(Fake())
    assert out[0] == 429 and "Try again" in out[1] and len(lim.calls) == 1 and verified == []


def test_bind_and_network_listener_report_clear_errors(monkeypatch, capsys):
    class InUse:
        def __init__(self, *a, **k):
            raise OSError(errno.EADDRINUSE, "Address already in use")

    class NoAddr:
        def __init__(self, *a, **k):
            raise OSError(errno.EADDRNOTAVAIL, "Can't assign requested address")

    monkeypatch.setattr(server, "HubServer", InUse)
    with pytest.raises(SystemExit) as e:
        server.bind_http("127.0.0.1", 8787)
    assert e.value.code == 1 and "already in use" in capsys.readouterr().err

    monkeypatch.setattr(server, "HubServer", NoAddr)
    with pytest.raises(SystemExit) as e:
        server.bind_http("100.64.0.9", 8787)
    assert e.value.code == 1 and "not an address" in capsys.readouterr().err

    monkeypatch.setattr(server, "HubServer", InUse)
    server.serve_network("100.64.0.9", 8787, retry_s=0.01)
    err = capsys.readouterr().err
    assert "already in use" in err and "Local access is unaffected" in err


def test_instance_lock_allows_one_hub_per_port(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    port = 59876
    first = server.instance_lock(port)
    assert first
    try:
        assert server.instance_lock(port) is False
    finally:
        first.close()
    again = server.instance_lock(port)
    assert again
    again.close()


def test_wall_marks_a_failed_local_snapshot_unavailable(monkeypatch):
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "digest_now", lambda: None)
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "down"))
    d = server.wall_payload()
    assert d["available"] is False and d["agents"] == []
    monkeypatch.setattr(server, "digest_now", lambda: {"agents": [], "counts": {}, "attention": []})
    assert server.wall_payload()["available"] is True


# ---- godctl retry/backoff, push/alert accounting, and gv state hygiene ----

import importlib.machinery  # noqa: E402
import importlib.util  # noqa: E402
import queue  # noqa: E402

import alerts  # noqa: E402
import godclient  # noqa: E402
import gvtools  # noqa: E402
import webpush  # noqa: E402


def _load_script(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ROOT = Path(__file__).resolve().parent.parent
godctl = _load_script("godctl_foundation_mod", ROOT / "godctl")
gv = _load_script("gv_foundation_mod", ROOT / "gv")


class Rng:
    def __init__(self, v):
        self.v = v

    def random(self):
        return self.v


def test_transient_god_errors_and_bounded_backoff():
    assert godctl.transient_god_error(godclient.GodError(0, "unreachable"))
    assert godctl.transient_god_error(godclient.GodError(429, "slow down"))
    assert godctl.transient_god_error(godclient.GodError(503, "down"))
    assert not godctl.transient_god_error(godclient.GodError(400, "bad"))
    assert not godctl.transient_god_error(godclient.GodError(401, "auth"))
    assert not godctl.transient_god_error(RuntimeError("not god"))

    assert godctl.backoff_delay(0, base=1.0, rng=Rng(0)) == 0.5
    assert godctl.backoff_delay(0, base=1.0, rng=Rng(1)) == 1.0
    assert godctl.backoff_delay(2, base=1.0, rng=Rng(1)) == 4.0
    assert godctl.backoff_delay(99, base=1.0, cap=30.0, rng=Rng(1)) == 30.0
    assert godctl.backoff_delay(-5, base=2.0, rng=Rng(0)) == 1.0


def test_retry_god_retries_only_transient_and_logs_recovery():
    calls, sleeps, logs = [], [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise godclient.GodError(503, "busy")
        return "ok"

    out = godctl.retry_god(flaky, what="push", attempts=4, base=1.0, cap=10.0,
                           log=logs.append, sleep=sleeps.append, rng=Rng(1))
    assert out == "ok" and len(calls) == 3 and sleeps == [1.0, 2.0]
    assert any("push: busy; retrying" in line for line in logs)
    assert logs[-1] == "push: recovered after 2 failed attempts"

    calls, sleeps = [], []
    def refused():
        calls.append(1)
        raise godclient.GodError(403, "no")
    with pytest.raises(godclient.GodError) as e:
        godctl.retry_god(refused, attempts=4, sleep=sleeps.append, rng=Rng(0))
    assert e.value.status == 403 and len(calls) == 1 and sleeps == []

    calls, sleeps = [], []
    def down():
        calls.append(1)
        raise godclient.GodError(0, "unreachable")
    with pytest.raises(godclient.GodError):
        godctl.retry_god(down, attempts=3, base=0.5, cap=4.0, sleep=sleeps.append, rng=Rng(0))
    assert len(calls) == 3 and sleeps == [0.25, 0.5]


def _sub():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": "https://web.push.apple.com/abc",
            "keys": {"p256dh": webpush._b64u_encode(pub), "auth": webpush._b64u_encode(os.urandom(16))}}


def test_webpush_failed_dispatch_releases_dedupe_and_blocked_key_is_stable(tmp_path):
    sub = _sub()
    t = [1000.0]
    status = [503, 201, 201]
    calls = []
    def transport(*a):
        calls.append(a[0])
        return status.pop(0) if status else 201
    wp = webpush.WebPush(tmp_path / "push.json", transport=transport, background=False,
                         clock=lambda: t[0], retries=0, sleep=lambda s: None)
    wp.subscribe(sub, now=1)
    assert wp.notify_blocked("w1:p1", now=1000) is False                  # delivery failed: slot must come back
    assert len(calls) == 1 and wp._seen == {} and wp._sent == []
    assert wp.notify_blocked("w1:p1", now=1000) is True                   # immediate retry is allowed
    assert len(calls) == 2 and wp.last["ok"] is True
    assert wp.notify_blocked("w1:p1", now=1010) is False                  # same blocked key even with a new now
    assert len(calls) == 2 and "blocked:w1:p1" in wp._seen
    t[0] += alerts.DEDUPE_S + 1
    assert wp.notify_blocked("w1:p1", now=t[0]) is True
    assert len(calls) == 3


def test_webpush_background_failure_accounting_and_queue_eviction(tmp_path):
    import threading
    sub = _sub()
    gate, calls = threading.Event(), []
    def transport(*a):
        calls.append(a[0])
        gate.wait(2)
        return 503 if len(calls) == 1 else 201
    wp = webpush.WebPush(tmp_path / "push.json", transport=transport, background=True, clock=lambda: 1000,
                         retries=0, sleep=lambda s: None)
    wp.subscribe(sub, now=1)
    assert wp.notify_blocked("w1:p1", now=1000) is True
    gate.set()
    for _ in range(200):
        if not wp._queued_tags:
            break
        threading.Event().wait(0.01)
    assert len(calls) == 1 and wp.last["ok"] is False
    assert "blocked:w1:p1" not in wp._seen and wp._sent == []
    assert wp.notify_blocked("w1:p1", now=1000) is True
    for _ in range(200):
        if len(calls) >= 2 and not wp._queued_tags:
            break
        threading.Event().wait(0.01)
    assert len(calls) == 2 and wp.last["ok"] is True

    qwp = webpush.WebPush(tmp_path / "push2.json", transport=lambda *a: 201, background=True, clock=lambda: 1000)
    qwp.subscribe(sub, now=1)
    qwp._queue = queue.Queue(maxsize=1)

    class Alive:
        def is_alive(self):
            return True
    qwp._worker = Alive()
    with qwp._lock:
        t1 = qwp._reserve_locked("event:a", 1000)
        assert qwp._enqueue_locked({"tag": "ta"}, 10, "high", 1000, token=t1)
        t2 = qwp._reserve_locked("event:b", 1001)
        assert qwp._enqueue_locked({"tag": "tb"}, 10, "high", 1001, token=t2)
    assert "event:a" not in qwp._seen and "event:b" in qwp._seen       # evicted item gave its slot back
    assert qwp._sent == [1001] and qwp._queued_tags == {"tb"}


def test_alert_failures_release_slots_and_config_write_is_atomic(tmp_path):
    import threading
    sent = []
    fail = [True]
    gate = threading.Event()
    def post(u, ti, tx):
        if fail[0]:
            gate.set()
            raise OSError("connection refused")
        sent.append(tx)
    a = alerts.Alerts(tmp_path / "alerts.json", post=post, clock=lambda: 1000, background=False)
    a.set(url="https://ntfy.sh/t")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["alerts.json"]
    assert a.notify("blocked", "w1:p1") is True and a.last["ok"] is False
    assert a._seen == {} and a._sent == []
    fail[0] = False
    assert a.notify("blocked", "w1:p1") is True and len(sent) == 1
    assert "w1:p1" in a._seen and len(a._sent) == 1
    assert a.notify("blocked", "w1:p1") is False                          # real delivery keeps dedupe

    fail[0], gate = [True], threading.Event()
    b = alerts.Alerts(tmp_path / "alerts2.json", post=post, clock=lambda: 1000, background=True)
    b.set(url="https://ntfy.sh/t")
    assert b.notify("blocked", "w2:p1") is True
    gate.wait(2)
    for _ in range(200):
        if b.last["ok"] is False and not b._seen:
            break
        threading.Event().wait(0.01)
    assert b.last["ok"] is False and b._seen == {} and b._sent == []


def test_gv_later_uses_stable_request_ids_and_retries_unreachable_tasks(monkeypatch, tmp_path):
    monkeypatch.setattr(gv.gvtools, "save_state", lambda st: True)
    monkeypatch.setattr(gv.gvtools, "STATE_FILE", str(tmp_path / "state.json"))

    app = gv.App.__new__(gv.App)
    app.lock, app.msg, app.hub_features = threading.Lock(), "", set()      # an older hub: gv sends them itself
    row = {"id": "w1:p1", "status": "idle", "view_only": False, "cwd": "/proj", "project": "proj",
           "tool": "claude", "title": "", "machine": "box", "since": 1}
    app.rows = [row]
    with gvtools.later_queue() as L:
        L["later"]["w1:p1"] = ["first", "second"]
        L["later_cwd"]["w1:p1"] = "/proj"
    app.later_sent = {}
    q = lambda: gvtools.later_read()

    class Hub:
        def __init__(self):
            self.calls, self.fail = [], gv.HubError("hub unreachable: refused", not_sent=True)

        def act(self, op, args, request_id=None):
            self.calls.append((op, args, request_id))
            if self.fail:
                raise self.fail
            return {"ok": True}
    app.hub = Hub()
    monkeypatch.setattr(gv, "later_owner", lambda: True)

    gv.App.send_later(app, 1000)
    assert app.hub.calls and app.hub.calls[0][0] == "send_prompt"
    first_id = app.hub.calls[0][2]
    assert first_id and "will retry" in app.msg
    assert q()["later"]["w1:p1"] == ["first", "second"]                  # certainly not sent: restored at the front
    assert q()["later_ids"]["w1:p1"][0] == first_id                      # same id, safe to retry
    assert q()["later_cwd"]["w1:p1"] == "/proj"

    app.hub.fail = None
    gv.App.send_later(app, 1000 + gvtools.LATER_GAP + 1)
    second = [c for c in app.hub.calls if c[0] == "send_prompt"][-1]
    assert second[1] == {"pane": "w1:p1", "text": "first"} and second[2] == first_id
    assert q()["later"]["w1:p1"] == ["second"] and len(q()["later_ids"]["w1:p1"]) == 1
    next_id = q()["later_ids"]["w1:p1"][0]
    assert next_id != first_id

    app.hub.fail = gv.HubError("hub unreachable: timed out")              # may have arrived: never sent again
    gv.App.send_later(app, 1000 + 2 * gvtools.LATER_GAP + 2)
    assert "w1:p1" not in q()["later"] and "may not have gone through" in app.msg

    gv.App.do_later(app, row, "third")
    gv.App.do_later(app, row, "fourth")
    assert q()["later"]["w1:p1"] == ["third", "fourth"]
    assert len(q()["later_ids"]["w1:p1"]) == 2
    gv.App.do_later(app, row, "clear")
    assert "w1:p1" not in q()["later"] and "w1:p1" not in q()["later_ids"]
    assert "w1:p1" not in q()["later_cwd"]


def test_two_gv_windows_never_lose_or_resend_later_tasks(tmp_path, monkeypatch):
    monkeypatch.setattr(gv.gvtools, "STATE_FILE", str(tmp_path / "state.json"))
    with gvtools.later_queue() as L:                                     # gv A sends X (takes it off the queue)
        L["later"]["s1"] = ["X"]
    with gvtools.later_queue() as L:
        L["later"]["s1"].pop(0)
    with gvtools.later_queue() as L:                                     # gv B queues Y for another session meanwhile
        L["later"].setdefault("s2", []).append("Y")
    assert gvtools.later_read()["later"] == {"s2": ["Y"]}                # X stays sent, Y stays queued
    st = {"later": {"s3": ["old"]}, "later_cwd": {"s3": "/p"}, "theme": "black"}
    assert gvtools.later_migrate(st) and st == {"theme": "black"}       # an older gv's queue moves over
    assert gvtools.later_read()["later"] == {"s2": ["Y"], "s3": ["old"]}


def test_gv_prunes_and_forgets_ended_session_state():
    state = {"hidden": ["a", "b"], "unhidden": ["b", "c"], "hidden_cwd": {"a": "/a", "b": "/b"},
             "later_cwd": {"a": "/a", "b": "/b"}, "later_ids": {"a": ["1"], "b": ["2"]},
             "later": {"a": ["task"], "b": ["task"], "c": []}, "opened": {"a": 1, "b": 2}}
    gv.prune_session_state(state, {"a", "c"})
    assert state == {"hidden": ["a"], "unhidden": ["c"], "hidden_cwd": {"a": "/a"},
                     "later_cwd": {"a": "/a"}, "later_ids": {"a": ["1"]},
                     "later": {"a": ["task"]}, "opened": {"a": 1}}
    gv.forget_session_state(state, "a")
    assert state == {"hidden": [], "unhidden": ["c"], "hidden_cwd": {}, "later_cwd": {},
                     "later_ids": {}, "later": {}, "opened": {}}


def test_what_waits_on_other_computers_shows_while_the_hubs_herdr_is_down(hub, monkeypatch):
    import beacon
    asks = {"sig": "a" * 12, "summary": ["$ npm test"], "options": ["Allow once", "Reject"], "selected": 0, "axis": "v", "agent": "claude"}
    far = beacon.clean_machine({"machine": "studio", "control": True, "workspaces": [{"workspace_id": "w1", "label": "shop", "number": 1}], "panes": [
        {"pane_id": "w1:p1", "workspace_id": "w1", "agent": "claude", "agent_status": "blocked", "cwd": "/home/me/shop", "prompt": asks}]})
    monkeypatch.setattr(server, "MACHINES", {"studio": {"t": time.time(), "data": far}})
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "no answer"))
    d = server.wall_payload()
    assert d["available"] is False                                  # still says so: nobody may think the hub's own agents ended
    assert [(a["id"], a["machine"], a["tool"], a["status"]) for a in d["agents"]] == [("studio/w1:p1", "studio", "claude", "blocked")]
    assert d["agents"][0]["needs_approval"]["sig"] == "a" * 12
    assert server.remote_prompts()["studio/w1:p1"]["options"] == ["Allow once", "Reject"]


def test_the_web_page_keeps_other_computers_and_names_who_waits():
    page = (Path(server.__file__).resolve().parent / "godview.html").read_text()
    assert "st0||(mc?S._st||{panes:[],workspaces:[]}:null)" in page and "herdr on the hub isn't answering" in page
    assert """<span class="onm">${esc(machineOf(p))} · ${esc(p.agent||'agent')}</span>""" in page


def test_gv_says_the_hubs_own_agents_are_missing_while_others_show():
    here = {"local_herdr": True}
    assert "herdr on box isn't answering" in gv.down_note([{"id": "studio/w1:p1"}], True, here, "box")
    assert gv.down_note([{"id": "w1:p1"}], False, here, "box") == ""                                    # all is well
    assert gv.down_note([], True, here, "box") == ""                                                    # the empty list has its own words
    assert gv.down_note([{"id": "studio/w1:p1"}], True, {"local_herdr": False}, "box") == ""            # a hub without herdr is fine


def test_gv_load_does_not_prune_sessions_when_the_wall_is_unavailable(monkeypatch):
    monkeypatch.setattr(gv.gvtools, "save_state", lambda st: True)
    monkeypatch.setattr(gv.gvtools, "write_status", lambda *a, **k: None)
    monkeypatch.setattr(gv.gvtools, "nudges_due", lambda *a, **k: [])

    class Hub:
        def __init__(self, available):
            self.available = available

        def get(self, path):
            if path == "/api/wall":
                agents = [{"id": "w1:p1", "tool": "claude", "status": "idle", "workspace": "box / proj",
                           "cwd": "/proj", "since_s": 5}] if self.available else []
                return {"available": self.available, "agents": agents}
            if path == "/api/machines":
                return {"local_name": "box", "local_herdr": True, "local_tools": {}, "machines": []}
            return {}

    class App:
        def pet_day(self, now):
            pass

        def watch_events(self, now):
            pass

        def later_drop(self, *a):
            pass

        def pet_award(self, *a, **k):
            pass

        def pet_watch(self, show):
            pass
    app = App()
    app.lock, app.rows, app.machines, app.controllers, app.err = threading.Lock(), [], {}, None, ""
    app.hub_name, app.cfg = "box", {**gv.DEFAULTS, "local": "box", "short": {}}
    app.renamed, app.ages, app.arrivals = {}, {}, {}
    app.last_load, app.first_load, app.unread, app.prev_status = 0, 0, set(), {}
    app.nudged, app.alert, app.seen_wait, app.cheer_until = {}, False, None, 0
    app.state = {"hidden": ["box/w9:p9"], "later": {"box/w9:p9": ["keep me"]},
                 "later_cwd": {"box/w9:p9": "/old"}, "later_ids": {"box/w9:p9": ["id"], "w1:p1": ["live"]},
                 "opened": {"box/w9:p9": 1}}
    app.hub = Hub(False)
    gv.App.load(app)
    assert app.state["later"]["box/w9:p9"] == ["keep me"]                 # no snapshot: nothing proves the session ended
    assert "box/w9:p9" in app.state["hidden"]

    app.hub = Hub(True)
    gv.App.load(app)
    assert app.state["later"]["box/w9:p9"] == ["keep me"]                 # missing, but not for long enough yet
    app.gone["box/w9:p9"] -= gv.GONE_GRACE_S
    gv.App.load(app)
    assert "box/w9:p9" not in app.state["later"] and "box/w9:p9" not in app.state["hidden"]
    assert "w1:p1" in app.state["later_ids"]                              # live session's state survives


def test_network_listener_waits_for_tailscale_after_a_reboot(monkeypatch, capsys):
    tries = []

    class LateAddr:
        def __init__(self, *a, **k):
            tries.append(1)
            if len(tries) < 3:                                       # Tailscale not up for the first two tries
                raise OSError(errno.EADDRNOTAVAIL, "Can't assign requested address")

        def serve_forever(self):
            pass
    monkeypatch.setattr(server, "HubServer", LateAddr)
    server.serve_network("100.64.0.9", 8787, retry_s=0.01)
    err = capsys.readouterr().err
    assert len(tries) == 3 and "waiting for 100.64.0.9" in err and "password required" in err


def test_herdr_is_started_in_one_place():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    direct = re.compile(r"""(?:run|Popen|check_output|call)\(\s*\[\s*["']herdr["']""")
    found = {f.name: len(direct.findall(f.read_text())) for f in [*root.glob("*.py"), root / "gv", root / "godctl"]}
    assert {k: v for k, v in found.items() if v} == {"gv": 1}            # that one is a small script gv runs on the other computer
