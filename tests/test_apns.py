"""Tests for notifications to the iPhone app (apns.py), and how they share the web push's rules."""
import json
import os
import stat

import pytest

import apns
import auth
import server
import webpush
from test_app_auth import get, hub, post, sign_in  # noqa: F401
from test_auth import secured  # noqa: F401

ec = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ec")
TOK, TOK2 = "ab" * 32, "cd" * 32
PAYLOAD = webpush.blocked_payload("box/w1:p1", name="Tests", workspace="shop", machine="box", now=5)


@pytest.fixture
def key(tmp_path):
    from cryptography.hazmat.primitives import serialization as s
    k = ec.generate_private_key(ec.SECP256R1())
    (tmp_path / "apns.p8").write_bytes(k.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()))
    (tmp_path / "apns.json").write_text(json.dumps({"team_id": "ABCDE12345", "key_id": "ABC123DEFG", "bundle_id": "com.example.godview"}))
    return k


class Apple:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, json.loads(body)))
        a = self.answers.pop(0) if self.answers else (200, "")
        if isinstance(a, Exception):
            raise a
        return a


def test_a_notification_is_signed_and_says_nothing_private(tmp_path, key):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    a = Apple()
    assert apns.Apns(tmp_path / "apns.json", a, clock=lambda: 1000).send({"token": TOK, "env": "sandbox"}, PAYLOAD, 60, "high") == (True, False, False, None)
    url, h, body = a.calls[0]
    assert url == "https://api.sandbox.push.apple.com/3/device/" + TOK
    assert h["apns-topic"] == "com.example.godview" and h["apns-expiration"] == "1060" and len(h["apns-collapse-id"]) <= 64
    assert body["aps"]["alert"] == {"title": "Approval needed", "body": "Tests · shop · box is waiting on you"} and body["pane"] == "box/w1:p1"
    assert body["aps"]["mutable-content"] == 1 and "sig" not in json.dumps(body)      # the app fetches the request itself
    assert apns.body_of({"event": "loop", "title": "t", "body": "b"})["aps"]["mutable-content"] == 1      # so the app can play the sound picked for it
    assert body["aps"]["interruption-level"] == "time-sensitive"                       # someone waits: through a Focus too
    assert all("interruption-level" not in apns.body_of({"event": e})["aps"] for e in ("finished", "loop", "test"))
    head, claims, sig = h["authorization"].split(" ")[1].split(".")
    raw = webpush._b64u_decode(sig)
    key.public_key().verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")), f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(webpush._b64u_decode(claims)) == {"iss": "ABCDE12345", "iat": 1000}


def test_the_signature_is_reused_then_renewed(tmp_path, key):
    now, a = [1000], Apple()
    p = apns.Apns(tmp_path / "apns.json", a, clock=lambda: now[0])
    for t in (1000, 1000 + apns.JWT_TTL_S - 1, 1000 + apns.JWT_TTL_S):
        now[0] = t
        p.send({"token": TOK, "env": "production"}, PAYLOAD, 60, "high")
    j = [c[1]["authorization"] for c in a.calls]
    assert j[0] == j[1] != j[2]


@pytest.mark.parametrize("answer,want", [
    ((410, '{"reason": "Unregistered"}'), (True, False)), ((400, '{"reason": "BadDeviceToken"}'), (True, False)),
    ((400, '{"reason": "DeviceTokenNotForTopic"}'), (False, False)), ((403, '{"reason": "InvalidProviderToken"}'), (False, False)),
    ((403, '{"reason": "ExpiredProviderToken"}'), (False, True)), ((503, ""), (False, True)), ((500, "[]"), (False, True)), (apns.ApnsError("down"), (False, True))])
def test_what_apple_says_decides_what_happens_next(tmp_path, key, answer, want):
    ok, dead, again, err = apns.Apns(tmp_path / "apns.json", Apple(answer)).send({"token": TOK, "env": "production"}, PAYLOAD, 60, "high")
    assert not ok and (dead, again) == want and err


def test_a_hub_without_a_key_or_with_a_bad_one_says_why(tmp_path):
    p = apns.Apns(tmp_path / "apns.json")
    assert "not set up" in p.problem()
    (tmp_path / "apns.json").write_text('{"team_id": "short"}')
    assert "team_id" in p.problem()
    (tmp_path / "apns.json").write_text(json.dumps({"team_id": "ABCDE12345", "key_id": "ABC123DEFG", "bundle_id": "com.example.godview"}))
    assert "key file" in p.problem()
    (tmp_path / "apns.p8").write_text("nonsense")
    assert "not a valid" in p.problem()


