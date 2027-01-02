"""transcripts.py: Claude Code / Codex transcripts as chat messages for the chat view. No tool output, incremental reads."""
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import transcripts  # noqa: E402

CWD = "/Users/me/My Proj"


def _claude(home, sid, recs):
    d = home / ".claude" / "projects" / transcripts.encode_cwd(CWD)
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    with open(f, "a") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
    return f


def U(text, **kw):
    return {"type": "user", "timestamp": "2026-12-06T10:00:00Z", "uuid": "u" + text[:4], "message": {"role": "user", "content": text}, **kw}


def A(mid, *content, **kw):
    return {"type": "assistant", "timestamp": "2026-12-06T10:00:01Z", "message": {"id": mid, "role": "assistant", "content": list(content)}, **kw}


def test_claude_messages_tools_and_no_tool_output(tmp_path):
    _claude(tmp_path, "abc-123", [
        {"type": "ai-title", "aiTitle": "x"},
        U("fix the login bug"),
        A("m1", {"type": "thinking", "thinking": "secret thoughts"}),
        A("m1", {"type": "tool_use", "name": "Read", "input": {"file_path": "/srv/a.py"}}),
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "TOOL OUTPUT password=hunter2"}]}},
        A("m1", {"type": "text", "text": "Fixed it. api_key=abcdef123456"}),
        A("m2", {"type": "text", "text": "side"}, isSidechain=True),
    ])
    r = transcripts.read("claude", "abc-123", CWD, home=tmp_path)
    assert [m["role"] for m in r["messages"]] == ["user", "assistant"]
    assert r["messages"][0]["items"] == [{"t": "text", "text": "fix the login bug"}]
    items = r["messages"][1]["items"]
    assert items[0] == {"t": "tool", "name": "Read", "summary": "/srv/a.py"}
    assert items[1]["text"].startswith("Fixed it.") and "abcdef123456" not in items[1]["text"]
    blob = json.dumps(r)
    assert "TOOL OUTPUT" not in blob and "secret thoughts" not in blob and "side" not in blob


def test_claude_commands_and_their_answers_are_shown(tmp_path):
    def cmd(name, args=""):
        return f"<command-name>/{name}</command-name>\n  <command-message>{name}</command-message>\n  <command-args>{args}</command-args>"
    _claude(tmp_path, "c1", [
        U("<local-command-caveat>Caveat: not for you</local-command-caveat>", isMeta=True), U(cmd("clear"), uuid="c1"), {"type": "system", "subtype": "local_command", "content": "<local-command-stdout></local-command-stdout>"},
        U(cmd("effort", "low"), uuid="c2"), U("<local-command-stdout>Set \x1b[1meffort\x1b[22m to low</local-command-stdout>"),
        {"type": "system", "subtype": "local_command", "content": cmd("context")}, {"type": "system", "content": "<local-command-stdout>" + "\x1b[1m*" * 30 + "</local-command-stdout>"},
        U("## Context Usage\n\n**Tokens:** 5k", isMeta=True), U("<command-message>tidy</command-message>\n<command-name>/tidy</command-name>\n<command-args>the api</command-args>", uuid="c4"), U("the skill's own long text", isMeta=True)])
    said = [(m["role"], m["items"][0]["text"]) for m in transcripts.read("claude", "c1", CWD, home=tmp_path)["messages"]]
    assert said == [("user", "/clear"), ("user", "/effort low"), ("assistant", "Set effort to low"), ("user", "/context"), ("assistant", "## Context Usage\n\n**Tokens:** 5k"), ("user", "/tidy the api")]


def test_claude_messages_sent_while_it_was_working_are_shown(tmp_path):
    def Q(prompt, mode="prompt", **kw):
        return {"type": "attachment", "timestamp": "2026-12-06T10:00:02Z", "uuid": "q" + str(prompt)[:20], "attachment": {"type": "queued_command", "prompt": prompt, "commandMode": mode, **kw}}
    _claude(tmp_path, "q1", [
        U("start"), A("m1", {"type": "text", "text": "on it"}), Q("also fix the footer"), Q([{"type": "text", "text": "and this"}, {"type": "image"}]),
        Q("<task-notification>x", "task-notification"), Q("from another agent", isMeta=True), {"type": "attachment", "attachment": {"type": "date"}}, {"type": "attachment", "attachment": None},
        A("m2", {"type": "text", "text": "done"})])
    said = [(m["role"], m["items"][0]["text"]) for m in transcripts.read("claude", "q1", CWD, home=tmp_path)["messages"]]
    assert said == [("user", "start"), ("assistant", "on it"), ("user", "also fix the footer"), ("user", "and this"), ("assistant", "done")]


