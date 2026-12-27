"""gv hands its /later queue to the hub: nothing lost, nothing typed twice, nothing to the wrong session.

These were written before the code. What isn't built yet is marked `todo`; the mark is strict, so take it off as each one is built.
What they expect:
  hub   POST /api/app/later {op: "add", pane, text, id, cwd} answers {"ok": true, "state": "queued" | "sent" | "cancelled"}.
        409, and nothing queued, when `cwd` isn't where that session works. {op: "remove", pane, id} also counts for an id it never saw.
  gv    App.hub_features: the features the hub names in /api/app/hello. With "later_handover" in it, App.send_later offers its tasks
        to the hub (hub.post, any path ending in /later) and sends none itself. Without it everything stays as it was.
"""
import importlib.machinery
import importlib.util
import threading
import time
from pathlib import Path

import pytest

import gvtools
import later
import server
from test_app_auth import hub, post, sign_in  # noqa: F401
from test_auth import secured  # noqa: F401

_loader = importlib.machinery.SourceFileLoader("gv_handover", str(Path(__file__).parent.parent / "gv"))
gv = importlib.util.module_from_spec(importlib.util.spec_from_loader("gv_handover", _loader))
_loader.exec_module(gv)

todo = pytest.mark.xfail(strict=True, reason="the handover isn't built yet")
PANE, HOME = "w1:p1", "/work/a"
TASK = {"op": "add", "pane": PANE, "text": "run the tests", "id": "t1", "cwd": HOME}


# ---------- the hub ----------
@pytest.fixture
def ask(hub, tmp_path, monkeypatch):  # noqa: F811
    """ask(body) -> (status, answer), as a signed-in device, with one busy session in HOME."""
    monkeypatch.setattr(server, "LATER", later.Later(tmp_path / "later.json"))
    monkeypatch.setattr(server, "later_rows", lambda: {PANE: ("working", HOME)})
    monkeypatch.setattr(server, "ACT_SEEN", {})
    token, _ = sign_in(hub)

    def send(body):
        r = post(hub, "/api/app/later", body, token)
        return r[0], r[2]
    return send


def take(now=1000):
    return server.LATER.take({PANE: ("idle", HOME)}, now)


@todo
def test_the_hub_says_what_became_of_a_task(ask):
    assert ask(TASK)[1]["state"] == "queued"
    assert ask(TASK)[1]["state"] == "queued" and len(server.LATER.view()[PANE]) == 1
    assert take()[1]["id"] == "t1"
    assert ask(TASK)[1]["state"] == "sent" and not server.LATER


@todo
def test_a_task_gv_already_sent_itself_is_not_queued(ask):
    """gv's own sends go through /api/action, with the same id: both have to look at the same memory."""
    server.mark_action_seen("t1", time.time())
    assert ask(TASK)[1]["state"] == "sent" and not server.LATER


@todo
def test_a_task_for_a_session_that_is_gone_never_goes_to_the_next_one(ask):
    code, out = ask({**TASK, "cwd": "/work/other"})
    assert code == 409 and out["ok"] is False and not server.LATER


@todo
@pytest.mark.parametrize("restart", [False, True])
def test_a_cancelled_task_that_arrives_late_stays_cancelled(ask, tmp_path, monkeypatch, restart):
    assert ask({"op": "remove", "pane": PANE, "id": "t1"})[0] == 200
    if restart:
        monkeypatch.setattr(server, "LATER", later.Later(tmp_path / "later.json"))
    assert ask(TASK)[1].get("state") == "cancelled" and not server.LATER


