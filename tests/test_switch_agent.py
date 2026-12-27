"""S in gv: another agent takes over a session with a handoff note, and gv only asks when something could go wrong."""
import importlib.machinery
import importlib.util
import threading
from pathlib import Path

import pytest

import gvtools

_loader = importlib.machinery.SourceFileLoader("gv_switch", str(Path(__file__).parent.parent / "gv"))
gv = importlib.util.module_from_spec(importlib.util.spec_from_loader("gv_switch", _loader))
_loader.exec_module(gv)

CHAT = [{"role": "user", "items": [{"t": "text", "text": "fix the login page"}]}, {"role": "assistant", "items": [{"t": "text", "text": "half done"}]}]


@pytest.fixture
def app():
    a = gv.App.__new__(gv.App)
    row = {"id": "w1:p1", "machine": "box", "tool": "claude", "status": "idle", "cwd": "/work/shop", "project": "shop", "view_only": False}
    a.cfg, a.lock, a.hub_name, a.msg, a.rows = {"short": {}}, threading.Lock(), "box", "", [row]
    a.scr = type("Scr", (), {"refresh": lambda self: None})()
    a.draw = lambda: None
    a.machine_tools = lambda m: {t: {"installed": True} for t in ("claude", "codex", "hermes")}
    a.same_session = lambda r: True
    a.chat_of = lambda r: CHAT
    a.asked, a.started, a.offered = [], [], []
    a.confirm_card = lambda title, lines, yes="y": a.asked.append(lines) or False
    a.pick = lambda title, items, label, **k: a.offered.append(items) or (items[0], "")
    a._start = lambda body, tool, machine, then, label="": a.started.append(body)
    return a


def test_picking_an_agent_is_enough(app):
    app.current = lambda: app.rows[0]
    app.handle("S")
    assert app.offered == [["codex", "claude"]]                                         # another agent first, no manager brain
    body = app.started[0]
    assert not app.asked and body["tool"] == "codex" and body["path"] == "/work/shop"
    assert "fix the login page" in body["prompt"] and "half done" in body["prompt"]


def test_the_agent_can_be_named(app):
    app.do_handoff(app.rows[0], "codex")
    assert not app.offered and app.started[0]["tool"] == "codex"
    app.do_handoff(app.rows[0], "opencode")
    assert len(app.started) == 1 and "isn't installed" in app.msg


@pytest.mark.parametrize("status", ["working", "blocked"])
def test_it_asks_when_the_old_agent_is_busy_also_when_it_became_so_meanwhile(app, status):
    old = dict(app.rows[0])
    app.rows[0]["status"] = status
    app.do_handoff(old, "codex")
    assert len(app.asked) == 1 and not app.started and app.msg == "not switched"
    app.confirm_card = lambda *a, **k: True
    app.do_handoff(old, "codex")
    assert len(app.started) == 1


def test_it_asks_when_the_conversation_cannot_be_read(app):
    app.chat_of = lambda r: []
    app.do_handoff(app.rows[0], "codex")
    assert "can't be read" in app.asked[0][0] and not app.started


def test_nothing_starts_for_a_session_that_ended(app):
    old = app.rows.pop()
    app.do_handoff(old, "codex")
    assert not app.started and "ended" in app.msg


def test_doubts():
    assert gvtools.switch_doubts({"tool": "claude", "status": "done"}, CHAT) == []
    assert len(gvtools.switch_doubts({"tool": "claude", "status": "working"}, [], home=True)) == 3


NOT_SENT = ["codex-1 is waiting for you", "first prompt not sent to codex-1: answer its question first, then send it"]


class Keys:
    """A screen that gives these keys, one per read."""

    def __init__(self, *keys):
        self.keys = list(keys)

    def get_wch(self):
        return self.keys.pop(0)

    def getmaxyx(self):
        return 40, 100

    def __getattr__(self, name):
        return lambda *a, **k: None


def box(app, *keys):
    """Open the message box on the new agent and press these keys; what was sent."""
    new = {"id": "w9:p1", "machine": "box", "tool": "codex", "status": "idle", "cwd": "/work/shop", "project": "shop", "view_only": False}
    app.rows = [new]
    sent, app.scr = [], Keys(*keys)
    app.C = dict.fromkeys(("accent", "warn", "ok", "bad", "dim", "white"), 0)
    app.hub = type("Hub", (), {"act": lambda self, op, args: sent.append(args)})()
    app.globe_w = lambda: 0
    app.card = lambda *a, **k: (0, 0)
    app.move = app.mark_opened = app.pet_award = lambda *a, **k: None
    app._do_message(new)
    return [x["text"] for x in sent]


@pytest.fixture
def switched(app, monkeypatch):
    """switched(warnings) -> gv after a switch to Codex that ended with them."""
    monkeypatch.setattr(gv, "set_cursor", lambda n: None)
    monkeypatch.setattr(gvtools, "save_state", lambda *a, **k: None)
    monkeypatch.setattr(gvtools, "touch_recent", lambda *a, **k: None)
    app.state, app.arrive = {}, lambda row, warn=None, ask=False: None

    def go(warnings):
        app._start = lambda body, tool, machine, then, label="": then([{"pane": "w9:p1"}], warnings)
        app.do_handoff(app.rows[0], "codex")
        return app
    return go


def test_a_note_the_new_agent_could_not_take_waits_in_its_message_box(switched):
    app = switched(NOT_SENT)
    assert "no note yet" in app.msg
    assert box(app, "\x1b") == []                                       # nothing goes by itself, and esc keeps it
    text = box(app, "\n", "\x1b")
    assert len(text) == 1 and "fix the login page" in text[0] and "\n" in text[0]
    assert box(app, "\n", "\x1b") == []                                 # once


def test_the_note_can_be_dropped(switched):
    app = switched(NOT_SENT)
    assert box(app, "\x15", "\x1b") == [] and box(app, "\n", "\x1b") == []


def test_a_note_that_arrived_is_not_offered_again(switched):
    assert box(switched([]), "\n", "\x1b") == []