def test_an_answer_stays_apart_from_the_one_after_a_turn_nobody_typed():
    def said(text, **more):
        return {"type": "user", "uuid": text[:30], "timestamp": "2026-01-01T10:00:00Z", "message": {"role": "user", "content": text}, **more}

    def answer(text):
        return {"type": "assistant", "timestamp": "2026-01-01T10:00:01Z", "message": {"id": "m-" + text, "role": "assistant", "content": [{"type": "text", "text": text}]}}

    peer = said("Another Claude session sent a message:\n<cross-session-message>secret plan</cross-session-message>", isMeta=True, origin={"kind": "peer"})
    done = said("<task-notification>\n<task-id>x1</task-id>", origin={"kind": "task-notification"})
    old = said("<task-notification>\n<task-id>x2</task-id>")           # a record from before `origin`
    other = said("<system-reminder>be nice</system-reminder>", isMeta=True)
    rows = [said("hello"), answer("one"), peer, answer("two"), done, old, answer("three"), other, answer("four")]
    msgs = transcripts._group([(*row, i) for i, r in enumerate(rows) for row in transcripts._claude_items(r)])
    assert [(m["role"], [x["text"] for x in m["items"]]) for m in msgs] == [
        ("user", ["hello"]), ("assistant", ["one"]), ("note", ["message from another session"]), ("assistant", ["two"]),
        ("note", ["a background task ended"]), ("assistant", ["three", "four"])]
    assert "secret" not in str(msgs)


def test_claude_incremental_reads_only_new_lines(tmp_path):
    f = _claude(tmp_path, "s1", [U("hello")])
    r = transcripts.read("claude", "s1", CWD, home=tmp_path)
    assert len(r["messages"]) == 1 and r["next"] == f.stat().st_size
    assert transcripts.read("claude", "s1", CWD, since=r["next"], home=tmp_path)["messages"] == []
    with open(f, "a") as fh:
        fh.write(json.dumps(A("m9", {"type": "text", "text": "hi back"})) + "\n")
        fh.write('{"type": "user", "mess')                       # half-written line: left for the next poll
    r2 = transcripts.read("claude", "s1", CWD, since=r["next"], home=tmp_path)
    assert [m["role"] for m in r2["messages"]] == ["assistant"]
    assert r2["next"] < f.stat().st_size


def test_claude_finds_session_when_cwd_unknown(tmp_path):
    _claude(tmp_path, "s2", [U("where am i")])
    assert transcripts.read("claude", "s2", "/elsewhere", home=tmp_path)["messages"]


def test_bad_ids_and_unknown_tools_are_refused(tmp_path):
    assert transcripts.read("claude", "../../etc/passwd", CWD, home=tmp_path).get("error")
    assert transcripts.read("shell", "x", CWD, home=tmp_path).get("error")


