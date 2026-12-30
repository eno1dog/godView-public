"""What the app's / commands need from the hub: tasks for later, the pet, and resuming a session that ended."""
import json
import os
import stat
import time

import pytest

import beacon
import gvtools
import later
import server
from test_app_auth import get, hub, post, sign_in  # noqa: F401
from test_auth import req, secured  # noqa: F401

SID = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def queue(tmp_path, monkeypatch):
    q = later.Later(tmp_path / "later.json")
    monkeypatch.setattr(server, "LATER", q)
    return q


# ---------- later ----------
def test_a_task_goes_once_and_only_when_the_session_is_free(queue):
    queue.add("box/w1:p1", "/work/a", "run the tests", "t1", 100)
    sent = []
    send = lambda pane, text: sent.append((pane, text)) or True  # noqa: E731
    for status in ("working", "blocked", "unknown"):
        assert server.later_tick(now=100, rows={"box/w1:p1": (status, "/work/a")}, send=send) is None
    assert server.later_tick(now=100, rows={}, send=send) is None and queue
    assert server.later_tick(now=101, rows={"box/w1:p1": ("idle", "/work/a")}, send=send) is True
    assert sent == [("box/w1:p1", "run the tests")] and not queue
    assert server.later_tick(now=200, rows={"box/w1:p1": ("idle", "/work/a")}, send=send) is None


def test_the_next_one_waits_until_the_first_had_time_to_start(queue):
    for i in (1, 2):
        queue.add("w1:p1", "/a", f"task {i}", f"t{i}", 0)
    rows, sent = {"w1:p1": ("done", "/a")}, []
    send = lambda pane, text: sent.append(text) or True  # noqa: E731
    server.later_tick(now=1000, rows=rows, send=send)
    server.later_tick(now=1000 + later.GAP_S - 1, rows=rows, send=send)
    assert sent == ["task 1"]
    server.later_tick(now=1000 + later.GAP_S, rows=rows, send=send)
    assert sent == ["task 1", "task 2"]


def test_what_was_not_typed_is_tried_again_and_what_may_have_been_never_is(queue):
    queue.add("w1:p1", "/a", "one", "t1", 0)
    rows = {"w1:p1": ("idle", "/a")}
    assert server.later_tick(now=100, rows=rows, send=lambda *a: False) is False
    assert queue.view()["w1:p1"][0]["why"] is None
    assert server.later_tick(now=200, rows=rows, send=lambda *a: None) is None
    assert "may not have been sent" in queue.view()["w1:p1"][0]["why"]
    assert server.later_tick(now=300, rows=rows, send=lambda *a: pytest.fail("typed twice")) is None


def test_another_session_in_the_same_place_never_gets_it(queue):
    queue.add("w1:p1", "/a", "one", "t1", 0)
    assert server.later_tick(now=100, rows={"w1:p1": ("idle", "/b")}, send=lambda *a: pytest.fail("wrong session")) is None
    assert queue.view()["w1:p1"][0]["why"] == later.MOVED
    queue.add("w1:p1", "/b", "two", "t2", 0)
    sent = []
    server.later_tick(now=100, rows={"w1:p1": ("idle", "/b")}, send=lambda p, t: sent.append(t) or True)
    assert sent == ["two"]


def test_the_queue_survives_a_restart_in_a_file_only_its_owner_reads(tmp_path):
    f, heard = tmp_path / "later.json", []
    q = later.Later(f, lambda: heard.append(1))
    q.add("w1:p1", "/a", "one", "t1", 5)
    q.add("w1:p1", "/a", "one", "t1", 6)                                    # the same request again
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600 and len(heard) == 2
    again = later.Later(f)
    assert [x["text"] for x in again.view()["w1:p1"]] == ["one"]
    assert again.remove("w1:p1", "nope") is False and again.remove("w1:p1", "t1") is True and not later.Later(f)
    f.write_text("{broken")
    assert not later.Later(f)


