"""The chat that is shown, and the one a message goes to, is the one on that terminal's screen. Never a neighbour's."""
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import beacon  # noqa: E402
import opencode_scan  # noqa: E402
import server  # noqa: E402
import transcripts  # noqa: E402

A, B, C = ("0a%06d-0000-4000-8000-000000000000" % i for i in (1, 2, 3))
LINE = "─" * 40


def claudes(home, *recs):
    d = home / ".claude" / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    for f in d.glob("*.json"):
        f.unlink()
    for pid, r in enumerate(recs, 100):
        (d / f"{pid}.json").write_text(json.dumps({"pid": pid, "startedAt": pid, **r}))


def shown(home, screen="", said=None):
    p = {"pane_id": "w1:p1", "agent": "claude", "cwd": "/work", "agent_session": {"value": said} if said else None}
    transcripts.claude_on_screen([p], lambda pid: screen, home, lambda pid: "w1:p1")
    return (p["agent_session"] or {}).get("value"), p.get("session_unclear", False)


FRONT = {"sessionId": A, "kind": "interactive", "name": "shop"}
BACK = {"sessionId": B, "kind": "bg", "jobId": "job1", "name": "adverts"}
BACK2 = {"sessionId": C, "kind": "bg", "jobId": "job2", "name": "docs"}


def test_a_background_claude_does_not_take_over_the_terminal_it_was_started_from(tmp_path):
    claudes(tmp_path, FRONT, BACK)
    assert shown(tmp_path, said=B) == (A, False)                       # herdr remembers the last one that spoke up
    claudes(tmp_path, {**FRONT, "parkedJobId": "job2"}, BACK, BACK2)
    assert shown(tmp_path, said=B) == (C, False)                       # it handed the screen to a background one


def test_the_name_on_the_screen_has_the_last_word(tmp_path):
    claudes(tmp_path, {**FRONT, "parkedJobId": "job2"}, BACK, BACK2)
    assert shown(tmp_path, f"hi\n{LINE} adverts ─\n> \n{LINE}\n", said=C) == (B, False)
    assert shown(tmp_path, f"{LINE} something else ─\n", said=C) == (None, True)      # it disagrees with all of them: none
    claudes(tmp_path, {**FRONT, "parkedJobId": "gone"}, BACK)
    assert shown(tmp_path, said=B) == (None, True)


def test_the_terminals_own_process_beats_what_herdr_heard(tmp_path):
    claudes(tmp_path, FRONT)
    assert shown(tmp_path, said=B) == (A, False)                       # B was a background one that has ended since, or the chat before /clear
    claudes(tmp_path)
    assert shown(tmp_path, said=B) == (B, False)                       # no record at all: herdr's word is all there is
    claudes(tmp_path, FRONT, {"sessionId": C, "kind": "interactive", "entrypoint": "sdk-cli", "name": "helper"})
    assert shown(tmp_path, said=C) == (A, False)                       # a `claude -p` the agent ran itself has no screen


def test_a_background_claude_opened_in_another_terminal(tmp_path):
    """As it was on 2026-12-31: two terminals of the same project, both background sessions started from the first one."""
    front2 = {"sessionId": "0a000009-0000-4000-8000-000000000000", "kind": "interactive", "name": "shop-de", "parkedJobId": "job1"}
    claudes(tmp_path, {**FRONT, "parkedJobId": "job2"}, BACK, BACK2, front2)
    at = {100: "w1:p1", 101: "w1:p1", 102: "w1:p1", 103: "w2:p1"}
    names = {"w1:p1": "docs", "w2:p1": "adverts"}
    for screen in (None, lambda pid: f"{LINE} {names[pid]} ─\n"):
        ps = [{"pane_id": "w1:p1", "agent": "claude", "agent_status": "idle", "agent_session": {"value": B}}, {"pane_id": "w2:p1", "agent": "claude", "agent_session": {"value": front2["sessionId"]}}]
        transcripts.claude_on_screen(ps, screen, tmp_path, at.get)
        assert [p["agent_session"]["value"] for p in ps] == [C, B]
    assert transcripts.claude_pane_session("w2:p1", tmp_path, at.get) == B


def test_a_process_outside_a_terminal_is_not_asked_about_each_time(tmp_path):
    claudes(tmp_path, FRONT)
    asked = []
    for _ in range(3):
        transcripts.claude_on_screen([{"pane_id": "w1:p1", "agent": "claude"}], None, tmp_path, lambda pid: asked.append(pid)) if not asked else None
    who = asked.append
    for _ in range(3):
        transcripts._claude_running(tmp_path, who)
    assert len(asked) == 2                                             # once for each of the two that were asking


def test_claudes_own_summary_is_not_something_you_said():
    row = {"type": "user", "uuid": "u", "timestamp": "2026-01-01T00:00:00Z", "message": {"role": "user", "content": "This session is being continued"}}
    assert transcripts._claude_items(row) and not transcripts._claude_items({**row, "isCompactSummary": True})