@pytest.mark.parametrize("tok,env", [("", "sandbox"), ("xyz", "sandbox"), (TOK + "/../x", "sandbox"), (TOK, "https://evil.example"), (5, "sandbox"), (TOK, None)])
def test_bad_addresses_are_refused(tok, env):
    with pytest.raises(apns.ApnsError):
        apns.clean_target(tok, env)


def test_secrets_reach_curl_on_its_input_not_its_command_line(tmp_path, monkeypatch):
    fake = tmp_path / "curl"
    fake.write_text(f'#!/bin/sh\necho "$@" > "{tmp_path}/args"\ncat > "{tmp_path}/input"\nprintf \'{{"reason":"x"}}\\n400\'\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert apns.curl_post("https://api.push.apple.com/3/device/" + TOK, {"authorization": "bearer SECRET"}, '{"a": "say \\"hi\\""}') == (400, '{"reason":"x"}')
    args, sent = (tmp_path / "args").read_text(), (tmp_path / "input").read_text()
    assert "SECRET" not in args and TOK not in args and 'header = "authorization: bearer SECRET"' in sent
    assert r'data-binary = "{\"a\": \"say \\\"hi\\\"\"}"' in sent
    with pytest.raises(apns.ApnsError):
        apns.curl_post("https://api.push.apple.com/", {"x": "a\nurl = https://evil.example"}, "{}")


@pytest.fixture
def phones(hub, tmp_path, key, monkeypatch):  # noqa: F811
    apple = Apple()
    monkeypatch.setattr(server, "APNS", apns.Apns(tmp_path / "apns.json", apple))
    monkeypatch.setattr(server, "PUSH", webpush.WebPush(tmp_path / "push.json", transport=lambda *a: 201, background=False, sleep=lambda s: None))
    server.PUSH.apps = server.AppPhones()
    return hub, apple


def test_a_phone_turns_notifications_on_gets_one_and_turns_them_off(phones):
    port, apple = phones
    t, _ = sign_in(port)
    assert get(port, "/api/app/push", t)[1] == {"available": True, "why": None, "on": False, "events": ["blocked", "finished", "stuck"], "event_options": list(webpush.EVENTS), "relay": None}
    assert not server.PUSH.notify_blocked("w1:p1", now=1000)                                  # nobody wants any yet
    assert post(port, "/api/app/push", {"token": TOK.upper(), "env": "sandbox"}, t)[0] == 200
    assert get(port, "/api/app/push", t)[1]["on"] and TOK not in json.dumps(get(port, "/api/app/devices", t)[1])
    assert server.PUSH.notify_blocked("w1:p1", now=1000) and not server.PUSH.notify_blocked("w1:p1", now=1001)   # the shared limits apply
    assert len(apple.calls) == 1
    assert post(port, "/api/push/test", {}, t)[0] == 200 and len(apple.calls) == 2
    server.PUSH.set_quiet(60, now=2000)
    assert not server.PUSH.notify_blocked("w2:p1", now=2001)
    assert post(port, "/api/app/push", {}, t)[0] == 200
    assert not get(port, "/api/app/push", t)[1]["on"] and post(port, "/api/push/test", {}, t)[0] == 400


def test_signing_a_phone_out_ends_its_notifications(phones):
    port, _ = phones
    t, _ = sign_in(port)
    post(port, "/api/app/push", {"token": TOK, "env": "sandbox"}, t)
    post(port, "/api/app/revoke", {}, t)
    assert server.DEVICES.push_targets(server.time.time()) == []


def test_a_phone_apple_says_is_gone_is_forgotten_and_a_hiccup_is_retried(phones):
    port, apple = phones
    t, _ = sign_in(port)
    post(port, "/api/app/push", {"token": TOK, "env": "sandbox"}, t)
    apple.answers = [(503, ""), (200, "")]
    assert server.PUSH.notify_blocked("w1:p1", now=1000) and len(apple.calls) == 2
    apple.answers = [(410, '{"reason": "Unregistered"}')]
    assert not server.PUSH.notify_blocked("w2:p1", now=1000)
    assert not get(port, "/api/app/push", t)[1]["on"]


def test_browsers_and_apps_both_get_an_alert(phones, monkeypatch):
    port, apple = phones
    t, _ = sign_in(port)
    post(port, "/api/app/push", {"token": TOK, "env": "sandbox"}, t)
    web = []
    monkeypatch.setattr(server.PUSH, "_transport", lambda *a: web.append(a) or 201)
    from cryptography.hazmat.primitives import serialization as s
    pub = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)
    server.PUSH.subscribe({"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": webpush._b64u_encode(pub), "auth": webpush._b64u_encode(b"a" * 16)}})
    assert server.PUSH.notify_blocked("w1:p1", now=1000) and len(web) == len(apple.calls) == 1


