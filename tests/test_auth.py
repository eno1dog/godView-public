"""Tests for the optional password login (auth.py) and how server.py uses it."""
import http.client
import json
import os
import sys
import threading
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import auth  # noqa: E402
import server  # noqa: E402


# ---------- password hashing ----------
def test_hash_and_verify_roundtrip():
    rec = auth.hash_password("correct horse battery")
    assert auth.verify_password("correct horse battery", rec)
    assert not auth.verify_password("correct horse batterY", rec)
    assert not auth.verify_password("", rec)


def test_hash_is_salted_and_never_contains_the_password():
    a, b = auth.hash_password("same password 123"), auth.hash_password("same password 123")
    assert a["salt"] != b["salt"] and a["hash"] != b["hash"]
    assert "same password" not in json.dumps(a)


@pytest.mark.parametrize("bad", [{}, {"salt": "zz", "hash": "00", "n": 16384, "r": 8, "p": 1}, {"salt": "00", "hash": "00"}, None, "x"])
def test_verify_rejects_malformed_records(bad):
    assert auth.verify_password("anything", bad) is False


def test_record_file_is_owner_only(tmp_path):
    p = tmp_path / "sub" / "auth.json"
    auth.save_record(auth.hash_password("a long enough password"), p)
    assert (p.stat().st_mode & 0o777) == 0o600
    assert auth.load_record(p)["alg"] == ("scrypt" if hasattr(auth.hashlib, "scrypt") else "pbkdf2")
    assert auth.load_record(tmp_path / "missing.json") is None
    (tmp_path / "junk.json").write_text("{not json")
    assert auth.load_record(tmp_path / "junk.json") is None


# ---------- sessions ----------
def test_session_lifecycle():
    s = auth.Sessions(ttl=100)
    t = s.create(1000)
    assert len(t) >= 32 and s.valid(t, 1050)
    assert not s.valid(t, 1101)                       # expired
    assert not s.valid("guess", 1050) and not s.valid(None, 1050) and not s.valid("", 1050)
    t2 = s.create(2000); s.revoke(t2)
    assert not s.valid(t2, 2001)


def test_session_tokens_are_unique():
    s = auth.Sessions()
    assert len({s.create(0) for _ in range(50)}) == 50


# ---------- brute-force limiter ----------
def test_limiter_locks_after_repeated_failures_then_recovers():
    lim = auth.LoginLimiter()
    for i in range(auth.MAX_FAILS - 1):
        lim.fail("1.2.3.4", 100 + i)
        assert lim.check("1.2.3.4", 100 + i)[0]
    lim.fail("1.2.3.4", 110)
    ok, wait = lim.check("1.2.3.4", 111)
    assert not ok and 0 < wait <= auth.LOCK_S + 1
    assert lim.check("5.6.7.8", 111)[0]                # someone else is unaffected
    assert lim.check("1.2.3.4", 110 + auth.LOCK_S + 1)[0]


def test_limiter_success_clears_failures_and_old_failures_expire():
    lim = auth.LoginLimiter()
    for i in range(auth.MAX_FAILS - 1):
        lim.fail("a", i)
    lim.success("a")
    lim.fail("a", 10)
    assert lim.check("a", 11)[0]                       # counter was reset
    lim = auth.LoginLimiter()
    for i in range(auth.MAX_FAILS - 1):
        lim.fail("b", i)
    lim.fail("b", auth.WINDOW_S + 100)                 # earlier failures are outside the window
    assert lim.check("b", auth.WINDOW_S + 101)[0]


# ---------- start-up policy ----------
@pytest.mark.parametrize("bind", ["127.0.0.1", "localhost", "::1", "127.0.0.5"])
def test_loopback_needs_no_password_by_default(bind):
    assert auth.check_bind(bind, False, False) is None


@pytest.mark.parametrize("bind", ["0.0.0.0", "192.168.1.5", "100.64.0.9", "::", "myhost.example"])
def test_non_loopback_refuses_to_start_without_a_password(bind):
    assert "password" in auth.check_bind(bind, False, False)
    assert auth.check_bind(bind, False, True) is None


