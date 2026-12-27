"""Plan limits: reading when one ends, and carrying on after it. And tasks for a set time."""
import time
from datetime import datetime

import pytest

import appsync
import beacon
import later
import limits
import server
from test_app_auth import hub, post, sign_in  # noqa: F401
from test_auth import secured  # noqa: F401

NOON = datetime(2026, 12, 9, 12, 0).timestamp()              # a Wednesday
BOX = ["─" * 30, "❯", "─" * 30, "  Opus | shop", "  ? for shortcuts"]


def at(*a):
    return datetime(*a).timestamp()


@pytest.mark.parametrize("lines, then", [
    (["⎿ You've hit your session limit · resets 3:45pm"], at(2026, 12, 9, 15, 45)),
    (["You’ve hit your Opus limit · resets 9am"], at(2026, 12, 10, 9, 0)),
    (["You've hit your weekly limit · resets Mon 12:00am"], at(2026, 12, 14, 0, 0)),
    (["You've hit your weekly limit · resets Wed 11:00am"], at(2026, 12, 16, 11, 0)),
    (["You've hit your weekly limit · resets Dec 12 at 6pm"], at(2026, 12, 12, 18, 0)),
    (["You've hit your session limit · resets 3:45pm (Not/AZone)"], None),
    (["■ You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit", "https://chatgpt.com/settings/usage to purchase more credits or try", "again at 3:40 PM."], at(2026, 12, 9, 15, 40)),
    (["■ You've hit your usage limit. Try again at Dec 14th, 2026 9:00 AM."], at(2026, 12, 14, 9, 0)),
    (["You've hit your usage limit. Try again at Feb 30th, 2027 9:00 AM."], None),
    (["You've hit your monthly spend limit · raise it at https://claude.ai/settings/usage"], None),
    (["You've used 85% of your session limit · resets 3:45pm"], None),
    (["⏺ When it says You've hit your session limit · resets 3:45pm, wait."], None),
    (["You've hit your session limit · resets 13:45pm"], None),
])
def test_when_a_limit_ends(lines, then):
    assert limits.until(["⏺ working on it", *lines, *BOX], NOON) == then


def test_only_the_last_thing_said_counts():
    said = "You've hit your session limit · resets 3:45pm"
    assert limits.until([said, *["⏺ more was said"] * 9], NOON) is None
    assert limits.until(["nothing"], NOON) is None and limits.until([], NOON) is None


def test_what_carries_on_by_itself_is_left_alone():
    wait = ["Usage limit reached · limit resets 3:45pm", "Continuing automatically at 3:45pm · esc to cancel"]
    assert limits.look(wait, NOON) == {"until": at(2026, 12, 9, 15, 45), "auto": True}
    said = "You've hit your session limit · resets 3:45pm"
    assert limits.look([said], NOON)["auto"] is False
    assert limits.look([said, "Automatic continue cancelled"], NOON) is None
    assert limits.look([said, "❯ 1. Wait here, then continue automatically at 3:45pm", "  2. Stop"], NOON) is None


def test_a_reporter_started_later_still_reads_the_time_right(tmp_path, monkeypatch):
    f = tmp_path / "record.jsonl"
    f.write_text("{}")
    import os
    os.utime(f, (NOON, NOON))
    monkeypatch.setattr(beacon, "session_record", lambda p, home=None: f)
    p = {"pane_id": "w1:p1", "agent": "claude"}
    lines = ["You've hit your session limit · resets 3:45pm"]
    assert beacon.plan_limit(p, "idle", lines, NOON + 5 * 3600, {})["until"] == at(2026, 12, 9, 15, 45)
    assert beacon.plan_limit(p, "working", lines, NOON, {}) is None
    assert beacon.plan_limit({**p, "agent": "opencode"}, "idle", lines, NOON, {}) is None


def test_the_hub_only_takes_a_limit_that_makes_sense():
    assert beacon._clean_limit({"until": NOON, "auto": "yes", "x": 1}) == {"until": NOON, "auto": False}
    for bad in (None, 5, {}, {"until": "soon"}, {"until": True}, {"until": -1}, {"until": float("inf")}, {"until": float("nan")}):
        assert beacon._clean_limit(bad) is None


# ---------- carrying on ----------
@pytest.fixture
def queue(tmp_path, monkeypatch):
    q = later.Later(tmp_path / "later.json")
    monkeypatch.setattr(server, "LATER", q)
    monkeypatch.setattr(server, "SHARED", appsync.Shared(tmp_path / "shared.json"))
    monkeypatch.setattr(server, "LIMITS", {})
    return q


PANE, ROW = "box/w1:p1", ("idle", "/work/a", "s1")
STOP = {PANE: {"until": NOON + 3600, "auto": False}}


