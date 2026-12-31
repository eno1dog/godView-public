"""Create a project folder (new, existing or cloned), set up git and starter files, and open a herdr workspace with coding agents in it.

Standard library only. Shared by the hub (for its own computer) and by the reporter (for a computer the hub is allowed to create projects on).
Everything is validated here, in one place: folders must live inside the user's home and may not be hidden or system folders, names are plain,
git URLs are restricted to https / ssh forms (never `ext::` or local paths), nothing is ever overwritten, and the tool must be one we know.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import time

import agents
import prompts

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,59}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")
URL_RE = re.compile(r"^(https://[\w.@:%+~#=/?&-]{3,300}|ssh://[\w.@:%+~#=/-]{3,300}|[\w.-]{1,60}@[\w.-]{1,120}:[\w./~-]{1,200})$")
WS_RE = re.compile(r"^w[0-9A-Za-z]{1,8}$")              # herdr ids run w1..w9, then wA, wB...
TOOLS = {**{t: agents.name(t) for t in ("opencode", "claude", "codex", *agents.startable(), "hermes")}, "shell": "a plain terminal"}
SKIP_DIRS = {"Library", "node_modules", "__pycache__", "venv", ".venv", "site-packages", "Applications"}
GITIGNORES = {
    "python": "__pycache__/\n*.pyc\n.venv/\nvenv/\n.env\n*.egg-info/\ndist/\nbuild/\n.pytest_cache/\n",
    "node": "node_modules/\ndist/\n.env\n*.log\n.next/\ncoverage/\n",
    "macos": ".DS_Store\n.env\n",
}
AGENTS_TEMPLATE = """# {name}

Notes for coding agents working in this folder.

- Keep changes small and explain what you changed.
- Run the tests (if any) before saying you are done.
- Ask before deleting files or running anything destructive.
"""


TEMPLATE_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$")
TEMPLATE_MAX_FILES, TEMPLATE_MAX_FILE, TEMPLATE_MAX_TOTAL = 30, 64 * 1024, 256 * 1024


def template_files(t):
    """A template sent with the request: {relative path: text}. Checked so it can only add files inside the new folder."""
    if not t:
        return {}
    if not isinstance(t, dict) or len(t) > TEMPLATE_MAX_FILES:
        raise ProjectError(f"a template is at most {TEMPLATE_MAX_FILES} files")
    total = 0
    for rel, body in t.items():
        parts = rel.split("/") if isinstance(rel, str) else []
        if (not isinstance(rel, str) or not TEMPLATE_PATH_RE.match(rel) or any(x.lower().rstrip(". ") in ("", ".git") or x in (".", "..") for x in parts)):
            raise ProjectError(f"template file name not allowed: {str(rel)[:60]}")
        if not isinstance(body, str) or len(body.encode()) > TEMPLATE_MAX_FILE:
            raise ProjectError(f"template file too large or not text: {rel}")
        total += len(body.encode())
    if total > TEMPLATE_MAX_TOTAL:
        raise ProjectError("the template is too large")
    return dict(t)


def need_herdr(herdr):
    """Before anything is made: installed but not started is where a first try usually ends."""
    try:
        herdr("workspace", "list")
    except Exception as e:
        if "server_not_running" in str(e) or "no herdr server" in str(e):
            raise ProjectError("herdr isn't running on that computer. Type  herdr  in a terminal there, then try again.") from None


class ProjectError(Exception):
    """A request we refuse, worded for the person who made it."""


def resolve(path, home, must_exist=False, home_too=False):
    """Absolute path for `path` (a leading ~ means home). Must be inside `home` (or `home` itself with
    `home_too`), never hidden, never a system folder."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ProjectError("pick a folder")
    p = os.path.expanduser(path.strip()) if path.strip().startswith("~") else path.strip()
    if not os.path.isabs(p):
        p = os.path.join(home, p)
    p = os.path.normpath(p)
    home = os.path.normpath(home)
    if home_too and p == home:
        return p
    if os.path.commonpath([p, home]) != home or p == home:
        raise ProjectError("projects live inside your home folder, in a folder of their own")
    parts = os.path.relpath(p, home).split(os.sep)
    if any(x.startswith(".") or x in ("Library", "Applications") for x in parts):
        raise ProjectError("hidden and system folders are not allowed")
    real_home, real_p = os.path.realpath(home), os.path.realpath(p)
    if os.path.commonpath([real_p, real_home]) != real_home or real_p == real_home:
        raise ProjectError("projects live inside your home folder, in a folder of their own")
    if any(x.startswith(".") or x in ("Library", "Applications") for x in os.path.relpath(real_p, real_home).split(os.sep)):
        raise ProjectError("hidden and system folders are not allowed")
    if must_exist and not os.path.isdir(real_p):
        raise ProjectError(f"{p} is not a folder")
    return p