def test_a_phone_chooses_its_own_events_apart_from_the_browsers(phones, monkeypatch):
    port, apple = phones
    from cryptography.hazmat.primitives import serialization as s
    web = []
    monkeypatch.setattr(server.PUSH, "_transport", lambda *a: web.append(a) or 201)
    pub = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)
    server.PUSH.subscribe({"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": webpush._b64u_encode(pub), "auth": webpush._b64u_encode(b"a" * 16)}})
    server.PUSH.set_events(["service"])
    t, _ = sign_in(port)
    assert post(port, "/api/app/push", {"events": ["loop"]}, t)[0] == 409                     # not on yet
    post(port, "/api/app/push", {"token": TOK, "env": "sandbox"}, t)
    counts = lambda: (len(web), len(apple.calls))  # noqa: E731
    assert server.PUSH.notify_blocked("w1:p1", now=1000) and counts() == (0, 1)               # off for browsers, on for the phone
    assert server.PUSH.notify_event("service", "vpn:bad", now=1000) and counts() == (1, 1)
    assert not server.PUSH.notify_event("computer", "silent:x", now=1000)                     # nobody asked for these
    assert post(port, "/api/app/push", {"events": ["computer", "nonsense"]}, t)[0] == 200
    assert not server.PUSH.notify_blocked("w2:p1", now=1000)
    assert server.PUSH.notify_event("computer", "silent:x", now=1000) and counts() == (1, 2)
    post(port, "/api/app/push", {"token": TOK2, "env": "sandbox"}, t)                          # a new address keeps the choices
    assert get(port, "/api/app/push", t)[1]["events"] == ["computer"]
    assert post(port, "/api/app/push", {"events": "all"}, t)[0] == 400
    assert post(port, "/api/push/test", {}, t)[0] == 200 and counts() == (2, 3)               # a test reaches everyone
    assert server.PUSH.public()["events"] == ["service"]                                      # and the browsers' choices never moved


def test_only_an_app_device_can_register_and_only_when_the_hub_has_a_key(phones, monkeypatch, tmp_path):
    port, _ = phones
    t, _ = sign_in(port)
    assert post(port, "/api/app/push", {"token": TOK, "env": "sandbox"})[0] == 401
    assert post(port, "/api/app/push", {"token": "zz", "env": "sandbox"}, t)[0] == 400
    monkeypatch.setattr(server, "APNS", apns.Apns(tmp_path / "none.json"))
    st, _, d = post(port, "/api/app/push", {"token": TOK, "env": "sandbox"}, t)
    assert st == 409 and "not set up" in d["error"]


def test_push_addresses_are_saved_and_belong_to_one_device(tmp_path):
    p = tmp_path / "devices.json"
    d = auth.Devices(p)
    a, b = d.create("A", 0)[1]["id"], d.create("B", 0)[1]["id"]
    x, y = {"token": TOK, "env": "sandbox"}, {"token": TOK2, "env": "sandbox"}
    d.set_push(a, x)
    d.set_push(b, x)                                          # the same phone signed in again
    assert auth.Devices(p).push_targets(1) == [(b, x)]
    d.set_push(b, y)
    d.drop_push(b, x)                                         # a late "gone" about the old address
    assert d.push_targets(1) == [(b, y)] and not d.set_push("nobody", x)


@pytest.fixture
def two(phones, monkeypatch):
    """A phone and a tablet that both want alerts. Returns (port, phone token, tablet token, their ids, the addresses rung so far)."""
    port, apple = phones
    for name in ("HELD", "BLOCKED_SINCE", "WORKING_SINCE", "FINISHING"):
        monkeypatch.setattr(server, name, {})
    monkeypatch.setattr(server, "FRONT", server.appsync.Front())
    a, b = sign_in(port)[0], sign_in(port)[0]
    for t, tok in ((a, TOK), (b, TOK2)):
        assert post(port, "/api/app/push", {"token": tok, "env": "sandbox"}, t)[0] == 200
    ids = [next(d["id"] for d in get(port, "/api/app/devices", t)[1]["devices"] if d["this"]) for t in (a, b)]
    return port, a, b, ids, lambda: [c[0][-64:] for c in apple.calls]


