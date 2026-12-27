"""gv hands its /later queue to the hub: nothing lost, nothing typed twice, nothing to the wrong session.

What these expect:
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


def test_the_hub_says_what_became_of_a_task(ask):
    assert ask(TASK)[1]["state"] == "queued"
    assert ask(TASK)[1]["state"] == "queued" and len(server.LATER.view()[PANE]) == 1
    assert take()[1]["id"] == "t1"
    assert ask(TASK)[1]["state"] == "sent" and not server.LATER


def test_a_task_gv_already_sent_itself_is_not_queued(ask):
    """gv's own sends go through /api/action, with the same id: both have to look at the same memory."""
    server.mark_action_seen("t1", time.time())
    assert ask(TASK)[1]["state"] == "sent" and not server.LATER


def test_a_task_for_a_session_that_is_gone_never_goes_to_the_next_one(ask):
    code, out = ask({**TASK, "cwd": "/work/other"})
    assert code == 409 and out["ok"] is False and not server.LATER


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


def test_gv_hands_over_the_oldest_first_and_sends_nothing_itself(app):
    passes(app)
    assert [(o["id"], o["text"], o["cwd"]) for o in app.hub.offers] == [("t1", "one", HOME), ("t2", "two", HOME)]
    assert left() == [] and app.hub.acts == []


def test_a_lost_answer_is_asked_again_with_the_same_id_and_later_ones_wait(app):
    app.hub.fail, app.hub.arrives = LOST, True
    passes(app, 3)
    assert {o["id"] for o in app.hub.offers} == {"t1"} and left() == ["one", "two"]
    app.hub.fail = None
    passes(app, 4, start=9000)
    assert app.hub.has == {"t1": "one", "t2": "two"} and left() == [] and app.hub.acts == []


def test_a_refused_task_stays_in_gv_and_says_why(app):
    app.hub.fail = REFUSED
    passes(app, 2)
    assert app.hub.offers and "too many tasks" in app.msg
    assert left() == ["one", "two"] and app.hub.acts == []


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


# ---------- what else can go wrong ----------
@pytest.fixture
def typed(monkeypatch):
    """The request ids of everything that really got typed through /api/action."""
    out = []

    def act(self, body, req_id):
        out.append(req_id)
        server.mark_action_seen(req_id)
        return self._send(200, {"ok": True})
    monkeypatch.setattr(server.Handler, "_act", act)
    return out


@pytest.fixture
def old_gv(hub, ask):  # noqa: F811
    """A gv that was open before the queue moved to the hub: it types its tasks itself, with their id."""
    token, _ = sign_in(hub)
    return lambda tid: post(hub, "/api/action", {"op": "send_prompt", "args": {"pane": PANE, "text": "run the tests"}, "request_id": tid}, token)[2]


def test_a_gv_that_was_still_open_never_types_a_task_the_hub_has(ask, old_gv, typed, tmp_path, monkeypatch):
    ask(TASK)
    assert old_gv("t1")["ok"] and typed == []                                           # waiting at the hub
    take()
    monkeypatch.setattr(server, "ACT_SEEN", {})
    monkeypatch.setattr(server, "LATER", later.Later(tmp_path / "later.json"))          # and after it was sent, over a restart
    assert old_gv("t1")["ok"] and typed == []
    ask({"op": "remove", "pane": PANE, "id": "t2"})
    assert old_gv("t2")["ok"] and typed == []                                           # called off
    assert old_gv("t3")["ok"] and typed == ["t3"]


def test_what_a_gv_typed_itself_is_remembered_over_a_hub_restart(ask, old_gv, typed, tmp_path, monkeypatch):
    old_gv("t1")
    assert ask(TASK)[1]["state"] == "sent" and typed == ["t1"]
    monkeypatch.setattr(server, "ACT_SEEN", {})
    monkeypatch.setattr(server, "LATER", later.Later(tmp_path / "later.json"))
    assert ask(TASK)[1]["state"] == "sent" and not server.LATER


def test_a_task_being_typed_right_now_is_not_queued_as_well(ask, monkeypatch):
    real = server.claim_action
    monkeypatch.setattr(server, "claim_action", lambda rid, wait=45: real(rid, wait=0.1))
    assert real("t1")
    code, out = ask(TASK)
    assert code == 503 and out["ok"] is False and not server.LATER
    server.release_action("t1")
    assert ask(TASK)[1]["state"] == "queued"


@pytest.mark.parametrize("tid", ["t1", None])
def test_a_task_cleared_while_it_was_being_typed_does_not_come_back(ask, tid):
    ask(TASK)
    pane, task, cwd = take()
    ask({"op": "remove", "pane": PANE, "id": tid})
    server.LATER.put_back(pane, cwd, task)                                              # it hadn't been typed after all
    assert not server.LATER and ask(TASK)[1]["state"] == "cancelled"


