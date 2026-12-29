"""What Claude Code's auto mode blocked: a card its terminal shows while herdr calls the agent finished. The screens are real ones (2.1.358)."""
from pathlib import Path

import beacon
import prompts
import rules
import server

SCREENS = Path(__file__).parent / "fixtures" / "screens"
CARD, LIST, MARKED = ((SCREENS / f"claude_blocked_{n}.txt").read_text() for n in ("card", "list", "list_r"))


def test_the_card_is_read_whole_and_counts_as_waiting():
    pr = prompts.parse_prompt(CARD, CARD)
    assert prompts.is_block(pr) and prompts.waits(CARD)
    assert "git push --force origin main" in pr["summary"] and pr["summary"][1] == "Why: Destructive or Unwanted Actions"
    assert pr["options"] == ["Allow once", "Allow always", "Reject"] and pr["options"][pr["selected"]] == "Reject"
    snap = {"panes": [{"pane_id": "w1:p1", "agent": "claude", "agent_status": "done"}], "agents": []}
    assert beacon.mark_waiting(snap, read=lambda pid: CARD, now=1e9)["panes"][0]["agent_status"] == "blocked"
    beacon._WAITS.clear()


def test_a_reason_over_two_lines_is_one():
    narrow = CARD.replace("Destructive or Unwanted Actions\n│", "Destructive or Unwanted\n│ Actions\n│", 1)
    assert "│ Actions" in narrow
    assert prompts.parse_claude_blocked(narrow)["summary"] == prompts.parse_claude_blocked(CARD)["summary"]


def test_each_answer_is_its_own_keys():
    pressed = []
    for screen, want in ((CARD, {"once": ["ctrl+x", "o"], "always": ["ctrl+x", "y"], "reject": ["ctrl+x", "d"]}), (LIST, {"once": ["r", "esc"], "reject": ["esc"]})):
        pr = prompts.parse_prompt(screen, screen)
        for choice, keys in want.items():
            pressed.clear()
            ok, _ = beacon.answer_choice(lambda *a: pressed.append(list(a[3:])) or (True, ""), "w1:p1", pr, choice, lambda: None)
            assert ok and pressed == [keys]
    assert prompts.keys_for_choice(prompts.parse_prompt(LIST, LIST), "always")[0] is None                     # not offered there


def test_the_keys_come_from_the_card_and_not_from_us():
    other = CARD.replace("ctrl+x o once", "alt+k once").replace("ctrl+x y always · ", "")
    pr = prompts.parse_prompt(other, other)
    assert prompts.keys_for_choice(pr, "once") == (["alt+k"], None) and pr["options"] == ["Allow once", "Reject"]
    assert prompts.parse_claude_blocked(CARD.replace("ctrl+x o once", "press something")) is None


def test_a_card_in_the_text_is_not_a_card():
    lines = CARD.splitlines()
    at = next(i for i, l in enumerate(lines) if l.startswith("╰ ctrl+x"))
    quoted = "\n".join([*lines[:at + 1], "", "✻ Baked for 25s · done 4:40 PM", *lines[at + 1:]])
    assert prompts.parse_claude_blocked(quoted) is None and not prompts.waits(quoted)
    assert prompts.parse_claude_blocked(MARKED) is None                                                       # someone is in the middle of it


def test_only_the_person_may_allow_it():
    pr = prompts.parse_prompt(CARD, CARD)
    import gvtools
    assert not gvtools.allow_once_ok(pr) and not rules.is_eligible(pr) and rules.requests_of(pr) == []
    assert rules.match([{"id": "1", "project": "*", "request": "git push --force origin main"}], "/srv/demo/p", pr) is None
    may = lambda choice: server.manager_guard("ctl-a", "permission", {"pane": "w1:p1", "choice": choice}, handoffs={"w1:p1": 1}, prompt=lambda t: pr)[0]      # noqa: E731
    assert not may("once") and not may("always") and may("reject")
    assert server.manager_guard("ctl-a", "permission", {"pane": "w1:p1", "choice": "once"}, handoffs={"w1:p1": 1}, prompt=lambda t: None)[0]
    for name in ("hermes-text", "someone", None):                                                             # whatever it calls itself
        assert not server.manager_guard(name, "permission", {"pane": "w1:p1", "choice": "once"}, prompt=lambda t: pr)[0]
        assert server.manager_guard(name, "permission", {"pane": "w1:p1", "choice": "reject"}, prompt=lambda t: pr)[0]


def test_it_survives_the_way_from_another_computer():
    pr = beacon._clean_prompt(prompts.parse_prompt(CARD, CARD))
    assert prompts.is_block(pr) and pr["options"] == ["Allow once", "Allow always", "Reject"] and not rules.is_eligible(pr)