def test_codex_rollout(tmp_path):
    d = tmp_path / ".codex" / "sessions" / "2026" / "12" / "06"
    d.mkdir(parents=True)
    recs = [{"type": "session_meta", "payload": {"id": "th-1", "cwd": CWD}},
            {"type": "response_item", "timestamp": "2026-12-06T10:00:00Z", "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "SYSTEM"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "add tests"}]}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": json.dumps({"command": ["pytest", "-q"]})}},
            {"type": "response_item", "payload": {"type": "function_call_output", "output": "OUTPUT"}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}}]
    (d / "rollout-2026-12-06T10-00-00-th-1.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    r = transcripts.read("codex", "th-1", CWD, home=tmp_path)
    assert [m["role"] for m in r["messages"]] == ["user", "assistant"]
    assert r["messages"][1]["items"][0] == {"t": "tool", "name": "shell", "summary": "pytest -q", "whole": True}
    blob = json.dumps(r)
    assert "SYSTEM" not in blob and "OUTPUT" not in blob and "environment_context" not in blob


def test_long_poll_wakes_on_enqueue_and_times_out():
    import server
    server.COMMANDS.clear()
    t0 = time.time()
    assert server.take_commands("box", wait=0.3) == []
    assert 0.25 <= time.time() - t0 < 2
    got = {}
    th = threading.Thread(target=lambda: got.setdefault("c", server.take_commands("box", wait=10)))
    th.start()
    time.sleep(0.2)
    server.enqueue_command("box", "read_chat", {"pane": "w1:p1"})
    th.join(3)
    assert not th.is_alive() and got["c"][0]["op"] == "read_chat"
    t0 = time.time()
    assert server.take_commands("box", wait=0.3) == []           # the event was cleared with the take
    assert time.time() - t0 >= 0.25


def test_a_claude_herdr_knows_nothing_about_is_found_by_its_own_process(tmp_path):
    d = tmp_path / ".claude" / "sessions"
    d.mkdir(parents=True)
    for pid, sid, at in ((11, "s-old", 1), (12, "s-new", 2), (13, "s-other", 3)):
        (d / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": sid, "startedAt": at, "name": sid}))
    (d / "14.json").write_text("half a fi")
    panes = {11: "w3:p1", 12: "w3:p1", 13: "w4:p1"}
    assert transcripts.claude_pane_session("w4:p1", tmp_path, panes.get) == "s-other"
    assert transcripts.claude_pane_session("w3:p1", tmp_path, panes.get) is None        # two terminals' worth behind one pane: the newest is a guess
    assert transcripts.claude_pane_session("w3:p1", tmp_path, panes.get, lambda: "─" * 20 + " s-old ─") == "s-old"      # its screen says which
    assert transcripts.claude_pane_session("w9:p1", tmp_path, panes.get) is None        # no process names it: no guess
    assert transcripts.claude_pane_session("", tmp_path, lambda pid: "") is None
    assert transcripts.claude_pane_session("w3:p1", tmp_path / "none", panes.get) is None


def test_a_process_names_its_own_pane():
    import os
    import subprocess
    p = subprocess.Popen([sys.executable, "-c", "import time; print(1, flush=True); time.sleep(20)"], env={**os.environ, "HERDR_PANE_ID": "w7:p2"}, stdout=subprocess.PIPE)
    try:
        p.stdout.readline()
        assert transcripts._pane_of(p.pid) == "w7:p2"
    finally:
        p.kill()
        p.wait()
    assert transcripts._pane_of("x") is None


def test_older_messages_page_back_to_the_very_first_without_gaps(tmp_path):
    recs = []
    for i in range(150):
        recs += [U(f"q{i} \u2028 é"), A(f"m{i}", {"type": "text", "text": f"a{i}"}), A(f"n{i}", {"type": "text", "text": f"b{i}"})]
    _claude(tmp_path, "s9", recs)
    r = transcripts.read("claude", "s9", CWD, home=tmp_path)
    said, pages = [], 0
    while True:
        said = [i["text"] for m in r["messages"] for i in m["items"]] + said
        pages += 1
        if not r["more"]:
            break
        r = transcripts.read("claude", "s9", CWD, before=r["messages"][0]["at"], home=tmp_path)
    assert pages == 5 and said == [x for i in range(150) for x in (f"q{i} \u2028 é", f"a{i}", f"b{i}")]


def test_older_messages_meet_where_a_cut_page_begins(tmp_path, monkeypatch):
    monkeypatch.setattr(transcripts, "TAIL_BYTES", 300)
    monkeypatch.setattr(transcripts, "KEEP", 2)
    _claude(tmp_path, "s8", [U("start")] + [A(f"m{i}", {"type": "text", "text": f"part {i}"}) for i in range(20)] + [U("end")])
    r = transcripts.read("claude", "s8", CWD, home=tmp_path)
    texts = [i["text"] for m in r["messages"] for i in m["items"]]
    while r["more"]:
        r = transcripts.read("claude", "s8", CWD, before=r["messages"][0]["at"], home=tmp_path)
        texts = [i["text"] for m in r["messages"] for i in m["items"]] + texts
    assert texts == ["start"] + [f"part {i}" for i in range(20)] + ["end"]
