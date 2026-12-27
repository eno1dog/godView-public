import base64
import hashlib
import hmac
import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402
import webpush  # noqa: E402


def _decode(seg):
    return base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4))


def make_sub(path="/push/abc", host="https://web.push.apple.com"):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    sub = {"endpoint": f"{host}{path}",
           "keys": {"p256dh": webpush._b64u_encode(pub), "auth": webpush._b64u_encode(auth)}}
    return sub, key, auth


def public_bytes(key):
    from cryptography.hazmat.primitives import serialization
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def decrypt(body, ua_key, auth_secret):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand
    from cryptography.hazmat.primitives import hashes
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_pub = body[21:21 + idlen]
    ciphertext = body[21 + idlen:]
    assert rs == webpush.RECORD_SIZE and idlen == 65 and as_pub[0] == 4
    ua_pub = public_bytes(ua_key)
    as_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub)
    shared = ua_key.exchange(ec.ECDH(), as_key)
    prk_key = hmac.new(auth_secret, shared, hashlib.sha256).digest()
    ikm = HKDFExpand(algorithm=hashes.SHA256(), length=32, info=b"WebPush: info\x00" + ua_pub + as_pub).derive(prk_key)
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    cek = HKDFExpand(algorithm=hashes.SHA256(), length=16, info=b"Content-Encoding: aes128gcm\x00").derive(prk)
    nonce = HKDFExpand(algorithm=hashes.SHA256(), length=12, info=b"Content-Encoding: nonce\x00").derive(prk)
    plain = AESGCM(cek).decrypt(nonce, ciphertext, None)
    assert plain[-1:] == b"\x02"
    return plain[:-1]


def test_cryptography_is_optional_and_lazy(tmp_path, monkeypatch):
    wp = webpush.WebPush(tmp_path / "push.json", transport=lambda *a: 201, background=False)
    def missing():
        raise webpush.PushError("web push needs Python's cryptography package (install it with: pip install cryptography)")
    monkeypatch.setattr(webpush, "_crypto", missing)
    out = wp.public()
    assert out["available"] is False and out["public_key"] is None and "cryptography" in out["error"]
    with pytest.raises(webpush.PushError):
        wp.subscribe({"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": "x", "auth": "y"}})
    with pytest.raises(webpush.PushError):
        wp.test()
    assert wp.notify_blocked("w1:p1", name="x") is False
    assert not (tmp_path / "push.json").exists()


def test_public_state_vapid_key_and_subscription_validation(tmp_path):
    wp = webpush.WebPush(tmp_path / "push.json", transport=lambda *a: 201, background=False)
    out = wp.public()
    assert out["available"] and out["public_key"] and not out["enabled"] and out["count"] == 0
    assert oct((tmp_path / "push.json").stat().st_mode)[-3:] == "600"
    assert wp.public()["public_key"] == out["public_key"]                      # stable across calls/restarts
    assert webpush.WebPush(tmp_path / "push.json").public()["public_key"] == out["public_key"]

    sub, _, _ = make_sub()
    good = [sub,
            make_sub(host="https://fcm.googleapis.com")[0],
            make_sub(host="https://updates.push.services.mozilla.com")[0],
            make_sub(host="https://wns2-bl2p.notify.windows.com")[0]]
    for bad in [None, {}, {"endpoint": "http://web.push.apple.com/x", "keys": sub["keys"]},
                {"endpoint": "https://localhost/x", "keys": sub["keys"]},
                {"endpoint": "https://user:pw@web.push.apple.com/x", "keys": sub["keys"]},
                {"endpoint": "https://web.push.apple.com:8443/x", "keys": sub["keys"]},
                {"endpoint": "https://web.push.apple.com:bad/x", "keys": sub["keys"]},
                {"endpoint": "https://example.com/x", "keys": sub["keys"]},
                {"endpoint": sub["endpoint"], "keys": {}},
                {"endpoint": sub["endpoint"], "keys": {"p256dh": "AAAA", "auth": sub["keys"]["auth"]}},
                {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["keys"]["p256dh"], "auth": "AAAA"}}]:
        with pytest.raises(webpush.PushError):
            wp.subscribe(bad)
    bad_point = webpush._b64u_encode(b"\x04" + b"\x00" * 64)
    with pytest.raises(webpush.PushError):
        wp.subscribe({"endpoint": sub["endpoint"], "keys": {"p256dh": bad_point, "auth": sub["keys"]["auth"]}})

    st = wp.subscribe(sub, now=100)
    assert st["count"] == 1 and st["enabled"]
    assert wp.subscribe(sub, now=200)["count"] == 1                            # same endpoint updates, no duplicate
    assert sub["endpoint"] not in json.dumps(st) and sub["keys"]["p256dh"] not in json.dumps(st)
    saved = json.loads((tmp_path / "push.json").read_text())
    assert saved["subscriptions"][0]["endpoint"] == sub["endpoint"]
    assert oct((tmp_path / "push.json").stat().st_mode)[-3:] == "600"
    st = wp.unsubscribe(sub["endpoint"])
    assert st["count"] == 0 and not st["enabled"]
    with pytest.raises(webpush.PushError):
        wp.unsubscribe("")