@pytest.fixture
def oc(tmp_path):
    def make(*rows):
        db = tmp_path / "oc.db"
        db.unlink(missing_ok=True)
        con = sqlite3.connect(db)
        con.execute("create table session (id text, parent_id text, directory text, title text, time_updated int, time_archived int)")
        con.executemany("insert into session values (?,null,?,?,?,null)", rows)
        con.commit()
        con.close()
        return db
    return make


def ocp(i, title, cwd="/w/a"):
    return {"pane_id": f"w1:p{i}", "agent": "opencode", "cwd": cwd, "terminal_title_stripped": title}


def test_an_opencode_without_a_chat_of_its_own_gets_no_other(oc):
    db = oc(("ses_mine", "/w/a", "Fix login", 1), ("ses_other", "/w/a", "Other work", 9))
    assert opencode_scan.pane_sessions([ocp(1, "OC | Fix login"), ocp(2, "OpenCode")], db=db) == {"w1:p1": "ses_mine"}
    assert opencode_scan.pane_sessions([ocp(2, "OpenCode")], db=db) == {}                 # asked about alone: still no guess
    one = oc(("ses_mine", "/w/a", "Fix login", 1))
    assert opencode_scan.pane_sessions([ocp(1, "")], db=one) == {"w1:p1": "ses_mine"}      # only one it can be
    assert opencode_scan.pane_sessions([ocp(1, ""), ocp(2, "")], db=one) == {}


def test_a_long_opencode_title_is_known_by_its_start_and_a_double_one_not_at_all(oc):
    long = "Make the checkout page faster on slow phones"
    db = oc(("ses_long", "/w/a", long, 1), ("ses_x", "/w/a", "Same", 2), ("ses_y", "/w/a", "Same", 3))
    assert opencode_scan.pane_sessions([ocp(1, "OC | " + long[:37] + "..."), ocp(2, "OC | Same")], db=db) == {"w1:p1": "ses_long"}


def codex(home, *ids, cwd="/work", at=1000):
    d = home / ".codex" / "sessions" / "2026" / "01" / "01"
    d.mkdir(parents=True, exist_ok=True)
    for n, i in enumerate(ids):
        f = d / f"rollout-2026-01-01T00-00-0{n}-{i}.jsonl"
        f.write_text(json.dumps({"payload": {"id": i, "cwd": cwd}}) + "\n")
        os.utime(f, (at + n * 100, at + n * 100))


def test_a_codex_chat_that_is_not_there_is_not_the_newest_one(tmp_path, monkeypatch):
    codex(tmp_path, A, B)
    assert transcripts.codex_file(C, "/work", tmp_path) is None
    assert transcripts.codex_file(None, "/work", tmp_path) is None
    assert transcripts.codex_file(A, "/elsewhere", tmp_path).stem.endswith(A)
    p = {"pane_id": "w1:p1", "agent": "codex", "cwd": "/work"}
    for began, want in ((1050, (B, False)), (900, (None, True)), (2000, (None, True)), (None, (None, True))):
        monkeypatch.setattr(beacon, "_pane_began", lambda pane, b=began: b)
        assert beacon.chat_on_screen(p, [p], tmp_path) == want, began
    monkeypatch.setattr(beacon, "_pane_began", lambda pane: 1050)
    assert beacon.chat_on_screen(p, [p, {**p, "pane_id": "w1:p2"}], tmp_path) == (None, True)      # two Codex in one folder
    assert beacon.chat_on_screen({**p, "cwd": "/new"}, [p], tmp_path) == (None, False)             # nothing written yet: nothing unclear


def test_a_reporter_types_only_into_the_chat_that_was_read():
    typed, now = [], {"panes": [{"pane_id": "w1:p1", "agent": "claude", "agent_session": {"value": A}}]}

    def send(**a):
        return beacon.execute({"op": "send_prompt", "args": {"pane": "w1:p1", "text": "go", **a}}, runner=lambda *x: typed.append(x) or (True, "ok"),
                              status_of=lambda p: "idle", agent_of=lambda p: "claude", herdr_snapshot=lambda: now)
    assert send(session=B) == (False, beacon.WRONG_CHAT) and not typed
    assert send(session=A)[0] and send()[0] and len(typed) == 2                  # an older app says nothing about the chat
    now["panes"][0].update(agent_session=None, session_unclear=True)
    assert send(session=A) == (False, beacon.UNCLEAR_SEND) and len(typed) == 2


def test_the_hub_says_which_way_it_went_wrong(monkeypatch):
    p = {"pane_id": "w1:p1", "agent": "claude", "cwd": "/work", "agent_session": {"value": A}}
    monkeypatch.setattr(server, "local_pane", lambda pane: p)
    monkeypatch.setitem(server.PANE_META, "panes", {"w1:p1": p})
    assert server.wrong_chat("w1:p1", A) is None and server.wrong_chat("w1:p1", None) is None
    said = server.wrong_chat("w1:p1", B)
    assert said["wrong_chat"] is True and said["ok"] is False
    p.update(agent_session=None, session_unclear=True)
    assert server.wrong_chat("w1:p1", A)["unclear"] is True
    st, body = server.chat_view({"pane": ["w1:p1"]})
    assert st == 409 and body["unclear"] is True and "messages" not in body


