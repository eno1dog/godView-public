"""Tests for what keeps every phone and tablet the same: shared state, and hearing about a change at once."""
import gzip
import http.client
import json
import stat
import threading
import time

import pytest

import appsync
import server
from test_app_auth import get, hub, post, sign_in  # noqa: F401  (hub is a fixture)
from test_auth import req, secured  # noqa: F401


@pytest.fixture
def live(hub, monkeypatch):  # noqa: F811
    shared, state = appsync.Shared(), {"sig": 1}
    monkeypatch.setattr(server, "SHARED", shared)
    monkeypatch.setattr(server, "LIVE", appsync.Live(lambda: state["sig"], shared, every=0.02))
    return hub, state


def sync(port, token, agents="", rev="", wait=0):
    return get(port, f"/api/app/sync?agents={agents}&rev={rev}&wait={wait}", token)


def test_reads_only_move_forward_and_hiding_can_be_undone():
    s = appsync.Shared()
    s.merge({"opened": {"a": 50}, "cleared": 40, "hidden": {"a": "/work/a", "b": ""}}, "phone", 100)
    s.merge({"opened": {"a": 30, "c": 999}, "cleared": 10, "hidden": {"a": None}}, "tablet", 100)
    v = s.view()
    assert v["opened"] == {"a": 50, "c": 100} and v["cleared"] == 40 and v["hidden"] == {"b": ""}      # a clock ahead of the hub's is held back


def test_snoozing_is_shared_ends_by_itself_and_outlives_a_restart(tmp_path):
    f = tmp_path / "shared.json"
    s = appsync.Shared(f)
    s.merge({"snoozed": {"a": {"until": 200, "folder": "/a"}, "b": {"until": 90, "folder": ""}}}, "phone", 100)
    assert s.view()["snoozed"] == {"a": {"until": 200, "folder": "/a"}}                        # b's time is over
    assert s.is_snoozed("a", 150) and s.is_snoozed("a", 150, "/a") and not s.is_snoozed("a", 150, "/other") and not s.is_snoozed("a", 201) and not s.is_snoozed("x", 1)
    assert appsync.Shared(f).is_snoozed("a", 150)
    rev = s.rev
    s.merge({"snoozed": {"a": None}}, "tablet", 110)
    assert s.view()["snoozed"] == {} and s.rev == rev + 1
    f.write_text('{"cleared": 1, "opened": {"z": 2}, "hidden": {}}')                          # kept by a hub from before this
    assert appsync.Shared(f).view()["opened"] == {"z": 2} and appsync.Shared(f).view()["snoozed"] == {}
    for bad in ({"a": 5}, {"a": {"until": 5}}, {"a": {"until": True, "folder": ""}}, {"a": {"until": 1e12, "folder": ""}}, {"a": {"until": float("nan"), "folder": ""}}):
        with pytest.raises(appsync.SyncError):
            s.merge({"snoozed": bad}, "phone", 100)


def test_the_last_words_typed_win_and_sending_empties_them_everywhere():
    s = appsync.Shared()
    s.merge({"drafts": {"a": "hel"}}, "phone", 1)
    one = s.view()["drafts"]["a"]
    s.merge({"drafts": {"a": "hello"}}, "tablet", 2)
    two = s.view()["drafts"]["a"]
    assert one["by"] == "phone" and two == {"text": "hello", "by": "tablet", "rev": two["rev"]} and two["rev"] > one["rev"]
    s.merge({"drafts": {"a": ""}}, "phone", 3)
    assert s.view()["drafts"]["a"]["text"] == ""


def test_nothing_new_is_not_a_change():
    s = appsync.Shared()
    c = {"opened": {"a": 5}, "hidden": {"a": "/x"}, "drafts": {"a": "x"}}
    s.merge(c, "phone", 10)
    assert s.merge(c, "tablet", 11) == s.rev == 1


def words(s, pane="a"):
    return s.view()["drafts"].get(pane, {}).get("text")


def test_emptied_words_are_news_even_to_a_hub_that_forgot_them(tmp_path):
    s = appsync.Shared(tmp_path / "s.json")
    s.merge({"drafts": {"a": "hello"}}, "tablet", 1)
    s = appsync.Shared(tmp_path / "s.json")                                  # the hub restarts: the words were only in memory
    assert s.view()["drafts"] == {}
    s.merge({"drafts": {"a": ""}}, "phone", 2)                               # sent from the phone
    assert s.view()["drafts"]["a"] == {"text": "", "by": "phone", "rev": s.rev} and s.rev > 0
    s = appsync.Shared(tmp_path / "s.json")                                  # and again, while the tablet sleeps
    assert s.view()["drafts"]["a"] == {"text": "", "by": "phone", "rev": 1} and s.rev == 1
    s.merge({"drafts": {"a": "new"}}, "tablet", 3)
    assert words(s) == "new" and words(appsync.Shared(tmp_path / "s.json")) is None      # being written again: no longer emptied, and still not on disk
    assert "new" not in (tmp_path / "s.json").read_text()
    (tmp_path / "s.json").write_text('{"cleared": 1, "opened": {}, "hidden": {}, "emptied": {"a": 5}}')
    assert appsync.Shared(tmp_path / "s.json").view()["drafts"] == {}