def test_limits(queue):
    for bad in ("", "  ", None, "x" * (later.TEXT_MAX + 1)):
        with pytest.raises(later.LaterError):
            queue.add("w1:p1", "/a", bad, "t", 0)
    for i in range(later.MAX_EACH):
        queue.add("w1:p1", "/a", "x", f"t{i}", 0)
    with pytest.raises(later.LaterError):
        queue.add("w1:p1", "/a", "x", "one more", 0)


def test_the_last_look_before_typing(monkeypatch):
    typed = []
    monkeypatch.setattr(server, "herdr", lambda *a, **k: typed.append(a) or (True, {}))
    monkeypatch.setattr(server, "_pane_status", lambda p: "blocked")
    assert server.later_send("w1:p1", "yes") is False and not typed          # Enter would have answered the request
    monkeypatch.setattr(server, "_pane_status", lambda p: "idle")
    assert server.later_send("w1:p1", "yes") is True and typed == [("pane", "run", "w1:p1", "yes")]


def test_a_task_for_another_computer(monkeypatch):
    seen = []
    monkeypatch.setattr(server, "enqueue_command", lambda m, op, a: seen.append((m, op, a)) or "c1")
    for answer, want in ((({"ok": True, "result": ""}, False), True), ((None, True), False), ((None, False), None),
                         (({"ok": False, "result": "agent is waiting on a permission prompt: answer it first"}, False), False), (({"ok": False, "result": "?"}, False), None)):
        monkeypatch.setattr(server, "await_command", lambda *a, answer=answer: answer)
        assert server.later_send("box/w1:p1", "go") is want
    assert seen[0] == ("box", "send_prompt", {"pane": "w1:p1", "text": "go"})


def test_only_sessions_that_can_be_typed_into_count(monkeypatch):
    pane = lambda i, agent: {"pane_id": f"w1:p{i}", "agent": agent, "agent_status": "idle", "cwd": "/a"}  # noqa: E731
    monkeypatch.setattr(server, "herdr", lambda *a, **k: (True, {"result": {"snapshot": {"panes": [pane(1, "claude"), pane(2, None)]}}}))
    rec = lambda t, control: {"t": t, "data": {"control": control, "panes": [pane(3, "codex"), pane(4, "shell")]}}  # noqa: E731
    now = time.time()
    monkeypatch.setattr(server, "MACHINES", {"box": rec(now, True), "watched": rec(now, False), "gone": rec(now - 9999, True)})
    assert set(server.later_rows()) == {"w1:p1", "box/w1:p3"}


def test_the_app_queues_sees_and_removes(hub, queue, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "later_rows", lambda: {"w1:p1": ("working", "/a")})
    tok, _ = sign_in(hub)
    body = {"op": "add", "pane": "w1:p1", "text": "then this", "id": "t1"}
    assert post(hub, "/api/app/later", body, tok)[2] == {"ok": True, "state": "queued", "waiting": 1, "went": False}
    assert get(hub, "/api/app/sync?wait=0", tok)[1]["shared"]["later"]["w1:p1"][0]["text"] == "then this"
    assert post(hub, "/api/app/later", {**body, "id": "t9", "pane": "w9:p9"}, tok)[0] == 404
    assert post(hub, "/api/app/later", {**body, "pane": "w1;rm"}, tok)[0] == 400
    assert post(hub, "/api/app/later", {**body, "id": None}, tok)[0] == 400
    assert post(hub, "/api/app/later", body)[0] == 401
    assert post(hub, "/api/app/later", {"op": "remove", "pane": "w1:p1", "id": "t1"}, tok)[2]["removed"] is True and not queue


# ---------- the pet ----------
@pytest.fixture
def pet(tmp_path, monkeypatch):
    for name, value in {"PET_FILE": tmp_path / "pet.json", "PET": {"profile": None, "busy": 0.0}, "PET_INBOX_FILE": tmp_path / "in.json", "PET_INBOX": {"items": None},
                        "GV_REPORT_FILE": tmp_path / "gv.json", "GV_REPORT": {"data": None}}.items():
        monkeypatch.setattr(server, name, value)
    state = {"pet": "cat", "petlife": {"xp": 300, "stats": {"reply": 4}, "streak": 2, "best_streak": 9, "last_day": ""}}      # level 5
    server.set_gv_report(gvtools.gv_report(state))
    return state


