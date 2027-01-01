"""Approvals through Claude Code's own hook: only the question on the screen, only what a person pressed, and never in the way."""
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import asks  # noqa: E402
import beacon  # noqa: E402
import prompts  # noqa: E402

A, B = "0a000001-0000-4000-8000-000000000000", "0a000002-0000-4000-8000-000000000000"
SCREEN = "─" * 60 + "\n Bash command\n\n   git push origin\n   main --tags\n   Push the tags\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel\n"


def event(command="git push origin main --tags", session=A, **more):
    return {"hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": command, "description": "x"}, "session_id": session, "transcript_path": f"/home/me/.claude/projects/-work/{session}.jsonl", "cwd": "/work", **more}


@pytest.fixture
def pr():
    p = prompts.parse_claude_prompt(SCREEN)
    assert p and p["agent"] == "claude" and {"Allow once", "Reject"} <= set(p["options"])
    return p


def test_only_exactly_the_question_on_the_screen_matches(tmp_path, pr):
    assert not asks.match("w1:p1", pr, A, tmp_path)
    asks.begin(event(session=B), "w1:p1", tmp_path)                    # a background Claude from the same terminal, the very same words
    asks.begin(event("git push"), "w1:p1", tmp_path)                   # a part of it
    asks.begin(event("Push the tags main"), "w1:p1", tmp_path)
    asks.begin(event(), "w1:p2", tmp_path)                             # another terminal
    assert not asks.match("w1:p1", pr, A, tmp_path)
    aid = asks.begin(event(), "w1:p1", tmp_path)
    assert asks.match("w1:p1", pr, A, tmp_path)["id"] == aid and not asks.match("w1:p1", pr, None, tmp_path)
    asks.begin(event(), "w1:p1", tmp_path)
    assert not asks.match("w1:p1", pr, A, tmp_path)                    # two of them: it can't be told which hook to answer
    assert not asks.begin({**event(), "hook_event_name": "Stop"}, "w1:p1", tmp_path) and not asks.begin(event(), "../x", tmp_path) and not asks.begin(event(), None, tmp_path)
    edit = {"agent": "claude", "summary": ["Do you want to make this edit to a.py?", "Edit file", "src/a.py", "1 - x"], "options": ["Allow once", "Reject"], "sig": "s"}
    asks.begin({**event(), "tool_name": "Edit", "tool_input": {"file_path": "/work/src/a.py"}}, "w1:p5", tmp_path)
    assert asks.match("w1:p5", edit, A, tmp_path)


def press(tmp_path, pr, choice, monkeypatch, hook=True):
    asks._write(asks.settings_file(tmp_path), {"mode": "answer"})
    aid, got = asks.begin(event(), "w1:p1", tmp_path), []
    th = threading.Thread(target=lambda: got.append(asks.wait(aid, tmp_path, seconds=8, alive=lambda: True)))
    if hook:
        th.start()
    said = asks.through_hook("w1:p1", pr, choice, lambda: None if got else pr, A, tmp_path, tries=12)
    if hook:
        th.join(9)
    return said, got


def test_allow_and_reject_reach_the_hook(tmp_path, pr, monkeypatch):
    assert press(tmp_path, pr, "once", monkeypatch) == ((True, "answered"), ["allow"])
    assert press(tmp_path, pr, "reject", monkeypatch) == ((True, "answered"), ["deny"])
    assert not list(asks.folder(tmp_path).glob("*.json"))
    assert json.loads(asks.output("allow"))["hookSpecificOutput"]["decision"] == {"behavior": "allow"}
    assert asks.through_hook("w1:p1", pr, "always", lambda: None, A, tmp_path) is None           # always is never given this way


def test_without_the_hook_the_keys_answer_and_never_both(tmp_path, pr, monkeypatch):
    said, _ = press(tmp_path, pr, "once", monkeypatch, hook=False)
    assert said is None and not list(asks.folder(tmp_path).glob("*.answer"))                      # called back before the keys are used
    asks._write(asks.settings_file(tmp_path), {"mode": "watch"})
    assert asks.through_hook("w1:p1", pr, "once", lambda: None, A, tmp_path) is None
    monkeypatch.setattr(asks, "mode", lambda home=None: "answer")
    monkeypatch.setattr(asks, "through_hook", lambda *a, **k: (False, "still there"))
    monkeypatch.setattr(beacon, "_claude_chat", lambda pane: A)
    assert beacon.answer_choice(lambda *a: 1 / 0, "w1:p1", pr, "once", lambda: pr) == (False, "still there")      # no key after the hook took it