def test_nothing_goes_on_unless_you_asked_for_it(queue):
    server.limit_tick(NOON, STOP, {PANE: ROW})
    assert not queue and server.LIMITS == STOP
    agents = [{"id": PANE}, {"id": "w9:p9"}]
    server.flag_limits(agents)
    assert agents[0]["limit"]["until"] == NOON + 3600 and "limit" not in agents[1]


def test_it_goes_on_once_after_the_reset(queue):
    server.SHARED.carry_on = True
    for i in range(3):
        server.limit_tick(NOON + i, STOP, {PANE: ROW})
    assert len(queue.view()[PANE]) == 1 and queue.view()[PANE][0]["limit"] is True
    sent = []
    send = lambda pane, text: sent.append(text) or True  # noqa: E731
    server.later_tick(NOON + 3600, {PANE: ROW}, send)
    assert not sent
    server.later_tick(NOON + 3600 + server.LIMIT_AFTER_S, {PANE: ROW}, send)
    assert sent == [server.GO_ON]
    server.limit_tick(NOON + 3800, STOP, {PANE: ROW})
    assert not queue                                          # the old words still stand on its screen


@pytest.mark.parametrize("stop", [{"until": NOON + 3600, "auto": True}, {"until": NOON - 7200, "auto": False}])
def test_not_for_one_that_does_it_itself_or_stopped_long_ago(queue, stop):
    server.SHARED.carry_on = True
    server.limit_tick(NOON, {PANE: stop}, {PANE: ROW})
    assert not queue


def test_it_is_dropped_when_the_session_went_on_or_ended_or_you_say_so(queue):
    server.SHARED.carry_on = True
    server.limit_tick(NOON, STOP, {PANE: ROW})
    queue.take({PANE: ("working", *ROW[1:])}, NOON + 5)
    assert not queue
    server.limit_tick(NOON + 9, STOP, {PANE: ROW})
    assert not queue
    other = {PANE: {"until": NOON + 7200, "auto": False}}
    server.limit_tick(NOON + 10, other, {PANE: ROW})
    queue.take({PANE: ("idle", "/work/b", "s2")}, NOON + 20)
    assert not queue
    third = {PANE: {"until": NOON + 9000, "auto": False}}
    server.limit_tick(NOON + 30, third, {PANE: ROW})
    queue.remove(PANE, queue.view()[PANE][0]["id"])
    server.limit_tick(NOON + 40, third, {PANE: ROW})
    assert not queue


def test_the_choice_is_shared_and_kept(tmp_path):
    s = appsync.Shared(tmp_path / "s.json")
    assert s.view()["carry_on"] is False
    s.merge({"carry_on": True}, "phone", NOON)
    s.merge({"opened": {}}, "pad", NOON)
    assert appsync.Shared(tmp_path / "s.json").view()["carry_on"] is True
    with pytest.raises(appsync.SyncError):
        s.merge({"carry_on": 1}, "phone", NOON)


# ---------- a set time ----------
def test_a_task_waits_for_its_time_and_lets_others_go_first(queue, tmp_path):
    queue.add(PANE, "/work/a", "at seven", "t1", NOON, at=NOON + 600)
    queue.add(PANE, "/work/a", "now", "t2", NOON)
    assert later.Later(tmp_path / "later.json").view()[PANE][0]["at"] == NOON + 600
    assert "at" not in queue.view()[PANE][1]
    assert queue.take({PANE: ROW}, NOON + 1)[1]["id"] == "t2"
    assert queue.take({PANE: ROW}, NOON + 599) is None
    assert queue.take({PANE: ("working", *ROW[1:])}, NOON + 601) is None
    assert queue.take({PANE: ROW}, NOON + 700)[1]["id"] == "t1"


@pytest.mark.parametrize("when", [NOON + 90 * 86400, -1, "7:00", True, float("nan")])
def test_a_time_that_makes_no_sense_is_refused(queue, when):
    with pytest.raises(later.LaterError):
        queue.add(PANE, "/a", "x", "t", NOON, at=when)


def test_the_app_can_set_a_time(hub, queue, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "later_rows", lambda: {PANE: ROW})
    monkeypatch.setattr(server, "ACT_SEEN", {})
    token, _ = sign_in(hub)
    t = time.time() + 3600
    r = post(hub, "/api/app/later", {"op": "add", "pane": PANE, "text": "hi", "id": "x1", "at": t}, token)
    assert r[0] == 200 and queue.view()[PANE][0]["at"] == t
    assert post(hub, "/api/app/later", {"op": "add", "pane": PANE, "text": "hi", "id": "x2", "at": "soon"}, token)[0] == 400
