"""The coding tools godView knows about, in one place. Standard library only.

herdr detects each of these in a terminal pane and reports whether it is working, waiting on you or done, so every tool
here gets the basics with no extra code: it shows in the list, you can read its screen, send it keys or a message, and end it.
Three tools also have "full" support, because godView reads their own history files: the conversation view, resume and
hand-over between tools, token use and plan limits.

    id     what herdr calls it, and the command that starts it
    name   what people call it
    badge  one character for the list, different for every tool
    tier   "full" or "basic"
    top    one of the ten the site and the manual put first
    exe, checked   see the comment on KINDS

The "herdr kind" for `herdr agent start --kind` is the id, as herdr 0.9.3 spells it. A kind that is not blocked on a screen godView can
read (prompts.py reads only the three full ones) shows its screen and offers keys: it never gets Allow / Reject buttons, and godView
never answers for it.
"""
import os
import shutil
from pathlib import Path

# id, name, badge, tier, top, exe, checked
#   exe      the command that starts it, only where the name is unambiguous. None: listed when herdr sees it running, but not
#            offered in the new-session picker, because a bare name like "amp" on PATH can be some other program (unless PROOF below tells).
#   Checked so far: agy (Antigravity CLI, Google's successor to Gemini CLI: trust question blocked, then working, then done; no approval question
#   came up because it ran in its default auto mode), copilot (working, then blocked on a command approval, then done, all seen in herdr). Google refuses personal
#   Google sign-in on Gemini CLI ("migrate to Antigravity"); only an API key or Vertex still works.
#   Qwen Code, Kilo and Copilot showed working, needs-you (a real command approval) and finished with a stand-in model instead of an account.
#   Gemini showed all three there too. So did Grok, Kimi and Cline.
#   Trust and sign-in pages, and Kimi at work without herdr's add-on, are idle to herdr: othersigns.py corrects that. Amp, Cursor, Devin, Droid,
#   Kiro and Qoder showed all three with real accounts. Amp asks only where its settings say so; Devin's question is done to herdr (othersigns.py).
#   Pi: idle, working and finished seen; it asks no permission questions of its own, so needs-you never came up.
#   checked  ("herdr version", "date") once someone has run the tool in godView and seen working, needs-you and finished
#            all show up correctly. None: not yet. Do not call a tool supported in the docs until this is filled in.
KINDS = [
    ("claude",     "Claude Code",     "C",  "full",  True,  "claude",     ("herdr 0.9.3", "2026-12-29")),
    ("codex",      "Codex",           "X",  "full",  True,  "codex",      ("herdr 0.9.3", "2026-12-29")),
    ("opencode",   "OpenCode",        "O",  "full",  True,  "opencode",   ("herdr 0.9.3", "2026-12-29")),
    ("gemini",     "Gemini CLI",      "G",  "basic", False, "gemini",     ("herdr 0.9.3 + Gemini CLI 0.74.1", "2027-01-01")),
    ("cursor",     "Cursor Agent",    "U", "basic", True,  "cursor-agent", ("herdr 0.9.3 + Cursor Agent 2026.12.29", "2027-01-01")),
    ("copilot",    "GitHub Copilot",  "P", "basic", True,  "copilot",    ("herdr 0.9.3 + Copilot CLI 1.0.129", "2026-12-29")),
    ("pi",         "Pi",              "π", "basic", True,  None,         ("herdr 0.9.5 + Pi 1.8.0", "2026-12-29")),
    ("amp",        "Amp",             "A",  "basic", True,  None,         ("herdr 0.9.3 + Amp 0.0.1798833632", "2027-01-01")),
    ("droid",      "Droid",           "D",  "basic", True,  None,         ("herdr 0.9.3 + Droid 1.44.1", "2027-01-01")),
    ("qwen",       "Qwen Code",       "Q",  "basic", True,  "qwen",       ("herdr 0.9.3 + Qwen Code 0.35.1", "2026-12-31")),
    ("grok",       "Grok Build",      "R", "basic", False, "grok",       ("herdr 0.9.3 + Grok Build 1.0.122", "2027-01-01")),
    ("kimi",       "Kimi",            "K", "basic", False, "kimi",       ("herdr 0.9.3 + Kimi Code 2.12.0", "2027-01-01")),
    ("kiro",       "Kiro",            "I", "basic", False, "kiro-cli",   ("herdr 0.9.3 + Kiro CLI 3.14.0", "2027-01-01")),
    ("cline",      "Cline",           "L", "basic", False, "cline",      ("herdr 0.9.3 + Cline 3.0.77", "2027-01-01")),
    ("kilo",       "Kilo",            "B", "basic", False, None,         ("herdr 0.9.3 + Kilo 7.11.3", "2026-12-31")),
    ("devin",      "Devin",           "V", "basic", False, "devin",      ("herdr 0.9.3 + Devin 3000.18.13", "2027-01-01")),
    ("agy",        "Antigravity",     "Y", "basic", True,  "agy",        ("herdr 0.9.3 + agy 1.5.26", "2026-12-29")),
    ("omp",        "Oh My Pi",        "Z", "basic", False, None,         None),
    ("mastracode", "Mastra Code",     "S", "basic", False, "mastracode", None),
    ("qodercli",   "Qoder",           "W", "basic", False, "qodercli",   ("herdr 0.9.3 + Qoder CLI 1.2.9", "2027-01-01")),
    ("letta",      "Letta Code",      "T",  "basic", False, "letta",      None),
    ("maki",       "Maki",            "k", "basic", False, None,         None),
    ("muse",       "Muse Code",       "u", "basic", False, "muse",       None),
]
MANAGERS = [("hermes", "Hermes", "H")]            # a manager's brain, not a coding tool; "shell" (a plain terminal) lives in projects.py

