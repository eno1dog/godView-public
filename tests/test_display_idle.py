"""/idle: gv tells read-only displays (the Pi desk) to show their idle screen; the digest's display field carries it."""
import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gvtools  # noqa: E402

_l = importlib.machinery.SourceFileLoader("gv_mod_idle", str(ROOT / "gv"))
_s = importlib.util.spec_from_loader("gv_mod_idle", _l)
gv = importlib.util.module_from_spec(_s)
_l.exec_module(gv)


def _hub(tmp_path, monkeypatch):
    import server
    monkeypatch.setattr(server, "DISPLAY_FILE", tmp_path / "display.json")
    monkeypatch.setattr(server, "DISPLAY", {"data": None})
    return server


def test_idle_words():
    assert gvtools.idle_request("") == {"toggle": True}
    assert gvtools.idle_request("on") == {"idle": True}
    assert gvtools.idle_request("OFF") == {"idle": False}
    assert gvtools.idle_request("wake") == {"idle": False}
    assert gvtools.idle_request("lock") == {"idle": True, "lock": True}
    assert gvtools.idle_request("30m") == {"idle": True, "minutes": 30}
    assert gvtools.idle_request("2h") == {"idle": True, "minutes": 120}
    assert gvtools.idle_request("1.5 hours") == {"idle": True, "minutes": 90}
    assert gvtools.idle_request("90") == {"idle": True, "minutes": 90}
    assert gvtools.idle_request("on 45m") == {"idle": True, "minutes": 45}
    for bad in ("banana", "0", "0m", "999h", "-5"):
        assert gvtools.idle_request(bad) is None


def test_idle_say():
    assert "awake" in gvtools.idle_say({"idle": False})
    assert "until you're back" in gvtools.idle_say({"idle": True, "until": None, "auto": True})
    assert "/idle off" in gvtools.idle_say({"idle": True, "until": None, "auto": False})
    assert gvtools.idle_say({"idle": True, "until": 1000 + 30 * 60}, now=1000).endswith("30m")
    assert "2h05 or until you're back" in gvtools.idle_say({"idle": True, "until": 1000 + 2 * 3600 + 5 * 60, "auto": True}, now=1000)


def test_hub_display_on_off_toggle_and_expiry(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    assert server.display_digest(1000) == {"idle": False, "until": None, "set": None, "auto": False}
    assert server.set_display({"idle": True}, now=1000) == {"idle": True, "until": None, "set": 1000, "auto": True}
    assert server.set_display({"toggle": True}, now=1001)["idle"] is False
    assert server.set_display({"toggle": True}, now=1002)["idle"] is True
    d = server.set_display({"idle": True, "minutes": 30}, now=2000)
    assert d == {"idle": True, "until": 2000 + 1800, "set": 2000, "auto": True}
    assert server.display_digest(2000 + 1799)["idle"] is True
    assert server.display_digest(2000 + 1801) == {"idle": False, "until": None, "set": 2000, "auto": False}   # ends by itself
    assert server.set_display({"toggle": True}, now=4000)["idle"] is True                      # an expired idle toggles on
    # survives a hub restart
    monkeypatch.setattr(server, "DISPLAY", {"data": None})
    assert server.display_digest(4001)["idle"] is True


def test_hub_display_rejects_junk(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    for bad in (None, [], "idle", {}, {"idle": "yes"}, {"idle": True, "minutes": 0}, {"idle": True, "minutes": True},
                {"idle": True, "minutes": 99999}, {"idle": True, "minutes": "5"}):
        with pytest.raises(ValueError):
            server.set_display(bad, now=1)
    assert server.display_digest(1)["idle"] is False
    assert server.set_display({"idle": False, "minutes": 30}, now=5)["until"] is None   # minutes only mean something when going idle


class _Req:
    def __init__(self, path, actor=None):
        self.path, self._actor = path, actor
        self.client_address, self.headers = ("127.0.0.1", 0), {}


def test_hub_wakes_when_you_act(tmp_path, monkeypatch):
    server = _hub(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "_audit_append", lambda rec: None)
    t = [1000.0]
    monkeypatch.setattr(server.time, "time", lambda: t[0])
    server.set_display({"idle": True})
    t[0] += 30
    server.audit("send", {"pane": "w1:p1"}, _Req("/api/action"))           # one last reply on the way out
    assert server.display_digest()["idle"] is True
    t[0] += 60
    server.audit("agent_claim", {"name": "ctl-x"}, _Req("/api/agent/claim", actor="ctl-x"))   # the manager is not you
    server.audit("display", {}, _Req("/api/display"))
    assert server.display_digest()["idle"] is True
    server.audit("send", {"pane": "w1:p1"}, _Req("/api/action"))           # you're back
    assert server.display_digest()["idle"] is False
    assert server.display_state()["woke"] == "activity"
    server.set_display({"idle": True, "lock": True})                         # /idle lock: only /idle off wakes it
    t[0] += 600
    server.audit("send", {"pane": "w1:p1"}, _Req("/api/action"))
    assert server.display_digest() == {"idle": True, "until": None, "set": t[0] - 600, "auto": False}
    assert server.set_display({"idle": False})["idle"] is False


class _Hub:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def post(self, path, body, timeout=40):
        if self.fail:
            raise gv.HubError("down")
        self.sent.append((path, body))
        idle = body.get("idle", True)
        return {"ok": True, "display": {"idle": idle, "until": None, "auto": idle and not body.get("lock")}}


class _Scr:
    last_key = 0.0


def _app(hub):
    app = gv.App.__new__(gv.App)
    app.hub, app.msg, app.scr = hub, "", _Scr()
    return app


def test_gv_idle_posts_and_says():
    hub = _Hub()
    app = _app(hub)
    app.do_idle("")
    assert hub.sent == [("/api/display", {"toggle": True})] and "idle screen" in app.msg
    app.do_idle("off")
    assert hub.sent[-1] == ("/api/display", {"idle": False}) and "awake" in app.msg
    app.do_idle("nonsense")
    assert len(hub.sent) == 2 and app.msg.startswith("/idle")
    bad = _app(_Hub(fail=True))
    bad.do_idle("on")
    assert "could not reach the hub" in bad.msg


def test_gv_key_after_a_minute_wakes(monkeypatch):
    hub = _Hub()
    app = _app(hub)
    t = [5000.0]
    monkeypatch.setattr(gv.time, "time", lambda: t[0])
    app.do_idle("on")
    app.scr.last_key = t[0] + 20                     # typing on the way out
    app.idle_wake(t[0] + 30)
    assert len(hub.sent) == 1
    app.idle_wake(t[0] + 3600)                       # no keys while away: still idle
    assert len(hub.sent) == 1
    app.scr.last_key = t[0] + 3700                   # back at the keyboard
    app.idle_wake(t[0] + 3701)
    assert hub.sent[-1] == ("/api/display", {"idle": False}) and "welcome back" in app.msg
    app.idle_wake(t[0] + 3800)                       # only once
    assert len(hub.sent) == 2
    app.do_idle("lock")                              # locked: keys don't wake it
    app.scr.last_key = t[0] + 99999
    app.idle_wake(t[0] + 99999)
    assert len(hub.sent) == 3