def test_a_message_that_arrived_empties_its_words_everywhere():
    s = appsync.Shared()
    s.merge({"drafts": {"a": "hello wor", "b": "other"}}, "tablet", 10)
    assert s.sent("a", "hello world", 20, 21) and words(s) == "" and words(s, "b") == "other"
    assert s.view()["drafts"]["a"]["by"] is None                             # for every device, the sender too
    s.merge({"drafts": {"a": "h"}}, "phone", 30)
    assert not s.sent("a", "hello again", 29, 31) and words(s) == "h"        # begun after that one was sent
    assert not s.sent("b", "Yes, go ahead.", 40, 41) and words(s, "b") == "other"      # a quick answer leaves what you were writing


def test_words_a_sleeping_device_still_had_are_dropped_if_they_were_sent_since():
    s = appsync.Shared()
    s.sent("a", "hello world", 20, 21)
    rev = s.rev
    s.merge({"drafts": {"a": "hello wor"}, "typed": {"a": 15}}, "tablet", 30)
    assert words(s) == "" and s.rev == rev + 1 and s.view()["drafts"]["a"]["by"] is None      # so the tablet hears it as well
    s.merge({"drafts": {"a": "hello world"}, "typed": {"a": 25}}, "phone", 31)
    assert words(s) == "hello world"                                         # typed again, or given back because it failed
    s.merge({"drafts": {"a": "something else"}, "typed": {"a": 15}}, "tablet", 32)
    assert words(s) == "something else"
    s.merge({"drafts": {"a": "hello"}, "typed": "no"}, "tablet", 33)         # an app from before this doesn't say when
    assert words(s) == "hello"


def test_a_reporter_that_restarts_does_not_make_every_chat_young_again(monkeypatch):
    monkeypatch.setattr(server, "REMOTE_SINCE", {})
    def look(now, *panes):
        rows = [{"pane_id": i, "agent_status": st, "since_s": s} for i, st, s in panes]
        server.keep_ages("box", rows, now)
        return [r["since_s"] for r in rows]
    assert look(1000, ("a", "done", 500), ("b", "idle", 900)) == [500, 900]
    assert look(1010, ("a", "done", 0), ("b", "idle", 0)) == [510, 910]                      # the reporter restarted
    assert look(1015, ("a", "done", 5), ("b", "idle", 5)) == [515, 915]                      # and counts from there
    server.REMOTE_SINCE = json.loads(json.dumps(server.REMOTE_SINCE))                        # the hub restarted: it is in its file
    assert look(1020, ("a", "done", 10), ("b", "working", 1)) == [520, 1]                    # one that really changed
    assert look(1025, ("a", "done", 1), ("b", "working", 6)) == [1, 6]                       # went off and finished again between two looks
    assert look(1030, ("a", "idle", 0), ("b", "working", 0)) == [0, 11]                      # restarted, and one changed meanwhile


@pytest.mark.parametrize("bad", [[], {"opened": []}, {"opened": {"a": "x"}}, {"opened": {"a": True}}, {"opened": {"a": float("nan")}}, {"opened": {"": 1}}, {"opened": {"a\n": 1}},
                                 {"cleared": -1}, {"hidden": {"a": 1}}, {"hidden": {"a": "x" * 1001}}, {"drafts": {"a": None}}, {"drafts": {"a": "x" * 20001}},
                                 {"drafts": {str(i): "x" for i in range(51)}}])
def test_a_bad_change_is_refused_whole(bad):
    s = appsync.Shared()
    with pytest.raises(appsync.SyncError):
        s.merge({"cleared": 5, **bad} if isinstance(bad, dict) else bad, "phone", 10)
    assert s.rev == 0 and s.view()["cleared"] == 0


def test_a_restart_keeps_what_you_read_and_hid_but_never_writes_half_written_messages(tmp_path):
    f = tmp_path / "app_shared.json"
    appsync.Shared(f).merge({"opened": {"a": 5}, "hidden": {"b": "/b"}, "drafts": {"a": "private words"}}, "phone", 10)
    assert "private words" not in f.read_text() and stat.S_IMODE(f.stat().st_mode) == 0o600
    v = appsync.Shared(f).view()
    assert v["opened"] == {"a": 5} and v["hidden"] == {"b": "/b"} and v["drafts"] == {}
    f.write_text('{"cleared": [], "opened": 3}')
    assert appsync.Shared(f).view()["opened"] == {}