HOME_FILE = os.path.join(".config", "godview", "projects.json")


def default_parent(home):
    """Where new projects go on this computer when nobody says otherwise: "~/Projects", or the folder its person chose."""
    try:
        with open(os.path.join(home, HOME_FILE)) as f:
            p = json.load(f)["folder"]
        resolve(p, home)
        return p
    except (OSError, ValueError, KeyError, TypeError, ProjectError):
        return "~/Projects"


def set_default_parent(path, home):
    """Choose that folder (made if it isn't there). Returns it as shown."""
    p = resolve(path, home)
    if os.path.exists(p) and not os.path.isdir(p):
        raise ProjectError(f"{shown(p, home)} is a file, not a folder")
    os.makedirs(p, exist_ok=True)
    resolve(p, home, must_exist=True)
    file = os.path.join(home, HOME_FILE)
    os.makedirs(os.path.dirname(file), mode=0o700, exist_ok=True)
    tmp = f"{file}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump({"folder": shown(p, home)}, f)
    os.replace(tmp, file)
    return shown(p, home)


def move(a, *, home, herdr=None, run=subprocess.run):
    """Give a project another folder. Without `go` it only says what would happen. Never over something that exists, never while a
    session is open in it (its agent would go on in a folder that isn't there), never to another disk (that would be a copy)."""
    old = resolve(a.get("path"), home, must_exist=True)
    name = str(a.get("name") or os.path.basename(old)).strip()
    if not NAME_RE.match(name) or name.endswith("."):
        raise ProjectError("name: letters, numbers, space . _ - only (max 64, must start with a letter or number)")
    parent = resolve(a.get("to") or os.path.dirname(old), home, home_too=True)
    new = resolve(os.path.join(parent, name), home)
    if os.path.islink(old):
        raise ProjectError(f"{shown(old, home)} is a link to another folder: move that one")
    if os.path.dirname(old) == os.path.normpath(home) and os.path.basename(old) in ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music", "Public"):
        raise ProjectError("that folder belongs to the computer: it stays where it is")
    inside = lambda p, folder: p == folder or p.startswith(folder + os.sep)      # noqa: E731
    real_old, real_new = os.path.realpath(old), os.path.join(os.path.realpath(parent), name)
    if real_old == real_new:
        raise ProjectError("it is there already")
    if inside(real_new, real_old):
        raise ProjectError("a folder can't go into itself")
    if inside(os.path.realpath(resolve(default_parent(home), home)), real_old):
        raise ProjectError("new projects go into that folder: choose another one for them first")
    if os.path.lexists(new):
        raise ProjectError(f"{shown(new, home)} already exists; pick another name")
    if os.path.exists(parent) and not os.path.isdir(parent):
        raise ProjectError(f"{shown(parent, home)} is not a folder")
    near = parent
    while not os.path.isdir(near):
        near = os.path.dirname(near)
    if os.stat(near).st_dev != os.stat(old).st_dev:
        raise ProjectError("that is on another disk: copy it there yourself, so nothing is lost if the copy fails")
    if herdr:
        try:
            panes = herdr("api", "snapshot")["result"]["snapshot"]["panes"]
        except (RuntimeError, OSError, KeyError, TypeError, subprocess.SubprocessError):
            raise ProjectError("can't tell whether a session is open in that folder: herdr doesn't answer") from None
        n = sum(1 for p in panes if p.get("cwd") and inside(os.path.realpath(p["cwd"]), real_old))
        if n:
            raise ProjectError(f"{n} terminal{'s are' if n > 1 else ' is'} open in that folder: end {'them' if n > 1 else 'it'} first, then move it")
    git = os.path.lexists(os.path.join(old, ".git"))
    out = {"path": shown(old, home), "to": shown(new, home), "was_full": old, "full": new, "moved": False,
           "steps": ([] if os.path.isdir(parent) else [f"create folder {shown(parent, home)}"]) + [f"move {shown(old, home)} to {shown(new, home)}"]
           + (["tell git about its new place"] if git else []),
           "notes": ["Earlier Claude Code chats from this folder can still be read here, but `claude --resume` looks for them in the old folder."]}
    if a.get("go") is not True:
        return out
    os.makedirs(parent, exist_ok=True)
    os.rename(old, new)
    out["moved"] = True
    if git:                                                          # its worktrees and it point at each other with whole paths
        ok, msg = _git(new, "worktree", "repair", run=run)
        if not ok:
            out["notes"].append(f"moved, but `git worktree repair` failed there: {msg[:120]}")
    return out


