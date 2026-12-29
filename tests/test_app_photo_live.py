"""A photo sent from the app, and the live status on its Lock Screen."""
import base64
import http.client
import json
import os
import stat
import time

import pytest

import apns
import beacon
import server
from test_app_auth import hub, post, sign_in  # noqa: F401
from test_auth import req, secured  # noqa: F401

JPG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 1200          # ~300 KB: three parts
TOK, TOK2 = "ab" * 80, "cd" * 80


def send(port, pane, data, token=None):
    h = {"Content-Type": "image/jpeg", **({"Authorization": "Bearer " + token} if token else {})}
    st, _, d = req(port, "POST", "/api/app/photo?pane=" + pane, data, h)
    return st, json.loads(d)


def offer(port, pane, size, token=None):
    """Only says a photo of this size is coming: the hub refuses one without reading it, and may hang up on a sender still busy."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.putrequest("POST", "/api/app/photo?pane=" + pane)
    for k, v in {"Content-Type": "image/jpeg", "Content-Length": str(size), **({"Authorization": "Bearer " + token} if token else {})}.items():
        c.putheader(k, v)
    c.endheaders()
    st = c.getresponse().status
    c.close()
    return st


def test_a_photo_lands_where_the_hubs_own_agents_can_read_it(hub, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path))
    tok, _ = sign_in(hub)
    st, d = send(hub, "w1:p1", JPG, tok)
    assert st == 200 and d["path"].startswith(str(tmp_path)) and d["path"].endswith(".jpg")
    assert open(d["path"], "rb").read() == JPG and stat.S_IMODE(os.stat(d["path"]).st_mode) == 0o600
    assert os.listdir(os.path.dirname(d["path"])) == [os.path.basename(d["path"])]


def test_a_photo_for_another_computer_goes_there_in_parts_and_stays_nowhere_else(hub, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path / "hub"))
    there, seen = tmp_path / "there", []

    def remote(machine, op, args, wait=60):
        seen.append((machine, len(json.dumps(args))))
        return beacon.execute({"op": op, "args": args}, home=str(there))
    monkeypatch.setattr(server, "remote_op", remote)
    tok, _ = sign_in(hub)
    st, d = send(hub, "box/w1:p1", JPG, tok)
    assert st == 200 and open(d["path"], "rb").read() == JPG and str(there) in d["path"]
    assert len(seen) == 3 and all(m == "box" and n < server.CMD_ARGS_MAX for m, n in seen) and not (tmp_path / "hub").exists()


def test_who_and_what_is_refused(hub, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path))
    tok, _ = sign_in(hub)
    assert offer(hub, "w1:p1", len(JPG)) == 401
    assert send(hub, "w1:p1", b"#!/bin/sh\nrm -rf /", tok)[0] == 400
    assert offer(hub, "w1%3Brm", len(JPG), tok) == 400
    monkeypatch.setattr(beacon, "PHOTO_MAX", 1000)
    assert offer(hub, "w1:p1", len(JPG), tok) == 413
    assert not (tmp_path / ".cache").exists()


def test_parts_must_fit_together_and_names_stay_in_the_folder(tmp_path):
    home, pid = str(tmp_path), "abcdefgh12"
    assert not beacon.save_photo("../../evil1", 0, JPG, True, home)[0] and not beacon.save_photo(pid, 0, b"GIF89a", True, home)[0]
    assert not beacon.save_photo(pid, 5, b"x", True, home)[0]                      # nothing to add to
    assert beacon.save_photo(pid, 0, JPG[:100], False, home) == (True, "ok")
    assert not beacon.save_photo(pid, 200, JPG[200:], True, home)[0]               # a gap
    assert beacon.save_photo(pid, 0, JPG[:100], False, home)[0]                    # started again
    assert open(beacon.save_photo(pid, 100, JPG[100:], True, home)[1], "rb").read() == JPG
    assert not beacon.execute({"op": "put_photo", "args": {"pane": "w1:p1", "id": pid, "at": 0, "last": True, "data": "%%"}}, home=home)[0]
    assert not beacon.execute({"op": "put_photo", "args": {"pane": "w1:p1", "id": pid, "at": 0, "last": True, "data": base64.b64encode(JPG).decode()}}, allow_control=False, home=home)[0]


def test_old_photos_go_and_other_files_stay(tmp_path):
    d = tmp_path / ".cache" / "godview" / "photos"
    d.mkdir(parents=True)
    for n in ("old_photo1.jpg", "new_photo1.jpg", "notes.txt"):
        (d / n).write_bytes(b"x")
    for n in ("old_photo1.jpg", "notes.txt"):
        os.utime(d / n, (1, 1))
    assert beacon.save_photo("abcdefgh12", 0, JPG, True, str(tmp_path))[0]
    assert sorted(p.name for p in d.iterdir()) == ["abcdefgh12.jpg", "new_photo1.jpg", "notes.txt"]


class Apple:
    def __init__(self):
        self.calls, self.answer = [], (True, False, False, None)

    def problem(self):
        return None

    def send_live(self, target, state, urgency, end=False):
        self.calls.append((target["token"], state, urgency, end))
        return self.answer


def A(i, name, status, since=5):
    return {"id": i, "name": name, "status": status, "since_s": since, "workspace": "shop"}


@pytest.fixture
def board(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "APNS", Apple())
    tok, dev = sign_in(hub)
    assert post(hub, "/api/app/live", {"token": TOK, "env": "sandbox"}, tok)[0] == 200
    return server.LiveBoard(), server.APNS, time.time(), hub, tok


def test_the_lock_screen_hears_of_changes_once(board):
    b, apple, now, _, _ = board
    agents = [A("w1:p1", "✳ Docs", "working", 50), A("w2:p1", "Tests", "working", 90), A("w3:p1", "Old", "idle")]
    b.tick(lambda: agents, now)
    b.tick(lambda: agents, now + 10)
    assert len(apple.calls) == 1
    _, state, urgency, end = apple.calls[0]
    assert (state["waiting"], state["working"], [r["name"] for r in state["rows"]], urgency, end) == (0, 2, ["Tests", "Docs"], "low", False)
    agents[1] = A("w2:p1", "Tests", "blocked", 1)
    b.tick(lambda: agents, now + 20)
    assert apple.calls[-1][2] == "high" and apple.calls[-1][1]["rows"][0]["asks"] is True      # someone waits: at once
    agents[0] = A("w1:p1", "✳ Docs", "done", 1)
    b.tick(lambda: agents, now + 22)
    assert len(apple.calls) == 2                                                              # too soon after the last one
    b.tick(lambda: agents, now + 25)
    assert apple.calls[-1][1]["finished"] == {"name": "Docs", "at": int(now + 22)} and apple.calls[-1][2] == "low"
    b.tick(lambda: None, now + 40)
    assert len(apple.calls) == 3 and len(json.dumps(apns.live_body(apple.calls[-1][1], now))) < 4000


def test_it_leaves_the_lock_screen_when_quiet_or_after_eight_hours(board):
    b, apple, now, _, _ = board
    b.tick(lambda: [A("w1:p1", "Docs", "idle")], now)
    b.tick(lambda: [A("w1:p1", "Docs", "idle")], now + server.LIVE_QUIET_S + 1)
    assert apple.calls[-1][3] is True and not server.DEVICES.live_targets(now)
    assert server.DEVICES.set_live(server.DEVICES.list(now)[0]["id"], {"token": TOK2, "env": "sandbox", "t": now})
    b.tick(lambda: [A("w1:p1", "Docs", "working")], now + 100)
    b.tick(lambda: [A("w1:p1", "Docs", "working")], now + server.LIVE_MAX_S + 1)
    assert apple.calls[-1][0] == TOK2 and apple.calls[-1][3] is True and not server.DEVICES.live_targets(now)


def test_nobody_is_looked_at_without_a_phone_and_a_dead_address_is_forgotten(board):
    b, apple, now, port, tok = board
    apple.answer = (False, True, False, "Apple said 410")
    b.tick(lambda: [A("w1:p1", "Docs", "working")], now)
    assert not server.DEVICES.live_targets(now)
    b.tick(lambda: pytest.fail("looked"), now + 9)
    assert post(port, "/api/app/live", {"token": TOK, "env": "sandbox"}, tok)[0] == 200
    assert TOK not in json.dumps(server.DEVICES.list(now)) and server.DEVICES.live_targets(now)
    import auth
    assert auth.Devices(server.DEVICES.path, server.AUTH_RECORD).live_targets(now)            # a restart keeps it
    assert post(port, "/api/app/live", {}, tok)[0] == 200 and not server.DEVICES.live_targets(now)
    assert post(port, "/api/app/live", {"token": "zz", "env": "sandbox"}, tok)[0] == 400
    assert post(port, "/api/app/live", {"token": TOK, "env": "sandbox"})[0] == 401


def test_apples_form(tmp_path, monkeypatch):
    sent = []
    p = apns.Apns(tmp_path / "x", lambda *a: sent.append(a) or (200, ""), clock=lambda: 1000)
    monkeypatch.setattr(p, "_settings", lambda: ("T", "K", "com.example.godview", b""))
    monkeypatch.setattr(p, "_token", lambda s: "jwt")
    assert p.send_live({"token": TOK, "env": "sandbox"}, {"waiting": 1}, "high", end=True)[0]
    url, h, body = sent[0]
    assert h["apns-topic"] == "com.example.godview.push-type.liveactivity" and h["apns-push-type"] == "liveactivity" and h["apns-priority"] == "10"
    assert json.loads(body)["aps"] == {"timestamp": 1000, "event": "end", "content-state": {"waiting": 1}, "stale-date": 1000 + apns.LIVE_STALE_S, "dismissal-date": 1000 + apns.LIVE_LINGER_S}


def test_the_lock_screen_only_marks_ordinary_approvals_as_safe_to_allow():
    def agent(text, options=("Allow once", "Allow always", "Reject"), **kw):
        return {**A("w1:p1", "Docs", "blocked"), "needs_approval": {"summary": [text], "options": list(options), **kw}}
    def safe(a):
        return server.live_state([a], 100)["rows"][0].get("safe") is True
    assert safe(agent("Run the tests"))
    assert safe(agent("Read src/app.py", labels=["Run tests", "Always", "No"]))
    for a in (agent("rm -rf build"), agent("git push origin main"), agent("npm publish"), agent("DELETE FROM users"),
              agent("Trust this folder?", kind="question"), agent("Which one?", options=("A", "B"), kind="question"),
              agent("Run the tests", options=("Allow always", "Reject")), {**agent("Run the tests"), "readonly": True},
              {**A("w1:p1", "Docs", "blocked")}):
        assert not safe(a)
    working = server.live_state([A("w1:p1", "Docs", "working")], 100)["rows"][0]
    assert "safe" not in working
