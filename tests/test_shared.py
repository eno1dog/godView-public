"""What you have read and hidden is kept by the hub, so the app, the pages and gv show the same."""
import copy
import importlib.machinery
import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest

import appsync
import server
from test_app_auth import get, hub, post, sign_in  # noqa: F401
from test_auth import req, secured  # noqa: F401

_loader = importlib.machinery.SourceFileLoader("gv_shared", str(Path(__file__).parent.parent / "gv"))
gv = importlib.util.module_from_spec(importlib.util.spec_from_loader("gv_shared", _loader))
_loader.exec_module(gv)


def test_the_pages_share_the_apps_list_and_never_its_drafts(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "SHARED", appsync.Shared())
    t, now = sign_in(hub)[0], time.time()
    assert post(hub, "/api/app/sync", {"drafts": {"w1:p1": "half a thought"}, "hidden": {"w2:p1": "/b"}}, t)[0] == 200
    code, _, out = post(hub, "/api/shared", {"opened": {"w1:p1": now - 5}, "hidden": {"w3:p1": "/c", "w2:p1": None}, "drafts": {"w1:p1": "no"}}, t)
    assert code == 200 and out["hidden"] == {"w3:p1": "/c"} and out["opened"]["w1:p1"] == pytest.approx(now - 5)
    assert "drafts" not in get(hub, "/api/shared", t)[1]
    assert get(hub, "/api/app/sync", t)[1]["shared"]["drafts"]["w1:p1"]["text"] == "half a thought"
    assert post(hub, "/api/shared", {"opened": {"w1:p1": "x"}}, t)[0] == 400 and post(hub, "/api/shared", [1], t)[0] == 400
    assert "shared" in get(hub, "/api/app/hello", t)[1]["features"]


def test_strangers_and_other_sites_get_nothing(hub):  # noqa: F811
    assert req(hub, "GET", "/api/shared")[0] == 401
    assert req(hub, "POST", "/api/shared", json.dumps({"hidden": {}}), {"Content-Type": "application/json"})[0] in (401, 403)


class Hub:
    """The hub as gv sees it, with the real merge."""
    def __init__(self, features=("shared",)):
        self.shared, self.features, self.posts, self.down = appsync.Shared(), features, [], False

    def view(self):
        v = self.shared.view()
        return {k: v[k] for k in ("rev", "cleared", "opened", "hidden")}

    def get(self, path):
        if self.down:
            raise gv.HubError("hub unreachable", not_sent=True)
        if path == "/api/app/hello":
            if self.features is None:
                raise gv.HubError("not found", not_sent=True)
            return {"features": list(self.features)}
        assert path == "/api/shared"
        return self.view()

    def post(self, path, body, timeout=40):
        self.posts.append(copy.deepcopy(body))
        self.shared.merge(body, None, time.time())
        return self.view()


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(gv.gvtools, "STATE_FILE", str(tmp_path / "state.json"))

    def app(h, **state):
        a = gv.App.__new__(gv.App)
        a.lock, a.msg, a.hub, a.state = threading.Lock(), "", h, state
        a.rows = [{"id": i, "cwd": c, "project": i, "tool": "claude", "title": "", "machine": "box", "status": "idle", "since": 60, "view_only": False}
                  for i, c in (("w1:p1", "/a"), ("w2:p1", "/b"))]
        return a
    return app


def test_gv_hands_over_what_it_had_once_and_then_follows_the_hub(make):
    now, h = time.time(), Hub()
    h.shared.merge({"opened": {"w2:p1": now - 10}, "hidden": {"w2:p1": "/b"}}, "phone", now)
    a = make(h, hidden=["w1:p1", "gone:p1"], hidden_cwd={"w1:p1": "/a"}, opened={"w1:p1": now - 20})
    a.share_sync(now)
    assert h.view()["hidden"] == {"w2:p1": "/b", "w1:p1": "/a"} and set(h.view()["opened"]) == {"w1:p1", "w2:p1"}
    assert set(a.state["hidden"]) == {"w1:p1", "w2:p1", "gone:p1"} and a.state["opened"]["w2:p1"] == pytest.approx(now - 10)
    h.shared.merge({"hidden": {"w1:p1": None}}, "phone", now)                          # brought back in the app
    a.share_sync(now + 3)
    assert "w1:p1" not in a.state["hidden"] and "w1:p1" not in h.view()["hidden"] and len(h.posts) == 1


def test_a_list_cleared_in_the_app_is_cleared_in_gv(make):
    now, h = time.time(), Hub()
    a = make(h)
    assert gv.is_ready(a.rows[0], a.state.get("opened") or {}, now)
    h.shared.merge({"cleared": now}, "phone", now)
    a.share_sync(now)
    assert not gv.is_ready(a.rows[0], a.state["opened"], now) and h.posts == []


def test_hiding_in_gv_reaches_the_hub_even_after_a_break(make):
    now, h = time.time(), Hub()
    a = make(h)
    a.share_sync(now)
    h.down = True
    a.toggle_hidden(a.rows[0])
    with pytest.raises(gv.HubError):
        a.share_sync(now + 3)
    assert a.state["hidden"] == ["w1:p1"]
    h.down = False
    a.share_sync(now + 6)
    assert h.view()["hidden"] == {"w1:p1": "/a"} and a.state["share_out"] == {} and a.state["hidden"] == ["w1:p1"]
    a.toggle_hidden(a.rows[0])
    a.share_sync(now + 9)
    assert h.view()["hidden"] == {} and a.state["hidden"] == []


def test_a_change_made_while_the_last_one_is_on_its_way_still_goes(make):
    now, h = time.time(), Hub()
    a = make(h)
    a.share_sync(now)
    a.toggle_hidden(a.rows[0])
    real = h.post

    def slow(path, body, timeout=40):
        out = real(path, body, timeout)
        a.toggle_hidden(a.rows[0])                                                      # changed your mind just now
        return out
    h.post = slow
    a.share_sync(now + 3)
    assert a.state["hidden"] == [] and a.state["share_out"] == {"w1:p1": None}
    h.post = real
    a.share_sync(now + 6)
    assert h.view()["hidden"] == {}


def test_a_reused_id_in_another_folder_is_not_handed_over(make):
    h = Hub()
    make(h, hidden=["w1:p1"], hidden_cwd={"w1:p1": "/old"}).share_sync(time.time())
    assert h.view()["hidden"] == {}


def test_a_fast_clock_does_not_repeat_a_read_mark_forever(make):
    now, h = time.time(), Hub()
    a = make(h, opened={"w1:p1": now + 500})
    for k in range(3):
        a.share_sync(now + k)
    assert len(h.posts) == 1


def test_an_older_hub_changes_nothing(make):
    a = make(Hub(features=None), hidden=["w1:p1"], hidden_cwd={"w1:p1": "/a"}, opened={"w1:p1": 5})
    was = copy.deepcopy(a.state)
    a.share_sync(time.time())
    assert a.state == was