def shown(path, home):
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def list_dirs(path, home, limit=200):
    """Subfolders of `path` for the folder picker. '~' (home itself) is allowed here so you can start from the top."""
    p = os.path.normpath(os.path.expanduser(path)) if path and path.strip() else home
    if not os.path.isabs(p):
        p = os.path.join(home, p)
    p = os.path.normpath(p)
    if os.path.commonpath([p, home]) != home:
        raise ProjectError("projects live inside your home folder")
    if os.path.commonpath([os.path.realpath(p), os.path.realpath(home)]) != os.path.realpath(home):
        raise ProjectError("projects live inside your home folder")
    if not os.path.isdir(p):
        raise ProjectError(f"{shown(p, home)} is not a folder")
    names = []
    try:
        for e in sorted(os.scandir(p), key=lambda e: e.name.lower()):
            if e.is_dir(follow_symlinks=False) and not e.name.startswith(".") and e.name not in SKIP_DIRS:
                names.append(e.name)
    except OSError as e:
        raise ProjectError(f"cannot read {shown(p, home)}: {e.strerror or e}") from None
    return {"path": shown(p, home), "parent": shown(os.path.dirname(p), home) if p != home else None, "dirs": names[:limit], "more": max(0, len(names) - limit),
            "is_repo": os.path.isdir(os.path.join(p, ".git")), "projects": default_parent(home)}


def _tool(a):
    tool = a.get("tool", "shell")
    if tool not in TOOLS:
        raise ProjectError("tool must be one of: " + ", ".join(TOOLS))
    return tool


def _model_prompt(a):
    model = str(a.get("model") or "").strip()
    if model and not MODEL_RE.match(model):
        raise ProjectError("model name has characters that are not allowed")
    prompt = str(a.get("prompt") or "").strip()
    if len(prompt) > 4000:
        raise ProjectError("the first prompt is limited to 4000 characters")
    return model, prompt


def _installed(tool, which):
    if tool != "shell" and not agents.find(tool, which):
        raise ProjectError(f"{TOOLS[tool]} is not installed on that computer")


