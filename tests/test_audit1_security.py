"""Audit 1: device addresses behind the proxy, second-yes on rules/reporters, pane reads, and app input validation."""
import json
import math
import threading
import time
import urllib.parse

import pytest

import appsync
import auth
import beacon
import joining
import prompts
import rules
import server
from test_auth import cookie_of, login, req, secured  # noqa: F401


PW = "test-password-123"
JSON = {"Content-Type": "application/json"}


def post(port, path, body, token=None, **headers):
    h = {**JSON, **headers, **({"Authorization": "Bearer " + token} if token else {})}
    st, hd, data = req(port, "POST", path, json.dumps(body), h)
    return st, hd, json.loads(data)


@pytest.fixture
def app_hub(secured, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "DEVICES", auth.Devices(tmp_path / "devices.json", server.AUTH_RECORD))
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    return secured


def sign_in(port, name="Test phone"):
    st, _, d = post(port, "/api/app/login", {"password": PW, "device": name})
    assert st == 200, d
    return d["token"], d["device"]["id"]


@pytest.fixture
def join_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr(server, "BEACON_KEY", "made-up-master")
    monkeypatch.setattr(server, "AUTH_ON", True)
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "JOIN_LIMIT", auth.LoginLimiter())
    monkeypatch.setattr(server, "JOIN_REPLAY", {})
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    monkeypatch.setattr(server.gitview, "machine_name", lambda: "homeserver")
    srv = server.HubServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], tmp_path
    srv.shutdown()
    srv.server_close()


def join_post(port, body, xff):
    st, _, raw = req(port, "POST", "/api/join", json.dumps(body), {**JSON, "X-Forwarded-For": xff})
    return st, json.loads(raw)


@pytest.fixture
def triage_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "herdr not found on PATH"))
    srv = server.HubServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def call(base, method, path, body=None, token=True):
    import urllib.error
    import urllib.request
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


# ---------- 1. rate limits and join replay use the device's own address ----------
def test_login_limiter_uses_the_forwarded_device_address_behind_the_proxy(secured):
    bad = urllib.parse.urlencode({"password": "wrong-wrong-wrong"})
    good = urllib.parse.urlencode({"password": PW})
    h1, h2 = {"X-Forwarded-For": "100.64.0.7"}, {"X-Forwarded-For": "100.64.0.8"}
    for _ in range(auth.MAX_FAILS):
        assert req(secured, "POST", "/login", bad, h1)[0] == 401
    assert req(secured, "POST", "/login", good, h1)[0] == 429
    assert req(secured, "POST", "/login", good, h2)[0] == 303               # one device's guesses never lock out another


def test_join_replay_and_limiter_use_the_forwarded_device_address(join_hub):
    port, data = join_hub
    code = joining.new_code(data)
    st, first = join_post(port, {"machine": "studio", "code": code}, "100.64.0.10")
    assert st == 200 and first["key"]
    assert join_post(port, {"machine": "studio", "code": code}, "100.64.0.10")[0] == 200       # lost reply, same device
    assert join_post(port, {"machine": "studio", "code": code}, "100.64.0.11")[0] == 401       # another address not replayed
    for _ in range(auth.MAX_FAILS):
        assert join_post(port, {"machine": "studio", "code": "AAAA-AAAA-AAAA"}, "100.64.0.12")[0] == 401
    code = joining.new_code(data)
    assert join_post(port, {"machine": "studio", "code": code}, "100.64.0.12")[0] == 429
    assert join_post(port, {"machine": "studio", "code": code}, "100.64.0.13")[0] == 200


# ---------- 2. risky prompts can't skip the second yes through rules or a reporter ----------
RISKY = {"summary": ["run: rm -rf build"], "options": ["Allow once", "Allow always", "Reject"], "selected": 0,
         "sig": "s1", "axis": "v", "agent": "claude"}


def test_rules_never_auto_allow_a_prompt_that_needs_a_second_yes():
    assert rules.requests_of(RISKY) == ["run: rm -rf build", "rm -rf build"]
    assert not rules.is_eligible(RISKY)
    assert rules.match([{"id": "r1", "project": "app", "request": "rm -rf build"}], "/work/app", RISKY) is None


@pytest.mark.parametrize("choice,args,allowed", [
    ("once", {}, False),
    ("once", {"sure": False}, False),
    ("once", {"sure": True}, True),
    ("reject", {}, True),
    ("option", {"index": 2}, True),                         # option 3 is Reject
])
def test_reporter_permission_answer_checks_the_second_yes(choice, args, allowed, monkeypatch):
    done = []
    monkeypatch.setattr(beacon, "answer_choice", lambda *a: done.append(a[3]) or (True, "ok"))
    monkeypatch.setattr(beacon, "answer_question", lambda *a, **k: done.append("question") or (True, "ok"))
    a = {"pane": "w1:p1", "choice": choice, "sig": "s1", **args}
    ok, said = beacon.execute({"op": "permission", "args": a}, runner=lambda *a, **k: (True, "ok"), prompt_of=lambda p: RISKY)
    assert ok is allowed
    if allowed:
        assert done == ["question" if choice == "option" else choice]
    else:
        assert "second yes" in said and done == []