def test_auth_flag_requires_a_password_even_on_loopback():
    assert "password" in auth.check_bind("127.0.0.1", True, False)
    assert auth.check_bind("127.0.0.1", True, True) is None


def test_cookie_parsing():
    assert auth.session_from_cookie("a=1; hw_session=tok123; b=2") == "tok123"
    assert auth.session_from_cookie("hw_session=") in ("", None)
    assert auth.session_from_cookie(None) is None and auth.session_from_cookie("garbage;;") is None


# ---------- the real server, with login switched on ----------
@pytest.fixture
def secured(monkeypatch):
    rec = auth.hash_password("test-password-123")
    monkeypatch.setattr(server, "AUTH_ON", True)
    monkeypatch.setattr(server, "AUTH_RECORD", rec)
    monkeypatch.setattr(server, "SESSIONS", auth.Sessions())
    monkeypatch.setattr(server, "LIMITER", auth.LoginLimiter())
    monkeypatch.setattr(server.time, "sleep", lambda s: None)          # the wrong-password delay is not under test
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown(); srv.server_close()


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = dict(headers or {})
    if body is not None:
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read().decode()
    out = (r.status, dict((k.lower(), v) for k, v in r.getheaders()), data)
    c.close()
    return out


def login(port, pw="test-password-123"):
    return req(port, "POST", "/login", urllib.parse.urlencode({"password": pw}))


def cookie_of(headers):
    return headers["set-cookie"].split(";")[0]


def test_unauthenticated_requests_get_the_login_page_or_401(secured):
    st, _, body = req(secured, "GET", "/")
    assert st == 200 and "Sign in" in body and "__TOKEN__" not in body
    assert "herdr-token" not in body                                    # the action token is never given to strangers
    for path in ["/api/state", "/api/models", "/api/last", "/api/dirs?path=~", "/docs.html", "/api/pane/w1%3Ap1/read"]:
        assert req(secured, "GET", path)[0] == 401, path
    assert req(secured, "POST", "/api/action", "{}", {"Content-Type": "application/json"})[0] in (401, 403)


def test_wrong_password_is_refused_and_sets_no_cookie(secured):
    st, h, body = login(secured, "nope-nope-nope")
    assert st == 401 and "set-cookie" not in h and "Incorrect" in body


def test_login_grants_a_cookie_that_opens_the_app(secured):
    st, h, _ = login(secured)
    assert st == 303 and h["location"] == "/"
    ck = h["set-cookie"]
    assert "HttpOnly" in ck and "SameSite=Strict" in ck and "Path=/" in ck
    st, _, body = req(secured, "GET", "/", headers={"Cookie": cookie_of(h)})
    assert st == 200 and 'name="herdr-token"' in body and 'name="herdr-auth" content="1"' in body
    assert req(secured, "GET", "/api/models", headers={"Cookie": cookie_of(h)})[0] == 200
    assert req(secured, "GET", "/docs.html", headers={"Cookie": cookie_of(h)})[0] == 200


def test_forged_or_expired_cookie_is_refused(secured):
    assert req(secured, "GET", "/api/models", headers={"Cookie": "hw_session=forged"})[0] == 401
    h = login(secured)[1]
    server.SESSIONS.revoke(cookie_of(h).split("=", 1)[1])
    assert req(secured, "GET", "/api/models", headers={"Cookie": cookie_of(h)})[0] == 401


def test_logout_ends_the_session(secured):
    h = login(secured)[1]
    ck = cookie_of(h)
    tok = req(secured, "GET", "/", headers={"Cookie": ck})[2].split('name="herdr-token" content="')[1].split('"')[0]
    st, h2, _ = req(secured, "POST", "/logout", "", {"Cookie": ck, "X-Herdr-Web": tok})
    assert st == 200
    assert req(secured, "GET", "/api/models", headers={"Cookie": ck})[0] == 401


