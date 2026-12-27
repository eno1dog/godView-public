"""The / commands an agent offers: the ones it comes with, and your own commands, skills and plugins. Standard library only.

Runs on the computer the agent is on, since that is where your own ones are kept. Only names and one-line descriptions are read, and
only from the places the agents themselves look in. Nothing is started. Each entry:
    {"name": "/clear", "help": "...", "kind": "built-in" | "yours"}  and maybe
    "ask": why to check with the person first     "menu": it shows in the terminal
    "pick": values to choose from                 "arg": what may follow it          "note": good to know
"""
import json
import os
import re

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,79}$")
MOST = 200

BUILT_IN = {
    "claude": [
        ("/clear", "a fresh start: it forgets this conversation", {"ask": "It starts fresh and forgets this conversation. The old one stays in its history."}),
        ("/compact", "sum up the conversation to make room", {}),
        ("/context", "how full its memory is", {}),
        ("/model", "which model it uses", {"pick": ["opus", "sonnet", "haiku", "fable", "default"], "note": "Also the model for new sessions on that computer."}),
        ("/effort", "how hard it thinks", {"pick": ["low", "medium", "high", "xhigh", "max", "auto"], "note": "Also the effort for new sessions on that computer."}),
        ("/plan", "plan first, then do it", {"arg": "what to plan"}),
        ("/review", "review the current changes", {"arg": "a pull request or branch"}),
        ("/security-review", "look for security problems in the changes", {}),
        ("/simplify", "tidy up the changed code", {"arg": "what to look at"}),
        ("/btw", "a side question that leaves the conversation alone", {"arg": "your question", "menu": True}),
        ("/goal", "keep going until this is true", {"arg": "the goal, or clear"}),
        ("/recap", "one line on where it stands", {}),
        ("/fast", "faster answers, on or off", {"pick": ["on", "off"]}),
        ("/init", "write a CLAUDE.md for the project", {}),
        ("/loop", "run something again and again", {"arg": "10m check the build"}),
        ("/rewind", "go back to an earlier point", {"menu": True}),
        ("/tasks", "its background work", {"menu": True}),
        ("/usage", "its limits and costs", {"menu": True}),
        ("/resume", "another conversation", {"menu": True}),
        ("/permissions", "what it may do without asking", {"menu": True}),
        ("/mcp", "its connected tools", {"menu": True}),
        ("/config", "its settings", {"menu": True}),
        ("/login", "sign in again", {"menu": True}),
        ("/exit", "end Claude in this terminal", {"ask": "Claude ends in this terminal."}),
    ],
    "codex": [
        ("/new", "a new conversation in this terminal", {"ask": "It starts a new conversation. The old one stays in its history."}),
        ("/clear", "a fresh start and a clean screen", {"ask": "It starts fresh and forgets this conversation. The old one stays in its history."}),
        ("/compact", "sum up the conversation to make room", {}),
        ("/model", "which model it uses, and how hard it thinks", {"menu": True}),
        ("/plan", "plan first, then do it", {"arg": "what to plan"}),
        ("/review", "review the current changes", {"menu": True}),
        ("/status", "model, limits and how full its memory is", {"menu": True}),
        ("/diff", "what changed, in the terminal", {"menu": True}),
        ("/goal", "keep going until this is done", {"arg": "the goal, or clear"}),
        ("/fast", "faster answers, on or off", {"pick": ["on", "off"]}),
        ("/init", "write an AGENTS.md for the project", {}),
        ("/ps", "its background terminals", {"menu": True}),
        ("/permissions", "what it may do without asking", {"menu": True}),
        ("/skills", "its skills", {"menu": True}),
        ("/mcp", "its connected tools", {"menu": True}),
        ("/resume", "another conversation", {"menu": True}),
        ("/exit", "end Codex in this terminal", {"ask": "Codex ends in this terminal."}),
    ],
    "opencode": [
        ("/new", "a new conversation in this terminal", {"ask": "It starts a new conversation. The old one stays in its history."}),
        ("/compact", "sum up the conversation to make room", {}),
        ("/models", "which model it uses", {"menu": True}),
        ("/agents", "plan, build, or another agent", {"menu": True}),
        ("/sessions", "another conversation", {"menu": True}),
        ("/undo", "take back your last message and what it changed", {"ask": "It takes back your last message, and the file changes that came after it."}),
        ("/redo", "bring back what was undone", {}),
        ("/btw", "a side question that leaves the conversation alone", {"arg": "your question", "menu": True}),
        ("/exit", "end OpenCode in this terminal", {"ask": "OpenCode ends in this terminal."}),
    ],
}


def built_in(tool):
    return [{"name": n, "help": h, "kind": "built-in", **more} for n, h, more in BUILT_IN.get(tool, [])]