CODERS = tuple(k[0] for k in KINDS)
FULL = tuple(k[0] for k in KINDS if k[3] == "full")
CHATS = (*FULL, "agy", "copilot", "pi", "qwen", "grok", "kimi")             # their chats can be read (otherchats.py); questions are only read and answered for FULL
TOP = tuple(k[0] for k in KINDS if k[4])
ALL = CODERS + tuple(m[0] for m in MANAGERS)
BADGE = {k[0]: k[2] for k in KINDS} | {m[0]: m[2] for m in MANAGERS}
NAME = {k[0]: k[1] for k in KINDS} | {m[0]: m[1] for m in MANAGERS}


def is_coder(tool):
    return tool in CODERS


def is_full(tool):
    return tool in FULL


def name(tool):
    return NAME.get(tool) or str(tool or "agent")


def badge(tool):
    return BADGE.get(tool) or (str(tool or "?")[:1].upper() or "?")


def exe(tool):
    return next((k[5] for k in KINDS if k[0] == tool), None)


def checked(tool):
    return next((k[6] for k in KINDS if k[0] == tool), None)


# Tools whose command name alone proves nothing: words in the real path of the program that do (one of them is enough).
PROOF = {"pi": ("/pi-coding-agent/",), "amp": ("/@ampcode/cli/", "/@sourcegraph/amp/"), "droid": ("/node_modules/droid/", "/@factory/cli/", "/Caskroom/droid/"),
         "kilo": ("/@kilocode/cli/",)}
USUAL = (".local/bin", ".npm-global/bin", ".bun/bin", ".volta/bin", "bin")      # in the home folder


def which(name):
    """Where a program is. A service starts with a short PATH, so the usual places count too; a new terminal has the person's own PATH."""
    more = [str(Path.home() / x) for x in USUAL] + ["/opt/homebrew/bin", "/usr/local/bin"]
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(more))


def startable():
    """The tools the new-session picker may offer: the ones with a safe command name, and the ones `find` can prove."""
    return tuple(k[0] for k in KINDS if k[5] or k[0] in PROOF)


def find(tool, which=which):
    """Where this tool's program is on this computer, or None: not installed, or another program that happens to have its name."""
    if tool in PROOF:
        path = which(tool)
        return path if path and any(x in os.path.realpath(path) for x in PROOF[tool]) else None
    command = exe(tool) or (tool if any(tool == m[0] for m in MANAGERS) else None)
    return which(command) if command else None