def test_actions_need_both_the_cookie_and_the_page_token(secured):
    h = login(secured)[1]
    ck = cookie_of(h)
    body = json.dumps({"op": "send_keys", "args": {"pane": "w1:p1", "keys": ["enter"]}})
    jh = {"Content-Type": "application/json"}
    assert req(secured, "POST", "/api/action", body, {**jh, "Cookie": ck})[0] == 403                          # no token
    assert req(secured, "POST", "/api/action", body, {**jh, "X-Herdr-Web": server.TOKEN})[0] in (401, 403)    # no cookie


def test_repeated_wrong_passwords_lock_the_address_out(secured):
    for _ in range(auth.MAX_FAILS):
        assert login(secured, "wrong-wrong-wrong")[0] == 401
    st, _, body = login(secured)                                         # even the right password is refused for a while
    assert st == 429 and "Try again" in body


def test_any_host_header_is_fine_once_login_is_required(secured):
    # With a password the loopback-only Host rule is replaced by the login itself (needed for Tailscale names).
    st, _, body = req(secured, "GET", "/", headers={"Host": "my-mac.tailnet.ts.net"})
    assert st == 200 and "Sign in" in body


def test_security_headers_present(secured):
    _, h, _ = req(secured, "GET", "/")
    assert h.get("x-content-type-options") == "nosniff" and h.get("referrer-policy") == "no-referrer"
    assert h.get("x-frame-options") == "SAMEORIGIN"


def test_god_view_shows_the_sign_in_page_and_returns_there_after_login(secured):
    st, _, body = req(secured, "GET", "/godview")
    assert st == 200 and "Sign in" in body and 'action="/login?next=/godview"' in body and "herdr-token" not in body
    st, h, _ = req(secured, "POST", "/login?next=/godview", urllib.parse.urlencode({"password": "test-password-123"}))
    assert st == 303 and h["location"] == "/godview"
    st, _, body = req(secured, "GET", "/godview", headers={"Cookie": cookie_of(h)})
    assert st == 200 and 'name="herdr-token"' in body                     # signed in: the real page


def test_login_redirect_target_is_limited_to_the_god_view(secured):
    for evil in ("https://evil.example", "//evil.example", "/api/state", "/godview/../x", ""):
        st, h, _ = req(secured, "POST", "/login?next=" + urllib.parse.quote(evil), urllib.parse.urlencode({"password": "test-password-123"}))
        assert st == 303 and h["location"] == "/", evil
    st, _, body = req(secured, "POST", "/login?next=/godview", urllib.parse.urlencode({"password": "wrong-wrong"}))
    assert st == 401 and 'action="/login?next=/godview"' in body           # a typo keeps the destination


def test_https_proxy_login_sets_a_secure_cookie(secured):
    st, h, _ = req(secured, "POST", "/login", urllib.parse.urlencode({"password": "test-password-123"}),
                   {"X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.9", "Host": "hub.tailnet.ts.net"})
    assert st == 303 and "Secure" in h["set-cookie"]
    ck = cookie_of(h)
    st, h2, _ = req(secured, "POST", "/logout", "", {"Cookie": ck, "X-Herdr-Web": server.TOKEN,
                                                      "X-Forwarded-Proto": "https"})
    assert st == 200 and "Secure" in h2["set-cookie"]
    st, h3, _ = req(secured, "GET", "/login", headers={"Forwarded": "for=100.64.0.9;proto=https"})
    assert st == 200
    st, h4, _ = req(secured, "POST", "/login?next=/godview", urllib.parse.urlencode({"password": "test-password-123"}),
                    {"Forwarded": "for=100.64.0.9;proto=https"})
    assert st == 303 and "Secure" in h4["set-cookie"]