def plan(a, home, which=shutil.which):
    """Validate a request and describe exactly what will happen. Raises ProjectError for anything unsafe or incomplete."""
    mode = a.get("mode", "new")
    if mode not in ("new", "existing", "clone"):
        raise ProjectError("mode must be new, existing or clone")
    out = {"mode": mode, "steps": []}
    if mode == "existing":
        # an agent may work in the home folder itself, and another take over from it there; but it never becomes a project
        bare = not any(a.get(k) for k in ("readme", "gitignore", "agents_md", "claude_md")) and a.get("git", "none") in ("none", None, False, "")
        out["path"] = resolve(a.get("path"), home, must_exist=True, home_too=bare)
        out["name"] = os.path.basename(out["path"])
    else:
        name = str(a.get("name", "")).strip()
        if not NAME_RE.match(name) or name.endswith("."):
            raise ProjectError("name: letters, numbers, space . _ - only (max 64, must start with a letter or number)")
        parent = resolve(a.get("parent") or default_parent(home), home)
        out["name"], out["parent"], out["path"] = name, parent, os.path.join(parent, name)
        if os.path.exists(out["path"]):
            raise ProjectError(f"{shown(out['path'], home)} already exists; pick another name")
        if not os.path.isdir(parent):
            out["steps"].append(f"create folder {shown(parent, home)}")
        out["steps"].append(f"create {shown(out['path'], home)}")
    git = a.get("git", "init" if mode == "new" else "none")
    if a.get("git") is True:
        git = "init"
    if mode == "clone":
        git = "clone"
    if git not in ("none", "init", "clone"):
        raise ProjectError("git must be none, init or clone")
    out["git"] = git
    if git == "clone":
        url = str(a.get("clone_url", "")).strip()
        if not URL_RE.match(url) or url.startswith("-") or "ext::" in url:
            raise ProjectError("clone URL must be an https:// or ssh:// address, or user@host:path")
        out["clone_url"] = url
        out["steps"].append(f"git clone {url}")
        if not which("git"):
            raise ProjectError("git is not installed on that computer")
    elif git == "init":
        branch = str(a.get("branch") or "main").strip()
        if not BRANCH_RE.match(branch) or ".." in branch or branch.endswith(("/", ".")):
            raise ProjectError("branch name: letters, numbers and . _ - / only")
        out["branch"] = branch
        if not which("git"):
            raise ProjectError("git is not installed on that computer")
        out["steps"].append(f"git init ({branch})")
    ignore = a.get("gitignore") or ""
    if ignore and ignore not in GITIGNORES:
        raise ProjectError("gitignore must be one of: " + ", ".join(sorted(GITIGNORES)))
    out["files"] = [f for f, on in (("README.md", a.get("readme")), (".gitignore", ignore), ("AGENTS.md", a.get("agents_md")), ("CLAUDE.md", a.get("claude_md"))) if on and mode != "clone"]
    out["gitignore"] = ignore
    out["template"] = template_files(a.get("template_files")) if mode == "new" else {}
    out["files"] = [f for f in out["files"] if f not in out["template"]]            # the template's own copy wins
    if out["template"]:
        out["steps"].append(f"write {len(out['template'])} files from the template")
    if out["files"]:
        out["steps"].append("write " + ", ".join(out["files"]))
    out["trust"] = bool(a.get("trust")) and out["path"] != os.path.normpath(home)      # all of home is trusted by the person, not for them
    out["first_commit"] = bool(a.get("first_commit")) and git == "init"
    if out["first_commit"]:
        out["steps"].append("make the first commit")
    tool = _tool(a)
    try:
        count = int(a.get("count", 1 if tool != "shell" else 0))
    except (TypeError, ValueError):
        raise ProjectError("agents must be a number from 0 to 6") from None
    if not 0 <= count <= 6:
        raise ProjectError("agents must be 0-6")
    model, prompt = _model_prompt(a)
    label = str(a.get("label") or out["name"]).strip()[:80] or out["name"]
    out.update(tool=tool, count=count, model=model, prompt=prompt if tool != "shell" and count else "", label=label)
    if count:
        _installed(tool, which)
    out["steps"].append("open a herdr workspace" + (f" with {count} × {TOOLS[tool]}" if count and tool != "shell" else " (a terminal)"))
    if out["trust"] and tool == "claude" and count:
        out["steps"].append("answer Claude Code's trust question for this folder with yes")
    if out["prompt"]:
        out["steps"].append("send the first prompt")
    return out