def test_an_unsaved_answer_is_no_answer(ask, monkeypatch):
    def full(self):
        raise OSError("disk full")
    monkeypatch.setattr(later.Later, "_save_locked", full)
    assert ask(TASK)[0] == 500 and server.LATER.state("t1") is None
    assert ask({"op": "remove", "pane": PANE, "id": "t1"})[0] == 500 and server.LATER.state("t1") is None


def test_a_clear_while_the_hub_is_away_survives_closing_gv(app):
    """The answer to t1 was lost, the hub went away, the queue was cleared, gv was closed. The hub has t1: it still gets called off."""
    app.hub.fail, app.hub.arrives = LOST, True
    passes(app, 1)
    down = app.hub.post

    def away(path, body, timeout=40):
        raise LOST
    app.hub.post = away
    gv.App.do_later(app, app.rows[0], "clear")
    passes(app, 3, start=5000)
    assert left() == [] and app.hub.removed == []
    b = gv.App.__new__(gv.App)
    b.lock, b.msg, b.later_sent, b.hub, b.hub_features, b.cfg, b.rows = threading.Lock(), "", {}, app.hub, set(app.hub_features), app.cfg, app.rows
    app.hub.post, app.hub.fail = down, None
    passes(b, 2, start=9000)
    assert app.hub.removed == ["t1", "t2"] and gvtools.later_read(gvtools.later_gone_path())["later"] == {}
    passes(b, 2, start=9900)
    assert app.hub.removed == ["t1", "t2"]                                              # told once


def test_a_clear_reaches_the_hub_from_a_gv_that_does_not_own_the_queue(app, monkeypatch):
    monkeypatch.setattr(gv, "later_owner", lambda: False)
    app.take_hub_later({PANE: [{"id": "app1", "text": "from the app"}]})
    assert app.later_q()["later"][PANE] == ["from the app", "one", "two"]
    gv.App.do_later(app, app.rows[0], "clear")
    app.take_hub_later({PANE: [{"id": "app1", "text": "from the app"}]})               # read before the hub heard of it
    assert app.later_q()["later"] == {}
    passes(app, 1)
    assert set(app.hub.removed) == {"t1", "t2", "app1"} and app.hub.offers == []


def test_one_session_turned_away_does_not_hold_up_the_others(app):
    app.rows.append({**app.rows[0], "id": "w2:p1"})
    with gvtools.later_queue() as q:
        q["later"]["w2:p1"], q["later_ids"]["w2:p1"], q["later_cwd"]["w2:p1"] = ["three"], ["t3"], HOME
    real = app.hub.post

    def moved(path, body, timeout=40):
        if body["pane"] == PANE:
            raise gv.HubError("another session has its place now", not_sent=True, code=409)
        return real(path, body, timeout)
    app.hub.post = moved
    passes(app, 1)
    assert [o["id"] for o in app.hub.offers] == ["t3"] and left() == ["one", "two"] and "another session" in app.msg


def test_gv_waits_until_it_knows_what_the_hub_can_do(app):
    app.hub_features = None

    def away(path):
        raise LOST
    app.hub.get = away
    passes(app, 2)
    assert app.hub.acts == app.hub.offers == [] and left() == ["one", "two"]


# ---------- a session that is gone: only the hub decides, and only a person removes a task ----------
FAR = "box2/w1:p1"


@pytest.fixture
def q(tmp_path):
    x = later.Later(tmp_path / "gone.json")
    x.add(FAR, HOME, "carry on", "t1", 0, "session-a")
    return x


def look(q, now, sid="session-a", there=True, reporting=("", "box2")):
    got = q.take({FAR: ("idle", HOME, sid)} if there else {}, now, reporting)
    return got and got[1]["id"]


def why(q):
    return [x["why"] for x in q.view().get(FAR, [])]


def away(q, start, end):
    for t in range(start, end, 3):
        assert look(q, t, there=False) is None


def test_a_session_gone_for_a_while_keeps_its_task_until_the_same_one_is_back(q, tmp_path):
    away(q, 3, 60)
    assert why(q) == [None]
    away(q, 60, 120)
    assert why(q) == [later.ENDED] and q.state("t1") == "queued"
    q = later.Later(tmp_path / "gone.json")                                             # also after a hub restart
    assert why(q) == [later.ENDED]
    assert look(q, 130) == "t1"


@pytest.mark.parametrize("gone", [9, 120])
def test_a_new_session_with_the_same_id_and_folder_never_gets_the_old_task(q, gone):
    away(q, 3, gone)
    for t in range(gone, gone + 300, 3):
        assert look(q, t, sid="session-b") is None
    assert why(q) in ([later.MOVED], [later.ENDED])
    q.add(FAR, HOME, "for the new one", "t2", gone + 300, "session-b")
    assert look(q, gone + 303, sid="session-b") == "t2" and q.state("t1") == "queued"