def test_docs_page_is_behind_the_sign_in_and_returns_there_after_login(secured):
    st, _, body = req(secured, "GET", "/godview/docs")
    assert st == 200 and "Sign in" in body and 'action="/login?next=/godview/docs"' in body and "God View docs" not in body
    st, h, _ = req(secured, "POST", "/login?next=/godview/docs", urllib.parse.urlencode({"password": "test-password-123"}))
    assert st == 303 and h["location"] == "/godview/docs"
    st, _, body = req(secured, "GET", "/godview/docs", headers={"Cookie": cookie_of(h)})
    assert st == 200 and "<title>God View docs</title>" in body and "Command palette" in body


def _raw(port, path):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", path)
    r = c.getresponse()
    body = r.read()
    out = (r.status, {k.lower(): v for k, v in r.getheaders()}, body)
    c.close()
    return out


def test_icons_and_manifest_load_without_signing_in(secured):
    for path, ctype in (("/manifest.webmanifest", "application/manifest+json"), ("/manifest-pocket.webmanifest", "application/manifest+json"),
                        ("/icons/apple-touch-icon.png", "image/png"), ("/favicon.ico", "image/x-icon"), ("/icons/god.svg", "image/svg+xml")):
        st, h, body = _raw(secured, path)
        assert st == 200 and h["content-type"] == ctype and "max-age" in h["cache-control"] and body, path
    assert _raw(secured, "/icons/../server.py")[0] in (401, 404)                    # only the listed files are public
    assert _raw(secured, "/icons/")[0] == 401


# ---------- remembered devices ("keep me signed in") ----------
def test_remembered_session_is_hashed_on_disk_and_survives_a_restart(tmp_path):
    import time
    now = time.time()
    p = tmp_path / "conf" / "sessions.json"
    s = auth.Sessions(path=p)
    tok = s.create(now, remember=True)
    assert p.exists() and (p.stat().st_mode & 0o777) == 0o600
    raw = p.read_text()
    assert tok not in raw and len(json.loads(raw)["tokens"]) == 1
    again = auth.Sessions(path=p)
    assert again.valid(tok, now + 10)
    assert not again.valid("not-the-token", now + 10)


def test_short_sessions_are_never_written_to_disk(tmp_path):
    import time
    now = time.time()
    p = tmp_path / "sessions.json"
    s = auth.Sessions(path=p)
    tok = s.create(now, remember=False)
    assert s.valid(tok, now + 10) and not p.exists()
    assert not auth.Sessions(path=p).valid(tok, now + 10)


def test_remembered_session_slides_forward_while_used(tmp_path):
    p = tmp_path / "sessions.json"
    import time
    s = auth.Sessions(path=p)
    t0 = time.time()
    tok = s.create(t0, remember=True)
    first = json.loads(p.read_text())["tokens"]
    exp0 = next(iter(first.values()))["exp"]
    assert exp0 == pytest.approx(t0 + auth.REMEMBER_TTL)
    # an hour in: no rewrite yet (renewal happens at most once a day)
    assert s.valid(tok, t0 + 3600)
    assert next(iter(json.loads(p.read_text())["tokens"].values()))["exp"] == pytest.approx(exp0)
    # a day and change later: the device is used again and stays signed in longer
    later = t0 + auth.REMEMBER_TTL - 86400 * 5
    assert s.valid(tok, later)
    exp1 = next(iter(json.loads(p.read_text())["tokens"].values()))["exp"]
    assert exp1 > exp0 and exp1 == pytest.approx(later + auth.REMEMBER_TTL)
    assert auth.Sessions(path=p).valid(tok, later + 1)


def test_revoke_removes_the_remembered_session_from_disk(tmp_path):
    p = tmp_path / "sessions.json"
    import time
    now = time.time()
    s = auth.Sessions(path=p)
    a, b = s.create(now, remember=True), s.create(now, remember=True)
    s.revoke(a)
    assert len(json.loads(p.read_text())["tokens"]) == 1
    again = auth.Sessions(path=p)
    assert not again.valid(a, now + 10) and again.valid(b, now + 10)


