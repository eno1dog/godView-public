"""What Claude Code 2.1.358, Codex 0.177 and OpenCode 2.5.1 really drew when they asked something, and the keys that answered it (2026-12-29)."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import beacon  # noqa: E402
import manager  # noqa: E402
import prompts  # noqa: E402

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "screens")


def read(name):
    text = open(os.path.join(HERE, name), encoding="utf-8").read()
    return prompts.parse_prompt(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text), text if name.endswith(".ansi") else "")


def keys(pr, *a, **k):
    steps, why = prompts.keys_for_answer(pr, *a, **k)
    return " ".join(x if kind == "text" else "+".join(x) for kind, x in steps) if steps else why


def test_opencode_question_with_descriptions_on_the_lines_below():
    pr = read("opencode-ask.ansi")
    assert pr["labels"] == ["Teal", "Amber", "Slate gray", "Type your own answer"] and all(pr["descs"][:3])
    assert (pr["agent"], pr["selected"], pr["free"], pr.get("multi"), pr.get("tabs")) == ("opencode", 1, 3, None, None)
    assert keys(pr, "option", 0) == "up enter"
    assert keys(pr, "text", text="Plum") == "down+down enter Plum enter"


def test_opencode_several_answers():
    pr = read("opencode-ask-several.ansi")
    assert pr["summary"] == ["Which pages?"] and pr["labels"][:4] == ["Home", "Cart", "Help", "About"]
    assert (pr["multi"], pr["checked"], pr["selected"], pr["tabs"]) == (True, [0], 1, True)
    assert keys(pr, "options", indexes=[1, 3]) == "up enter down enter down+down enter tab"       # Home off again, then the two
    assert keys(pr, "options", indexes=[0], text="Blog") == "down+down+down enter Blog enter tab"


def test_claude_several_answers_go_on_with_next():
    pr = read("claude-ask-several.txt")
    assert pr["summary"] == ["Which pages?"] and pr["labels"][:2] == ["Home", "Cart"]
    assert (pr["multi"], pr["checked"], pr["selected"], pr["free"]) == (True, [0], 1, 4)
    assert keys(pr, "options", indexes=[0, 2]) == "down space down+down+down enter"
    assert keys(pr, "options", indexes=[0], text="Blog") == "down+down+down Blog down enter"
    assert keys(pr, "option", index=0) == "down+down+down+down enter"                             # an older app picks one
    assert keys(pr, "options", indexes=[]) == "pick at least one"


def test_one_of_several_questions_has_no_tabs_in_its_text():
    pr = read("claude-ask-tabs.txt")
    assert pr["summary"] == ["Which font?"] and pr["tabs"] and not pr.get("multi")
    assert keys(pr, "options", indexes=[0, 1]) == "this question takes one answer"


def test_the_last_page_is_sent_only_when_everything_is_answered():
    for name, done in (("claude-ask-review.txt", True), ("claude-ask-review-open.txt", False), ("opencode-ask-review.ansi", True)):
        pr, pressed = read(name), []
        assert pr["review"] and pr["done"] is done and pr["labels"][0] == "Submit answers"
        plain = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", open(os.path.join(HERE, name), encoding="utf-8").read())
        prompts.finish_answer({"tabs": True}, pressed.append, lambda: plain)
        assert pressed == ([[("keys", ["enter"])]] if done else [])
        prompts.finish_answer({}, pressed.append, lambda: 1 / 0)                                  # a lone question has no such page


def test_claude_plan_is_a_question_in_its_own_words():
    pr = read("claude-plan.txt")
    assert pr["kind"] == "question" and pr["labels"] == ["Yes, and use auto mode", "Yes, manually approve edits", "Tell Claude what to change"]
    assert "Add green to README.md" in pr["summary"][1] and pr["free"] == 2
    assert keys(pr, "text", text="Use teal") == "down+down Use teal enter"


def test_codex_update_notice():
    pr = prompts.parse_prompt("""
  ✨ Update available! 0.177.4 -> 0.180.0

› 1. Update now (runs `sh -c 'curl example | sh'`)
  2. Skip
  3. Skip until next version

  enter continue · esc skip
