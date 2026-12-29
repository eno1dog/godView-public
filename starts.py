"""Starting work by request of a person's assistant (the assistant): new agent sessions in a project, and self-improvement loops.

Standard library only. The hub's manager brain can never do this (it has no such tool and the lease does not grant it): starting
work spends compute, so only a person, or the assistant acting on a person's text, may. Every start is recorded, capped, and
told to work on its own git branch so "go back to how it was" is simply not merging that branch.
"""
import json
import os
import re
import secrets
import threading
import time

import agents

SESSIONS_PER_HOUR = 10          # new agent sessions started through the assistant, all computers together
ACTIVE_LOOPS_MAX = 6            # self-improvement loops the assistant may have running at once
KEEP = 200                      # start records kept
TASK_MAX = 1500
TOOLS = tuple(dict.fromkeys(("opencode", "claude", "codex", *agents.startable())))
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
# Folders something runs from: an agent switching branches inside one would change what is running right now, so work never
# starts there this way. God View's own folder always counts; roles.json adds yours (see load_roles).
ALWAYS_PROTECTED = ("godview",)
PROTECTED_NAMES = ALWAYS_PROTECTED


def is_protected(path):
    """True for a live folder (or anything inside one). Case-insensitive, ~ expanded, and symlinks followed when the path
    exists here, so `godView`, `~/x/Herdr-Web` or a link to one are all caught."""
    raw = str(path or "").replace("\\", "/")
    seen = [raw]
    try:
        full = os.path.realpath(os.path.expanduser(raw)) if raw else ""
        if full and full != raw:
            seen.append(full)
    except (OSError, ValueError):
        pass
    return any(part.lower() in PROTECTED_NAMES for p in seen for part in p.split("/"))


# Relay-only computers: they exist to serve models to the other machines, never to build on. One is watched like any other
# computer, but no session is ever started there and no project is ever created there, whatever its reporter advertises.
RELAY_MACHINES = ()
PERSON = "you"                  # who the log says acted when it was the person at the hub
BRANCH_PREFIX = "assistant"     # agents started for a request work on <prefix>/<date-time> branches


def load_roles(path):
    """Read roles.json: {"relay_machines": ["name"], "protected_names": ["folder"], "person": "you", "branch_prefix": "assistant"},
    all optional. No file: no relays, only God View's own folder protected. Raises ValueError for a file that can't be read as that, so a typo never quietly drops a protection."""
    global RELAY_MACHINES, PROTECTED_NAMES, PERSON, BRANCH_PREFIX
    try:
        with open(path) as f:
            d = json.load(f)
    except FileNotFoundError:
        d = {}
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read {path}: {e}")
    if not isinstance(d, dict) or set(d) - {"relay_machines", "protected_names", "person", "branch_prefix"}:
        raise ValueError(f"{path} may only hold relay_machines, protected_names, person and branch_prefix")
    person, prefix = d.get("person", "you"), d.get("branch_prefix", "assistant")
    if not (isinstance(person, str) and NAME_RE.match(person)) or not (isinstance(prefix, str) and re.match(r"^[a-z][a-z0-9-]{0,30}$", prefix)):
        raise ValueError(f"{path}: person must be one word, and branch_prefix lower-case letters, digits and dashes")
    for k in ("relay_machines", "protected_names"):
        v = d.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() and "/" not in x for x in v):
            raise ValueError(f"{path}: {k} must be a list of names (no paths)")
    PERSON, BRANCH_PREFIX = person, prefix
    RELAY_MACHINES = tuple(x.strip() for x in d.get("relay_machines", []))
    PROTECTED_NAMES = tuple(dict.fromkeys([*ALWAYS_PROTECTED, *(x.strip().lower() for x in d.get("protected_names", []))]))


def relay_why(machine):
    return f"{machine} only relays models to your other computers; no work is started there"

BRANCH_RULES = ("Rules for this work: before changing anything, create and switch to a new git branch named {branch} (if this folder is not "
                "a git repo, run git init and commit the current state first). Commit your work on that branch in small steps with clear "
                "messages. Never push, never merge, never switch back to or change the main branch, never delete files you did not create, "
                "and never touch secrets or .env files. When you finish, reply with a short summary: what you changed, how you checked it "
                "(quote the real test output), and what is left.")

IMPROVE_TASK = ("Improve this project. First read it to learn what it is for and how it is run and tested. Then, one change at a time, "
                "fix real bugs, finish half-done features, add missing tests for important code, and make it simpler and more reliable. "
                "Run its tests or run it after each change and keep everything working. Prefer a few solid improvements over many "
                "shallow ones.")

NEW_PROJECT_TASK = ("Get this project going. Read what is already in the folder (it was just created, so not much), set up a sensible "
                   "starting structure for what it is meant to be, and make a small first commit of real content beyond the generated files.")


class StartError(Exception):
    """A message written for the person (or their assistant): what is wrong and what to do."""


def branch_name(now=None):
    return BRANCH_PREFIX + "/" + time.strftime("%Y%m%d-%H%M", time.localtime(now if now is not None else time.time()))


def wrap_task(task, branch, default=None):
    """The first prompt a started agent gets: the person's task plus the branch-safety rules."""
    task = " ".join(str(task or "").split())
    if not task:
        task = default if default is not None else IMPROVE_TASK
    if len(task) > TASK_MAX:
        raise StartError(f"the task is too long ({len(task)} characters); keep it under {TASK_MAX}")
    return task + "\n\n" + BRANCH_RULES.format(branch=branch)