def test_aes128gcm_encryption_and_vapid_jwt_are_standard(tmp_path):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    sub, ua_key, auth_secret = make_sub()
    sent = {}
    def transport(endpoint, body, headers):
        sent.update(endpoint=endpoint, body=body, headers=headers)
        return 201
    wp = webpush.WebPush(tmp_path / "push.json", transport=transport, background=False,
                         clock=lambda: 1700000000, subject="mailto:me@example.com")
    wp.subscribe(sub, now=1)
    res = wp.test()
    assert res["sent"] == 1 and res["failed"] == 0 and res["total"] == 1
    headers = sent["headers"]
    assert headers["Content-Encoding"] == "aes128gcm"
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["TTL"] == str(webpush.TTL_S) and headers["Urgency"] == "high"
    payload = json.loads(decrypt(sent["body"], ua_key, auth_secret))
    assert payload["title"] == "God View" and "connected" in payload["body"] and payload["url"] == "/godview"

    auth = headers["Authorization"]
    assert auth.startswith("vapid t=") and ", k=" in auth
    jwt, k = auth[len("vapid t="):].split(", k=")
    h, c, sig = jwt.split(".")
    assert json.loads(_decode(h)) == {"typ": "JWT", "alg": "ES256"}
    claims = json.loads(_decode(c))
    assert claims == {"aud": "https://web.push.apple.com", "exp": 1700000000 + webpush.VAPID_TTL_S, "sub": "mailto:me@example.com"}
    raw_sig = _decode(sig)
    assert len(raw_sig) == 64
    der = encode_dss_signature(int.from_bytes(raw_sig[:32], "big"), int.from_bytes(raw_sig[32:], "big"))
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _decode(k))
    pub.verify(der, f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))            # raises if invalid


def test_legacy_localhost_vapid_subject_is_migrated(tmp_path):
    path = tmp_path / "push.json"
    sub, _, _ = make_sub()
    wp = webpush.WebPush(path, transport=lambda *a: 201, background=False)
    wp.subscribe(sub, now=1)
    saved = json.loads(path.read_text())
    saved["vapid"]["subject"] = "mailto:godview@localhost"
    path.write_text(json.dumps(saved))
    sent = {}
    wp2 = webpush.WebPush(path, transport=lambda ep, b, h: sent.update(headers=h) or 201,
                          background=False, clock=lambda: 1700000000)
    assert wp2.test()["sent"] == 1
    jwt = sent["headers"]["Authorization"][len("vapid t="):].split(", k=")[0]
    claims = json.loads(_decode(jwt.split(".")[1]))
    assert claims["sub"] == webpush.DEFAULT_SUBJECT == "mailto:godview@example.com"
    assert json.loads(path.read_text())["vapid"]["subject"] == webpush.DEFAULT_SUBJECT