def test_a_hook_goes_home_by_itself(tmp_path):
    aid = asks.begin(event(), "w1:p1", tmp_path)
    assert asks.wait(aid, tmp_path, seconds=0.3, alive=lambda: True) is None and not asks.waiting("w1:p1", tmp_path)
    aid = asks.begin(event(), "w1:p1", tmp_path, now=1000)
    asks.settle("w1:p1", B, tmp_path)
    assert (asks.folder(tmp_path) / f"{aid}.json").exists()
    asks.settle("w1:p1", A, tmp_path)
    assert asks.wait(aid, tmp_path, seconds=5, alive=lambda: True) is None


def test_the_trial_counts_and_keeps_no_words(tmp_path, pr):
    asks.SEEN.clear()
    assert asks.compare("w1:p1", pr, A, tmp_path) is None and not asks.settings_file(tmp_path).exists()
    asks._write(asks.settings_file(tmp_path), {"mode": "watch"})
    assert asks.compare("w1:p1", pr, A, tmp_path, now=1000) is None                               # the hook may still come
    assert asks.compare("w1:p1", pr, A, tmp_path, now=1010) == "no hook" and asks.compare("w1:p1", pr, A, tmp_path, now=1011) is None
    asks.begin(event(), "w1:p2", tmp_path)
    assert asks.compare("w1:p2", pr, A, tmp_path) == "same"
    asks.begin(event("something else"), "w1:p3", tmp_path)
    asks.compare("w1:p3", pr, A, tmp_path)
    asks.SEEN[("w1:p3", pr["sig"])] = 1.0
    assert asks.compare("w1:p3", pr, A, tmp_path) == "different"
    r = asks.report(tmp_path)
    assert (r["mode"], r["same"], r["different"]) == ("watch", 1, 1) and "push" not in (asks.folder(tmp_path).parent / "asks.log").read_text()


def test_on_and_off_leave_other_hooks_alone(tmp_path):
    f = tmp_path / ".claude" / "settings.json"
    f.parent.mkdir()
    mine = {"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}], "PermissionRequest": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}]}}
    f.write_text(json.dumps(mine))
    asks.turn("watch", tmp_path)
    asks.turn("answer", tmp_path)
    now = json.loads(f.read_text())
    assert len(now["hooks"]["PermissionRequest"]) == 2 and "ask_hook.py" in json.dumps(now) and asks.mode(tmp_path) == "answer"
    asks.turn(None, tmp_path)
    assert json.loads(f.read_text()) == mine and asks.mode(tmp_path) is None
    f.write_text('{"hooks": []}')
    with pytest.raises(RuntimeError):
        asks.turn("watch", tmp_path)
    assert f.read_text() == '{"hooks": []}' and asks.mode(tmp_path) is None


def test_the_hook_itself_says_nothing_when_anything_is_wrong(tmp_path):
    def run(text, **env):
        return subprocess.run([sys.executable, str(ROOT / "ask_hook.py")], input=text, capture_output=True, text=True, timeout=20, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", **env})
    assert (lambda r: (r.returncode, r.stdout, r.stderr))(run(json.dumps(event()), HERDR_PANE_ID="w1:p1")) == (0, "", "")      # off
    asks._write(asks.settings_file(tmp_path), {"mode": "answer"})
    for text, env in (("not json", {"HERDR_PANE_ID": "w1:p1"}), (json.dumps(event()), {}), ("[]", {"HERDR_PANE_ID": "w1:p1"})):
        r = run(text, **env)
        assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def test_only_claude_code_is_waited_for(tmp_path):
    """Devin runs Claude Code's hooks too, and doesn't ask the person before they are done: waiting there would hold it up for ten minutes."""
    devin = {**event(), "session_id": "salty-tailor"}
    devin.pop("transcript_path")
    for other in (devin, {**event(), "transcript_path": None}, {**event(), "transcript_path": "/home/me/.other/chats/1.jsonl"}, {**event(), "session_id": ""}):
        assert asks.begin(other, "w1:p1", tmp_path) is None
    assert asks.begin(event(), "w1:p1", tmp_path)
