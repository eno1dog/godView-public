"""Finding words in what was said, in every agent's own records."""
import json
import os
import sqlite3
import time

import pytest

import beacon
import chatsearch
import server
import transcripts
from test_app_auth import get, hub, sign_in  # noqa: F401
from test_auth import secured  # noqa: F401

SID = "11111111-2222-4333-8444-55555555555%d"


def claude(role, text, i, **kw):
    return {"type": role, "uuid": f"u{i}", "cwd": "/work/shop", "timestamp": f"2026-12-01T10:00:{i % 60:02d}Z", "message": {"role": role, "id": f"m{i}", "content": [{"type": "text", "text": text}]}, **kw}


@pytest.fixture
def home(tmp_path):
    d = tmp_path / ".claude/projects/-work-shop"
    d.mkdir(parents=True)
    rows = [claude("user", "Fix the checkout page", 1), claude("assistant", "The Checkout button was\n  too small. é", 2)]
    rows += [claude("assistant", f"step {i}", i) for i in range(3, 40)]
    rows += [{"type": "user", "uuid": "t", "message": {"role": "user", "content": [{"type": "tool_result", "content": "checkout tool output"}]}},
             claude("user", "<system-reminder>checkout</system-reminder>", 41), claude("assistant", "checkout inside a helper", 42, isSidechain=True)]
    (d / f"{SID % 1}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nbroken checkout {\n")
    c = tmp_path / ".codex/sessions/2026/12/02"
    c.mkdir(parents=True)
    say = lambda role, text: {"type": "response_item", "timestamp": "2026-12-02T10:00:00Z", "payload": {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}}
    (c / f"rollout-2026-12-02T10-00-00-{SID % 2}.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"type": "session_meta", "payload": {"id": SID % 2, "cwd": "/work/notes"}}, {"type": "event_msg", "payload": {"type": "user_message", "message": "Add a note"}}, say("user", "Add a note about the CHECKOUT")]))
    return tmp_path


@pytest.fixture
def db(tmp_path):
    f = tmp_path / "opencode.db"
    con = sqlite3.connect(f)
    con.execute("create table session (id text, title text, directory text, parent_id text, time_updated int)")
    con.executemany("insert into session values (?,?,?,?,?)", [("ses_a", "Recipes", "/work/recipes", None, 5), ("ses_b", "helper", "/work/recipes", "ses_a", 6)])
    con.execute("create table session_message (id text, session_id text, type text, time_created int, data text)")
    con.execute("create table session_part (message_id text, session_id text, type text, time_created int, data text)")
    con.executemany("insert into session_message values (?,?,?,?,?)", [("m1", "ses_a", "user", 1, json.dumps({"text": "100% of the checkout_flow"})), ("m2", "ses_a", "user", 2, json.dumps({"text": "nothing", "files": ["checkout"]}))])
    con.executemany("insert into session_part values (?,?,?,?,?)", [("m3", "ses_a", "text", 3, json.dumps({"type": "text", "text": "the checkout works"})), ("m4", "ses_a", "tool", 4, '{"checkout": 1}'), ("m5", "ses_b", "text", 5, '{"text": "checkout"}')])
    con.commit()
    con.close()
    return str(f)


def test_it_finds_what_was_said_and_nothing_else(home, db):
    r = chatsearch.search("checkout", home, db)
    by = {c["tool"]: c for c in r["chats"]}
    assert not r["partial"] and set(by) == {"claude", "codex", "opencode"}
    assert [h["text"] for h in by["claude"]["hits"]] == ["The Checkout button was too small. é", "Fix the checkout page"] and by["claude"]["title"] == "Fix the checkout page"
    assert by["codex"]["session"] == SID % 2 and by["codex"]["cwd"] == "/work/notes" and by["codex"]["hits"][0]["role"] == "user"
    assert [h["text"] for h in by["opencode"]["hits"]] == ["the checkout works", "100% of the checkout_flow"] and by["opencode"]["title"] == "Recipes"


def test_all_words_or_a_phrase(home, db):
    n = lambda q: sum(len(c["hits"]) for c in chatsearch.search(q, home, db)["chats"])
    assert n("small CHECKOUT") == 1 and n('"button was too"') == 1 and n('"too button"') == 0 and n("é small") == 1
    assert n("0% of") == 1 and n("checkout_flow") == 1 and n("checkoutxflow") == 0 and n("") == n("a") == n('""') == 0


def test_reading_from_a_hit_shows_it_and_what_came_next(home):
    hit = chatsearch.search("small", home, "")["chats"][0]
    page = transcripts.read("claude", hit["session"], hit["cwd"], home=home, before=hit["hits"][0]["to"])
    texts = [i["text"] for m in page["messages"] for i in m["items"]]
    assert "too small" in " ".join(texts) and "step 10" in texts and "step 30" not in texts


def test_secrets_stay_masked_and_long_messages_are_cut(home):
    f = next((home / ".claude/projects/-work-shop").glob("*.jsonl"))
    f.write_text(json.dumps(claude("assistant", "word " * 100 + "the token is sk-ant-" + "a1b2c3d4" * 6 + " needle " + "word " * 100, 1)))
    text = chatsearch.search("needle", home, "")["chats"][0]["hits"][0]["text"]
    assert "a1b2c3d4" not in text and text.startswith("…") and text.endswith("…") and len(text) < 260


def test_it_stops_in_time(home):
    assert chatsearch.search("checkout", home, "", budget=-1) == {"chats": [], "partial": True}


def test_out_of_time_still_gives_names(db):
    con = sqlite3.connect(db)
    con.executemany("insert into session_part values ('x','ses_a','text',?,?)", [(i, json.dumps({"text": "filler " * 50})) for i in range(20000)])
    con.commit()
    con.close()
    chats, cut = chatsearch._opencode(["checkout"], db, time.monotonic() - 1)
    assert cut and [(c["title"], c["cwd"]) for c in chats] == [("Recipes", "/work/recipes")]


def test_a_reporter_only_searches_when_the_hub_may_read(monkeypatch):
    monkeypatch.setattr(chatsearch, "search", lambda q: {"chats": [], "partial": False, "q": q})
    assert json.loads(beacon.execute({"op": "search_chats", "args": {"q": "x"}})[1])["q"] == "x"
    assert beacon.execute({"op": "search_chats", "args": {"q": "x"}}, allow_control=False)[0] is False


def test_the_hub_puts_every_computer_together(hub, monkeypatch):  # noqa: F811
    chat = lambda sid, t, **kw: {"tool": "claude", "session": sid, "title": "T", "cwd": "/w", "updated": 1, "hits": [{"role": "user", "time": t, "to": 9, "text": "x" * 900}], **kw}
    now = time.time()
    monkeypatch.setattr(server, "MACHINES", {m: {"t": now, "data": {"control": True, "panes": [{"pane_id": "w1:p1", "session_id": "s2"}]}} for m in ("studio", "old")})
    monkeypatch.setattr(server, "PANE_META", {"t": now, "panes": {"w9:p1": {"pane_id": "w9:p1", "agent_session": {"value": "s1"}}}})
    monkeypatch.setattr(server, "PANE_SESSIONS", {})
    monkeypatch.setattr(chatsearch, "search", lambda q: {"chats": [chat("s1", 5), chat("../etc", 6), chat("s0", 1)], "partial": True})
    ask = lambda m, op, a, w: ({"chats": [chat("s2", 7), 5, chat("s3", 8, tool="evil")]}, None, 200) if m == "studio" else (None, "op 'search_chats' is not allowed", 502)
    st, r = server.search_chats("hello", ask)
    assert st == 200 and [(c["session"], c["pane"]) for c in r["chats"]] == [("s2", "studio/w1:p1"), ("s1", "w9:p1"), ("s0", None)]
    assert len(r["chats"][0]["hits"][0]["text"]) == 400 and r["silent"] == ["old"] and len(r["partial"]) == 1
    assert server.search_chats("x")[0] == 400
    assert get(hub, "/api/app/search?q=a", sign_in(hub)[0])[0] == 400