def test_a_failed_save_changes_nothing(tmp_path):
    s = appsync.Shared(tmp_path / "gone" / "x.json")
    with pytest.raises(OSError):
        s.merge({"cleared": 5}, "phone", 10)
    assert s.view()["cleared"] == 0 and s.rev == 0


def test_a_spinner_is_not_news_but_a_new_state_title_or_request_is():
    p = {"pane_id": "w1:p1", "agent_status": "working", "terminal_title": "⠋ Fix login", "revision": 1}
    one = appsync.signature([p])
    assert appsync.signature([{**p, "terminal_title": "⠙ Fix login", "revision": 2}]) == one
    assert appsync.signature([{**p, "terminal_title": "⠙ Add tests"}]) != one != appsync.signature([{**p, "agent_status": "idle"}])
    b = {**p, "agent_status": "blocked"}
    assert appsync.signature([b]) != appsync.signature([{**b, "revision": 2}])
    assert appsync.signature([], {"a": {"sig": "1"}}) != appsync.signature([], {"a": {"sig": "2"}})


def test_many_waiting_devices_cost_one_look_and_a_failed_look_is_not_news():
    looks, clock = [], [0.0]
    sig = {"v": "a"}
    live = appsync.Live(lambda: looks.append(1) or sig["v"], appsync.Shared(), every=1, clock=lambda: clock[0], sleep=lambda s: None)
    tags = {live.agents() for _ in range(10)}
    assert len(looks) == 1 and len(tags) == 1
    clock[0], sig["v"] = 2, None
    assert {live.agents()} == tags and len(looks) == 2


def test_a_waiting_device_hears_about_a_change_at_once_and_otherwise_waits(live):
    port, state = live
    token = sign_in(port)[0]
    _, first = sync(port, token)
    assert first["shared"]["drafts"] == {} and first["device"]
    t = time.time()
    _, same = sync(port, token, first["agents"], first["rev"], 0.3)
    assert time.time() - t >= 0.28 and (same["agents"], same["rev"]) == (first["agents"], first["rev"]) and "shared" not in same
    threading.Timer(0.2, lambda: state.update(sig=2)).start()
    t = time.time()
    _, new = sync(port, token, first["agents"], first["rev"], 10)
    assert time.time() - t < 2 and new["agents"] != first["agents"] and new["rev"] == first["rev"]


def test_one_device_sees_what_another_did(live):
    port, _ = live
    phone, tablet = sign_in(port, "Phone")[0], sign_in(port, "Tablet")
    _, first = sync(port, tablet[0])
    threading.Timer(0.2, lambda: post(port, "/api/app/sync", {"drafts": {"w1:p1": "half a mess"}, "opened": {"w1:p1": 5}}, phone)).start()
    _, new = sync(port, tablet[0], first["agents"], first["rev"], 10)
    assert new["shared"]["drafts"]["w1:p1"]["text"] == "half a mess" and new["shared"]["drafts"]["w1:p1"]["by"] != new["device"] == tablet[1]
    post(port, "/api/action", {"op": "nonsense"}, phone)
    assert sync(port, tablet[0], new["agents"], new["rev"])[1]["agents"] != new["agents"]              # anything done on one makes the others look
    assert "half a mess" not in server.AUDIT_FILE.read_text()


def test_sync_needs_a_device_and_stops_when_it_is_signed_out(live):
    port, _ = live
    token, did = sign_in(port)
    assert sync(port, "gvd_nope")[0] == 401 and post(port, "/api/app/sync", {}, "gvd_nope")[0] == 401
    assert post(port, "/api/app/sync", {"opened": 3}, token)[0] == 400
    assert sync(port, token, wait="nan")[0] == 200 and sync(port, token, wait="x")[0] == 200
    _, first = sync(port, token)
    threading.Timer(0.1, lambda: server.DEVICES.revoke(did)).start()
    assert sync(port, token, first["agents"], first["rev"], 0.4)[0] == 401


def test_big_answers_are_compressed_for_the_app_only(live, monkeypatch):
    port, _ = live
    token = sign_in(port)[0]
    monkeypatch.setattr(server, "wall_payload", lambda: {"agents": ["x" * 50] * 200})
    c = http.client.HTTPConnection("127.0.0.1", port)
    c.request("GET", "/api/wall", headers={"Authorization": "Bearer " + token, "Accept-Encoding": "gzip"})
    r = c.getresponse()
    body = r.read()
    assert r.getheader("Content-Encoding") == "gzip" and len(body) < 1000 and len(json.loads(gzip.decompress(body))["agents"]) == 200
    assert "content-encoding" not in {k.lower() for k in req(port, "GET", "/api/wall", headers={"Authorization": "Bearer " + token})[1]}