def test_blocked_payload_is_generic_and_dead_subscriptions_are_removed(tmp_path):
    good, ua_key, auth_secret = make_sub(path="/good")
    dead, _, _ = make_sub(path="/dead")
    calls = []
    def transport(endpoint, body, headers):
        calls.append((endpoint, body, headers))
        return 410 if endpoint.endswith("/dead") else 201
    wp = webpush.WebPush(tmp_path / "push.json", transport=transport, background=False, clock=lambda: 1000)
    wp.subscribe(good, now=1)
    wp.subscribe(dead, now=1)
    assert wp.notify_blocked("mac/w1:p1", name="Fix the bug", workspace="mac", machine="mac", now=1000) is True
    assert len(calls) == 2
    good_call = next(x for x in calls if x[0].endswith("/good"))
    payload = json.loads(decrypt(good_call[1], ua_key, auth_secret))
    assert payload["title"] == "Approval needed"
    assert payload["body"] == "Fix the bug · mac is waiting on you"
    assert payload["pane"] == "mac/w1:p1"
    assert payload["url"] == "/godview#sel=" + urllib.parse.quote("mac/w1:p1", safe="")
    assert "prompt" not in json.dumps(payload).lower()
    out = wp.public()
    assert out["count"] == 1 and out["enabled"] and out["last"]["ok"] is True
    assert wp.last["sent"] == 1 and wp.last["failed"] == 0 and wp.last["dead"] == 1
    assert json.loads((tmp_path / "push.json").read_text())["subscriptions"][0]["endpoint"] == good["endpoint"]

    # all dead: removed and reported, and test() fails cleanly without raising over the network
    wp2 = webpush.WebPush(tmp_path / "push2.json", transport=lambda *a: 404, background=False)
    wp2.subscribe(dead, now=1)
    assert wp2.notify_blocked("w1:p1") is False
    assert wp2.public()["count"] == 0
    with pytest.raises(webpush.PushError):
        wp2.test()


def test_blocked_push_payload_never_includes_prompt_text_and_bounds_names():
    p = webpush.blocked_payload("w1:p1", name="secret prompt text " * 10, workspace="proj", machine="box", now=10)
    assert p["title"] == "Approval needed" and p["pane"] == "w1:p1" and p["tag"] == "blocked:w1:p1"
    assert len(p["body"]) < 200 and "proj" in p["body"] and "box" in p["body"] and "waiting on you" in p["body"]


def test_quiet_pauses_real_pushes_but_not_tests_and_persists(tmp_path):
    sub, _, _ = make_sub()
    sent = []
    wp = webpush.WebPush(tmp_path / "push.json", transport=lambda ep, b, h: sent.append(ep) or 201,
                         background=False, clock=lambda: 1000)
    wp.subscribe(sub, now=1)
    st = wp.set_quiet(60, now=1000)
    assert st["quiet_left_s"] == 3600 and st["quiet_until"] == 4600
    assert wp.notify_blocked("w1:p1", name="x", now=1000) is False and not sent
    assert wp.notify_event("loop", "abc", name="x", now=1001) is False and not sent
    assert wp.test()["sent"] == 1 and len(sent) == 1                    # test notification still arrives
    again = webpush.WebPush(tmp_path / "push.json", transport=lambda *a: 201, background=False, clock=lambda: 1000)
    assert again.public()["quiet_left_s"] == 3600                      # reloaded from disk
    assert again.set_quiet(0, now=1000)["quiet_left_s"] == 0
    assert again.notify_blocked("w1:p1", name="x", now=1000) is True


class FakePush:
    def __init__(self):
        self.calls = []
    def notify_blocked(self, key, **kw):
        self.calls.append((key, kw))


def test_blocked_transition_pushes_immediately_once_per_wait(monkeypatch):
    fake = FakePush()
    monkeypatch.setattr(server, "PUSH", fake)
    monkeypatch.setattr(server, "BLOCKED_SINCE", {})
    ev = lambda f, t: [{"pane": "w1:p1", "from": f, "to": t, "title": "Fix it", "workspace": "proj"}]  # noqa: E731
    local = server.gitview.machine_name()
    server.alert_events(ev("working", "blocked"), "", now=1000)
    assert fake.calls == [("w1:p1", {"name": "Fix it", "workspace": "proj", "machine": local, "now": 1000})]
    server.alert_events(ev("blocked", "blocked"), "", now=1001)                # repeated polling: no second push
    server.alert_events(ev("blocked", "blocked"), "", now=1002)
    assert len(fake.calls) == 1
    server.alert_events(ev("blocked", "working"), "", now=1003)                # answered...
    server.alert_events(ev("working", "blocked"), "", now=1004)                # ...and asks again later: new wait, new push
    assert len(fake.calls) == 2 and fake.calls[1][1]["now"] == 1004
    fake.calls.clear()
    server.alert_events([{"pane": "w2:p1", "from": "working", "to": "blocked", "title": "Remote job", "workspace": "studio"}], "studio", now=2000)
    assert fake.calls == [("studio/w2:p1", {"name": "Remote job", "workspace": "studio", "machine": "studio", "now": 2000})]