def _norm(path):
    return os.path.normpath(str(path or "")).rstrip("/") if path else ""


def projects(local_name, local_panes, local_workspaces, machines, git_remote, local_repos=(), now=None, stale_s=120):
    """Project folders across computers that work could start in, most recently active first.

    local_panes / local_workspaces: this hub's herdr snapshot. machines: {name: {"t", "data": {panes, workspaces, control, create}}}.
    git_remote: {machine: {"repos": [...]}}; local_repos: this hub's repos. Each row: machine, path, name, workspace (an id to add a
    session to, or ""), agents [{id, status, tool}], last commit time, dirty files, and whether that computer lets work start there."""
    now = now if now is not None else time.time()
    rows = {}

    def row(machine, path):
        k = (machine, _norm(path))
        if k not in rows:
            rows[k] = {"machine": machine, "path": k[1], "name": os.path.basename(k[1]) or k[1], "workspace": "", "agents": [],
                       "last_commit": 0, "dirty": 0, "branch": "", "can_start": True, "protected": is_protected(k[1]),
                       "build": "/idea-builds/" in k[1]}       # an idea build's own checkout: a copy to review, not a place to route work
        return rows[k]

    def add_panes(machine, panes, workspaces, prefix, can_start):
        wl = {w["workspace_id"]: w for w in workspaces or []}
        for p in panes or []:
            cwd = p.get("cwd")
            if not cwd or p.get("restore_error"):
                continue
            r = row(machine, cwd)
            r["can_start"] = can_start
            if not r["workspace"] and p.get("workspace_id") in wl:
                r["workspace"] = p["workspace_id"]
            kind = p.get("agent") or "shell"
            if kind != "shell":
                r["agents"].append({"id": prefix + p["pane_id"], "status": p.get("agent_status") or "unknown", "tool": kind})

    add_panes(local_name, local_panes, local_workspaces, "", True)
    for name, rec in sorted((machines or {}).items()):
        d = rec.get("data") or {}
        live = now - rec.get("t", 0) <= stale_s
        add_panes(name, d.get("panes"), d.get("workspaces"), name + "/", bool(live and d.get("create")))
    repo_sets = [(local_name, list(local_repos or []), True)]
    for name, g in sorted((git_remote or {}).items()):
        rec = (machines or {}).get(name) or {}
        live = now - rec.get("t", 0) <= stale_s
        repo_sets.append((name, g.get("repos") or [], bool(live and (rec.get("data") or {}).get("create"))))
    for machine, repos, can_start in repo_sets:
        for rp in repos:
            if not rp.get("path"):
                continue
            k = (machine, _norm(rp["path"]))
            r = rows.get(k) or row(machine, rp["path"])
            if k not in rows or not r["agents"]:
                r["can_start"] = r["can_start"] and can_start
            r["last_commit"] = max(r["last_commit"], max((c.get("t", 0) for c in rp.get("commits") or []), default=0))
            r["dirty"] = int(rp.get("dirty") or 0)
            r["branch"] = str(rp.get("branch") or "")
            if rp.get("name"):
                r["name"] = str(rp["name"])[:60]
    for r in rows.values():                 # relay computers serve models; nothing is ever built on them
        if r["machine"] in RELAY_MACHINES:
            r["can_start"], r["relay"] = False, True
    out = sorted(rows.values(), key=lambda r: (-(r["last_commit"] or 0), r["machine"], r["name"]))
    return [r for r in out if r["path"] and r["path"] not in ("/", os.path.expanduser("~"))]


class Ledger:
    """What the assistant started: capped, kept on disk so the watchdog can report progress and a restart forgets nothing."""

    def __init__(self, load=lambda: [], save=lambda items: None, clock=time.time):
        self.items = list(load() or [])[-KEEP:]
        self._save, self.clock = save, clock
        self._lock = threading.RLock()

    def check_session(self):
        with self._lock:
            now = self.clock()
            n = sum(1 for x in self.items if x["kind"] == "session" and now - x["t"] < 3600)
            if n >= SESSIONS_PER_HOUR:
                raise StartError(f"already started {n} sessions in the last hour (the limit is {SESSIONS_PER_HOUR}). Let those work, then check progress.")

    def check_loop(self, active_loop_ids):
        with self._lock:
            mine = [x for x in self.items if x["kind"] == "loop" and x.get("loop") in set(active_loop_ids)]
            if len(mine) >= ACTIVE_LOOPS_MAX:
                raise StartError(f"{len(mine)} improvement loops started this way are already running (the limit is {ACTIVE_LOOPS_MAX}). Wait for one to finish.")

    def add(self, kind, by, **kw):
        with self._lock:
            if kind == "session":                    # re-check under the lock: two concurrent requests can't both slip past the cap
                self.check_session()
            rec = {"id": secrets.token_hex(3), "t": round(self.clock(), 1), "kind": kind, "by": str(by or "")[:40], "state": "starting", **kw}
            self.items.append(rec)
            del self.items[:-KEEP]
            self._save(self.items)
            return rec

    def update(self, sid, **kw):
        with self._lock:
            for x in self.items:
                if x["id"] == sid:
                    x.update(kw)
            self._save(self.items)

    def recent(self, hours=24):
        with self._lock:
            now = self.clock()
            return [dict(x) for x in self.items if now - x["t"] < hours * 3600]
