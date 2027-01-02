"""What a finished turn shows for its work: never more than the steps prove."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import proof  # noqa: E402

EDIT = {"t": "tool", "name": "Edit", "summary": "/w/a.py", "bad": False}


def sh(command, bad=False, name="Bash"):
    return {"t": "tool", "name": name, "summary": command, "whole": "\n" not in command and len(command) < 160, **({} if bad is None else {"bad": bad})}


def kind(*items):
    p = proof.look([{"role": "user", "items": [{"t": "text", "text": "go"}]}, {"role": "assistant", "items": list(items)}])
    return p and p["kind"]


@pytest.mark.parametrize("command", ["pytest -q", "python3 -m pytest tests", "cd app && npm test", "uv run pytest", "CI=1 npx vitest run", "go test ./...", "cargo test 2>&1",
                                     ".venv/bin/pytest -x", "swift test", "make test && git commit -m x", "node tests/a.test.js", "zsh runtests.sh"])
def test_runs_it_knows(command):
    assert kind(EDIT, sh(command)) == "passed"


def test_failures():
    assert kind(EDIT, sh("pytest", True)) == "failed" and kind(EDIT, sh("pytest", True), EDIT, sh("pytest")) == "passed"


@pytest.mark.parametrize("command", ["pytest | tail -5", "pytest; echo done", "pytest || true", "pytest &", "make lint || pytest", "pytest\ngit status", "pytest " + "x" * 160])
def test_a_hidden_result_is_not_a_pass(command):
    assert kind(EDIT, sh(command)) == "unclear"


def test_nothing_is_claimed_without_a_step():
    assert kind(EDIT) == "none" and kind(sh("pytest"), EDIT) == "none"                    # before the last edit doesn't count
    assert kind(EDIT, sh("pytest", None)) == "unclear" and kind(EDIT, sh("x" * 160)) == "unclear"
    for c in ("cat pytest.ini", "grep -rn 'npm test' .", "echo pytest", "pip install pytest", "git log --grep test"):
        assert kind(EDIT, sh(c)) == "none", c
    assert kind(sh("pytest")) is None and kind({"t": "text", "text": "All tests pass!"}) is None and proof.look([]) is None and proof.look(None) is None
    assert kind({**EDIT, "bad": True}) is None                                           # the edit itself failed
    assert kind({"t": "patch", "files": ["a"], "n": 1}, sh("npm run test", name="bash")) == "passed"


def test_only_this_turn_and_commits():
    old = [{"role": "assistant", "items": [EDIT, sh("pytest")]}, {"role": "user", "items": []}, {"role": "assistant", "items": [EDIT]}]
    assert proof.look(old)["kind"] == "none"
    look = lambda *i: proof.look([{"role": "assistant", "items": list(i)}])["committed"]
    assert look(EDIT, sh("git add a && git commit -m x")) and not look(EDIT, sh("git commit -m x"), EDIT) and not look(EDIT, sh("git commit", True))


def test_the_real_records_say_when_a_label_is_not_everything():
    import opencode_scan
    import transcripts

    def claude(command, said="ok", error=False):
        rows = [{"type": "assistant", "message": {"id": "m", "role": "assistant", "content": [{"type": "tool_use", "id": "e", "name": "Edit", "input": {"file_path": "/w/a"}}, {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": command, "description": "Run tests"}}]}},
                {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "is_error": error, "content": said}]}}]
        return proof.look(transcripts._group([(*i, 0) for r in rows for i in transcripts._claude_items(r)]))["kind"]
    assert claude("pytest -q") == "passed" and claude("pytest -q", error=True) == "failed"
    assert claude("pytest\ngit status") == "unclear" and claude("pytest -q " + "x" * 200) == "unclear"
    assert claude("pytest -q", "Command running in background with ID: b1") == "unclear"
    assert claude("pytest -q", [{"type": "text", "text": "Command was moved to the background"}]) == "unclear"
    for args, want in (({"cmd": "pytest -q"}, True), ({"command": ["bash", "-lc", "pytest"]}, True), ({"cmd": "a\nb"}, False)):
        assert transcripts._whole(__import__("json").dumps(args)).get("whole", False) is want
    st = {"input": {"command": "pytest -q"}, "status": "completed", "metadata": {"exit": 0}}
    assert opencode_scan._whole(st) and not opencode_scan._whole({**st, "title": "Run tests"})


NOTE = {"role": "note", "items": [{"t": "text", "text": "a background task ended"}]}


def test_a_note_between_two_answers_does_not_end_the_work():
    import gvtools
    import stuck
    you, says = {"role": "user", "items": [{"t": "text", "text": "go"}]}, lambda *items: {"role": "assistant", "items": list(items)}
    assert proof.look([you, says(EDIT), NOTE, says(sh("pytest"))])["kind"] == "passed"
    assert proof.look([you, says(EDIT, sh("pytest")), NOTE])["kind"] == "passed"
    assert proof.look([you, says(EDIT, sh("pytest")), you, NOTE, says(sh("ls"))]) is None      # what you typed does end it
    fails = [sh("make", True)] * (stuck.FAILS - 1)
    assert stuck.look([you, says(*fails), NOTE, says(sh("make", True))], 1000)["kind"] == "fails"
    lines = gvtools.timeline_lines([], [{**NOTE, "time": 990_000}], [], 1000)
    assert any("a background task ended" in text and k == "meta" for text, k in lines) and "it said" not in str(lines)


@pytest.mark.parametrize("page", ["godview.html", "pocket.html", "desk.html"])
def test_every_page_draws_a_note_as_a_line_and_not_as_the_agent(page):
    assert (ROOT / page).read_text().count("if(m.role==='note')return `<div class=\"ct\"") == 1
