"""Prompts captured from real Codex 0.177 and Claude Code screens (scratch sessions, 2026-12-17)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import beacon  # noqa: E402
import prompts  # noqa: E402

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "screens")


def screen(name):
    with open(os.path.join(HERE, name)) as f:
        return f.read()


def test_codex_command_approval_is_read_whole_and_answered_with_arrows():
    pr = prompts.parse_prompt(screen("codex-approve.txt"), "")
    assert pr["agent"] == "codex" and pr["selected"] == 0
    assert pr["summary"][0] == "Would you like to run the following command?"
    assert "$ touch hello.txt" in pr["summary"]
    assert any(s.startswith("Reason: The workspace is read-only") and s.endswith("Allow creating the file?") for s in pr["summary"])
    assert pr["options"] == ["Allow once", "Allow always", "Reject"]
    assert pr["labels"][2] == "No, and tell Codex what to do differently"
    assert prompts.keys_for_choice(pr, "once") == (["enter"], None)
    assert prompts.keys_for_choice(pr, "reject") == (["down", "down", "enter"], None)


def test_codex_folder_trust_is_an_approval():
    pr = prompts.parse_prompt(screen("codex-trust.txt"), "")
    assert pr["summary"][0] == "Codex asks whether to trust this folder" and pr["summary"][1] == "/Users/me/projects/demo"
    assert pr["options"] == ["Allow once", "Reject"] and pr["labels"][0] == "Trust and continue"


def test_claude_question_options_descriptions_and_typed_answer():
    pr = prompts.parse_prompt(screen("claude-question.txt"), "")
    assert pr["kind"] == "question" and pr["summary"][0] == "Which colour should the new button be?"
    assert pr["options"] == ["Red", "Green", "Blue", "Type something else"] and pr["free"] == 3
    assert pr["descs"][1] == "Make the new button green."
    assert prompts.keys_for_answer(pr, "option", 2) == ([("keys", ["down", "down"]), ("keys", ["enter"])], None)
    assert prompts.keys_for_answer(pr, "text", text="teal please") == (
        [("keys", ["down", "down", "down"]), ("text", "teal please"), ("keys", ["enter"])], None)
    assert prompts.keys_for_answer(pr, "option", 3)[0] is None          # the typed-answer option needs text
    assert prompts.keys_for_answer(pr, "text", text="two\nlines")[0] is None
    assert prompts.keys_for_choice(pr, "once")[0] is None                # a question is never "approved"


def test_reporters_pass_questions_and_long_lines_through():
    pr = prompts.parse_prompt(screen("claude-question.txt"), "")
    c = beacon._clean_prompt(pr)
    assert c["kind"] == "question" and c["free"] == 3 and c["descs"][0] == "Make the new button red."
    long = dict(prompts.parse_prompt(screen("codex-approve.txt"), ""), summary=["x" * 590])
    assert len(beacon._clean_prompt(long)["summary"][0]) == 590


def test_reporter_answers_a_question_in_steps_and_checks_the_prompt_first():
    pr = prompts.parse_prompt(screen("claude-question.txt"), "")
    calls = []

    def runner(*argv):
        calls.append(argv)
        return True, "ok"
    ok, _ = beacon.execute({"op": "permission", "args": {"pane": "w1:p1", "choice": "text", "sig": pr["sig"], "text": "teal"}},
                           runner=runner, prompt_of=lambda p: pr, status_of=lambda p: "blocked")
    assert ok and calls == [("pane", "send-keys", "w1:p1", "down", "down", "down"), ("pane", "send-text", "w1:p1", "teal"),
                            ("pane", "send-keys", "w1:p1", "enter")]
    ok, why = beacon.execute({"op": "permission", "args": {"pane": "w1:p1", "choice": "option", "index": 0, "sig": "000000000000"}},
                             runner=runner, prompt_of=lambda p: pr, status_of=lambda p: "blocked")
    assert not ok and "changed" in why


def test_reporter_never_shows_a_previous_question_for_a_new_wait():
    snap = lambda st: {"panes": [{"pane_id": "w1:p1", "agent": "claude", "agent_status": st, "revision": 0, "workspace_id": "w1"}], "workspaces": []}
    asked = {"n": 0}

    def reader(pid):
        asked["n"] += 1
        return {"summary": [f"question {asked['n']}"], "options": ["a", "b"], "selected": 0, "sig": f"{asked['n']:012x}", "axis": "v"}
    st = {}
    first = beacon.collect("m", st, snapshot=snap("blocked"), reader=lambda p: "", now=100.0, prompt_reader=reader, control=True)
    beacon.collect("m", st, snapshot=snap("working"), reader=lambda p: "", now=101.0, prompt_reader=reader, control=True)
    second = beacon.collect("m", st, snapshot=snap("blocked"), reader=lambda p: "", now=102.0, prompt_reader=reader, control=True)
    assert first["panes"][0]["prompt"]["summary"] == ["question 1"] and second["panes"][0]["prompt"]["summary"] == ["question 2"]
    later = beacon.collect("m", st, snapshot=snap("blocked"), reader=lambda p: "", now=110.0, prompt_reader=reader, control=True)
    assert later["panes"][0]["prompt"]["summary"] == ["question 3"]          # still waiting: re-read anyway, in case it changed
