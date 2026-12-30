"""Tests for the phone app's sign-in: a revocable token for each device."""
import json
import time

import pytest

import auth
import server
from test_auth import cookie_of, login, req, secured  # noqa: F401  (secured is a fixture)

PW = "test-password-123"
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def hub(secured, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "DEVICES", auth.Devices(tmp_path / "devices.json", server.AUTH_RECORD))
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    return secured


def post(port, path, body, token=None, **headers):
    h = {**JSON, **headers, **({"Authorization": "Bearer " + token} if token else {})}
    st, hd, data = req(port, "POST", path, json.dumps(body), h)
    return st, hd, json.loads(data)


def get(port, path, token):
    st, _, data = req(port, "GET", path, headers={"Authorization": "Bearer " + token})
    return st, json.loads(data)


def sign_in(port, name="Test phone"):
    st, _, d = post(port, "/api/app/login", {"password": PW, "device": name})
    assert st == 200, d
    return d["token"], d["device"]["id"]


def test_the_app_signs_in_and_can_read_and_act_without_a_cookie_or_page_token(hub):
    st, h, d = post(hub, "/api/app/login", {"password": PW, "device": "Test phone"})
    assert st == 200 and "set-cookie" not in h and d["device"]["name"] == "Test phone"
    assert get(hub, "/api/models", d["token"])[0] == 200
    st, _, r = post(hub, "/api/action", {"op": "nonsense", "args": {}}, d["token"])
    assert st == 400 and "unknown op" in r["error"]                     # past both the sign-in and the page-token checks


@pytest.mark.parametrize("body", [{"password": "nope-nope-nope"}, {}, {"password": None}, {"password": [PW]}, [PW]])
def test_a_wrong_or_malformed_password_gets_no_token(hub, body):
    st, _, d = post(hub, "/api/app/login", body)
    assert st == 401 and "token" not in d and not server.DEVICES.list(time.time())


def test_the_app_and_the_page_share_one_lockout(hub):
    for i in range(auth.MAX_FAILS):
        if i % 2:
            assert login(hub, "wrong-wrong-wrong")[0] == 401
        else:
            assert post(hub, "/api/app/login", {"password": "wrong-wrong-wrong"})[0] == 401
    assert post(hub, "/api/app/login", {"password": PW})[0] == 429
    assert login(hub)[0] == 429


def test_made_up_tokens_are_refused(hub):
    sign_in(hub)
    for t in ("gvd_guess", "x", server.TOKEN):
        assert get(hub, "/api/models", t)[0] == 401
        assert post(hub, "/api/action", {"op": "nonsense"}, t)[0] == 401


def test_a_bad_token_does_not_replace_the_page_token(hub):
    ck = cookie_of(login(hub)[1])
    assert post(hub, "/api/action", {"op": "nonsense"}, "gvd_guess", Cookie=ck)[0] == 403


def test_an_app_token_is_not_an_agent_key(hub):
    t, _ = sign_in(hub)
    assert get(hub, "/api/agent/digest", t)[0] in (401, 403)


def test_home_gives_the_app_the_pet_and_the_limits_and_nobody_else(hub, monkeypatch):
    import gvtools
    monkeypatch.setitem(server.PET, "profile", gvtools.pet_profile({"pet": "frog", "pet_name": "Hopper"}))
    monkeypatch.setattr(server, "digest_now", lambda: {"counts": {"working": 1}, "attention": [], "agents": []})
    st, d = get(hub, "/api/app/home", sign_in(hub)[0])
    assert st == 200 and set(d) == {"pet", "limits", "counts", "pet_show"} and d["counts"] == {"working": 1}
    assert d["pet"]["pet"] == "frog" and d["pet"]["name"] == "Hopper" and d["pet"]["mood"] == "working" and d["pet"]["frames"]
    assert get(hub, "/api/app/home", "gvd_nope")[0] == 401