def test_a_session_that_does_not_say_which_one_it_is_waits_and_then_counts_as_ended(q):
    away(q, 3, 9)
    assert look(q, 9, sid="") is None and why(q) == [None]                              # it may still say so
    assert look(q, 12, sid="") is None
    for t in range(15, 120, 3):
        assert look(q, t, sid="") is None
    assert why(q) == [later.ENDED]
    q.add(FAR, HOME, "new", "t2", 130, "")
    assert look(q, 133, sid="") == "t2"
    assert look(q, 170) == "t1"                                                         # the same one after all


def test_a_silent_computer_proves_nothing(q):
    for t in range(3, 900, 3):
        look(q, t, there=False, reporting=("",))
    assert why(q) == [None] and look(q, 900) == "t1"


def test_another_session_after_a_silence_or_a_hub_restart_does_not_get_it(q, tmp_path):
    look(q, 3, there=False, reporting=())
    assert look(q, 900, sid="session-b") is None and why(q) == [later.MOVED]


def test_an_agent_that_was_there_all_along_may_change_its_session_id(q):
    busy = lambda sid, t: q.take({FAR: ("working", HOME, sid)}, t, ("box2",))
    busy("session-a", 3), busy("session-b", 6)                                          # /clear
    assert look(q, 9, sid="session-b") == "t1"


def test_what_was_judged_is_judged_again_when_it_could_not_be_saved(q, monkeypatch):
    away(q, 3, 9)
    real = later.Later._save_locked

    def full(self):
        raise OSError("disk full")
    monkeypatch.setattr(later.Later, "_save_locked", full)
    with pytest.raises(OSError):
        look(q, 9, sid="session-b")
    monkeypatch.setattr(later.Later, "_save_locked", real)
    assert look(q, 12, sid="session-b") is None and why(q) == [later.MOVED]


def test_the_hub_knows_each_session_by_its_agents_own_id(monkeypatch):
    snap = {"result": {"snapshot": {"panes": [{"pane_id": "w1:p1", "agent": "claude", "agent_status": "idle", "cwd": HOME, "agent_session": {"value": "s1"}}]}}}
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, snap))
    monkeypatch.setattr(server, "MACHINES", {"box2": {"t": time.time(), "data": {"control": True, "panes": [{"pane_id": "w1:p1", "agent": "claude", "cwd": HOME, "session_id": "s2"}]}},
                                             "asleep": {"t": 0, "data": {"control": True, "panes": []}}})
    rows, reporting = server.later_look()
    assert rows["w1:p1"][2] == "s1" and rows[FAR][2] == "s2" and reporting == {"", "box2"}
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "herdr is not running"))
    assert server.later_look()[1] == {"box2"}


class LoadHub(FakeHub):
    """Enough of the hub for gv's load(): box2 reports, and has no session gv lists."""
    def get(self, path):
        if path == "/api/wall":
            return {"available": True, "agents": []}
        if path == "/api/machines":
            return {"local_name": "box", "local_herdr": True, "local_tools": {}, "machines": [{"machine": "box2", "age": 1, "ok": True, "tools": {}}]}
        return {}


@pytest.mark.parametrize("skip", [[], ["box2"]])
def test_gv_never_takes_a_task_off_the_hub_because_a_session_is_missing(app, monkeypatch, skip):
    """Gone for a while, or on a computer gv leaves out: with gv open the hub's queue is what it is with gv closed."""
    clock = [1000.0]
    monkeypatch.setattr(gv.time, "time", lambda: clock[0])
    monkeypatch.setattr(gv.gvtools, "write_status", lambda *a, **k: None)
    app.hub, app.cfg = LoadHub(), {**app.cfg, "skip": skip}
    app.state, app.machines, app.controllers, app.err, app.hub_name = {}, {}, None, "", "box"
    app.renamed, app.ages, app.arrivals, app.last_load, app.first_load, app.unread, app.prev_status = {}, {}, {}, 0, 0, set(), {}
    app.nudged, app.alert, app.seen_wait, app.cheer_until = {}, False, None, 0
    for name in ("pet_day", "watch_events", "pet_award"):
        monkeypatch.setattr(app, name, lambda *a, **k: None, raising=False)
    app.take_hub_later({FAR: [{"id": "app1", "text": "from the app", "why": None}]})
    for _ in range(5):
        app.load()
        app.send_later(clock[0])
        clock[0] += 60
    assert app.hub.removed == [] and app.hub_later[FAR] and gvtools.later_read(gvtools.later_gone_path())["later"] == {}
    assert left() == [] and "dropped 2 queued tasks" in app.msg                         # its own, not handed over yet: it says so


def test_clearing_says_whether_the_hub_knows(app):
    gv.App.do_later(app, app.rows[0], "clear")
    assert "hasn't confirmed" in app.msg
    passes(app, 1)
    assert "has confirmed" in app.msg and "hasn't" not in app.msg