def test_allow_all_refuses_risky_prompts_and_remote_yes_carries_sure(triage_hub, monkeypatch):
    import time
    risky = {**RISKY, "summary": ["Bash command", "rm -rf build"]}
    monkeypatch.setattr(server, "read_prompt", lambda p: risky)
    sent = []
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (sent.append(a) or True, ""))
    st, d = call(triage_hub, "POST", "/api/action", {"op": "permission_all", "args": {"items": [{"pane": "w1:p1", "sig": "s1"}]}})
    assert st == 409 and not d["ok"] and "answer it by itself" in d["result"]["failed"][0]["error"] and not sent
    now = time.time()
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": now, "data": {"control": True, "panes": [
        {"pane_id": "w1:p1", "agent_status": "blocked", "prompt": risky}]}}})
    queued = []
    monkeypatch.setattr(server, "enqueue_command", lambda m, op, a: queued.append((m, op, a)) or "c1")
    monkeypatch.setattr(server, "await_command", lambda *a: ({"ok": True, "result": "ok"}, False))
    assert call(triage_hub, "POST", "/api/action", {"op": "permission", "args": {"pane": "box/w1:p1", "choice": "once", "sig": "s1", "sure": True}})[0] == 200
    assert queued[-1][2]["sure"] is True
    assert call(triage_hub, "POST", "/api/action", {"op": "permission", "args": {"pane": "box/w1:p1", "choice": "reject", "sig": "s1", "sure": False}})[0] == 200
    assert "sure" not in queued[-1][2]


# ---------- 3. pane read validates its pane id and line count ----------
def test_pane_read_refuses_bad_ids_and_line_counts(triage_hub, monkeypatch):
    calls = []
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (calls.append(a) or True, "screen text"))
    for path in ("/api/pane/-rf/read", "/api/pane/w1:../read", "/api/pane/w1:p1/read?lines=abc", "/api/pane/w1:p1/read?lines=1e3"):
        st, d = call(triage_hub, "GET", path, token=False)
        assert st == 400, (path, st, d)
        assert not calls
    st, d = call(triage_hub, "GET", "/api/pane/w1%3Ap1/read?lines=10", token=False)
    assert st == 200 and d["text"] == "screen text" and calls == [("pane", "read", "w1:p1", "--source", "recent", "--lines", "10")]


# ---------- 9. app endpoints and shared state reject malformed values ----------
def test_app_live_refuses_bool_and_non_finite_began(app_hub):
    tok, _ = sign_in(app_hub)
    for bad in (True, False, "1", float("nan"), float("inf"), -float("inf")):
        st, _, d = post(app_hub, "/api/app/live", {"token": "aa" * 20, "env": "sandbox", "began": bad}, tok)
        assert st == 400 and not d["ok"], bad


def test_app_revoke_checks_device_id_type_and_length(app_hub):
    tok, _ = sign_in(app_hub)
    for bad in (["x"], 5, "", "x" * 201):
        st, _, d = post(app_hub, "/api/app/revoke", {"id": bad}, tok)
        assert st == 400 and not d["ok"], bad
    assert post(app_hub, "/api/app/revoke", {"id": None}, tok)[0] == 404
    assert post(app_hub, "/api/app/revoke", [1], tok)[0] == 400


def test_logout_clears_the_cookie_even_if_the_session_file_cannot_be_saved(secured, monkeypatch):
    h = login(secured)[1]
    ck = cookie_of(h)
    monkeypatch.setattr(server.SESSIONS, "revoke", lambda token: (_ for _ in ()).throw(OSError("disk full")))
    st, h2, _ = req(secured, "POST", "/logout", "", {"Cookie": ck, "X-Herdr-Web": server.TOKEN})
    assert st == 500 and "Max-Age=0" in h2.get("set-cookie", "")


def test_shared_rejects_malformed_times_and_typed_map(app_hub):
    s = appsync.Shared()
    for bad in (True, False, float("nan"), float("inf"), -1, "5"):
        with pytest.raises(appsync.SyncError):
            appsync._when(bad, 100)
    for bad in (True, float("nan"), float("inf"), -1, "5"):
        with pytest.raises(appsync.SyncError):
            s.merge({"cleared": bad}, "phone", 100)
    for bad in ({"a": True}, {"a": float("nan")}, {"a": float("inf")}, {"a": -1}, {"a": "5"}, {"a": 10 ** 400}):
        with pytest.raises(appsync.SyncError):
            s.merge({"drafts": {"a": "hi"}, "typed": bad}, "phone", 100)
    assert s.view()["drafts"] == {}
    s.merge({"drafts": {"a": "hi"}, "typed": "no"}, "phone", 100)           # old app: no per-device times, still fine
    assert s.view()["drafts"]["a"]["text"] == "hi"
    tok, _ = sign_in(app_hub)
    assert post(app_hub, "/api/shared", [1], tok)[0] == 400
    assert post(app_hub, "/api/app/sync", [1], tok)[0] == 400
