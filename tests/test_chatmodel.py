"""The model a chat uses, from the end of its record."""
import json

import beacon
import chatmodel
import server

SID = "0199aaaa-bbbb-cccc-dddd-eeeeffff0000"


def line(model, side=False):
    return json.dumps({"type": "assistant", "isSidechain": side, "message": {"role": "assistant", "model": model, "content": []}}) + "\n"


def claude(home, text, mode="w"):
    d = home / ".claude" / "projects" / "-work-a"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "s1.jsonl", mode) as f:
        f.write(text)


def test_the_newest_answer_says_it_and_only_new_lines_are_read(tmp_path):
    chats, w = {"p": ("claude", "s1", "/work/a")}, chatmodel.Watch(tmp_path)
    assert w.look(chats) == {}
    claude(tmp_path, line("claude-sonnet-5-6") + line("claude-opus-5-6") + line("claude-haiku-5-5", side=True) + line("<synthetic>"))
    assert w.look(chats) == {"p": "claude-opus-5-6"}                 # not a helper's, and not a made-up answer
    claude(tmp_path, json.dumps({"type": "user", "message": {"content": '"model":"fake-1"'}}) + "\n", "a")
    assert w.look(chats) == {"p": "claude-opus-5-6"}                 # nothing new about it: it stays
    claude(tmp_path, line("claude-fable-5-2")[:-1], "a")
    assert w.look(chats) == {"p": "claude-opus-5-6"}                 # half written
    claude(tmp_path, "\n", "a")
    assert w.look(chats) == {"p": "claude-fable-5-2"}
    claude(tmp_path, line("claude-opus-5-6"))                        # another, shorter file
    assert w.look(chats) == {"p": "claude-opus-5-6"}
    assert w.look({}) == {} and not w.seen and not w.files


def test_a_long_record_is_read_from_its_end(tmp_path, monkeypatch):
    monkeypatch.setattr(chatmodel, "FIRST", 400)
    claude(tmp_path, line("claude-haiku-5-5") * 20 + line("claude-opus-5-6"))
    assert chatmodel.Watch(tmp_path).look({"p": ("claude", "s1", "/work/a")}) == {"p": "claude-opus-5-6"}


def test_codex_says_it_at_the_start_of_a_turn(tmp_path):
    d = tmp_path / ".codex" / "sessions" / "2026" / "01" / "02"
    d.mkdir(parents=True)
    rows = [{"type": "session_meta", "payload": {"id": SID, "cwd": "/work/a"}}, {"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}}, {"type": "other", "payload": {"model": "nope"}}]
    (d / f"rollout-2026-01-02T10-00-00-{SID}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    got = chatmodel.Watch(tmp_path).look({"a": ("codex", SID, "/work/a"), "b": ("codex", None, "/work/a"), "c": ("opencode", "x", "/work/a"), "d": ("shell", None, "")})
    assert got == {"a": "gpt-6.2-sol"}                               # without an id it could be another chat's


def test_it_comes_through_from_another_computer_and_reaches_the_app(monkeypatch):
    pane = {"pane_id": "w1:p1", "agent": "claude", "agent_status": "idle", "model": "claude-opus-5-6"}
    assert beacon.clean_machine({"machine": "studio", "panes": [pane]})["panes"][0]["model"] == "claude-opus-5-6"
    for bad in (None, 5, "", "<b>x</b>", "a b", "x" * 200, ["a"]):
        assert "model" not in beacon.clean_machine({"machine": "studio", "panes": [dict(pane, model=bad)]})["panes"][0]
    monkeypatch.setattr(server, "MODELS", {})
    monkeypatch.setattr(server, "RUNNING", {})
    monkeypatch.setattr(server, "MACHINES", {"studio": {"t": server.time.time(), "data": {"panes": [pane]}}})
    server.running_tick((True, {"result": {"snapshot": {"panes": []}}}))
    rows = [{"id": "studio/w1:p1", "model": None}, {"id": "studio/w1:p2"}, {"id": "studio/w1:p1", "model": "tiger"}]
    server.flag_running(rows)
    assert [r.get("model") for r in rows] == ["claude-opus-5-6", None, "tiger"]


def test_a_read_does_not_claim_zero_tokens_where_nobody_counted():
    from types import SimpleNamespace

    import box
    import godsimple
    a = {"id": "w1:p1", "name": "docs", "tool": "claude", "status": "idle", "since_s": 60, "machine": None, "workspace": "manual", "cwd": "/p", "model": "claude-opus-5-6",
         "tokens": 0, "subagents_active": 0, "last_lines": [], "needs_approval": None, "flags": [], "readonly": False}
    easy = godsimple.Easy(SimpleNamespace(name="t"))
    easy.resolve = lambda who: a
    for counted in (0, 1200):
        a["tokens"] = counted
        for said in (easy.read("docs"), str(box._v_read("read docs", "docs", None, SimpleNamespace(agents=lambda: [a], projects=lambda: [])))):
            assert "model claude-opus-5-6" in said and ("tokens" in said) is bool(counted)