def _head(path):
    """The first lines' settings (between ---), one per line; a longer text gives its first line."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(6000)
    except OSError:
        return {}
    if not text.startswith("---"):
        return {}
    out, key = {}, None
    for line in text.splitlines()[1:]:
        if line.strip() == "---":
            break
        m = re.match(r"([A-Za-z_-]+):\s*(.*)$", line)
        if m:
            key, value = m.group(1).lower(), m.group(2).strip()
            out[key] = "" if value in (">", "|", ">-", "|-", ">+", "|+") else value.strip("\"'")
        elif key and line.startswith((" ", "\t")) and not out[key]:
            out[key] = line.strip()
    return out


def _entry(name, head, sign="/"):
    help_ = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", head.get("description", "")).split())
    e = {"name": sign + name, "help": help_[:140], "kind": "yours"}
    hint = " ".join(head.get("argument-hint", "").split()).strip("[]<>")
    return {**e, "arg": hint[:60]} if hint else e


def _files(folder, prefix="", sep=":"):
    """Commands kept as <name>.md; ones in a subfolder are called folder<sep>name."""
    out = []
    for at, dirs, files in os.walk(folder):
        inside = os.path.relpath(at, folder)
        depth = 0 if inside == "." else inside.count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))[:40] if depth < 2 else []
        for f in sorted(files):
            if f.endswith(".md") and not f.startswith(".") and len(out) < MOST:
                name = prefix + sep.join(([] if depth == 0 else inside.split(os.sep)) + [f[:-3]])
                out.append((name, _head(os.path.join(at, f))))
    return out


def _skills(folder, prefix=""):
    """Skills kept as <name>/SKILL.md, without the ones only the agent may use."""
    out = []
    try:
        names = sorted(os.listdir(folder))[:300]
    except OSError:
        return out
    for n in names:
        p = os.path.join(folder, n, "SKILL.md")
        if not n.startswith(".") and os.path.isfile(p):
            head = _head(p)
            if head.get("user-invocable", "").lower() != "false":
                out.append((prefix + n, head))
    return out


def _above(cwd, home):
    """The session's folder and those above it up to its repository (never the home folder itself, or outside it), nearest first."""
    home, at, out = os.path.realpath(home), os.path.realpath(cwd or home), []
    while at.startswith(home + os.sep):
        out.append(at)
        if os.path.exists(os.path.join(at, ".git")):
            return out
        at = os.path.dirname(at)
    return out[:1]                                            # not in a repository: only the folder itself


def _plugins(home):
    try:
        with open(os.path.join(home, ".claude", "plugins", "installed_plugins.json"), encoding="utf-8") as f:
            found = json.load(f).get("plugins")
        with open(os.path.join(home, ".claude", "settings.json"), encoding="utf-8") as f:
            on = json.load(f).get("enabledPlugins")
    except (OSError, ValueError, AttributeError):
        return []
    out = []
    for full, places in (found.items() if isinstance(found, dict) else []):
        if not isinstance(on, dict) or on.get(full) is not True:
            continue
        for x in places if isinstance(places, list) else []:
            path = x.get("installPath") if isinstance(x, dict) else None
            if isinstance(path, str) and x.get("scope", "user") == "user":
                name = str(full).split("@")[0] + ":"
                out += _files(os.path.join(path, "commands"), name) + _skills(os.path.join(path, "skills"), name)
                break
    return out


def yours(tool, cwd, home=None):
    home = home or os.path.expanduser("~")
    here, found = _above(cwd, home), []
    if tool == "claude":
        for d in [os.path.join(x, ".claude") for x in here] + [os.path.join(home, ".claude")]:
            found += _files(os.path.join(d, "commands")) + _skills(os.path.join(d, "skills"))
        found += _plugins(home)
        sign = "/"
    elif tool == "codex":                                       # a skill is called with $ there
        for d in [os.path.join(x, ".agents") for x in here] + [os.path.join(home, ".agents"), os.path.join(home, ".codex")]:
            found += _skills(os.path.join(d, "skills"))
        sign = "$"
    elif tool == "opencode":
        for d in [os.path.join(x, ".opencode") for x in here] + [os.path.join(home, ".config", "opencode")]:
            found += _files(os.path.join(d, "commands"), sep="/") + _files(os.path.join(d, "command"), sep="/")
        sign = "/"
    else:
        return []
    out, seen = [], set()
    for name, head in found:                                    # the nearest one wins
        if NAME.match(name) and name not in seen:
            seen.add(name)
            out.append(_entry(name, head, sign))
    return out[:MOST]


def commands(tool, cwd, home=None):
    mine = yours(tool, cwd, home)
    taken = {x["name"] for x in mine}                           # your own one replaces a built-in of that name
    return {"tool": tool, "commands": [x for x in built_in(tool) if x["name"] not in taken] + mine}