def asks(pane="w1:p1", to="blocked", now=None):
    server.alert_events([{"pane": pane, "from": "working", "to": to, "title": "Tests", "workspace": "shop"}], "", now)


def test_only_the_device_in_use_rings_and_the_others_hear_if_you_leave_it_waiting(two):
    port, _, tablet, _, rung = two
    now = server.time.time()
    assert get(port, "/api/app/sync?idle=2", tablet)[0] == 200
    asks(now=now)
    assert rung() == [TOK2]
    server.held_tick(now + 1)
    assert post(port, "/api/app/sync", {"away": True}, tablet)[0] == 200              # the tablet is put down
    server.held_tick(now + 2)
    server.held_tick(now + 30)
    assert rung() == [TOK2]
    server.held_tick(now + 63)
    server.held_tick(now + 70)
    assert rung() == [TOK2, TOK]                                                        # once, and not on the tablet again


def test_an_answered_request_never_reaches_the_other_device(two):
    port, _, tablet, _, rung = two
    now = server.time.time()
    get(port, "/api/app/sync?idle=0", tablet)
    asks(now=now)
    asks(to="working", now=now + 5)
    post(port, "/api/app/sync", {"away": True}, tablet)
    for s in (6, 100, 200):
        server.held_tick(now + s)
    assert rung() == [TOK2] and not server.HELD


def test_every_device_rings_when_none_is_in_use(two):
    port, phone, tablet, _, rung = two
    get(port, "/api/app/sync", phone)                                                   # an app from before this doesn't say
    get(port, "/api/app/sync?idle=600", tablet)                                         # lying open
    get(port, "/api/app/sync?idle=nan", tablet)
    asks()
    assert sorted(rung()) == [TOK, TOK2] and not server.HELD


def test_a_device_in_use_without_alerts_still_keeps_the_others_quiet(two):
    port, _, tablet, _, rung = two
    now = server.time.time()
    post(port, "/api/app/push", {}, tablet)
    get(port, "/api/app/sync?idle=0", tablet)
    asks(now=now)
    assert rung() == []
    server.FRONT.left(two[3][1])
    server.held_tick(now + 1)
    server.held_tick(now + 62)
    assert rung() == [TOK]


def test_finished_work_you_saw_is_not_announced_again(two):
    _, _, _, (_, tablet), rung = two
    now = server.time.time()
    for pane, touched in (("w1:p1", True), ("w2:p1", False)):
        server.HELD.clear()
        server.FRONT.seen(tablet, 0, now)
        server.hold_alert("finished", pane, {"name": "Tests", "workspace": "", "machine": "box"}, now)
        if touched:
            server.FRONT.seen(tablet, 0, now + 5)
        server.FRONT._of[tablet] = (now - 100, server.FRONT._of[tablet][1])            # not heard from since
        server.held_tick(now + 30)
        server.held_tick(now + 95)
        assert rung() == ([] if touched else [TOK])


# ---------- through godviewer.com, for a hub without a key ----------
@pytest.fixture
def relayed(hub, tmp_path, monkeypatch):  # noqa: F811
    site = Apple()
    site.answers = [(200, '{"sent": true}')] * 20
    now = [1000.0]
    clock = lambda: now[0]  # noqa: E731
    monkeypatch.setattr(server, "APNS", apns.Apns(tmp_path / "apns.json", Apple(AssertionError("Apple was asked")), relay=apns.Relay(tmp_path / "relay.json", site, clock)))
    monkeypatch.setattr(server, "PUSH", webpush.WebPush(tmp_path / "push.json", transport=lambda *a: 201, background=False, sleep=lambda s: None))
    server.PUSH.apps = server.AppPhones()
    return hub, site, now


def test_the_relay_is_off_until_a_person_turns_it_on(relayed, tmp_path):
    port, site, _ = relayed
    t, _ = sign_in(port)
    st = get(port, "/api/app/push", t)[1]
    assert st["relay"] is False and not st["available"] and "not set up" in st["why"]
    assert post(port, "/api/app/push", {"token": TOK, "env": "production"}, t)[0] == 409
    assert post(port, "/api/app/relay", {"on": True})[0] == 401 and post(port, "/api/app/relay", {"on": "yes"}, t)[0] == 400 and post(port, "/api/app/relay", [], t)[0] == 400
    assert not (tmp_path / "relay.json").exists()
    assert post(port, "/api/app/relay", {"on": True}, t)[0] == 200
    assert stat.S_IMODE((tmp_path / "relay.json").stat().st_mode) == 0o600
    st = get(port, "/api/app/push", t)[1]
    assert st["relay"] is True and st["available"] and site.calls == []
    assert post(port, "/api/app/push", {"token": TOK, "env": "production"}, t)[0] == 200
    assert post(port, "/api/app/live", {"token": TOK, "env": "production"}, t)[0] == 409          # it names agents, so it never goes that way
    assert post(port, "/api/app/relay", {"on": False}, t)[0] == 200
    assert not server.PUSH.notify_blocked("w1:p1", now=1000) and site.calls == []


