import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import server  # noqa: E402


def handler(listener_host, host_header, cookie=None, extra=None):
    h = server.Handler.__new__(server.Handler)
    h.server = SimpleNamespace(server_address=(listener_host, 8787))
    h.headers = {"Host": host_header, **({"Cookie": cookie} if cookie else {}), **(extra or {})}
    return h


@pytest.fixture
def modes(monkeypatch):
    def set_(auth_on, local_trusted):
        monkeypatch.setattr(server, "AUTH_ON", auth_on)
        monkeypatch.setattr(server, "LOCAL_TRUSTED", local_trusted)
    return set_


def test_plain_loopback_mode_is_unchanged(modes):
    modes(False, False)
    assert handler("127.0.0.1", "127.0.0.1:8787")._authed()
    assert handler("127.0.0.1", "localhost:8787")._host_ok()
    assert not handler("127.0.0.1", "evil.example:8787")._host_ok()          # DNS-rebinding guard


def test_network_listener_needs_a_login(modes):
    modes(True, True)
    h = handler("100.64.0.30", "100.64.0.30:8787")
    assert h._host_ok() and not h._authed()                                  # any tailnet name is fine, but a session is required


def test_trusted_loopback_listener_skips_password_but_keeps_host_guard(modes):
    modes(True, True)
    assert handler("127.0.0.1", "127.0.0.1:8787")._authed()
    assert handler("127.0.0.1", "localhost:8787")._host_ok()
    assert not handler("127.0.0.1", "evil.example:8787")._host_ok()          # rebinding still blocked on the local door


def test_forced_auth_disables_the_local_shortcut(modes):
    modes(True, False)                                                       # --auth: password everywhere, even on loopback
    assert not handler("127.0.0.1", "127.0.0.1:8787")._authed()


@pytest.mark.parametrize("extra", [
    {"X-Forwarded-For": "100.64.0.9"},
    {"x-forwarded-proto": "https"},
    {"X-Forwarded-Host": "hub.tailnet.ts.net"},
    {"Forwarded": "for=100.64.0.9;proto=https"},
    {"X-Real-IP": "100.64.0.9"},
])
def test_forwarded_requests_never_get_the_local_shortcut(modes, extra):
    modes(True, True)
    h = handler("127.0.0.1", "hub.tailnet.ts.net", extra=extra)             # Tailscale Serve proxies to loopback
    assert not h._local() and not h._authed()                                 # still needs the password
    assert h._host_ok()                                                       # tailnet host name is allowed behind the login


def test_direct_non_loopback_host_on_local_door_is_dns_rebinding(modes):
    modes(True, True)
    h = handler("127.0.0.1", "evil.example:8787")
    assert not h._local() and not h._host_ok()
    assert handler("127.0.0.1", "127.0.0.1:8787")._authed()


def test_absolute_form_host_header_with_loopback_listener(modes):
    modes(False, False)
    assert handler("127.0.0.1", "127.0.0.1:8787")._host_ok()
    assert not handler("127.0.0.1", "evil.example:8787")._host_ok()


# ---------- real HTTP through the handler in network mode ----------
import json  # noqa: E402
import threading  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

import beacon  # noqa: E402
import manager  # noqa: E402


class NetworkHandler(server.Handler):
    def _local_listener(self):             # behave as if the request arrived on the tailnet listener
        return False

    def _local(self):
        return False


def test_network_listener_over_real_http(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", True)
    monkeypatch.setattr(server, "LOCAL_TRUSTED", True)
    monkeypatch.setattr(server, "AGENT_KEY", "a" * 40)
    monkeypatch.setattr(server, "BEACON_KEY", "b" * 40)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    monkeypatch.setattr(server, "MACHINES", {})
    monkeypatch.setattr(server, "LEASE", manager.Lease())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), NetworkHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"

    def call(method, path, key=None, body=None, host="hub.tailnet.example"):
        headers = {"Content-Type": "application/json", "Host": host}
        if key:
            headers["Authorization"] = "Bearer " + key
        req = urllib.request.Request(base + path, method=method, headers=headers, data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    try:
        for path in ("/api/state", "/api/machines", "/api/git", "/api/controllers", "/api/audit"):
            assert call("GET", path) == 401, path                              # no login, no data
        assert call("GET", "/godview") == 200                                   # the God View address serves only the sign-in page (no token, no data)
        assert call("POST", "/api/action", body={"op": "send_prompt", "args": {}}) == 401
        pushed = beacon.collect("box", {}, snapshot={"panes": [], "workspaces": []}, reader=lambda p: "")
        assert call("POST", "/api/agent/machine", "b" * 40, pushed) == 200      # a beacon needs no cookie
        assert call("POST", "/api/agent/machine", "wrong", pushed) == 401
        assert call("POST", "/api/agent/claim", "b" * 40, {"name": "x"}) == 403 # push-only key cannot manage
        assert call("POST", "/api/agent/claim", "a" * 40, {"name": "x"}) == 200
        assert call("GET", "/agent.md") == 200                                  # the manual is public
    finally:
        srv.shutdown()