def test_revoking_one_device_leaves_the_others(hub):
    a, _ = sign_in(hub, "A")
    b, bid = sign_in(hub, "B")
    st, d = get(hub, "/api/app/devices", a)
    assert st == 200 and [(x["name"], x["this"]) for x in d["devices"]] == [("A", True), ("B", False)]
    assert a not in json.dumps(d) and b not in json.dumps(d)
    assert post(hub, "/api/app/revoke", {"id": bid}, a)[0] == 200
    assert get(hub, "/api/models", b)[0] == 401 and get(hub, "/api/models", a)[0] == 200
    assert post(hub, "/api/app/revoke", {"id": bid}, a)[0] == 404
    assert post(hub, "/api/app/revoke", {"id": None}, a)[0] == 404       # a null id is a mistake, not "me"
    assert post(hub, "/api/app/revoke", {}, a)[0] == 200                 # signs itself out
    assert get(hub, "/api/models", a)[0] == 401


def test_revoking_needs_a_sign_in(hub):
    _, did = sign_in(hub)
    assert post(hub, "/api/app/revoke", {"id": did})[0] == 401
    ck = cookie_of(login(hub)[1])
    assert post(hub, "/api/app/revoke", {"id": did}, Cookie=ck)[0] == 403      # another site using the cookie
    assert post(hub, "/api/app/revoke", {"id": did}, Cookie=ck, **{"X-Herdr-Web": server.TOKEN})[0] == 200


def test_the_log_says_which_device_acted_and_never_its_token(hub):
    t, _ = sign_in(hub, "Test phone")
    post(hub, "/api/action", {"op": "nonsense"}, t)
    raw = server.AUDIT_FILE.read_text()
    rows = [json.loads(x) for x in raw.splitlines()]
    assert rows[0]["op"] == "device_signed_in" and rows[-1]["device"] == "Test phone"
    assert t not in raw and PW not in raw


def test_a_hub_without_a_password_hands_out_no_tokens(hub, monkeypatch):
    monkeypatch.setattr(server, "AUTH_ON", False)
    assert post(hub, "/api/app/login", {"password": PW})[0] == 409


def test_devices_survive_a_restart_but_not_a_password_change(tmp_path):
    p, rec = tmp_path / "conf" / "devices.json", {"hash": "aa"}
    t, _ = auth.Devices(p, rec).create("Phone", 1000)
    assert (p.stat().st_mode & 0o777) == 0o600 and t not in p.read_text()
    assert auth.Devices(p, rec).check(t, 1001)["name"] == "Phone"
    assert auth.Devices(p, {"hash": "bb"}).check(t, 1001) is None


def test_a_revoked_device_stays_out_after_a_restart(tmp_path):
    p = tmp_path / "devices.json"
    d = auth.Devices(p)
    t, rec = d.create("Phone", 1000)
    assert d.revoke(rec["id"])
    assert auth.Devices(p).check(t, 1001) is None


def test_a_device_expires_unless_it_is_used(tmp_path):
    p = tmp_path / "devices.json"
    d = auth.Devices(p, ttl=10 * 86400)
    t, _ = d.create("Phone", 0)
    assert d.check(t, 9 * 86400)
    assert auth.Devices(p, ttl=10 * 86400).check(t, 18 * 86400)          # the renewal was saved
    assert d.check(t, 40 * 86400) is None and d.list(40 * 86400) == []


def test_names_are_cleaned_and_the_number_of_devices_is_limited():
    d = auth.Devices()
    assert d.create("a\nb\x1b" + "x" * 99, 0)[1]["name"] == "ab" + "x" * 58
    assert d.create(None, 0)[1]["name"] == "unnamed device"
    for _ in range(auth.MAX_DEVICES - 2):
        d.create("x", 0)
    with pytest.raises(auth.DevicesFull):
        d.create("one too many", 0)
    d.create("room again once the old ones expire", auth.REMEMBER_TTL + 1)


@pytest.mark.parametrize("junk", ["{no", "[]", '{"devices": 3}', '{"password": "x", "devices": {}}'])
def test_a_damaged_file_signs_everyone_out_instead_of_crashing(tmp_path, junk):
    p = tmp_path / "devices.json"
    p.write_text(junk)
    assert auth.Devices(p).list(0) == []