def test_the_relay_gets_no_names_and_the_phone_gets_them_from_the_hub(relayed):
    port, site, now = relayed
    t, _ = sign_in(port)
    post(port, "/api/app/relay", {"on": True}, t)
    post(port, "/api/app/push", {"token": TOK, "env": "production"}, t)
    assert server.PUSH.notify_blocked("box/w1:p1", name="Tests", workspace="shop", machine="box", now=1000)
    url, headers, body = site.calls[0]
    assert url == "https://godviewer.com/api/push" and set(headers) == {"content-type"}
    assert set(body) == {"token", "env", "event", "pane"} and (body["token"], body["env"], body["event"]) == (TOK, "production", "blocked")
    assert apns.REF_RE.match(body["pane"]) and not any(x in json.dumps(site.calls[0]) for x in ("Tests", "shop", "box", "w1:p1"))
    ask = "/api/app/alert?ref=" + body["pane"]
    assert get(port, ask, "wrong")[0] == 401
    assert get(port, ask, t)[1] == {"title": "Approval needed", "body": "Tests · shop · box is waiting on you", "event": "blocked", "pane": "box/w1:p1"}
    assert get(port, "/api/app/alert?ref=r-" + "0" * 24, t)[0] == get(port, "/api/app/alert", t)[0] == 404
    server.PUSH.notify_event("finished", "box/w1:p1", name="Tests", now=1100)
    server.PUSH.notify_blocked("box/w1:p1", name="Tests", now=9000)
    refs = [c[2]["pane"] for c in site.calls]
    assert refs[0] == refs[2] != refs[1]                                       # a newer alert replaces the older one of the same agent
    now[0] += apns.RELAY_KEEP_S
    assert get(port, ask, t)[0] == 404


def test_what_the_relay_answers_decides_what_happens_next(tmp_path):
    def ask(answer):
        r = apns.Relay(tmp_path / "relay.json", Apple(answer), lambda: 1000)
        return r.send({"token": TOK, "env": "production"}, PAYLOAD), r
    for answer, want in (((200, '{"sent": true}'), (True, False, False)), ((410, '{"gone": true}'), (False, True, False)), ((410, ""), (False, False, False)),
                         ((502, '{"retry": true}'), (False, False, True)), ((502, '{"retry": false, "reason": "x"}'), (False, False, False)),
                         ((429, "{}"), (False, False, False)), ((200, "<html>"), (False, False, False)), ((400, "[]"), (False, False, False)), (apns.ApnsError("down"), (False, False, True))):
        got, r = ask(answer)
        assert got[:3] == want and bool(got[3]) != want[0] and r.problem() is None, answer
    got, r = ask((503, '{"off": true}'))
    assert got[:3] == (False, False, False) and "no alerts right now" in r.problem()
    r.clock = lambda: 1000 + apns.RELAY_OFF_S
    assert r.problem() is None


def test_a_hub_with_its_own_key_never_uses_the_relay(tmp_path, key):
    site, apple = Apple(), Apple()
    r = apns.Relay(tmp_path / "relay.json", site)
    r.set(True)
    p = apns.Apns(tmp_path / "apns.json", apple, relay=r)
    assert p.relay_state() is None and p.send({"token": TOK, "env": "production"}, PAYLOAD, 60, "high")[0]
    (tmp_path / "apns.json").write_text("{}")                                  # a broken one is a problem to mend, not a reason to use someone else's
    assert "team_id" in p.problem() and not p.send({"token": TOK, "env": "production"}, PAYLOAD, 60, "high")[0]
    assert len(apple.calls) == 1 and site.calls == []


def test_the_relay_forgets_the_oldest_alerts(tmp_path):
    r = apns.Relay(tmp_path / "relay.json", Apple(*[(200, '{"sent": true}')] * (apns.RELAY_KEEP + 1)))
    for i in range(apns.RELAY_KEEP + 1):
        r.send({"token": TOK, "env": "production"}, {"event": "blocked", "tag": str(i), "title": "t"})
    assert len(r._kept) == apns.RELAY_KEEP