def test_the_digest_carries_the_stats_and_every_pet(pet):
    d = server.pet_digest({"counts": {}}, now=1000)
    assert d["best_streak"] == 9 and d["stats"]["reply"] == 4 and "level 7" in d["next"] and d["wish"] is None
    assert {k["pet"]: k["level"] for k in d["kinds"]}["dragon"] == 20 and all(k["face"] for k in d["kinds"])


def test_pick_and_name_reach_gv_once(hub, pet):  # noqa: F811
    tok, _ = sign_in(hub)
    assert post(hub, "/api/app/pet", {"pet": "dragon"}, tok)[0] == 400              # not at this level
    assert post(hub, "/api/app/pet", {"pet": "unicorn"}, tok)[0] == 400
    assert post(hub, "/api/app/pet", {"pet": "dog"}, tok)[0] == 200 and post(hub, "/api/app/pet", {"pet": "fox"}, tok)[0] == 200
    assert post(hub, "/api/app/pet", {"name": "Rex<script>"}, tok)[0] == 200
    d = server.pet_digest({"counts": {}}, now=1000)
    assert d["name"] == "Rexscript" and d["wish"] == {"pet": "fox"}
    items = get(hub, "/api/gv/inbox", tok)[1]["items"]
    took, _ = gvtools.take_inbox(pet, items)
    assert (pet["pet"], pet["pet_name"]) == ("fox", "Rexscript")
    server.set_gv_report({**gvtools.gv_report(pet), "took": took})
    d = server.pet_digest({"counts": {}}, now=1000)
    assert (d["pet"], d["name"], d["wish"]) == ("fox", "Rexscript", None) and server.pet_inbox_view() == []


def test_xp_from_the_app_is_counted_once_even_when_an_answer_is_lost(pet):
    for kind in ("reply", "reply", "answered"):
        server.pet_inbox_add("xp", kind)
    first = server.pet_inbox_view()
    assert [(x["value"], x["n"]) for x in first] == [("reply", 2), ("answered", 1)]
    gvtools.take_inbox(pet, first)
    server.pet_inbox_add("xp", "reply")                                              # after gv looked: a new entry, not added to the old one
    took, _ = gvtools.take_inbox(pet, server.pet_inbox_view())                       # the first report never arrived, so gv sees them again
    assert pet["petlife"]["xp"] == 300 + 2 * 2 + 3 + 2 and pet["petlife"]["stats"]["reply"] == 7
    server.PET_INBOX["items"] = None                                                 # read back after a hub restart
    server.pet_inbox_took(took)
    assert server.pet_inbox_view() == []


def test_a_message_from_the_app_earns_xp_and_a_failed_one_does_not(hub, pet, monkeypatch):  # noqa: F811
    tok, _ = sign_in(hub)
    monkeypatch.setattr(server, "pane_statuses", lambda: {})
    for ok, rid in ((False, "request-0001"), (True, "request-0002"), (True, "request-0002")):
        monkeypatch.setattr(server, "herdr", lambda *a, ok=ok, **k: (ok, "x"))
        post(hub, "/api/action", {"op": "send_prompt", "args": {"pane": "w1:p1", "text": "hi"}, "request_id": rid}, tok)
    assert [(x["value"], x["n"]) for x in server.pet_inbox_view()] == [("reply", 1)]


# ---------- resume ----------
def _herdr(calls):
    def run(*a):
        calls.append(a)
        return {"result": {"panes": [], "workspace": {"workspace_id": "w5"}, "root_pane": {"pane_id": "w5:p1"}}}
    return run


