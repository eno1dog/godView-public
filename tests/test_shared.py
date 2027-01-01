"""What you have read, hidden and half-written is kept by the hub, so the app, the pages and gv show the same."""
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


@pytest.fixture(autouse=True)
def no_herdr(monkeypatch):
    """Never this computer's own herdr: when it is busy, its answer takes longer than these tests wait."""
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (False, "herdr not found on PATH"))


def test_the_pages_and_the_app_share_the_list_and_its_drafts(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "SHARED", appsync.Shared())
    t, now = sign_in(hub)[0], time.time()
    assert post(hub, "/api/app/sync", {"drafts": {"w1:p1": "half a thought"}, "hidden": {"w2:p1": "/b"}}, t)[0] == 200
    code, _, out = post(hub, "/api/shared", {"opened": {"w1:p1": now - 5}, "hidden": {"w3:p1": "/c", "w2:p1": None},
                                              "drafts": {"w1:p1": "no"}, "by": "phone"}, t)
    assert code == 200 and out["hidden"] == {"w3:p1": "/c"} and out["opened"]["w1:p1"] == pytest.approx(now - 5)
    assert out["drafts"]["w1:p1"]["text"] == "no" and out["drafts"]["w1:p1"]["by"] == "phone"
    assert get(hub, "/api/shared", t)[1]["drafts"]["w1:p1"]["text"] == "no"
    assert get(hub, "/api/app/sync", t)[1]["shared"]["drafts"]["w1:p1"]["text"] == "no"
    assert post(hub, "/api/shared", {"drafts": {"w1:p1": "from gv"}, "by": "gv"}, t)[2]["drafts"]["w1:p1"]["by"] == "gv"
    assert post(hub, "/api/shared", {"drafts": {"w1:p1": 5}}, t)[0] == 400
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
        return {k: v[k] for k in ("rev", "cleared", "opened", "hidden", "drafts")}

    def get(self, path):
        if self.down:
            raise gv.HubError("hub unreachable", not_sent=True)
        if path == "/api/app/hello":
            if self.features is None:
                raise gv.HubError("not found", not_sent=True, code=404)
            return {"features": list(self.features)}
        assert path == "/api/shared"
        return self.view()

    def post(self, path, body, timeout=40):
        self.posts.append(copy.deepcopy(body))
        self.shared.merge(body, body.get("by") if isinstance(body, dict) else None, time.time())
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


@pytest.mark.parametrize("code", [500, 400, None])
def test_a_share_that_keeps_failing_never_stops_the_rest_of_gv(make, monkeypatch, code):
    """The loader's own order: tasks, the manager, the pet and the rest go on; a refused change is not offered forever."""
    h, ran = Hub(), []
    a = make(h)
    a.share_sync(time.time())
    a.toggle_hidden(a.rows[0])

    def no(path, body, timeout=40):
        h.posts.append(body)
        raise gv.HubError("no", not_sent=code == 400, code=code)
    h.post, a.stop, a.err, clock = no, False, "", [time.time()]
    monkeypatch.setattr(gv.time, "time", lambda: clock[0])
    monkeypatch.setattr(gv.time, "sleep", lambda s: None)
    a.load = lambda: clock.__setitem__(0, clock[0] + 3)
    for name in ("send_later", "follow_tick", "pet_sync"):
        monkeypatch.setattr(a, name, lambda now, name=name: ran.append(name), raising=False)

    def last(now):
        ran.append("idle_wake")
        a.stop = ran.count("idle_wake") >= 12
    a.idle_wake = last
    a._loader()
    assert {ran.count(n) for n in ("send_later", "follow_tick", "pet_sync", "idle_wake")} == {12}
    assert len(h.posts) == (1 if code == 400 else 2)                                    # again after half a minute, not every pass
    assert a.state["share_out"] == ({} if code == 400 else {"w1:p1": "/a"})


def test_a_key_press_while_the_answer_is_taken_in_is_never_lost(make, monkeypatch):
    now, h = time.time(), Hub()
    a = make(h)
    a.share_sync(now)
    a.toggle_hidden(a.rows[0])
    real, press = gv.shared_in, []

    def slow(state, hub, live):
        press.append(threading.Thread(target=a.toggle_hidden, args=(a.rows[1],)))
        press[0].start()
        time.sleep(0.1)
        return real(state, hub, live)
    monkeypatch.setattr(gv, "shared_in", slow)
    a.share_sync(now + 3)
    press[0].join()
    monkeypatch.setattr(gv, "shared_in", real)
    assert set(a.state["hidden"]) == {"w1:p1", "w2:p1"}
    a.share_sync(now + 6)
    assert set(h.view()["hidden"]) == {"w1:p1", "w2:p1"} == set(a.state["hidden"])