def _start_agent(herdr, name, kind, pane, extra, sleep, taken):
    """Start one agent in its pane without ever waiting long or starting it twice. Returns True if herdr confirmed it ready.

    `agent start` types the command and then waits for the agent to be ready. A tool that opens with a question (Claude Code asks whether you trust a
    new folder) is never "ready" until someone answers, so a short wait that ends in a failure is not an error: the agent is running, just waiting.
    Only if the agent does not exist at all is it tried once more (the new shell may not have been at a prompt yet)."""
    def exists():
        try:
            return any(x.get("name") == name for x in herdr("agent", "list")["result"].get("agents", []))
        except Exception:
            return False
    for attempt in (1, 2):
        try:
            sleep(1.0 if attempt == 1 else 2.5)
            herdr("agent", "start", name, "--kind", kind, "--pane", pane, "--timeout", "12000", *(["--", *extra] if extra else []))
            return True
        except Exception:
            if exists():
                return False                                       # it is there and running; do not type the command again
    return False


def _answer_trust(herdr, pane, sleep, tries=10):
    """If Claude Code is asking whether to trust the folder, answer yes the way a person would (move to the option, press Enter)."""
    for _ in range(tries):
        try:
            screen = herdr("pane", "read", pane, "--source", "visible", "--lines", "40")
        except Exception:
            screen = ""
        pr = prompts.parse_claude_trust(screen if isinstance(screen, str) else "")
        if pr:
            keys, why = prompts.keys_for_choice(pr, "once")
            if not keys:
                return "could not tell which option is highlighted; answer it in the pane"
            herdr("pane", "send-keys", pane, *keys)
            return "trusted the folder"
        sleep(1.0)
    return "no trust question appeared (already trusted, or Claude Code was not ready); nothing was answered"


_MODEL_FLAG = {}


