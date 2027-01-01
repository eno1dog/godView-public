"""Audit 1: synchronized machine snapshots, app-sync slots without a locked look, and ageing finished ask trials."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

import appsync
import asks
import auth
import server
from test_auth import req, secured  # noqa: F401


PW = "test-password-123"


@pytest.fixture
def app_hub(secured, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "DEVICES", auth.Devices(tmp_path / "devices.json", server.AUTH_RECORD))
    monkeypatch.setattr(server, "AUDIT_FILE", tmp_path / "actions.log")
    return secured


def post(port, path, body, token=None):
    h = {"Content-Type": "application/json", **({"Authorization": "Bearer " + token} if token else {})}
    st, _, data = req(port, "POST", path, json.dumps(body), h)
    return st, json.loads(data)


def sign_in(port):
    st, d = post(port, "/api/app/login", {"password": PW, "device": "Test phone"})
    assert st == 200, d
    return d["token"], d["device"]["id"]


# ---------- 4. MACHINES is only iterated or guarded under its lock ----------
class LockChecked(dict):
    def items(self):
        assert server.MACH_LOCK._is_owned(), "MACHINES.items() outside the lock"
        return super().items()

    def __contains__(self, key):
        assert server.MACH_LOCK._is_owned(), "MACHINES membership outside the lock"
        return super().__contains__(key)


def test_machines_views_snapshot_under_the_lock(monkeypatch):
    rec = {"t": time.time(), "data": {"control": True, "workspaces": [], "panes": [], "discovered": [], "herdr_version": "1"}}
    monkeypatch.setattr(server, "MACHINES", LockChecked({"box": rec}))
    assert server.machines_items() == [("box", rec)]
    assert server.remote_panes(time.time())[0] == []
    assert server.remote_prompts() == {}
    assert server.talk_view()["box"]["heard"] >= 0
    assert server.hardware_digest() == {}
    assert server.computers_op({"op": "remove", "name": "not-there"})[0] == 404


# ---------- 5. app sync does not queue behind a slow look and sheds waits when full ----------
def test_live_agents_runs_one_look_and_never_holds_the_lock_while_looking():
    entered, release = threading.Event(), threading.Event()
    calls = []

    def look():
        calls.append(1)
        entered.set()
        release.wait(2)
        return 1

    live = appsync.Live(look, appsync.Shared(), every=0)
    first, second = [], []
    t1 = threading.Thread(target=lambda: first.append(live.agents()))
    t2 = None
    try:
        t1.start()
        assert entered.wait(1)
        t2 = threading.Thread(target=lambda: second.append(live.agents()))
        t2.start()
        t2.join(0.5)
        assert not t2.is_alive() and len(second) == 1 and len(calls) == 1      # returned at once with the old tag
    finally:
        release.set()
        t1.join(2)
        if t2 is not None:
            t2.join(2)
    assert first and first[0].split(".")[0] == second[0].split(".")[0]


def test_app_sync_answers_at_once_when_all_wait_slots_are_taken(app_hub, monkeypatch):
    tok, _ = sign_in(app_hub)
    monkeypatch.setattr(server, "APP_SYNC_SLOTS", threading.BoundedSemaphore(1))
    assert server.APP_SYNC_SLOTS.acquire(blocking=False)
    seen = []

    def wait(agents, rev, seconds):
        seen.append(seconds)
        return [agents], rev

    monkeypatch.setattr(server.LIVE, "wait", wait)
    st, _, raw = req(app_hub, "GET", "/api/app/sync?wait=5", headers={"Authorization": "Bearer " + tok})
    assert st == 200 and seen == [0.0]


# ---------- 10. finished ask trials age out just like open ones ----------
A = "0a000001-0000-4000-8000-000000000000"


def test_finished_ask_trials_are_pruned(tmp_path, monkeypatch):
    monkeypatch.setattr(asks, "SEEN", {})
    monkeypatch.setattr(asks, "SEEN_DONE", {})
    asks._write(asks.settings_file(tmp_path), {"mode": "watch"})
    pr = lambda sig: {"agent": "claude", "summary": ["run: ls"], "options": ["Allow once", "Reject"], "sig": sig}  # noqa: E731
    assert asks.compare("w1:p1", pr("s1"), A, tmp_path, now=1000) is None      # first sight
    assert asks.compare("w1:p1", pr("s1"), A, tmp_path, now=1010) == "no hook"  # logged: keeps None in SEEN
    key = ("w1:p1", "s1")
    assert asks.SEEN[key] is None and asks.SEEN_DONE[key] == 1010
    asks.SEEN[("w1:old", "sx")] = 1.0                                        # entries from a page before SEEN_DONE
    assert asks.compare("w1:p2", pr("s2"), A, tmp_path, now=4611) is None
    assert asks.compare("w1:p2", pr("s2"), A, tmp_path, now=4620) == "no hook"
    assert key not in asks.SEEN and key not in asks.SEEN_DONE and ("w1:old", "sx") not in asks.SEEN