def test_resuming_uses_the_computers_own_record(tmp_path):
    calls, asked = [], []
    rec = {"id": SID, "title": "Fix the login", "cwd": str(tmp_path), "tool": "claude", "updated": 1}
    past = lambda skip: asked.append(skip) or [rec]  # noqa: E731
    ok, msg = beacon.resume_session(SID, herdr=_herdr(calls), past=past, sleep=lambda s: None)
    assert ok and json.loads(msg)["pane"] == "w5:p1"
    assert calls[1] == ("workspace", "create", "--cwd", str(tmp_path), "--label", "Fix the login", "--no-focus")
    assert calls[2] == ("pane", "run", "w5:p1", "claude --resume " + SID)
    for bad in ("nope", SID + "; rm -rf /", ""):
        assert not beacon.resume_session(bad, herdr=_herdr([]), past=past, sleep=lambda s: None)[0]
    rec["cwd"] = str(tmp_path / "gone")
    assert "no longer exists" in beacon.resume_session(SID, herdr=_herdr([]), past=past, sleep=lambda s: None)[1]
    assert not beacon.execute({"op": "resume_session", "args": {"pane": "w0:p0", "session": SID}}, allow_create=False)[0]


def test_the_app_resumes_on_another_computer(hub, monkeypatch):  # noqa: F811
    tok, _ = sign_in(hub)
    monkeypatch.setattr(server, "MACHINES", {"box": {"t": time.time(), "data": {"past": [{"id": SID}], "control": True, "panes": []}}})
    monkeypatch.setattr(server, "remote_op", lambda m, op, a, wait=0: (True, json.dumps({"pane": "w5:p1", "cwd": "/a"})))
    assert post(hub, "/api/app/resume", {"machine": "box", "session": SID}, tok)[2]["result"]["pane"] == "w5:p1"
    assert post(hub, "/api/app/resume", {"machine": "box", "session": "other"}, tok)[0] == 404
    monkeypatch.setattr(server, "remote_op", lambda *a, **k: (False, "op 'resume_session' is not allowed"))
    assert "too old" in post(hub, "/api/app/resume", {"machine": "box", "session": SID}, tok)[2]["error"]


def test_a_task_sent_again_after_it_went_out_is_not_queued_twice(tmp_path):
    f = tmp_path / "later.json"
    q = later.Later(f)
    assert q.add("w1:p1", "/work", "Run the tests", "t1", 1) == 1
    assert q.take({"w1:p1": ("idle", "/work")}, 100)[1]["text"] == "Run the tests"
    assert q.add("w1:p1", "/work", "Run the tests", "t1", 101) == 0 and not q            # the answer was lost, so the app asks again
    assert q.state("t1") == "sent" and q.state("t2") is None
    q = later.Later(f)
    assert q.add("w1:p1", "/work", "Run the tests", "t1", 102) == 0 and not q            # also after a restart
    f.write_text(json.dumps({"w1:p1": {"cwd": "/work", "tasks": [{"id": "old", "text": "x", "t": 1, "why": None}]}}))
    assert later.Later(f).view()["w1:p1"][0]["id"] == "old"                              # a file from before this


def test_hello_says_what_the_hub_is_and_no_more_until_you_sign_in(hub):  # noqa: F811
    code, out = get(hub, "/api/app/hello", "")[:2]
    assert code == 200 and out == {"app": "godview", "api": 1, "sign_in": True, "join": True}
    out = get(hub, "/api/app/hello", sign_in(hub)[0])[1]
    assert out["name"] and "later" in out["features"] and "sync" in out["features"]


def test_the_lines_on_the_globe_know_when_a_computer_last_spoke(monkeypatch):
    monkeypatch.setattr(server, "MACHINES", {"studio": {"t": 990.0, "data": {}}, "server": {"t": 999.5, "data": {}}})
    monkeypatch.setattr(server, "SENT_AT", {"studio": 998.0})
    assert server.talk_view(1000.0) == {"studio": {"heard": 10.0, "sent": 2.0}, "server": {"heard": 0.5, "sent": None}}