def opencode_takes_model_flag(run=subprocess.run):
    """OpenCode 1.x takes -m PROVIDER/MODEL; the 2.x interactive command has no model flag (it opens with the model used last)."""
    if "v" not in _MODEL_FLAG:
        try:
            out = run(["opencode", "--help"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        _MODEL_FLAG["v"] = "--model" in out
    return _MODEL_FLAG["v"]


def _launch(herdr, panes, base, pl, sleep, step, notes, warnings, first=1):
    """Start pl["tool"] in each pane, answer the trust question if asked to, send the first prompt. Returns the started agents."""
    taken = {x["name"] for x in herdr("agent", "list")["result"].get("agents", []) if x.get("name")}
    extra, oc_env = [], None
    if pl["model"]:
        if pl["tool"] == "opencode" and not opencode_takes_model_flag():
            # OpenCode 2 has no model flag and its shared background service ignores per-launch config. A standalone OpenCode
            # (its own private server) does read OPENCODE_CONFIG_CONTENT, so the pane's shell gets that first.
            oc_env = "export OPENCODE_CONFIG_CONTENT=" + shlex.quote(json.dumps({"model": pl["model"]}))
            extra = ["--standalone"]
        else:
            extra = {"opencode": ["-m", pl["model"]], "claude": ["--model", pl["model"]], "codex": ["-m", pl["model"]],
                     "pi": ["--model", pl["model"]], "copilot": ["--model", pl["model"]]}.get(pl["tool"], [])
            if not extra:
                warnings.append(f"{TOOLS[pl['tool']]} opens with its own model: pick another one in its terminal")
    started = []
    for i, pid in enumerate(panes, 1):
        n = first + i - 1
        name = f"{base}-{n}"
        while name in taken:
            n += 1
            name = f"{base}-{n}"
        taken.add(name)
        step(f"starting {TOOLS[pl['tool']]} ({i} of {len(panes)})")
        if oc_env:
            try:
                sleep(1.0)                                         # the new shell needs a moment before it is at a prompt
                herdr("pane", "run", pid, oc_env)
            except Exception:
                warnings.append(f"could not set the model for {name}; it opens with the model OpenCode used last")
        ready = _start_agent(herdr, name, pl["tool"], pid, extra, sleep, taken)
        started.append({"name": name, "pane": pid, "ready": ready})
        if not ready:
            warnings.append(f"{name} was started but did not report ready in time; it is probably waiting for you in its pane (for example a trust question)")
    notes.append(f"{len(started)} × {TOOLS[pl['tool']]} started")
    if pl["trust"] and pl["tool"] == "claude":
        for ag in started:
            step("answering Claude Code's trust question")
            t = _answer_trust(herdr, ag["pane"], sleep)
            notes.append(f"{ag['name']}: " + t)
            ag["ready"] = ag["ready"] or t.startswith("trusted")
    if pl["prompt"]:
        for ag in started:
            if not ag["ready"] and pl["tool"] not in ("codex", "opencode"):         # it may be asking something: words sent now would answer it
                warnings.append(f"first prompt not sent to {ag['name']}: answer its question first, then send it")
                continue
            for attempt in range(8):                                # right after the trust answer herdr may still call it blocked for a moment
                try:
                    herdr("agent", "prompt", ag["name"], pl["prompt"])
                    step(f"sent the first prompt to {ag['name']}")
                    break
                except Exception as e:
                    if "agent_blocked" in str(e) and attempt < 7:
                        sleep(1.5)
                        continue
                    warnings.append(f"first prompt not sent to {ag['name']}: {str(e)[:100]}")
                    break
    return started


def slug(s):
    s = re.sub(r"[^a-z0-9_-]+", "-", s.lower()).strip("-_")
    return (s if s and s[0].isalpha() else "a" + s)[:24]


def _git(path, *args, run=subprocess.run, timeout=60):
    p = run(["git", "-C", path, *args], capture_output=True, text=True, timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    return p.returncode == 0, (p.stderr or p.stdout or "").strip()


def create(a, *, home, herdr, which=shutil.which, run=subprocess.run, sleep=time.sleep, progress=None):
    """Do what `plan` describes. `herdr(*args)` runs a herdr command and returns its parsed JSON (raising on failure).
    Returns {path, workspace, agents, notes}. A failure partway leaves what was already made (and says so)."""
    pl = plan(a, home, which)
    notes, warnings, path = [], [], pl["path"]
    step = progress or (lambda msg: None)
    need_herdr(herdr)
    step("checked the request")
    if pl["mode"] == "clone":
        os.makedirs(pl["parent"], exist_ok=True)
        p = run(["git", "clone", "--quiet", "--", pl["clone_url"], path], capture_output=True, text=True, timeout=300, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if p.returncode != 0:
            raise ProjectError("git clone failed: " + (p.stderr or p.stdout).strip()[:200])
        notes.append("cloned " + pl["clone_url"])
        step("cloned the repository")
    elif pl["mode"] == "new":
        os.makedirs(pl["parent"], exist_ok=True)
        os.mkdir(path)                                    # never exist_ok: a race with another creator must not overwrite anything
        step("created the folder")
    if pl["git"] == "init":
        if os.path.isdir(os.path.join(path, ".git")):
            notes.append("already a git repository; left as it is")
        else:
            ok, msg = _git(path, "init", "-q", "-b", pl["branch"], run=run)
            if not ok:
                ok, msg = _git(path, "init", "-q", run=run)                                  # older git without -b
                if ok:
                    _git(path, "checkout", "-q", "-b", pl["branch"], run=run)
            notes.append(f"git initialised ({pl['branch']})" if ok else f"git init failed: {msg[:120]}")
    written = []
    for f in pl["files"]:
        target = os.path.join(path, f)
        if os.path.exists(target):
            notes.append(f"{f} already exists; kept")
            continue
        body = {"README.md": f"# {pl['name']}\n", ".gitignore": GITIGNORES.get(pl["gitignore"], ""), "AGENTS.md": AGENTS_TEMPLATE.format(name=pl["name"]),
                "CLAUDE.md": AGENTS_TEMPLATE.format(name=pl["name"])}[f]
        with open(target, "x") as fh:
            fh.write(body)
        written.append(f)
    for rel, body in pl["template"].items():
        target = os.path.join(path, *rel.split("/"))
        if os.path.exists(target):
            notes.append(f"{rel} already exists; kept")
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "x") as fh:
            fh.write(body)
        written.append(rel)
    if written:
        notes.append("wrote " + ", ".join(written))
        step(f"wrote {len(written)} files" if len(written) > 4 else "wrote " + ", ".join(written))
    if pl["first_commit"]:
        has_id = all(_git(path, "config", k, run=run)[1] for k in ("user.name", "user.email"))
        if not has_id:
            notes.append("no git name/email is set on that computer, so no first commit was made")
        else:
            _git(path, "add", "-A", run=run)
            ok, msg = _git(path, "commit", "-q", "-m", "Start from the template" if pl["template"] else "Initial commit", run=run)
            notes.append("first commit made" if ok else f"first commit failed: {msg[:120]}")
            step("made the first commit" if ok else "first commit failed")
    ws = herdr("workspace", "create", "--cwd", path, "--label", pl["label"], "--no-focus")["result"]
    pane = ws["root_pane"]["pane_id"]
    step("opened a herdr workspace")
    started = []
    if pl["tool"] != "shell" and pl["count"]:
        panes = [pane]
        for i in range(1, pl["count"]):                                  # tile the panes: alternate right and down
            sp = herdr("pane", "split", panes[-1], "--direction", "right" if i % 2 else "down", "--cwd", path, "--no-focus")
            panes.append(sp["result"]["pane"]["pane_id"])
        started = _launch(herdr, panes, slug(pl["label"]), pl, sleep, step, notes, warnings)
    else:
        notes.append("terminal workspace opened")
    return {"path": path, "workspace": ws["workspace"]["workspace_id"], "agents": started, "notes": notes, "warnings": warnings}


def add_session(a, *, herdr, which=shutil.which, sleep=time.sleep, progress=None):
    """Start one more agent (or a terminal) in an existing herdr workspace, in a new pane split off the one shown last.
    The folder comes from the workspace's own panes, never from the request. Returns {path, workspace, agents, notes, warnings}."""
    ws_id = str(a.get("workspace") or "")
    if not WS_RE.match(ws_id):
        raise ProjectError("bad workspace id")
    tool = _tool(a)
    model, prompt = _model_prompt(a)
    _installed(tool, which)
    need_herdr(herdr)
    step = progress or (lambda msg: None)
    wss = herdr("workspace", "list")["result"].get("workspaces", [])
    ws = next((w for w in wss if w.get("workspace_id") == ws_id), None)
    if not ws:
        raise ProjectError("that workspace is not open on this computer any more")
    panes = [p for p in herdr("pane", "list", "--workspace", ws_id)["result"].get("panes", []) if p.get("workspace_id", ws_id) == ws_id]
    if not panes:
        raise ProjectError("that workspace has no panes to add to")
    path = panes[0].get("cwd") or ""
    if not path or not os.path.isdir(path):
        raise ProjectError("could not tell which folder that workspace is in")
    shown_tab = [p for p in panes if p.get("tab_id") == ws.get("active_tab_id")] or panes
    n_tab = len(shown_tab)
    sp = herdr("pane", "split", shown_tab[-1]["pane_id"], "--direction", "right" if n_tab % 2 else "down", "--cwd", path, "--no-focus")
    pane = sp["result"]["pane"]["pane_id"]
    step("split a new pane in " + (ws.get("label") or ws_id))
    notes, warnings, started = [], [], []
    pl = {"tool": tool, "model": model, "prompt": prompt if tool != "shell" else "", "trust": bool(a.get("trust"))}
    if tool != "shell":
        started = _launch(herdr, [pane], slug(ws.get("label") or os.path.basename(path)), pl, sleep, step, notes, warnings, first=len(panes) + 1)
    else:
        notes.append("terminal pane opened")
    return {"path": path, "workspace": ws_id, "pane": pane, "agents": started, "notes": notes, "warnings": warnings}
