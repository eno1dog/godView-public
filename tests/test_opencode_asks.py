"""OpenCode 2.5.1's question dialog and its permission row ("Always allow"), from a real pty capture (2026-12-28)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import beacon  # noqa: E402
import prompts  # noqa: E402

E = "\x1b"
PLAIN = """  ◆ Questions

  Which color do you want?

  1. Alpha Choose Alpha
  2. Beta Choose Beta
  3. Type your own answer


  ↑↓ select   enter choose   tab next   esc dismiss
"""


def question_ansi(selected):
    panel, hi = f"{E}[48;2;21;20;27m", f"{E}[48;2;15;15;15m"
    out = [f"{E}[0m{E}[38;2;237;236;238m{panel}  ◆ Questions{E}[0m",
           f"{E}[0m{E}[38;2;237;236;238m{panel}  Which color do you want?{E}[0m"]
    for i, (num, label, desc) in enumerate([("1.", "Alpha", "Choose Alpha"), ("2.", "Beta", "Choose Beta"),
                                            ("3.", "Type your own answer", "")]):
        if i == selected:
            bg, fg = hi, "38;2;162;119;255"
        else:
            bg, fg = panel, "38;2;237;236;238"
        line = f"{E}[0m{bg}{E}[{fg}m  {num} {E}[0m{E}[{fg}m{bg}{label}{E}[0m"
        if desc:
            line += f"{E}[38;2;109;109;109m{bg} {desc}{E}[0m"
        out.append(line)
    out.append(f"{E}[0m{E}[38;2;109;109;109m{panel}  ↑↓ select   enter choose   tab next   esc dismiss{E}[0m")
    return "\n".join(out)


def test_opencode_question_is_read_with_labels_descriptions_and_free_answer():
    pr = prompts.parse_prompt(PLAIN, question_ansi(0))
    assert pr["kind"] == "question" and pr["agent"] == "opencode" and pr["axis"] == "v"
    assert pr["summary"] == ["Which color do you want?"]
    assert pr["options"] == pr["labels"] == ["Alpha", "Beta", "Type your own answer"]
    assert pr["descs"] == ["Choose Alpha", "Choose Beta", ""]
    assert pr["selected"] == 0 and pr["free"] == 2
    assert prompts.keys_for_answer(pr, "option", 1) == ([("keys", ["down"]), ("keys", ["enter"])], None)
    assert prompts.keys_for_answer(pr, "text", text="Gamma") == (
        [("keys", ["down", "down"]), ("keys", ["enter"]), ("text", "Gamma"), ("keys", ["enter"])], None)     # enter opens the row for typing
    assert prompts.keys_for_answer(pr, "option", 2)[0] is None          # the free option takes text
    assert prompts.keys_for_choice(pr, "once")[0] is None               # a question is never approved


def test_the_highlighted_row_comes_from_the_background_not_a_guess():
    assert prompts.parse_prompt(PLAIN, question_ansi(1))["selected"] == 1
    assert prompts.parse_prompt(PLAIN, question_ansi(2))["selected"] == 2
    no_colour = prompts.parse_prompt(PLAIN, PLAIN)
    assert no_colour["kind"] == "question" and no_colour["selected"] is None
    assert prompts.keys_for_answer(no_colour, "option", 0)[0] is None


def test_the_reporter_passes_an_opencode_question_through():
    pr = prompts.parse_prompt(PLAIN, question_ansi(0))
    c = beacon._clean_prompt(pr)
    assert c["kind"] == "question" and c["free"] == 2 and c["descs"][0] == "Choose Alpha" and c["sig"] == pr["sig"]


def test_the_reporter_answers_an_opencode_question_in_steps_checking_the_prompt_first():
    pr = prompts.parse_prompt(PLAIN, question_ansi(1))
    calls = []

    def runner(*argv):
        calls.append(argv)
        return True, "ok"
    shown = lambda: prompts.parse_prompt(PLAIN, question_ansi(0 if calls else 1))       # noqa: E731
    ok, _ = beacon.execute({"op": "permission", "args": {"pane": "w1:p1", "choice": "option", "index": 0, "sig": pr["sig"]}},
                           runner=runner, prompt_of=lambda p: shown())
    assert ok and calls == [("pane", "send-keys", "w1:p1", "up"), ("pane", "send-keys", "w1:p1", "enter")]
    ok, why = beacon.execute({"op": "permission", "args": {"pane": "w1:p1", "choice": "option", "index": 0, "sig": "000000000000"}},
                             runner=runner, prompt_of=lambda p: pr)
    assert not ok and "changed" in why


def permission_screen(selected):
    plain = "\n".join([
        "  ┃  △ Permission required",
        "  ┃    → Bash: rm -rf build",
        "  ┃",
        "  ┃   Allow once   Always allow   Reject",
    ])
    hi, lo = f"{E}[48;2;255;202;133m", f"{E}[48;2;21;20;27m"
    names = ["Allow once", "Always allow", "Reject"]
    opts = f"{E}[0m{lo}  ".join(f"{E}[0m{hi if i == selected else lo}{n}" for i, n in enumerate(names))
    return plain, plain.replace(plain.splitlines()[-1], f"  ┃   {E}[0m{lo}  {opts}{E}[0m")


def test_always_allow_is_the_same_option_as_allow_always():
    pr = prompts.parse_prompt(*permission_screen(1))
    assert pr["agent"] == "opencode" and pr["options"] == ["Allow once", "Allow always", "Reject"]
    assert pr["selected"] == 1
    assert prompts.keys_for_choice(pr, "always") == (["enter"], None)
    assert prompts.keys_for_choice(pr, "once") == (["left", "enter"], None)
    assert prompts.keys_for_choice(pr, "reject") == (["right", "enter"], None)


def test_two_option_opencode_permission_still_finds_the_highlight():
    plain = "\n".join([
        "  ┃  △ Permission required",
        "  ┃    → Read notes.txt",
        "  ┃   Allow once   Reject",
    ])
    hi, lo = f"{E}[48;2;255;202;133m", f"{E}[48;2;21;20;27m"
    ansi = plain.replace(plain.splitlines()[-1], f"  ┃   {E}[0m{lo}  {E}[0m{hi}Allow once{E}[0m{lo}   Reject{E}[0m")
    pr = prompts.parse_prompt(plain, ansi)
    assert pr["options"] == ["Allow once", "Reject"] and pr["selected"] == 0
    assert prompts.keys_for_choice(pr, "reject") == (["right", "enter"], None)