def test_expired_and_corrupt_session_files_are_ignored(tmp_path):
    p = tmp_path / "sessions.json"
    p.write_text("{broken")
    s = auth.Sessions(path=p)
    assert s.create(1000, remember=False) and not s.valid("x", 1000)
    p.write_text(json.dumps({"tokens": {"0" * 64: {"exp": 1, "created": 0}, "short": {"exp": 9e12}}}))
    assert not auth.Sessions(path=p).valid("anything", 2)


def test_login_with_remember_sets_a_long_lived_cookie_that_outlasts_a_restart(secured, tmp_path, monkeypatch):
    p = tmp_path / "sessions.json"
    monkeypatch.setattr(server, "SESSIONS", auth.Sessions(path=p))
    st, h, _ = req(secured, "POST", "/login", urllib.parse.urlencode({"password": "test-password-123", "remember": "1"}))
    ck = h["set-cookie"]
    assert st == 303 and f"Max-Age={auth.REMEMBER_TTL}" in ck
    tok = cookie_of(h).split("=", 1)[1]
    assert p.exists() and tok not in p.read_text()
    assert req(secured, "GET", "/api/models", headers={"Cookie": cookie_of(h)})[0] == 200
    # a hub restart re-reads the saved sessions from disk: the phone stays signed in
    monkeypatch.setattr(server, "SESSIONS", auth.Sessions(path=p))
    assert req(secured, "GET", "/api/models", headers={"Cookie": cookie_of(h)})[0] == 200
    # signing out ends it for good, on disk too
    st, _, _ = req(secured, "POST", "/logout", "", {"Cookie": cookie_of(h), "X-Herdr-Web": server.TOKEN})
    assert st == 200
    assert req(secured, "GET", "/api/models", headers={"Cookie": cookie_of(h)})[0] == 401
    assert not auth.Sessions(path=p).valid(tok, __import__("time").time())


def test_login_without_remember_uses_a_short_in_memory_session(secured, tmp_path, monkeypatch):
    p = tmp_path / "sessions.json"
    monkeypatch.setattr(server, "SESSIONS", auth.Sessions(path=p))
    st, h, _ = login_unremembered(secured)
    assert st == 303 and f"Max-Age={auth.SESSION_TTL}" in h["set-cookie"] and not p.exists()
    assert req(secured, "GET", "/api/models", headers={"Cookie": cookie_of(h)})[0] == 200
    monkeypatch.setattr(server, "SESSIONS", auth.Sessions(path=p))
    assert req(secured, "GET", "/api/models", headers={"Cookie": cookie_of(h)})[0] == 401   # gone after a restart


def login_unremembered(port, pw="test-password-123"):
    return req(port, "POST", "/login", urllib.parse.urlencode({"password": pw, "remember": "0"}))


def test_pocket_page_is_behind_the_sign_in_and_returns_there_after_login(secured):
    st, _, body = req(secured, "GET", "/godview/pocket")
    assert st == 200 and "Sign in" in body and 'action="/login?next=/godview/pocket"' in body and "herdr-token" not in body
    st, h, _ = req(secured, "POST", "/login?next=/godview/pocket", urllib.parse.urlencode({"password": "test-password-123"}))
    assert st == 303 and h["location"] == "/godview/pocket"
    st, _, body = req(secured, "GET", "/godview/pocket", headers={"Cookie": cookie_of(h)})
    assert st == 200 and 'name="herdr-token"' in body and 'id="keys"' in body


def test_a_python_without_scrypt_still_hashes_and_checks_passwords(monkeypatch):
    monkeypatch.setattr(auth, "PBKDF2_ROUNDS", 1000)
    monkeypatch.delattr(auth.hashlib, "scrypt", raising=False)
    r = auth.hash_password("correct horse battery")
    assert r["alg"] == "pbkdf2" and "correct" not in str(r)
    assert auth.verify_password("correct horse battery", r) and not auth.verify_password("wrong horse battery", r)
    assert not auth.verify_password("x", {"alg": "scrypt", "salt": "00", "hash": "00", "n": 2, "r": 1, "p": 1})