# ---------- HTTP routes through the real hub ----------
@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    sent = []
    push = webpush.WebPush(tmp_path / "push.json", transport=lambda ep, b, h: sent.append((ep, b, h)) or 201, background=False)
    monkeypatch.setattr(server, "PUSH", push)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", sent, push
    srv.shutdown()


def call(base, method, path, body=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(base + path, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    def _body(raw, headers):
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            return raw.decode("utf-8", "replace")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            hs = {k.lower(): v for k, v in r.getheaders()}
            return r.status, _body(r.read(), hs), hs
    except urllib.error.HTTPError as e:
        hs = {k.lower(): v for k, v in e.getheaders()}
        return e.code, _body(e.read(), hs), hs


def test_push_routes_need_the_page_token_validate_and_test(hub):
    base, sent, push = hub
    st, d, _ = call(base, "GET", "/api/push")
    assert st == 200 and d["available"] and d["public_key"] and d["count"] == 0
    sub, ua_key, auth_secret = make_sub()
    assert call(base, "POST", "/api/push/subscribe", {"subscription": sub})[0] == 403
    tok = {"X-Herdr-Web": server.TOKEN}
    st, d, _ = call(base, "POST", "/api/push/subscribe", {"subscription": sub}, tok)
    assert st == 200 and d["ok"] and d["count"] == 1 and d["enabled"] and sub["endpoint"] not in json.dumps(d)
    st, d, _ = call(base, "POST", "/api/push/subscribe", {"subscription": {"endpoint": "http://127.0.0.1/x", "keys": sub["keys"]}}, tok)
    assert st == 400 and "https" in d["error"]
    st, d, _ = call(base, "POST", "/api/push/test", {}, tok)
    assert st == 200 and d["ok"] and d["sent"] == 1 and len(sent) == 1
    payload = json.loads(decrypt(sent[0][1], ua_key, auth_secret))
    assert payload["title"] == "God View" and payload["url"] == "/godview"
    st, d, _ = call(base, "POST", "/api/push/unsubscribe", {}, tok)
    assert st == 400
    st, d, _ = call(base, "POST", "/api/push/unsubscribe", {"endpoint": sub["endpoint"]}, tok)
    assert st == 200 and d["count"] == 0 and not d["enabled"]
    st, d, _ = call(base, "POST", "/api/push/test", {}, tok)
    assert st == 400 and "subscribed" in d["error"]
    log = (Path(server.AUDIT_FILE)).read_text()
    assert "push_config" in log and sub["endpoint"] not in log


def test_service_worker_is_public_uncached_and_push_only(hub):
    base, _, _ = hub
    for path in ("/api/push", "/sw.js"):
        st, _, headers = call(base, "GET", path)
        assert st == 200, path
    st, _, h = call(base, "GET", "/sw.js")
    assert h["content-type"] == "application/javascript" and h["cache-control"] == "no-cache"
    sw = (Path(__file__).resolve().parent.parent / "sw.js").read_text()
    assert "addEventListener('push'" in sw and "notificationclick" in sw
    assert "addEventListener('fetch'" not in sw and "caches" not in sw and "importScripts" not in sw


def test_godview_wires_push_install_guidance_and_deep_links():
    root = Path(__file__).resolve().parent.parent
    html = (root / "godview.html").read_text()
    for needle in ("navigator.serviceWorker.register('/sw.js'", "PushManager", "Add to Home Screen",
                   "gv-open", "PENDING_SEL", "/api/push/subscribe", "/api/push/test", "/api/push/unsubscribe",
                   "/api/push/config", "data-push-ev", "push-remove-all", "gv-close", "that agent is gone",
                   "enable phone push", "tailscale serve"):
        assert needle in html, needle
    sw = (root / "sw.js").read_text()
    assert "gv-close" in sw and "view: data.view" in sw and "event: data.event" in sw
    godctl = (root / "godctl").read_text()
    assert "webpush.py" in godctl and "sw.js" in godctl
    assert "push.json" in (root / ".gitignore").read_text()
    assert (root / "webpush.py").exists() and (root / "sw.js").exists()


def test_event_payloads_preferences_and_delivery_options(tmp_path):
    sub, ua_key, auth_secret = make_sub()
    calls = []
    def transport(endpoint, body, headers):
        calls.append((body, headers))
        return 201
    wp = webpush.WebPush(tmp_path / "push.json", transport=transport, background=False,
                         clock=lambda: 1000, sleep=lambda s: None)
    wp.subscribe(sub, now=1)
    st = wp.public()
    assert "blocked" in st["events"] and "idea" not in st["events"]
    assert set(st["event_options"]) == set(webpush.EVENTS) and st["events"] == list(webpush.DEFAULT_EVENTS)

    assert wp.notify_event("loop", "abc:loop_stopped", name="abc", detail="stopped: round limit reached",
                           pane="w1:p1", now=1000) is True
    payload = json.loads(decrypt(calls[-1][0], ua_key, auth_secret))
    assert payload["event"] == "loop" and payload["title"] == "Loop stopped"
    assert payload["body"] == "abc: round limit reached" and payload["url"] == "/godview#sel=w1%3Ap1"
    assert calls[-1][1]["Urgency"] == "high" and calls[-1][1]["TTL"] == str(webpush.EVENT_DELIVERY["loop"][0])

    assert wp.notify_event("review", "built:i1", name="Add dark mode", workspace="desk", now=1001) is True
    payload = json.loads(decrypt(calls[-1][0], ua_key, auth_secret))
    assert payload["title"] == "Ready to review" and payload["view"] == "inbox"
    assert payload["url"] == "/godview#inbox" and payload["body"] == "Add dark mode · desk is ready to review"
    assert calls[-1][1]["Urgency"] == "normal" and calls[-1][1]["TTL"] == str(webpush.EVENT_DELIVERY["review"][0])

    assert wp.notify_event("computer", "silent:vm", name="vm", detail="vm has not reported for 6 min.",
                           now=1002) is True
    payload = json.loads(decrypt(calls[-1][0], ua_key, auth_secret))
    assert payload["title"] == "Computer offline" and payload["view"] == "changes" and payload["url"] == "/godview#changes"
    assert wp.notify_event("computer", "back:vm", name="vm", detail="vm is reporting again.", now=2003) is True
    assert json.loads(decrypt(calls[-1][0], ua_key, auth_secret))["title"] == "Computer back online"
    assert wp.notify_event("service", "svc:vm/VPN:bad", detail="VPN on vm: needs sign-in", now=2004) is True
    assert json.loads(decrypt(calls[-1][0], ua_key, auth_secret))["title"] == "Service needs attention"
    assert wp.notify_event("service", "svc:vm/VPN:ok", detail="VPN on vm is fine again.", now=2005) is True
    assert json.loads(decrypt(calls[-1][0], ua_key, auth_secret))["title"] == "Service is fine again"

    n = len(calls)
    assert wp.notify_event("idea", "ideas:p:1", detail="2 new ideas", now=2006) is False and len(calls) == n
    st = wp.set_events(["idea", "loop", "bogus"])
    assert st["events"] == ["loop", "idea"] and json.loads((tmp_path / "push.json").read_text())["events"] == ["loop", "idea"]
    assert wp.notify_event("blocked", "w1:p1", name="x", now=2007) is False                # disabled event
    assert wp.notify_event("idea", "ideas:p:1", detail="2 new ideas", workspace="desk", now=2008) is True
    payload = json.loads(decrypt(calls[-1][0], ua_key, auth_secret))
    assert payload["title"] == "New ideas" and calls[-1][1]["Urgency"] == "low"


def test_push_dedupe_and_hourly_cap(tmp_path):
    sub, _, _ = make_sub()
    t = [1000.0]
    wp = webpush.WebPush(tmp_path / "push.json", transport=lambda *a: 201, background=False,
                         clock=lambda: t[0], sleep=lambda s: None)
    wp.subscribe(sub, now=1)
    assert wp.notify_event("loop", "same", detail="stopped: x") is True
    assert wp.notify_event("loop", "same", detail="stopped: x") is False                   # same event inside 10 minutes
    t[0] += 601
    assert wp.notify_event("loop", "same", detail="stopped: x") is True
    sent = 0
    for i in range(30):
        t[0] += 1
        sent += bool(wp.notify_event("loop", f"k{i}", detail="paused: y"))
    assert sent <= 20 and len(wp._sent) <= 20                                              # hourly cap shared with text alerts


def test_retries_transient_failures_and_caches_vapid_jwt(tmp_path):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import hashes
    sub1, _, _ = make_sub(path="/one")
    sub2, _, _ = make_sub(path="/two")
    statuses = [503, 201]
    calls, delays, auths = [], [], []
    def transport(endpoint, body, headers):
        calls.append(endpoint)
        auths.append(headers["Authorization"])
        return statuses.pop(0) if statuses else 201
    t = [1700000000]
    wp = webpush.WebPush(tmp_path / "push.json", transport=transport, background=False, clock=lambda: t[0],
                         retries=2, backoff=(0.5, 1.5), sleep=delays.append)
    wp.subscribe(sub1, now=1)
    assert wp.test()["sent"] == 1 and len(calls) == 2 and delays == [0.5]                   # 503 retried, then sent
    calls.clear(); delays.clear(); auths.clear()
    statuses[:] = [500, 502, 503]
    wp._retries = 2
    wp.notify_event("loop", "retry", detail="stopped: x", now=t[0])
    assert len(calls) == 3 and delays == [0.5, 1.5] and wp.last["ok"] is False             # bounded: one try + two retries
    calls.clear(); delays.clear(); auths.clear()
    statuses.clear()
    wp._retries = 2
    wp.subscribe(sub2, now=2)
    assert wp.notify_event("loop", "cached", detail="paused: y", now=t[0]) is True
    assert len(calls) == 2 and len(set(auths)) == 1                                        # one JWT reused for both phones
    old_auth = auths[0]
    calls.clear(); auths.clear()
    t[0] += webpush.VAPID_TTL_S + 1
    wp.notify_event("loop", "new-token", detail="paused: y", now=t[0])
    assert len(auths) == 2 and all(a != old_auth for a in auths)                           # renewed once near expiry
    assert len(set(auths)) == 1
    jwt = auths[0][len("vapid t="):].split(", k=")[0]
    claims = json.loads(_decode(jwt.split(".")[1]))
    assert claims["exp"] == t[0] + webpush.VAPID_TTL_S


def test_worker_queue_and_no_disk_write_for_successful_send(tmp_path):
    sub, _, _ = make_sub()
    done = threading.Event()
    calls, lock = [], threading.Lock()
    def transport(endpoint, body, headers):
        with lock:
            calls.append(endpoint)
            if len(calls) >= 2:
                done.set()
        return 201
    wp = webpush.WebPush(tmp_path / "push.json", transport=transport, background=True, clock=lambda: 1000)
    wp.subscribe(sub, now=1)
    before = (tmp_path / "push.json").read_text()
    assert wp.notify_blocked("w1:p1", name="One", now=1000) is True
    assert wp.notify_blocked("w2:p1", name="Two", now=1001) is True
    assert done.wait(5)
    assert wp._worker is not None and wp._worker.name == "godview-push" and len(calls) == 2
    for _ in range(100):
        if not wp._queued_tags:
            break
        threading.Event().wait(0.01)
    assert (tmp_path / "push.json").read_text() == before                                  # last lives in memory only
    assert wp.public()["last"]["ok"] is True and wp.public()["last"]["sent"] == 1          # the second send overwrote last


def test_push_config_and_remove_all_routes(hub):
    base, sent, push = hub
    sub1, _, _ = make_sub(path="/one")
    sub2, _, _ = make_sub(path="/two")
    tok = {"X-Herdr-Web": server.TOKEN}
    assert call(base, "POST", "/api/push/config", {"events": ["loop"]})[0] == 403
    assert call(base, "POST", "/api/push/subscribe", {"subscription": sub1}, tok)[0] == 200
    assert call(base, "POST", "/api/push/subscribe", {"subscription": sub2}, tok)[0] == 200
    st, d, _ = call(base, "GET", "/api/push")
    assert st == 200 and d["count"] == 2 and "blocked" in d["events"] and "idea" not in d["events"]
    st, d, _ = call(base, "POST", "/api/push/config", {"events": "loop"}, tok)
    assert st == 400
    st, d, _ = call(base, "POST", "/api/push/config", {"events": ["loop", "review", "bogus"]}, tok)
    assert st == 200 and d["events"] == ["loop", "review"] and d["ok"]
    assert call(base, "POST", "/api/push/config", {}, tok)[0] == 400
    assert call(base, "POST", "/api/push/config", {"quiet_minutes": "soon"}, tok)[0] == 400
    assert call(base, "POST", "/api/push/config", {"quiet_minutes": 9999}, tok)[0] == 400
    st, d, _ = call(base, "POST", "/api/push/config", {"quiet_minutes": 60}, tok)
    assert st == 200 and 3500 <= d["quiet_left_s"] <= 3600 and d["quiet_until"] > 0
    st, d, _ = call(base, "GET", "/api/push")
    assert st == 200 and d["quiet_left_s"] > 0
    st, d, _ = call(base, "POST", "/api/push/config", {"quiet_minutes": 0}, tok)
    assert st == 200 and d["quiet_left_s"] == 0 and d["quiet_until"] == 0
    assert call(base, "POST", "/api/push/unsubscribe", {"all": True}, tok)[0] == 200
    st, d, _ = call(base, "GET", "/api/push")
    assert d["count"] == 0 and not d["enabled"]
    log = Path(server.AUDIT_FILE).read_text()
    assert "unsubscribe_all" in log and "events" in log


def test_central_dispatch_sends_push_and_legacy_with_shared_quiet_period(monkeypatch, tmp_path):
    import alerts as alerts_mod
    sub, ua_key, auth_secret = make_sub()
    pushed, posted = [], []
    push = webpush.WebPush(tmp_path / "push.json", transport=lambda ep, b, h: pushed.append((ep, b, h)) or 201,
                           background=False, clock=lambda: 1000, sleep=lambda s: None)
    push.subscribe(sub, now=1)
    legacy = alerts_mod.Alerts(tmp_path / "alerts.json", post=lambda u, ti, tx: posted.append(tx),
                               background=False, clock=lambda: 1000)
    legacy.set(url="https://ntfy.sh/t", events=["loop"])
    monkeypatch.setattr(server, "PUSH", push)
    monkeypatch.setattr(server, "ALERTS", legacy)
    assert server.notify_alert("loop", "abc:loop_stopped", name="abc", detail="stopped: budget reached",
                               pane="w1:p1") is True
    assert len(pushed) == 1 and len(posted) == 1
    payload = json.loads(decrypt(pushed[0][1], ua_key, auth_secret))
    assert payload["title"] == "Loop stopped" and payload["body"] == "abc: budget reached"
    assert server.notify_alert("loop", "abc:loop_stopped", name="abc", detail="stopped: budget reached",
                               pane="w1:p1") is False                                      # same quiet period for both
    assert len(pushed) == 1 and len(posted) == 1
    legacy.set(url="https://ntfy.sh/t", events=["review"])                                  # legacy preference doesn't disable push here
    assert server.notify_alert("idea", "i1", detail="new idea") is False                    # push default leaves ideas off
    push.set_events(["idea"])
    assert server.notify_alert("idea", "i2", detail="new idea") is True
    assert len(pushed) == 2 and len(posted) == 1                                            # legacy still only wants review


# ---------- an agent that finishes ----------
class Finished(FakePush):
    def notify_event(self, event, key, **kw):
        self.calls.append((event, key, kw["name"]))


@pytest.fixture
def finishing(monkeypatch, tmp_path):
    fake = Finished()
    monkeypatch.setattr(server, "PUSH", fake)
    monkeypatch.setattr(server, "SHARED", server.appsync.Shared(tmp_path / "shared.json"))
    for name in ("BLOCKED_SINCE", "WORKING_SINCE", "FINISHING", "LOOPS"):
        monkeypatch.setattr(server, name, {})

    def go(frm, to, now, machine="studio"):
        server.alert_events([{"pane": "w1:p1", "from": frm, "to": to, "title": "Fix it", "workspace": "proj"}], machine, now=now)
        return fake.calls
    return go


def test_finished_work_is_announced_once_it_stays_finished(finishing):
    finishing("idle", "working", 1000)
    calls = finishing("working", "done", 1100)
    server.finished_tick(1103)
    assert not calls
    finishing("done", "working", 1104)                                         # it only paused
    server.finished_tick(1120)
    assert not calls
    finishing("working", "done", 1105)                                         # a short last step still counts as the whole stretch
    server.finished_tick(1112)
    server.finished_tick(1113)
    assert calls == [("finished", "studio/w1:p1", "Fix it")]


def test_a_snoozed_agent_finishes_quietly(finishing):
    server.SHARED.merge({"snoozed": {"studio/w1:p1": {"until": 2000, "folder": ""}}}, "phone", 1000)
    finishing("idle", "working", 1000)
    calls = finishing("working", "done", 1100)
    server.finished_tick(1120)
    assert not calls


def test_finished_work_that_is_no_news_stays_quiet(finishing):
    finishing("idle", "working", 1000)
    calls = finishing("working", "done", 1005)                                 # a blink
    server.finished_tick(1020)
    finishing("done", "working", 2000)
    finishing("working", "done", 2100)
    finishing("done", "idle", 2102)                                            # looked at on its own computer
    server.finished_tick(2120)
    finishing("idle", "working", 3000)
    finishing("working", "done", 3100)
    server.SHARED.merge({"opened": {"studio/w1:p1": 3101}}, "phone", 3101)     # open in the app
    server.finished_tick(3120)
    finishing("done", "working", 4000)
    finishing("working", "blocked", 4100)                                      # asking is not finishing
    server.finished_tick(4120)
    server.LOOPS["x"] = {"machine": "studio", "pane": "w1:p1", "state": "running"}
    finishing("blocked", "working", 5000)
    finishing("working", "idle", 5100)
    server.finished_tick(5120)
    assert not [c for c in calls if c[0] == "finished"]


def test_finished_alerts_never_use_up_the_ones_for_a_waiting_agent(tmp_path, monkeypatch):
    wp = webpush.WebPush(tmp_path / "p.json", background=False)
    monkeypatch.setattr(wp, "_recipients", lambda *a: [1])
    monkeypatch.setattr(wp, "_safe_send", lambda *a, **k: {"sent": 1})
    n = sum(bool(wp.notify_event("finished", f"w{i}:p1", name="x", now=1000)) for i in range(60))
    assert n == webpush.FINISHED_PER_HOUR and wp.notify_blocked("w1:p1", now=1000)
    assert not wp.notify_event("finished", "w1:p1", now=1020)
    p = webpush.event_payload("finished", "mac/w1:p1", name="Fix it", workspace="proj", machine="mac", now=1)
    assert (p["title"], p["body"], p["pane"]) == ("Finished", "Fix it · proj · mac", "mac/w1:p1")


def test_the_same_request_waits_for_the_first_and_is_done_once(monkeypatch):
    monkeypatch.setattr(server, "ACT_SEEN", {})
    monkeypatch.setattr(server, "ACT_BUSY", set())
    assert server.claim_action("a")
    assert not server.claim_action("a", wait=0)                                # still on its way
    got = []
    t = threading.Thread(target=lambda: got.append(server.claim_action("a")))
    t.start()
    server.mark_action_seen("a")
    server.release_action("a")
    t.join(5)
    assert got == [False]
    assert server.claim_action("b")
    server.release_action("b")                                                 # it failed, so it may be tried again
    assert server.claim_action("b")