# ---------- gv ----------
class FakeHub:
    """Remembers what it was asked. `fail` is raised for an offered task; `arrives`: whether that one got there all the same."""

    def __init__(self):
        self.offers, self.removed, self.acts, self.fail, self.arrives, self.has = [], [], [], None, False, {}

    def post(self, path, body, timeout=40):
        assert path.endswith("/later")
        if body["op"] == "remove":
            self.removed.append(body.get("id"))
            return {"ok": True, "removed": True}
        self.offers.append(body)
        if self.fail is None or self.arrives:
            self.has[body["id"]] = body["text"]
        if self.fail:
            raise self.fail
        return {"ok": True, "state": "queued"}

    def act(self, op, args, request_id=None):
        self.acts.append((op, args, request_id))
        return {"ok": True}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(gvtools, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(gv.gvtools, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(gv, "later_owner", lambda: True)
    a = gv.App.__new__(gv.App)
    a.lock, a.msg, a.later_sent, a.hub, a.hub_features = threading.Lock(), "", {}, FakeHub(), {"later", "later_handover"}
    a.cfg = {**gv.DEFAULTS, "local": "box", "short": {}}
    a.rows = [{"id": PANE, "status": "idle", "view_only": False, "cwd": HOME, "project": "a", "tool": "claude", "title": "", "machine": "box", "since": 1}]
    with gvtools.later_queue() as q:
        q["later"][PANE], q["later_ids"][PANE], q["later_cwd"][PANE] = ["one", "two"], ["t1", "t2"], HOME
    return a


def left():
    return gvtools.later_read()["later"].get(PANE, [])


def passes(a, n=4, start=1000):
    for i in range(n):
        gv.App.send_later(a, start + i * (gvtools.LATER_GAP + 1))


LOST = gv.HubError("hub unreachable: timed out")
REFUSED = gv.HubError("too many tasks are waiting already", not_sent=True)


@todo
def test_gv_hands_over_the_oldest_first_and_sends_nothing_itself(app):
    passes(app)
    assert [(o["id"], o["text"], o["cwd"]) for o in app.hub.offers] == [("t1", "one", HOME), ("t2", "two", HOME)]
    assert left() == [] and app.hub.acts == []


@todo
def test_a_lost_answer_is_asked_again_with_the_same_id_and_later_ones_wait(app):
    app.hub.fail, app.hub.arrives = LOST, True
    passes(app, 3)
    assert {o["id"] for o in app.hub.offers} == {"t1"} and left() == ["one", "two"]
    app.hub.fail = None
    passes(app, 4, start=9000)
    assert app.hub.has == {"t1": "one", "t2": "two"} and left() == [] and app.hub.acts == []


@todo
def test_a_refused_task_stays_in_gv_and_says_why(app):
    app.hub.fail = REFUSED
    passes(app, 2)
    assert app.hub.offers and "too many tasks" in app.msg
    assert left() == ["one", "two"] and app.hub.acts == []


@todo
def test_clearing_also_reaches_a_task_whose_answer_was_lost(app):
    app.hub.fail, app.hub.arrives = LOST, True
    passes(app, 1)
    gv.App.do_later(app, app.rows[0], "clear")
    app.hub.fail = None
    passes(app, 2, start=9000)
    assert left() == [] and ("t1" in app.hub.removed or None in app.hub.removed)
    assert {o["id"] for o in app.hub.offers} == {"t1"}


# these hold today, and have to keep holding
def test_only_the_gv_that_owns_the_queue_touches_it(app, monkeypatch):
    monkeypatch.setattr(gv, "later_owner", lambda: False)
    passes(app)
    assert app.hub.offers == [] and app.hub.acts == [] and left() == ["one", "two"]


def test_with_an_older_hub_gv_sends_them_itself(app):
    app.hub_features = {"later"}
    passes(app)
    assert [a[2] for a in app.hub.acts] == ["t1", "t2"] and app.hub.offers == [] and left() == []


def test_a_task_gv_may_have_sent_is_never_offered(app, monkeypatch):
    app.hub_features = set()

    def lost(op, args, request_id=None):
        raise LOST
    monkeypatch.setattr(app.hub, "act", lost)
    passes(app, 1)
    app.hub_features = {"later", "later_handover"}
    passes(app, 3, start=9000)
    assert "t1" not in [o["id"] for o in app.hub.offers]