def test_the_wall_and_an_alert_name_the_chat(monkeypatch):
    here = {"w1:p1": {"pane_id": "w1:p1", "agent_session": {"value": A}}, "w1:p2": {"pane_id": "w1:p2", "agent_session": None, "session_unclear": True}}
    monkeypatch.setattr(server, "PANE_SESSIONS", {})
    monkeypatch.setattr(server, "MACHINES", {"studio": {"t": server.time.time(), "data": {"panes": [{"pane_id": "w5:p1", "session_id": B}, {"pane_id": "w5:p2"}]}}})
    assert server.chats_now(here) == {"w1:p1": A, "studio/w5:p1": B}
    monkeypatch.setattr(server, "local_pane", here.get)
    assert [server.chat_of(p) for p in ("w1:p1", "w1:p2", "studio/w5:p1", "studio/w5:p2", "gone/w1:p1", None)] == [A, None, B, None, None, None]


def test_background_claude_sessions_get_rows_of_their_own(tmp_path):
    import agent_scan
    ids = {n: f"0b00000{n}-0000-4000-8000-000000000000" for n in range(1, 6)}
    recs = tmp_path / ".claude" / "sessions"
    recs.mkdir(parents=True)

    def rec(pid, n, **more):
        (recs / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": ids[n], "cwd": "/work/app", "kind": "interactive", **more}))
    rec(11, 1, parkedJobId="aaaa")                                       # a terminal that shows the background session aaaa
    rec(12, 2, kind="bg", jobId="aaaa", name="shown-one", status="busy")
    rec(13, 3, kind="bg", jobId="bbbb", name="night-work", status="busy")
    rec(14, 4, kind="bg", jobId="cccc", name="ended", status="busy")
    (recs / "15.json").write_text("{half")
    chats = tmp_path / ".claude" / "projects" / "-work-app"
    chats.mkdir(parents=True)
    for n in (3, 5):
        (chats / f"{ids[n]}.jsonl").write_text("{}\n")
    found = agent_scan.background(tmp_path, alive=lambda pid: pid != 14)
    assert [t["pid"] for t in found] == [13]
    later = int(time.time() * 1000) + 3_600_000                          # nothing written for an hour, but it says it works
    row, = agent_scan.discover(found, tmp_path, now_ms=later)
    assert (row["session"], row["title"], row["status"], row["background"]) == (ids[3], "night-work", "working", True)
    # a terminal outside herdr shows its own chat, not the newest one in the folder
    rec(16, 3)
    row, = agent_scan.discover([{"tool": "claude", "pid": 16, "cwd": "/work/app"}], tmp_path, now_ms=later)
    assert row["session"] == ids[3] and "background" not in row
    rec(17, 4)                                                           # nothing written yet: still never another chat
    assert agent_scan.discover([{"tool": "claude", "pid": 17, "cwd": "/work/app"}], tmp_path)[0]["session"] == ids[4]


def test_claudes_own_helpers_are_not_agents():
    import agent_scan
    lines = ["  21 1 /x/claude daemon run --origin transient", "  22 21 claude bg-pty-host --bg-pty-host /tmp/a.sock 200 50 -- /x", "  23 22 claude bg-spare --bg-spare /tmp/a.sock", "  24 1 claude --model opus"]
    assert [t["pid"] for t in agent_scan.live_terminals(lambda: lines, lambda pid: "/work/app")] == [24]


def test_another_sessions_finish_is_not_this_ones(tmp_path):
    def status(herdr, *recs):
        claudes(tmp_path, *recs)
        p = {"pane_id": "w1:p1", "agent": "claude", "cwd": "/work", "agent_status": herdr, "agent_session": {"value": B}}
        transcripts.claude_on_screen([p], None, tmp_path, lambda pid: "w1:p1")
        return p["agent_status"]
    assert status("done", {**FRONT, "status": "busy"}, {**BACK, "status": "idle"}) == "working"
    assert status("working", {**FRONT, "status": "idle"}, {**BACK, "status": "busy"}) == "idle"
    assert status("blocked", {**FRONT, "status": "busy"}, BACK) == "blocked"        # a question on the screen stays one
    assert status("done", {**FRONT, "status": "idle"}, BACK) == "done"


def test_a_terminal_of_another_herdr_session_with_the_same_name_is_not_this_one():
    def env(*more):
        return ["claude", "HERDR_ENV=1", "HERDR_PANE_ID=w1:p1", *more]
    assert transcripts._own_pane(env(), None) == transcripts._own_pane(env("HERDR_SESSION=default"), "") == "w1:p1"
    assert transcripts._own_pane(env("HERDR_SESSION=spare"), None) is None and transcripts._own_pane(env(), "spare") is None
    assert transcripts._own_pane(env("HERDR_SESSION=spare"), "spare") == "w1:p1" and transcripts._own_pane(["claude"], None) is None
