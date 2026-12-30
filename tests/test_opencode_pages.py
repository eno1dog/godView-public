"""OpenCode stores every step of an answer as its own message: a page of a chat still shows what the person asked."""
import json
import sqlite3

import beacon
import opencode_scan
import pytest
import server


def chat(path, turns, new):
    """A session "s": for each turn what was asked, then that many steps, each with some thinking."""
    con, t = sqlite3.connect(path), 1000
    con.execute("create table session (id text primary key, revert text, time_updated int)")
    con.execute("create table message (id text primary key, session_id text, time_created int, data text)")
    con.execute("create table part (id text primary key, message_id text, session_id text, time_created int, data text)")
    if new:
        con.execute("create table session_message (id text primary key, session_id text, type text, time_created int, data text)")

    def add(role, parts):
        nonlocal t
        t += 10
        mid = f"m{t}"
        if new:
            con.execute("insert into session_message values (?,?,?,?,?)", (mid, "s", role, t, "{}"))
        else:
            con.execute("insert into message values (?,?,?,?)", (mid, "s", t, json.dumps({"role": role})))
        con.executemany("insert into part values (?,?,?,?,?)", [(f"{mid}-{i}", mid, "s", t + i, json.dumps(p)) for i, p in enumerate(parts)])
    for asked, steps, think in turns:
        add("user", [{"type": "text", "text": asked}] if asked else [])
        for i in range(steps):
            add("assistant", [{"type": "reasoning", "text": "hm " * think}, {"type": "tool", "tool": "bash", "state": {"title": f"step {i} " + "x" * 90}}])
        add("assistant", [{"type": "text", "text": f"answer to {asked}"}])
    con.commit()
    con.close()
    return str(path)


def said(page):
    return [x["text"] for m in page["messages"] for x in m["items"] if x["t"] == "text"]


@pytest.mark.parametrize("new", [True, False])
def test_a_long_answer_starts_with_what_was_asked(tmp_path, new):
    db = chat(tmp_path / "o.db", [("first", 2, 1), ("second", 90, 1)], new)
    plain = opencode_scan.conversation("s", limit=40, db=db)
    assert len(plain["messages"]) == 40 and "second" not in said(plain)                     # without `turn`: as it was
    page = opencode_scan.conversation("s", limit=40, db=db, turn=True)
    assert said(page) == ["second", "answer to second"] and len(page["messages"]) == 92 and page["more"]
    back = opencode_scan.conversation("s", before=page["oldest"], limit=40, db=db, turn=True)
    assert said(back) == ["first", "answer to first"] and not back["more"]


def test_a_page_with_what_was_asked_in_it_stays_a_page(tmp_path):
    db = chat(tmp_path / "o.db", [("first", 60, 1), ("second", 3, 1)], True)
    page = opencode_scan.conversation("s", limit=40, db=db, turn=True)
    assert len(page["messages"]) == 40 and said(page) == ["answer to first", "second", "answer to second"]
    back = opencode_scan.conversation("s", before=page["oldest"], limit=20, db=db, turn=True)
    assert said(back) == ["first"] and len(back["messages"]) + 40 == 67 and not back["more"]     # nothing lost, nothing twice


def test_a_very_long_answer_leaves_out_its_oldest_steps_and_says_so(tmp_path):
    db = chat(tmp_path / "o.db", [("first", 1, 1), ("second", 700, 300)], True)
    page = opencode_scan.conversation("s", limit=40, db=db, turn=True)
    assert len(json.dumps(page)) < 50000 and said(page) == ["second", "answer to second"] and page["more"]
    assert not any(x["t"] == "reasoning" for m in page["messages"][:-40] for x in m["items"])
    first = page["messages"][1]["items"][0]
    assert first["name"] == "steps" and first["summary"].endswith("earlier steps are not shown here")
    assert page["messages"][-2]["items"][-1]["summary"].startswith("step 699")                  # the newest are all there
    sent = beacon.fit_json({**page, "tool": "opencode", "replace": True, "messages": [dict(m, at=m["time"]) for m in page["messages"]]})
    assert json.loads(sent)["messages"][0]["items"][0]["text"] == "second"


def test_a_note_of_opencodes_own_is_not_what_was_asked(tmp_path):
    db = chat(tmp_path / "o.db", [("first", 5, 1), ("", 60, 1)], True)
    assert said(opencode_scan.conversation("s", limit=40, db=db, turn=True))[0] == "first"


def test_more_steps_than_are_read_are_never_counted_too_low(tmp_path):
    first = lambda page: page["messages"][1]["items"][0]["summary"]                         # noqa: E731
    a = opencode_scan.conversation("s", limit=40, db=chat(tmp_path / "a.db", [("only", 700, 1)], True), turn=True)
    assert first(a).startswith("more than ")
    b = opencode_scan.conversation("s", limit=40, db=chat(tmp_path / "b.db", [("only", 350, 1)], True), turn=True)
    assert int(first(b).split()[0]) + sum(x["t"] == "tool" for m in b["messages"] for x in m["items"]) - 1 == 350


def test_the_chat_a_person_opens_gets_the_whole_answer_here_and_from_another_computer(tmp_path, monkeypatch):
    db = chat(tmp_path / "o.db", [("first", 1, 1), ("second", 90, 1)], True)
    pane = {"pane_id": "w1:p1", "agent": "opencode", "agent_session": {"value": "s"}}
    monkeypatch.setattr(server, "OC_DB", db)
    monkeypatch.setattr(server, "local_pane", lambda p: pane)
    status, here = server.chat_view({"pane": ["w1:p1"]})
    monkeypatch.setattr(opencode_scan, "find_db", lambda: db)
    monkeypatch.setattr(beacon, "snapshot_from_herdr", lambda: {"panes": [pane]})
    ok, there = beacon.execute({"op": "read_chat", "args": {"pane": "w1:p1"}}, None, lambda p: "idle")
    for body in (here, json.loads(there)):
        assert said(body) == ["second", "answer to second"] and body["replace"] and body["messages"][0]["at"] == body["messages"][0]["time"]
    assert status == 200 and ok