""", "")
    assert pr["labels"][1:] == ["Skip", "Skip until next version"] and "0.180.0" in pr["summary"][0]
    assert keys(pr, "option", 1) == "down enter"


def test_codex_name_and_description_apart_under_the_same_signature():
    a, b = prompts.codex_ask("Which?", ["Teal\nCool and calm", "Amber"]), prompts.codex_ask("Which?", ["Teal Cool and calm", "Amber"])
    assert a["labels"] == ["Teal", "Amber", "Other"] and a["descs"] == ["Cool and calm", "", ""] and a["sig"] == b["sig"]


def test_a_question_herdr_calls_idle_counts_as_waiting():
    asking = open(os.path.join(HERE, "claude-ask-several.txt"), encoding="utf-8").read()
    screens = {"a": asking, "b": asking + "\n❯ \n  manual mode on", "c": asking, "d": asking + "─" * 60 + " add-a-page ─\n"}
    snap = {"panes": [{"pane_id": i, "agent": "codex" if i == "c" else "claude", "agent_status": "idle", "revision": 1} for i in "abcd"]}
    beacon._WAITS.clear()
    beacon.mark_waiting(snap, screens.get, 100)
    assert [p["agent_status"] for p in snap["panes"]] == ["blocked", "idle", "idle", "blocked"]
    screens["a"], snap["panes"][0]["agent_status"] = "❯ ", "idle"
    beacon.mark_waiting(snap, screens.get, 100)
    assert snap["panes"][0]["agent_status"] == "idle"                                             # answered: over at once


def test_what_a_reporter_sends_keeps_several_answers():
    pr = read("claude-ask-several.txt")
    kept = beacon._clean_prompt(pr)
    assert kept["multi"] and kept["checked"] == [0] and kept["tabs"] and kept["sig"] == pr["sig"]


class Dialog:
    """A question as Claude draws it, that misses some of the keys pressed."""

    def __init__(self, miss=(), several=True):
        self.names, self.on, self.at, self.miss, self.n, self.gone, self.several = ["Home", "Cart", "Help", "Type something else"], set(), 0, set(miss), 0, None, several

    def press(self, steps):
        for kind, val in steps:
            for k in [val] if kind == "text" else val:
                self.n += 1
                if self.n in self.miss or self.gone is not None:
                    continue
                if kind == "text":
                    self.names[self.at] = val
                    self.on.add(self.at)
                elif k in ("up", "down"):
                    self.at += 1 if k == "down" else -1
                elif k == "space":
                    self.on ^= {self.at}
                elif k == "enter" and (self.at == 4 or not self.several):
                    self.gone = [self.names[i] for i in sorted(self.on)] if self.several else self.names[self.at]
        return True, "ok"

    def read(self):
        if self.gone is not None:
            return None
        rows = [("❯" if i == self.at else " ") + f" {i + 1}. " + (f"[{'✔' if i in self.on else ' '}] " if self.several else "") + n for i, n in enumerate(self.names)]
        rows += [("❯" if self.at == 4 else " ") + "    Submit"] if self.several else []
        return prompts.parse_prompt("─" * 40 + "\n  Ask · Pages\n\n  Which pages?\n" + "\n".join("  " + r for r in rows)
                                    + "\n\n  ↑/↓ to navigate · " + ("enter to confirm" if self.at > 2 else "space to toggle") + " · esc to cancel\n", "")


def test_a_missed_key_never_sends_something_else():
    whole = Dialog()
    assert prompts.answer_several(whole.read(), [0, 2], "Blog", whole.press, whole.read)[0] and whole.gone == ["Home", "Help", "Blog"]
    for lost in range(1, whole.n + 1):
        d = Dialog({lost})
        ok, _ = prompts.answer_several(d.read(), [0, 2], "Blog", d.press, d.read)
        assert (ok and d.gone == ["Home", "Help", "Blog"]) or (not ok and d.gone is None), (lost, d.gone)
    for lost in (None, 1, 2):
        d = Dialog({lost}, several=False)
        pr = d.read()
        ok, _ = prompts.answer_checked(pr, prompts.keys_for_answer(pr, "option", 2)[0], d.press, d.read)
        assert ok and d.gone == "Help"


def test_reject_is_confirmed_only_once_it_is_highlighted():
    at, pressed = [0], []

    def runner(*a):
        keys = a[3:]
        pressed.append(keys)
        at[0] += keys.count("down") if len(pressed) > 1 else 1                                    # the first time one of two is missed
        return True, ""
    ask = lambda: {"summary": ["Run it?"], "options": ["Allow once", "Allow always", "Reject"], "selected": at[0], "axis": "v", "sig": "0" * 12}   # noqa: E731
    assert beacon.answer_choice(runner, "w1:p1", ask(), "reject", ask)[0] and pressed == [("down", "down"), ("down",), ("enter",)]


def test_the_list_of_agents_says_that_several_may_be_picked():
    d = manager.build_digest(panes=[{"pane_id": "w1:p1", "workspace_id": "w1", "agent": "claude", "agent_status": "blocked", "cwd": "/x"}], ws_labels={}, sessions={}, pane_sessions={},
                             last={}, prompts={"w1:p1": read("claude-ask-several.txt")}, since={}, now=1, now_ms=1000, last_seq=0)
    ask = d["agents"][0]["needs_approval"]
    assert ask["multi"] is True and ask["checked"] == [0]


def test_a_claude_menu_nobody_knows_counts_as_waiting():
    first = "Let's get started.\n\n Choose the text style\n\n ❯ 1. Dark mode ✔\n   2. Light mode\n   3. Dark mode (ANSI)\n\n preview\n"
    assert prompts.waits(first) and prompts.parse_prompt(first, first) is None
    line = "─" * 60
    assert not prompts.waits(f"done\n{line}\n❯ 1. fix this\n  2. and that\n{line}\n  ? for shortcuts\n")            # typed in the message box
    assert not prompts.waits(f"❯ 1. fix this\n  2. and that\n\n● Done.\n{line}\n❯ \n{line}\n")                      # sent earlier
    assert not prompts.waits("") and not prompts.waits(" ❯ 1. only one\n")