def test_a_draft_from_the_phone_is_there_in_gv_and_a_draft_from_gv_goes_back(make):
    now, h = time.time(), Hub()
    h.shared.merge({"drafts": {"w1:p1": "half a thought"}}, "phone", now)
    h.shared.merge({"drafts": {"w2:p1": "older words"}, "hidden": {"w2:p1": "/b"}}, "dev_app_1", now)
    a = make(h)
    a.share_sync(now)
    assert gv.draft_text(a.state, "w1:p1") == "half a thought" and gv.draft_note(a.state, "w1:p1") == "draft from the phone"
    assert gv.draft_note(a.state, "w2:p1") == "draft from the app"
    a.state["draft_out"] = {"w1:p1": "from gv"}
    a.share_sync(now + 3)
    assert h.posts[-1] == {"drafts": {"w1:p1": "from gv"}, "by": "gv"}
    assert h.view()["drafts"]["w1:p1"]["text"] == "from gv" and h.view()["drafts"]["w1:p1"]["by"] == "gv"
    assert a.state.get("draft_out") == {} and gv.draft_text(a.state, "w1:p1") == "from gv"
    a.state["draft_out"] = {"w1:p1": ""}                          # sent or cleared: it empties everywhere
    a.share_sync(now + 6)
    assert h.view()["drafts"]["w1:p1"]["text"] == "" and gv.draft_note(a.state, "w1:p1") == ""


def test_a_draft_typed_in_gv_survives_a_failed_post_and_is_sent_again(make):
    now, h = time.time(), Hub()
    a = make(h)
    a.share_sync(now)
    a.state["draft_out"] = {"w1:p1": "still typing"}
    h.down = True
    with pytest.raises(gv.HubError):
        a.share_sync(now + 3)
    assert a.state["draft_out"] == {"w1:p1": "still typing"}
    h.down = False
    a.share_sync(now + 6)
    assert h.view()["drafts"]["w1:p1"]["text"] == "still typing"


def test_putting_the_news_away_is_shared_and_only_moves_forward(tmp_path):
    """One device putting "While you were away" away puts it away on the others; an older clock never rewinds it."""
    now = time.time()
    sh = appsync.Shared(tmp_path / "shared.json")
    assert sh.view()["away"] == 0
    sh.merge({"away": now - 30}, "phone", now)
    assert sh.view()["away"] == pytest.approx(now - 30)
    sh.merge({"away": now - 90}, "tablet", now)                               # older: ignored
    assert sh.view()["away"] == pytest.approx(now - 30)
    assert appsync.Shared(tmp_path / "shared.json").view()["away"] == pytest.approx(now - 30)
    sh.merge({"away": now + 5000}, "phone", now)                              # a fast clock is held to now
    assert sh.view()["away"] == pytest.approx(now)
    for bad in ("yesterday", True, -1):
        with pytest.raises(appsync.SyncError):
            sh.merge({"away": bad}, "phone", now)
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"cleared": now - 10, "opened": {}, "hidden": {}, "snoozed": {}, "undone": {}, "carry_on": False}))
    assert appsync.Shared(old).view()["away"] == 0                             # a file from before this keeps working


def test_the_app_hears_about_a_put_away_time_from_any_device(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "SHARED", appsync.Shared())
    t, now = sign_in(hub)[0], time.time()
    assert post(hub, "/api/app/sync", {"away": now - 5}, t)[0] == 200
    assert get(hub, "/api/app/sync", t)[1]["shared"]["away"] == pytest.approx(now - 5)
    assert post(hub, "/api/app/sync", {"away": "soon"}, t)[0] == 400
    assert post(hub, "/api/shared", {"cleared": now}, t)                        # pages and gv don't change it
    code, _, out = post(hub, "/api/shared", {"away": now}, t)
    assert code == 400 or out.get("away") in (None, pytest.approx(now - 5))     # never through the pages
    assert get(hub, "/api/app/sync", t)[1]["shared"]["away"] == pytest.approx(now - 5)
