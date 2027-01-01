"""Pages of other coding tools that wait for the person. The screens are shortened from the real programs (2026-12-31)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import beacon  # noqa: E402
import othersigns  # noqa: E402

BOX = "╭────╮\n│ >  │\n╰────╯\n plum-1  /tmp/app"
PAGES = {
    "grok": "   Do you trust the contents of this directory?\n  /tmp/app\n  Grok Build may run or modify contents\n   Yes, proceed    y\n   No, quit     n\n      Grok Build  1.0.122",
    "kimi": " ────\n  Trust this project?\n  ↑↓ navigate · Enter select · Esc exit\n  /tmp/app\n\n   ❯ Trust and continue\n     Exit\n ────",
    "gemini": " │ Do you trust the files in this folder?  │\n │     │\n │ Trusting a folder allows ... │\n │ ● 1. Trust folder (app)   │\n │   2. Trust parent folder (tmp) │\n │   3. Don't trust │\n ╰───╯",
    "cline": "◆  Do you trust the files in this folder?\n│  ● Yes, I trust this folder\n│  ○ No, exit\n│  ↑/↓ to navigate • Enter: confirm\n└",
    "droid": "Please login with your Factory account to continue.\n> Login\n  Sign in to a Factory Custom Deployment\n  Exit",
    "amp": "No API key found. Starting login flow...\nWould you like to log in to Amp? [(y)es, (n)o]:",
    "cursor": "   Cursor Agent\n\n   Press any key to log in...",
    "qodercli": " Sign in to get started, or exit the application.\n\n  ❯ 1. Sign in to continue\n    2. Exit the application\n ↑/↓ navigate · Enter select · Esc back",
    "kiro": "  You are not logged in. Login now?\n❯ Yes\n  No",
    "devin": " How would you like to log in?\n\n ┃ 1 Log in with browser\n ┃   Recommended for most users\n   2 Paste a token manually\n     For SSH\n   3 Log in with Windsurf for Enterprise\n     For enterprise customers only\n\n ↑↓ select · ↵ confirm · esc cancel",
}
TRUST = {                                            # shown once the person has signed in (2027-01-01)
    "cursor": "  │  Cursor Agent can execute code and access files in this directory.  │\n  │  Do you trust the contents of this directory?  │\n  │    /tmp/app  │\n  │  ▶ [a] Trust this workspace  │\n  │    [q] Quit  │\n  │  Use arrow keys to navigate, Enter to select, or press the key shown  │\n  ╰────╯",
    "kiro": " ────\n Trust this workspace?\n ────\n /tmp/app\n This folder can contain hooks that run commands on your machine. Only trust folders\n you know.\n Trusting lets Kiro use this workspace's configuration.\n ❯ Trust, continue\n   Don't trust, exit\n ────\n esc to exit · ↑↓ to navigate · ↵ to select\n Revoke later by removing workspaceTrusted from\n /tmp/permissions.yaml",
    "qodercli": " Do you trust the files in this folder?\n────\n Please confirm this is your own project or from a trusted source.\n /tmp/app\n  ❯ 1. Trust folder\n    2. Don't trust and exit\n ↑/↓ navigate · Enter select · Esc back",
    "devin": " ✱ Do you trust the authors of this directory?\n   For security, devin should not be run in directories with untrusted content.\n /tmp/app\n ┃ 1 Yes, trust\n   2 No, exit\n ↑↓ select · ↵ confirm · esc cancel",
}
ALLOW = {"devin": " ⏺ Running command\n └ $ touch plum.txt && sleep 4\n┃ Allow        ← ◼◼◼◼ → Once     Exec(touch)\n  Bypass mode\n  Deny\n↑↓ select · ←→ 1-4 scope · e edit · ↵ confirm · esc cancel"}
ALL = [*PAGES.items(), *TRUST.items(), *ALLOW.items()]


@pytest.fixture(autouse=True)
def fresh():
    othersigns.SEEN.clear()


def state(tool, screen, said="idle", now=100.0, **more):
    snap = {"panes": [{"pane_id": "w1:p1", "agent": tool, "agent_status": said, **more}], "agents": [{"pane_id": "w1:p1", "agent_status": said}]}
    beacon.mark_waiting(snap, lambda pid: screen, now)
    assert snap["agents"][0]["agent_status"] == snap["panes"][0]["agent_status"]
    return snap["panes"][0]["agent_status"]


def test_every_page_that_waits_counts_as_needs_you():
    assert set(PAGES) == set(othersigns.ASKS)
    for i, (tool, page) in enumerate(ALL):
        assert state(tool, page, "working" if tool == "cline" else "idle", 100 + 9 * i) == "blocked", tool


def test_words_in_a_chat_are_not_such_a_page():
    for i, (tool, page) in enumerate(ALL):
        said = "\n".join("  the docs say: " + x for x in page.splitlines())
        assert state(tool, said + "\n" + BOX, now=100 + 9 * i) == "idle", tool                       # not at the beginning of the line
        assert state(tool, page + "\n" + "\n".join(f"line {n}" for n in range(20)) + "\n" + BOX, now=900 + 9 * i) == "idle", tool      # further up
    assert state("copilot", PAGES["cline"]) == "idle" and state("grok", None) == "idle"


def test_kimi_at_work_then_ready_until_looked_at():
    moon = " ❯ do it\n  🌒 · Tip: /goal for multi-step work\n" + BOX
    assert state("kimi", moon) == "working" and state("kimi", BOX, now=104) == "done" and state("kimi", BOX, now=200) == "done"
    assert state("kimi", BOX, now=204, focused=True) == "idle" and state("kimi", BOX, now=208) == "idle"
    assert state("kimi", " ● the moon 🌒 is nice\n" + BOX, now=212) == "idle"
