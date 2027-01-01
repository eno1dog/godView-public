"""gvtools: the parts of gv that are not drawing. Standard library only, no curses, so every piece is testable.

State (last choices, recent and pinned projects), plan limits (Claude and Codex), resuming a past session, iTerm desk
commands (tidy, autosnap, connect), starting gv at login, and the hub job that starts a session.
"""
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import time

import ending
import petmoves
from petmoves import HATS, PET_NAMES, PET_UNLOCKS, PETS

HOME = os.path.expanduser("~")
STATE_FILE = os.path.join(HOME, ".config", "gv", "state.json")
CACHE = os.path.join(HOME, ".cache", "gv")
TERMSETUP = os.path.join(HOME, ".config", "termsetup")
LABELS = {"autostart": "com.godview.gv-autostart", "tabnamer": ""}         # LaunchAgent names; gv sets them from its config


# ------------------------------------------------------------------------------------------- remembered choices

_BASES = {}            # id(state dict) -> (path, the JSON text as last read or written): lets save_state merge with other gv processes


def _read(path):
    try:
        with open(path) as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def load_state(path=None):
    path = path or STATE_FILE                                # resolved at call time, so tests can point STATE_FILE at a temp file
    st = _read(path)
    _BASES[id(st)] = (path, json.dumps(st))
    return st


import threading as _threading
LOGIN_SHELL = next((p for p in ("/bin/zsh", "/bin/bash") if os.path.exists(p)), "/bin/sh")      # many Linux computers have no zsh
_SAVE_LOCK = _threading.Lock()


def save_state(st, path=None):
    """Write gv's state atomically. Safe from two threads at once (the loader awards pet xp and sends /later while the screen
    saves) and from two gv processes: a top-level key this process didn't change since it last read or wrote the file takes
    whatever another gv wrote since (so `gv new` picking a machine isn't undone by the open list). Never raises: False if it failed."""
    path = path or STATE_FILE                                # resolved at call time (see load_state)
    try:
        return _save(st, path)
    except OSError:
        return False


def _norm(v):
    try:
        return json.loads(json.dumps(v))                    # tuples become lists, as they would after a save and load
    except (TypeError, ValueError, RuntimeError):
        return v


def _save(st, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _SAVE_LOCK:
        base = _BASES.get(id(st))
        if base and base[0] == path:
            old, disk = json.loads(base[1]), _read(path)
            for k in set(disk) | set(old):
                mine_changed = _norm(st.get(k, None)) != old.get(k, None)
                if not mine_changed and disk.get(k, None) != old.get(k, None):
                    if k in disk:
                        st[k] = disk[k]
                    else:
                        st.pop(k, None)
        for _ in range(5):
            try:
                text = json.dumps(st, indent=1)        # can fail if another thread changes the dict mid-way: try again
                break
            except RuntimeError:
                time.sleep(0.01)
        else:
            return False
        tmp = f"{path}.{os.getpid()}.{_threading.get_ident()}.tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, path)
        _BASES[id(st)] = (path, text)
        return True


# ------------------------------------------------------------------------------------------- the /later queue

LATER_KEYS = ("later", "later_ids", "later_cwd")      # session id -> [task text] / [task id] / the folder it was queued for


def later_path():
    return os.path.join(os.path.dirname(STATE_FILE), "later.json")


def later_gone_path():
    """Tasks that were cleared and that the hub may still have: {"later": {session id: [task id]}}, until the hub has confirmed it."""
    return os.path.join(os.path.dirname(STATE_FILE), "later-gone.json")


def later_read(path=None):
    """The /later queue as it is on disk now: {"later": {...}, "later_ids": {...}, "later_cwd": {...}}."""
    d = _read(path or later_path())
    return {k: (d.get(k) if isinstance(d.get(k), dict) else {}) for k in LATER_KEYS}


class later_queue:
    """with later_queue() as q: change q (same shape as later_read); it is written back when the block ends.
    The queue has its own file, changed only like this: locked (threads and other gv processes), read fresh, changed, written.
    When it lived in state.json, each gv saved its whole copy, so a task already sent came back or a new one vanished."""
    _tlock = _threading.Lock()

    def __init__(self, path=None):
        self.path = path or later_path()

    def __enter__(self):
        import fcntl
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._tlock.acquire()
        try:
            self.fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        except OSError:
            self._tlock.release()
            raise
        self.q = later_read(self.path)
        self.before = json.dumps(self.q, sort_keys=True)
        return self.q

    def __exit__(self, kind, *a):
        try:
            for k in list(self.q["later"]):                       # an empty queue is no queue, and its bookkeeping goes with it
                if not self.q["later"][k]:
                    self.q["later"].pop(k)
            for k in ("later_ids", "later_cwd"):
                for sid in [s for s in self.q[k] if s not in self.q["later"]]:
                    self.q[k].pop(sid)
            text = json.dumps(self.q, indent=1)
            if kind is None and json.dumps(self.q, sort_keys=True) != self.before:
                tmp = f"{self.path}.{os.getpid()}.{_threading.get_ident()}.tmp"
                with open(tmp, "w") as f:
                    f.write(text)
                os.replace(tmp, self.path)
        finally:
            try:
                os.close(self.fd)                                 # closing releases the flock
            finally:
                self._tlock.release()
        return False


def later_migrate(st):
    """Move a queue left in state.json (older gv) into later.json. True if anything moved (then save the state)."""
    if not any(st.get(k) for k in LATER_KEYS):
        for k in LATER_KEYS:
            st.pop(k, None)
        return False
    with later_queue() as q:
        for k in LATER_KEYS:
            for sid, v in (st.get(k) or {}).items():
                if k == "later_cwd":
                    q[k].setdefault(sid, v)
                elif isinstance(v, list):
                    q[k].setdefault(sid, []).extend(v)
    for k in LATER_KEYS:
        st.pop(k, None)
    return True


def project_key(machine, path):
    return f"{machine}|{path}"


def touch_recent(st, machine, path, keep=12):
    """Remember a project was just used: most recent first, no repeats."""
    k = project_key(machine, path)
    st["recent"] = [k] + [x for x in st.get("recent", []) if x != k][: keep - 1]
    return st


def toggle_pin(st, machine, path):
    k = project_key(machine, path)
    pins = st.get("pinned", [])
    st["pinned"] = [x for x in pins if x != k] if k in pins else pins + [k]
    return k in st["pinned"]


def order_projects(projects, st):
    """Pinned first, then recently used from gv, then by last commit. Each project gets 'pinned' and 'recent' flags."""
    pins, rec = st.get("pinned", []), st.get("recent", [])
    for p in projects:
        k = project_key(p["machine"], p.get("path", ""))
        p["pinned"], p["recent_i"] = k in pins, (rec.index(k) if k in rec else None)
    return sorted(projects, key=lambda p: (not p["pinned"], p["recent_i"] is None, p["recent_i"] or 0, -(p.get("recent") or 0)))


def git_marks(git, machine, path):
    """'2 changed · 1 to push' for a project folder, from the hub's /api/git (empty when clean or unknown)."""
    for m in (git or {}).get("machines", []):
        if m.get("machine") != machine:
            continue
        for r in m.get("repos") or []:
            if r.get("path") == path:
                bits = []
                if r.get("dirty"):
                    bits.append(f"{r['dirty']} changed")
                if (r.get("ahead") or 0) < 0:
                    bits.append("never pushed")
                elif r.get("ahead"):
                    bits.append(f"{r['ahead']} to push")
                if r.get("behind"):
                    bits.append(f"{r['behind']} behind")
                return " · ".join(bits)
    return ""


def git_summary(git, short=lambda m: m):
    """Lines for the git status screen: every repo that has something uncommitted, unpushed or behind."""
    out = []
    for m in (git or {}).get("machines", []):
        for r in m.get("repos") or []:
            ahead = r.get("ahead") or 0
            bits = [f"{r['dirty']} changed" if r.get("dirty") else "", "never pushed" if ahead < 0 else f"{ahead} to push" if ahead else "",
                    f"{r['behind']} behind" if r.get("behind") else ""]
            bits = [b for b in bits if b]
            if bits:
                out.append(f"{short(m['machine']):<8} {r.get('name', '?')[:28]:<28} {r.get('branch', '')[:22]:<22} {' · '.join(bits)}")
    return out or ["everything is committed and pushed"]


# ------------------------------------------------------------------------------------------- plan limits

def _fmt_reset(ts, now):
    if not ts:
        return ""
    d = ts - now
    if d <= 0:
        return "now"
    return f"{int(d // 3600)}h{int(d % 3600 // 60):02d}" if d < 86400 else f"{d / 86400:.1f}d"


def claude_limits(path=os.path.join(CACHE, "claude-limits.json"), now=None):
    """Claude's 5-hour and weekly use, as the status line last saw them: {"5h": (pct, resets), "week": ..., "age": s} or None."""
    now = now or time.time()
    try:
        with open(path) as f:
            d = json.load(f)
        rl = d["rate_limits"]
        out = {"age": now - d.get("t", now)}
        for k, name in (("five_hour", "5h"), ("seven_day", "week")):
            if isinstance(rl.get(k), dict) and rl[k].get("used_percentage") is not None:
                reset = rl[k].get("resets_at") or 0
                # a window that already reset reads 0 (the status line only keeps the last numbers it was given)
                out[name] = (0.0, "reset") if reset and reset <= now else (float(rl[k]["used_percentage"]), _fmt_reset(reset, now))
        return out if len(out) > 1 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def codex_limits_from(lines, now=None):
    """The last rate-limit numbers in a Codex session log (lines of JSON), or None."""
    now = now or time.time()
    last = None
    for line in lines:
        if '"rate_limits"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        stack = [d]
        while stack:                                          # the numbers sit a few levels down in an event
            x = stack.pop()
            if isinstance(x, dict):
                rl = x.get("rate_limits")
                if isinstance(rl, dict) and isinstance(rl.get("primary"), dict):
                    last = rl
                stack.extend(v for v in x.values() if isinstance(v, (dict, list)))
            elif isinstance(x, list):
                stack.extend(x)
    if not last:
        return None
    out = {}
    for k in ("primary", "secondary"):
        w = last.get(k)
        if isinstance(w, dict) and w.get("used_percent") is not None:
            name = "5h" if (w.get("window_minutes") or 0) <= 600 else "week"
            reset = w.get("resets_at") or 0
            out[name] = (0.0, "reset") if reset and reset <= now else (float(w["used_percent"]), _fmt_reset(reset, now))
    return out or None


def codex_limits(root=os.path.join(HOME, ".codex", "sessions"), now=None, files=8):
    """Codex's limits from the newest session logs on this computer that carry them (OpenAI's numbers, per account)."""
    now = now or time.time()
    paths = sorted(glob.glob(os.path.join(root, "*", "*", "*", "*.jsonl")), key=lambda p: os.path.getmtime(p), reverse=True)[:files]
    for p in paths:
        try:
            with open(p, errors="replace") as f:
                got = codex_limits_from(f, now)
        except OSError:
            continue
        if got:
            got["age"] = now - os.path.getmtime(p)
            return got
    return None


def ssh_dest(host):
    """The ssh destination argument, guarded with `--` when a host name could be mistaken for an ssh option."""
    h = str(host or "")
    return ["--", h] if h.startswith("-") else [h]


def codex_limits_remote(ssh_host, now=None, run=subprocess.run):
    """The same numbers from another computer's newest Codex logs (one ssh call, a few seconds at most)."""
    cmd = ("ls -t ~/.codex/sessions/*/*/*/*.jsonl 2>/dev/null | head -8 | while read f; do "
           "grep -h '\"primary\":{' \"$f\" | tail -1 | grep . && { stat -f %m \"$f\" 2>/dev/null || stat -c %Y \"$f\"; } && break; done")
    try:
        p = run(["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes"] + ssh_dest(ssh_host) + [cmd],
                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (p.stdout or "").strip().splitlines()
    if len(lines) < 2:
        return None
    got = codex_limits_from(lines[:-1], now)
    if got:
        try:
            got["age"] = (now or time.time()) - float(lines[-1])
        except ValueError:
            got["age"] = None
    return got


def newest(*ds):
    """The freshest of several readings of the same account's limits."""
    ds = [d for d in ds if d]
    return min(ds, key=lambda d: d.get("age") if d.get("age") is not None else 1e12) if ds else None


def limits_line(items):
    """'claude 5h 8% · wk 55%   codex 5h 11% · wk 8%' from [(label, reading)]; readings that are None show as '?'."""
    def one(name, d):
        if not d:
            return f"{name} ?"
        bits = [f"{k if k == '5h' else 'wk'} {v[0]:.0f}%" for k, v in sorted(d.items(), key=lambda kv: kv[0] != "5h") if k in ("5h", "week")]
        return f"{name} " + " · ".join(bits)
    return "   ".join(one(n, d) for n, d in items)


def limits_hot(*ds):
    return any(v[0] >= 80 for d in ds if d for k, v in d.items() if k in ("5h", "week"))


# ------------------------------------------------------------------------------------------- resuming a past session

RESUME = {"claude": "claude --resume {id}", "codex": "codex resume {id}", "opencode": "opencode -s {id}", "agy": "agy --conversation {id}", "pi": "pi --session {id}",
          "copilot": "copilot --resume={id}", "qwen": "qwen --resume {id}", "grok": "grok --resume {id}", "kimi": "kimi --session session_{id}"}
# Antigravity holds this file open while a chat is open somewhere; herdr doesn't know which chat it shows. No lsof there: it can't be told, so no.
AGY_FREE = ("f=\"$HOME/.gemini/antigravity-cli/presence/{id}.lock\"; PATH=\"$PATH:/usr/sbin\"; if [ -e \"$f\" ]; then command -v lsof >/dev/null || {{ echo 'can not tell whether that chat is open' >&2; exit 1; }}; "
            "if [ -n \"$(lsof -t -- \"$f\" 2>/dev/null)\" ]; then echo 'that chat is open in a terminal already' >&2; exit 1; fi; fi; ")
# Copilot, Qwen Code, Grok and Kimi write down the process a chat is open in. One that lives, or a record that can't be read: no.
OPEN_CHECK = """import glob, json, os, sys
tool, sid = sys.argv[1:]
home = os.path.expanduser("~")
try:
    if tool == "copilot":
        pids = [f.rsplit(".", 2)[1] for f in glob.glob(f"{home}/.copilot/session-state/{sid}/inuse.*.lock")]
    elif tool == "kimi":
        pids = [os.path.basename(f).split("-")[0] for f in glob.glob(f"{home}/.kimi-code/sessions/*/session_{sid}/presence/*.json")]
    else:
        files = glob.glob(f"{home}/.qwen/projects/*/chats/{sid}.runtime.json") if tool == "qwen" else glob.glob(f"{home}/.grok/active_sessions.json")
        rows = [x for f in files for d in [json.load(open(f))] for x in (d if isinstance(d, list) else [d])]
        pids = [x["pid"] for x in rows if x["session_id"] == sid]
    for p in pids:
        try:
            os.kill(int(p), 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        sys.exit("that chat is open in a terminal already")
except (OSError, ValueError, KeyError, TypeError):
    sys.exit("can not tell whether that chat is open")
"""


def resume_command(item):
    """The shell command that continues a past session, or None for a tool we can't resume."""
    tmpl = RESUME.get(item.get("tool") or "")
    sid = str(item.get("id") or "")
    if not tmpl or not sid or not all(c.isalnum() or c in "-_" for c in sid):
        return None
    return tmpl.format(id=sid)


def resume_argv(item, ssh_host=None, label=None):
    """argv that opens a new herdr workspace in the session's folder and continues it there (locally, or over ssh)."""
    cmd = resume_command(item)
    if not cmd:
        return None
    cwd, label = item.get("cwd") or "~", (label or item.get("title") or "resumed")[:40]
    script = ("set -e; ws=$(herdr workspace create --cwd {cwd} --label {label} --no-focus | python3 -c "
              "'import json,sys;print(json.load(sys.stdin)[\"result\"][\"workspace\"][\"workspace_id\"])'); "
              "sleep 1; herdr pane run \"$ws:p1\" {cmd} >/dev/null; echo \"$ws\"").format(
        cwd=shlex.quote(cwd), label=shlex.quote(label), cmd=shlex.quote(cmd))
    if item.get("tool") == "agy":
        script = AGY_FREE.format(id=item["id"]) + script
    elif item.get("tool") in ("copilot", "qwen", "grok", "kimi"):
        script = "python3 -c " + shlex.quote(OPEN_CHECK) + f" {item['tool']} {shlex.quote(str(item['id']))} || exit 1; " + script
    if ssh_host:
        return ["ssh", "-o", "ConnectTimeout=8"] + ssh_dest(ssh_host) + ["exec $SHELL -lc " + shlex.quote(script)]
    return [LOGIN_SHELL, "-lc", script]


def past_items(machines, local_name, skip=()):
    """Every past session the hub knows, newest first: [{machine, id, title, cwd, tool, updated}]."""
    out = [dict(x, machine=local_name) for x in machines.get("local_past") or []]
    for m in machines.get("machines", []):
        if m["machine"] not in skip:
            out += [dict(x, machine=m["machine"]) for x in m.get("past") or []]
    for x in out:                                         # an untitled session is named by its folder, and sorts last
        t = (x.get("title") or "").strip()
        x["untitled"] = not t or t == "(untitled)"
        if x["untitled"]:
            x["title"] = "(untitled) · " + (os.path.basename((x.get("cwd") or "").rstrip("/")) or "~")
    return sorted([x for x in out if resume_command(x)], key=lambda x: (x["untitled"], -(x.get("updated") or 0)))


# ------------------------------------------------------------------------------------------- the desk (iTerm setup)

def tidy():
    os.makedirs(TERMSETUP, exist_ok=True)
    open(os.path.join(TERMSETUP, "tidy-request"), "w").close()
    return "snapping terminal windows into the LG corners, God View to the middle"


def autosnap(on=None):
    """Turn auto-snap on/off (None: flip it). Returns the message."""
    flag = os.path.join(TERMSETUP, "autosnap-off")
    if on is None:
        on = os.path.exists(flag)
    if on:
        try:
            os.remove(flag)
        except FileNotFoundError:
            pass
        return "auto-snap on"
    os.makedirs(TERMSETUP, exist_ok=True)
    open(flag, "w").close()
    return "auto-snap off"


def autosnap_on():
    return not os.path.exists(os.path.join(TERMSETUP, "autosnap-off"))


def iterm_window(command, run=subprocess.run):
    """Open a new iTerm window running `command` in a login shell (so your own shell functions work)."""
    if sys.platform != "darwin":
        return False, "new windows need macOS with iTerm2"
    inner = "/bin/zsh -lic " + shlex.quote(command + "; exec zsh -l")       # when it ends: a shell, not a dead window
    script = f'tell application "iTerm2"\ncreate window with default profile command {json.dumps(inner)}\nactivate\nend tell'
    p = run(["osascript", "-e", script], capture_output=True, text=True, timeout=20)
    return p.returncode == 0, (p.stderr or "").strip()[:120]


def reset_tabs(run=subprocess.run):
    if not LABELS["tabnamer"]:
        return False
    p = run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LABELS['tabnamer']}"], capture_output=True, text=True, timeout=10)
    return p.returncode == 0


# ------------------------------------------------------------------------------------------- gv at login

def autostart_plist(gv_path):
    script = ('tell application "iTerm2"\ncreate window with default profile command "/bin/zsh -lic \'' + gv_path + ' --wait; exec zsh -l\'"\nend tell')
    return {"Label": LABELS["autostart"], "RunAtLoad": True, "ProgramArguments": ["/usr/bin/osascript", "-e", script]}


def autostart_path():
    return os.path.join(HOME, "Library", "LaunchAgents", LABELS["autostart"] + ".plist")


def set_autostart(on, gv_path, path=None):
    """Write or remove the login item. It is not loaded now (that would open a window); it runs at the next login."""
    import plistlib
    path = path or autostart_path()
    if on:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            plistlib.dump(autostart_plist(gv_path), f)
        return "gv will open in its own iTerm window when you log in"
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABELS['autostart']}"], capture_output=True, timeout=10)
    return "gv will no longer open at login"


def autostart_on(path=None):
    return os.path.exists(path or autostart_path())


# ------------------------------------------------------------------------------------------- status for the tab

def write_status(need, path=os.path.join(CACHE, "status.json"), waiting=None, working=0, ready=None):
    """What gv knows right now, for the tab names and the note inside sessions: how many wait on you (and which), which
    finished and haven't been opened since (ready for your next prompt), how many work."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump({"t": time.time(), "need": need, "waiting": [str(x) for x in (waiting or [])][:6], "working": working,
                       "ready": [str(x) for x in (ready or [])][:6]}, f)
        os.replace(tmp, path)
    except OSError:
        pass


# ------------------------------------------------------------------------------------------- starting a session

def start_job(hub, body, progress=None, wait_s=180):
    """POST /api/project/start and wait for the job. Returns (agents, warnings); raises the hub's error as RuntimeError."""
    job = hub.post("/api/project/start", body)["job"]
    t0, j = time.time(), {}
    while time.time() - t0 < wait_s:
        j = hub.get(f"/api/project/job?id={job}")
        if progress and j.get("steps"):
            progress(j["steps"][-1]["msg"])
        if j.get("done"):
            break
        time.sleep(1)
    if not j.get("done"):
        raise RuntimeError("still starting; it will show up in the list")
    if not j.get("ok"):
        raise RuntimeError(f"could not start: {j.get('error')}")
    res = j.get("result") or {}
    return res.get("agents") or [], res.get("warnings") or []


def valid_name(name):
    """A project name the hub will accept as a folder (projects.NAME_RE): starts with a letter or digit; then letters,
    digits, space, . _ -; at most 64; not ending in a dot."""
    import re
    n = (name or "").strip()
    return bool(re.match(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$", n)) and not n.endswith(".")



# ---- new-project template: plain files in ~/.config/gv/template, sent with every new project (any machine)
TEMPLATE_DIR = os.path.join(os.path.expanduser("~"), ".config", "gv", "template")

DEFAULT_TEMPLATE = {
    "README.md": """# {{name}}

What this is, in a sentence or two.

## Run it

```
(how to start it)
```
""",
    "AGENTS.md": """# {{name}}: notes for coding agents

Started {{date}} on {{machine}}. Claude, Codex and OpenCode all read this file.

## At the start of a session
1. Read PROGRESS.md (where things stand) and BACKLOG.md (what's next).
2. Work on the top item in BACKLOG.md "Now" unless told otherwise.

## While working
- Keep changes small; explain what you changed and why.
- Run the tests (if any) before saying you are done.
- Ask before deleting files, rewriting history, or anything hard to undo.
- Never commit secrets (.env, keys, tokens). Never push unless asked.
- An idea that isn't for now goes in IDEAS.md, not into the code.

## Before you stop
- Add a dated entry at the top of PROGRESS.md: what you did, what's left, anything odd.
- Tick off or move items in BACKLOG.md.
- Commit with a plain message describing the change.
""",
    "CLAUDE.md": """@AGENTS.md
""",
    "BACKLOG.md": """# Backlog

## Now
- [ ] Decide what the first working version does (write it in README.md)

## Next

## Later

## Done
""",
    "PROGRESS.md": """# Progress

Newest first. One entry per working session: what was done, what's left, anything surprising.

## {{date}}
- Project created on {{machine}} with {{agent}}.
""",
    "IDEAS.md": """# Ideas

Things worth doing someday. Not commitments; move one to BACKLOG.md when it's time.

-
""",
    ".gitignore": """.env
.env.*
!.env.example
*.key
*.pem
.DS_Store
__pycache__/
*.pyc
.venv/
venv/
node_modules/
dist/
build/
*.log
""",
}


def ensure_template(path=TEMPLATE_DIR):
    """Write the starter template the first time, so it is there to edit. Never overwrites a file you changed."""
    os.makedirs(path, exist_ok=True)
    for rel, body in DEFAULT_TEMPLATE.items():
        target = os.path.join(path, rel)
        if not os.path.exists(target):
            with open(target, "w") as f:
                f.write(body)
    return path


def template_files(name, machine, agent, path=TEMPLATE_DIR, today=None):
    """The template's files with {{name}} {{date}} {{machine}} {{agent}} filled in: {relative path: text}.
    Skips hidden files other than .gitignore / .env.example, anything that isn't text, and editor backups."""
    import datetime
    if not os.path.isdir(path):
        return {}
    vals = {"name": name, "date": today or datetime.date.today().isoformat(), "machine": machine, "agent": agent}
    out = {}
    for root, dirs, files in os.walk(path):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fn in sorted(files):
            if (fn.startswith(".") and fn not in (".gitignore", ".env.example")) or fn.endswith(("~", ".bak", ".swp")) or ".bak-" in fn:
                continue
            full = os.path.join(root, fn)
            try:
                with open(full, encoding="utf-8") as f:
                    body = f.read()
            except (OSError, UnicodeDecodeError):
                continue
            for k, v in vals.items():
                body = body.replace("{{" + k + "}}", str(v))
            out[os.path.relpath(full, path).replace(os.sep, "/")] = body
    return out


# ---- themes: the same list as the God View web page, read from godview-themes.js (one source for both)
THEMES_JS = os.path.join(os.path.dirname(os.path.realpath(__file__)), "godview-themes.js")
_THEME_ROW = re.compile(r"\[\s*'([a-z0-9-]+)'\s*,\s*'([^']*)'\s*,\s*([01])\s*,((?:\s*'#[0-9a-fA-F]{6}'\s*,?){7,10})\]")
THEME_KEYS = ("bg", "text", "muted", "working", "blocked", "done", "bad", "panel", "line", "line2")


def load_themes(path=THEMES_JS):
    """[{id, label, light, bg, text, muted, working, blocked, done, bad, panel, line, line2}] in the web page's order."""
    try:
        with open(path, encoding="utf-8") as f:
            src = f.read()
    except OSError:
        src = ""
    out = []
    for m in _THEME_ROW.finditer(src):
        cols = re.findall(r"#[0-9a-fA-F]{6}", m.group(4))
        t = {"id": m.group(1), "label": m.group(2), "light": m.group(3) == "1"}
        t.update(zip(THEME_KEYS, cols))
        for k, fb in (("panel", "bg"), ("line", "bg"), ("line2", "muted")):
            t.setdefault(k, t[fb])
        out.append(t)
    return out or [{"id": "black", "label": "Black (default)", "light": False, "bg": "#000000", "text": "#d6e2ee", "muted": "#6a7b8e",
                    "working": "#38e8ff", "blocked": "#ffb020", "done": "#4ade80", "bad": "#ff5d6c", "panel": "#000000", "line": "#1c1c1c",
                    "line2": "#333333"}]


def hex_rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, b, t):
    """Hex color t of the way from a to b."""
    x, y = hex_rgb(a), hex_rgb(b)
    return "#" + "".join(f"{round(p + (q - p) * t):02x}" for p, q in zip(x, y))


def xterm256(h):
    """Nearest xterm-256 color (16-255: the cube and the grays, which look the same in every terminal profile)."""
    r, g, b = hex_rgb(h)
    steps = (0, 95, 135, 175, 215, 255)
    best, bd = 16, 1 << 30
    for i in range(16, 256):
        if i < 232:
            n = i - 16
            c = (steps[n // 36], steps[(n // 6) % 6], steps[n % 6])
        else:
            v = 8 + (i - 232) * 10
            c = (v, v, v)
        d = 2 * (c[0] - r) ** 2 + 4 * (c[1] - g) ** 2 + 3 * (c[2] - b) ** 2       # weighted: eyes care most about green
        if d < bd:
            best, bd = i, d
    return best


def theme_colors(t):
    """gv's color roles for a theme, as hex. gv's red is what needs you, amber what's working, the accent the selection."""
    return {"bad": t["bad"], "warn": t["blocked"], "ok": t["done"], "accent": t["working"], "dim": t["muted"], "text": t["text"],
            "land": mix(t["done"], t["bg"], 0.35), "ocean": mix(t["working"], t["bg"], 0.65), "night": t["line2"],
            "rim": t["working"], "star": mix(t["muted"], t["bg"], 0.3), "orbit": mix(t["muted"], t["bg"], 0.5), "bg": t["bg"]}


# ---- small charts for the machines panel
BARS = " ▁▂▃▄▅▆▇█"


def sparkline(values, width, top=100.0):
    """The last `width` values (0..top, None = no data) as one line of block characters, oldest on the left.
    Fewer values than width: padded on the left with blanks, so the newest is always at the right edge."""
    vals = [v for v in (values or [])][-width:] if width > 0 else []
    out = []
    for v in vals:
        if v is None:
            out.append(" ")
            continue
        f = max(0.0, min(1.0, float(v) / top))
        out.append(BARS[max(1, round(f * 8))] if f > 0 else BARS[1])
    return " " * (max(0, width) - len(out)) + "".join(out)


def hw_series(hist, field):
    """One column of the hub's hardware history ([t, cpu, gpu, mem %, pressure, swap]) by name."""
    i = {"cpu": 1, "gpu": 2, "mem": 3, "pressure": 4}[field]
    return [row[i] if len(row) > i else None for row in hist or []]


# ---- choosing where a new project goes: a tiny shell over the hub's folder listing (works for any machine)
class FolderShell:
    """ls / cd / pwd / tab completion over `lister(path) -> {"path", "dirs"}` (raises with a message on a bad path).
    Paths are shown the way the machine shows them ('~/Projects/x'). Enter on an empty line = put it here."""

    def __init__(self, lister, start="~"):
        self.lister, self.cwd, self._cache = lister, start, {}

    def _join(self, arg):
        import posixpath
        arg = (arg or "").strip()
        if not arg:
            return self.cwd
        if arg == "~" or arg.startswith("~/") or arg.startswith("/"):
            base = arg
        else:
            base = self.cwd.rstrip("/") + "/" + arg
        if base.startswith("~"):
            rest = posixpath.normpath("/" + base[1:].lstrip("/"))
            return "~" if rest == "/" else "~" + rest
        return posixpath.normpath(base)

    def listing(self, path):
        hit = self._cache.get(path)
        if hit is None:
            hit = self.lister(path)
            self._cache[path] = hit
            self._cache[hit["path"]] = hit
        return hit

    def run(self, line):
        """(output lines, chosen folder or None)."""
        line = (line or "").strip()
        if line in ("", ".", "here"):
            return [], self.cwd
        cmd, _, arg = line.partition(" ")
        try:
            if cmd == "pwd":
                return [self.cwd], None
            if cmd in ("ls", "ll", "dir"):
                d = self.listing(self._join(arg))
                return (columns(d["dirs"]) if d["dirs"] else ["(no folders here)"]), None
            if cmd == "cd":
                d = self.listing(self._join(arg or "~"))
                self.cwd = d["path"]
                return [], None
            if cmd == "..":
                self.cwd = self.listing(self._join("..")).get("path")
                return [], None
            d = self.listing(self._join(line))           # just a folder name: go there, like zsh's auto-cd
            self.cwd = d["path"]
            return [], None
        except Exception as e:
            return [str(e) or "no such folder"], None

    def plan(self, arg):
        """mkdir: go to a folder that isn't there yet. Nothing is made here; whoever uses the answer makes it."""
        parts = [x for x in arg.strip().strip("/").split("/")]
        if self.cwd.startswith("/") or not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}", x) for x in parts):
            return False
        path = self._join("/".join(parts))
        self._cache.setdefault(path, {"path": path, "dirs": []})
        self.cwd = path
        return True

    def complete(self, line):
        """Tab: (new line, candidates shown when there is more than one)."""
        cmd, sep, token = line.partition(" ")
        if not sep:
            if cmd in ("ls", "cd"):
                return line + " ", []
            cmd, sep, token = "", "", line                      # a bare folder name (auto-cd)
        head = cmd
        dirpart, slash, prefix = token.rpartition("/")
        where = self._join((dirpart + "/") if slash else "")
        if slash and not dirpart:
            where = "/"
        try:
            dirs = self.listing(where)["dirs"]
        except Exception:
            return line, []
        hits = [d for d in dirs if d.lower().startswith(prefix.lower())]
        if not hits:
            return line, []
        if len(hits) == 1:
            done = hits[0] + "/"
        else:
            n = len(prefix)
            while all(len(h) > n and h[n].lower() == hits[0][n].lower() for h in hits):
                n += 1
            done = hits[0][:n] if n > len(prefix) else prefix
        new = (dirpart + slash if slash else "") + done
        return (head + sep if sep else "") + new, (hits if len(hits) > 1 else [])


def columns(names, width=90):
    """Folder names in columns, like ls; an over-long name is shortened (…) so one name can't make everything one column."""
    if not names:
        return []
    w = min(max(len(n) for n in names) + 2, 30, width)
    cut = lambda n: n if len(n) <= w - 2 else n[: w - 3] + "…"
    per = max(1, width // w)
    rows = (len(names) + per - 1) // per
    return ["".join(cut(names[c * rows + r]).ljust(w) for c in range(per) if c * rows + r < len(names)).rstrip() for r in range(rows)]


# ---- the dashboard's empty space: a timeline strip per session, plan limits as bars
def state_strip(log, now, span, width, status, since):
    """One status per character, oldest left, `now` at the right edge. `log` = [[t, from, to], ...] from the hub;
    before anything is known the character is None. The current status runs back `since` seconds even with no log."""
    step = span / width
    out = []
    for i in range(width):
        t = now - span + (i + 1) * step
        st = None
        for at, frm, to in log or []:
            if at <= t:
                st = to
            elif st is None:
                st = frm
                break
        if t >= now - (since or 0):
            st = status
        out.append(st)
    return out


STRIP = {"working": ("▆", "warn"), "blocked": ("▆", "bad"), "idle": ("▁", "dim"), "done": ("▁", "dim")}


def bar(pct, width):
    """▕████░░░░▏ style meter, width counts only the inside."""
    pct = max(0.0, min(100.0, float(pct or 0)))
    full = int(round(pct / 100 * width))
    return "█" * full + "░" * (width - full)


def limit_rows(items):
    """[(name, window, pct, resets)] for the bars: 5h first, then the week; unread readings are skipped."""
    out = []
    for name, d in items:
        for k in ("5h", "week"):
            if d and d.get(k):
                pct, resets = d[k]
                out.append((name, "5h" if k == "5h" else "wk", pct, resets))
    return out


# ---------------------------------------------------------------------------------------------- big letters, heatmap, mascot

FONT = {  # 5 rows tall; '#' is a filled cell
    "0": ["###", "# #", "# #", "# #", "###"], "1": [" # ", "## ", " # ", " # ", "###"], "2": ["###", "  #", "###", "#  ", "###"],
    "3": ["###", "  #", " ##", "  #", "###"], "4": ["# #", "# #", "###", "  #", "  #"], "5": ["###", "#  ", "###", "  #", "###"],
    "6": ["###", "#  ", "###", "# #", "###"], "7": ["###", "  #", "  #", "  #", "  #"], "8": ["###", "# #", "###", "# #", "###"],
    "9": ["###", "# #", "###", "  #", "###"], ":": [" ", "#", " ", "#", " "], "!": ["#", "#", "#", " ", "#"], " ": ["  "] * 5,
    "A": [" # ", "# #", "###", "# #", "# #"], "C": ["###", "#  ", "#  ", "#  ", "###"], "D": ["## ", "# #", "# #", "# #", "## "],
    "E": ["###", "#  ", "## ", "#  ", "###"], "L": ["#  ", "#  ", "#  ", "#  ", "###"], "N": ["#  #", "## #", "# ##", "#  #", "#  #"],
    "O": ["###", "# #", "# #", "# #", "###"], "R": ["## ", "# #", "## ", "# #", "# #"], "S": ["###", "#  ", "###", "  #", "###"],
    "U": ["# #", "# #", "# #", "# #", "###"], "Y": ["# #", "# #", " # ", " # ", " # "], "K": ["# #", "## ", "#  ", "## ", "# #"],
}


def bigtext(s):
    """Five rows of block letters for s (unknown characters become blanks)."""
    rows = [""] * 5
    for ch in s.upper():
        g = FONT.get(ch, FONT[" "])
        for i in range(5):
            rows[i] += g[i].replace("#", "█") + " "
    return [r.rstrip() for r in rows]


def bigwidth(s):
    return max(len(r) for r in bigtext(s)) if s else 0


HEAT = " ·░▒▓█"


def heat_grid(heat, now, days=7, tz=None):
    """heat: {hour index (unix seconds // 3600): agent-seconds working}. Returns [(day label, [level 0..5] * 24)], oldest day first,
    in local time. Levels are relative to the busiest hour shown, so a quiet week still has texture."""
    lt = tz or time.localtime
    today = lt(now)
    midnight = now - (today.tm_hour * 3600 + today.tm_min * 60 + today.tm_sec)
    cells, top = [], 0.0
    for d in range(days - 1, -1, -1):
        start = midnight - d * 86400
        vals = []
        for hr in range(24):
            t = start + hr * 3600
            v = float((heat or {}).get(str(int(t // 3600)), 0) or 0)
            vals.append(v if t <= now else None)
            top = max(top, v)
        cells.append((time.strftime("%a", lt(start + 43200)), vals))
    out = []
    for label, vals in cells:
        lv = [None if v is None else 0 if v <= 0 or top <= 0 else max(1, min(5, int(round(v / top * 5)))) for v in vals]
        out.append((label, lv))
    return out


def halfblock(s):
    """Three rows of half-block digits for s: the 5-dot font packed two dots to a cell, so it keeps its shape on tall cells."""
    big = bigtext(s)
    width = max(len(r) for r in big)
    big = [r.ljust(width) for r in big] + [" " * width]
    out = []
    for a, b in ((0, 1), (2, 3), (4, 5)):
        out.append("".join("█" if big[a][x] != " " and big[b][x] != " " else "▀" if big[a][x] != " " else "▄" if big[b][x] != " " else " "
                           for x in range(width)).rstrip())
    return out


def today(heat, heat_ev, now, lt=time.localtime):
    """(agent-seconds working, sessions finished, times something needed you) since local midnight."""
    t = lt(now)
    start = int((now - (t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec)) // 3600)
    hours = [str(h) for h in range(start, int(now // 3600) + 1)]
    secs = sum(float((heat or {}).get(h, 0) or 0) for h in hours)
    ev = [(heat_ev or {}).get(h) or [0, 0] for h in hours]
    return secs, sum(e[0] for e in ev), sum(e[1] for e in ev)


def hm(secs):
    m = int(secs // 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


# Pets: three lines each, per mood. working has two last lines (paws typing); a "|>" flag blinks when something needs you.
def mascot(need, working, t, pet="cat", cheer=False, night=False):
    """The pet says how things are: asleep when all is quiet (yawning late at night), typing while agents work, a cheer
    when a session just finished, waving a flag when one needs you. Returns (three lines, mood)."""
    p = PETS.get(pet) or PETS["cat"]
    mood = "blocked" if need else "cheer" if cheer else "working" if working else "yawn" if night else "idle"
    lines = list(p[mood])
    if mood == "working":                                   # typing: the keyboard stays put, the paws take turns on it
        face, lead = lines[1].strip(), len(lines[1]) - len(lines[1].lstrip())
        kb = "[" + "▪" * (len(face) - 2) + "]"
        ears = lines[0][lead:] if lines[0][:lead].strip() == "" else lines[0]
        n = len(kb) - 2
        if int(t * 5) % 2:                                  # left paw down: a key on the left lights up, the right paw lifts
            k = 1 + (int(t * 5) // 2) % max(1, n // 2)
            lines = [" " + ears, " " + face + "o", "o" + kb[:k] + "▫" + kb[k + 1:]]
        else:                                               # and the other way round
            k = len(kb) - 2 - (int(t * 5) // 2) % max(1, n // 2)
            lines = [" " + ears, "o" + face, " " + kb[:k] + "▫" + kb[k + 1:] + "o"]
    elif mood == "idle":
        z = ("  z", "  zZ", "   Z")[int(t * 1.2) % 3]
        lines[1] = lines[1] + z
    elif mood == "blocked" and int(t * 2) % 2:
        lines[0] = lines[0].replace("|>", "| ")
    elif mood == "cheer" and int(t * 3) % 2:
        lines[0] = lines[0] + " *"
    return lines, mood


# ---------------------------------------------------------------------------------------------- a session's screen, readable

_BOX = re.compile(r"^[\s│┃|╭╮╰╯─━┌┐└┘├┤╔╗╚╝═║]*$")
_EDGE = re.compile(r"^\s*[│┃║]\s?|\s?[│┃║]\s*$")


def style_screen(lines):
    """A terminal screen as (text, style) lines: the agent's frame lines dropped, its side borders trimmed, blank runs
    squeezed, and each line tagged: prompt, tool, add, del, error, ok, hint (status/footer/thinking), bullet, quote, or plain."""
    out, blank = [], 0
    for raw in lines:
        t = raw.rstrip()
        if _BOX.match(t) and t.strip():
            continue                                        # ╭────╮ and friends
        t = _EDGE.sub("", t).rstrip()
        if not t.strip():
            blank += 1
            if blank == 1 and out:
                out.append(("", "plain"))
            continue
        blank = 0
        s = t.strip()
        low = s.lower()
        if s.startswith(("> ", "❯", "›")) or s == ">":
            st = "prompt"
        elif s.startswith(("⏺", "●", "•", "⎿", "✻", "✶", "✳", "∴")):
            st = "tool"
        elif re.match(r"^\d+\s+\+", s) or (s.startswith("+") and not s.startswith("++")):
            st = "add"
        elif re.match(r"^\d+\s+-", s) or (s.startswith("-") and not s.startswith(("--", "- "))):
            st = "del"
        elif re.search(r"\b(error|failed|traceback|exception|denied)\b", low):
            st = "error"
        elif re.search(r"\b(passed|success|done|✓|ok)\b", low) and len(s) < 120:
            st = "ok"
        elif re.search(r"(esc to interrupt|shift\+tab|\? for shortcuts|tokens|tok/s|ctrl\+|auto-accept|bypass permissions|context left)", low) \
                or re.match(r"^(build|plan|thought|thinking)\b.*(·|:)", low):
            st = "hint"
        elif s.startswith(("- ", "* ", "– ")):
            st, t = "bullet", t.replace(s[:2], "• ", 1)
        elif s.startswith(("```", "    ")) or t.startswith("    "):
            st = "quote"
        else:
            st = "plain"
        out.append((t, st))
    while out and not out[-1][0]:
        out.pop()
    return out


# ---------------------------------------------------------------------------------------------- wrap up, since you left, nudges

WRAP_UP = ending.WRAP_UP        # one text for the wrap-up and for End
AWAY_S = 4 * 3600          # gone this long (or since yesterday): say what happened


def away_long_enough(last_seen, now, lt=time.localtime):
    if not last_seen:
        return False
    return now - last_seen >= AWAY_S or (now - last_seen >= 1800 and lt(last_seen).tm_yday != lt(now).tm_yday)


def since_summary(last_seen, now, heat, heat_ev, events, names):
    """What happened while you were away. heat / heat_ev: the hub's hourly tallies; events: its recent changes
    [{t, id, to, from, title}]; names: {id: display name}. Returns a dict for the card."""
    h0, h1 = int(last_seen // 3600), int(now // 3600)
    hours = [str(h) for h in range(h0, h1 + 1)]
    secs = sum(float((heat or {}).get(h, 0) or 0) for h in hours)
    first = (heat or {}).get(str(h0))
    if first:                                               # only the part of the first hour after you left
        secs -= float(first) * ((last_seen % 3600) / 3600)
    ev = [(heat_ev or {}).get(h) or [0, 0] for h in hours]
    finished, seen = [], set()
    for e in sorted(events or [], key=lambda e: -e.get("t", 0)):
        if e.get("t", 0) >= last_seen and e.get("to") in ("idle", "done") and e.get("from") == "working" and e["id"] not in seen:
            seen.add(e["id"])
            finished.append(names.get(e["id"]) or e.get("title") or e["id"])
    return {"away": now - last_seen, "worked": max(0.0, secs), "finished": sum(x[0] for x in ev), "needed": sum(x[1] for x in ev),
            "finished_names": finished[:5]}


NUDGE_FIRST, NUDGE_AGAIN = 600, 1200


def nudges_due(waiting, nudged, now):
    """waiting: {id: seconds it has waited}. nudged: {id: when we last nudged} (updated here). Returns the ids to nudge now:
    once at 10 minutes, then every 20 while it keeps waiting. Forgets ones that stopped waiting."""
    for k in [k for k in nudged if k not in waiting]:
        del nudged[k]
    due = []
    for rid, waited in waiting.items():
        last = nudged.get(rid)
        if (last is None and waited >= NUDGE_FIRST) or (last is not None and now - last >= NUDGE_AGAIN):
            nudged[rid] = now
            due.append(rid)
    return due


# ---------- what a session changed: a small count on its row, a coloured diff on d ----------
def delta_badge(ch):
    """'Δ3' (files not committed yet), or '✓2' when everything is committed and 2 commits landed today. At most 4 characters."""
    f = int((ch or {}).get("files") or 0)
    if f:
        return f"Δ{f}" if f < 100 else "Δ99+"
    c = int((ch or {}).get("commits_today") or 0)
    return (f"✓{c}" if c < 100 else "✓99+") if c else ""


def changes_text(ch):
    """'3 files +120 −14 · 2 commits today' (only the parts that are not zero)."""
    ch = ch or {}
    f, a, d, c = (int(ch.get(k) or 0) for k in ("files", "add", "del", "commits_today"))
    bits = []
    if f:
        bits.append(f"{f} file{'s' if f != 1 else ''} not committed" + (f" +{a} −{d}" if a or d else ""))
    if c:
        bits.append(f"{c} commit{'s' if c != 1 else ''} today")
    return " · ".join(bits) or "nothing changed"


def style_diff(lines):
    """[(text, kind)] for the changes screen: kind is head, file, hunk, add, del, commit, meta or plain."""
    out, in_log = [], False
    for t in lines:
        if t.startswith("── "):
            in_log = "committed" in t
            out.append((t, "head"))
        elif t.startswith("diff --git"):
            out.append((t, "file"))
        elif t.startswith(("index ", "--- ", "+++ ", "new file mode", "deleted file mode", "similarity index", "rename ")):
            out.append((t, "meta"))
        elif t.startswith("@@"):
            out.append((t, "hunk"))
        elif t.startswith("+"):
            out.append((t, "add"))
        elif t.startswith("-"):
            out.append((t, "del"))
        elif in_log and re.match(r"^[0-9a-f]{7,12} \d\d:\d\d ", t):
            out.append((t, "commit"))
        elif re.match(r"^ .+\|\s+\d+ [+-]*$", t) or re.match(r"^ \d+ files? changed", t):
            out.append((t, "meta"))
        elif t.startswith("branch "):
            out.append((t, "head"))
        else:
            out.append((t, "plain"))
    return out


# ---------- /usage: tokens by machine and agent (read from each machine's own session records) ----------
SPARK = " ▁▂▃▄▅▆▇█"


def fmt_tokens(n):
    n = int(n or 0)
    return f"{n / 1e9:.1f}B" if n >= 1e9 else f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(n)


def _day_tokens(d):
    return int(d.get("in") or 0) + int(d.get("out") or 0) + int(d.get("reason") or 0)


def usage_rows(machines):
    """[(machine, tool, summary)] from /api/machines: each reporter's Claude Code, Codex and OpenCode usage, and the hub's own."""
    out = []
    for m in machines.get("machines", []):
        for tool, u in (m.get("usage_other") or {}).items():
            out.append((m["machine"], tool, u))
        if m.get("usage"):
            out.append((m["machine"], "opencode", m["usage"]))
    hub = machines.get("local_name") or "hub"
    for tool, u in (machines.get("local_usage_other") or {}).items():
        out.append((hub, tool, u))
    if machines.get("local_usage"):
        out.append((hub, "opencode", machines["local_usage"]))
    return [r for r in out if isinstance(r[2], dict)]


def usage_report(machines, filt="", now=None, short=lambda m: m, days=14):
    """Lines [(text, kind)] for /usage. filt (one word) keeps machines or agents whose name holds it; a word that names neither
    looks through models and projects instead. Tokens = input + output (+ reasoning); cache reads are counted apart."""
    import time as _t
    now = now or _t.time()
    today = _t.strftime("%Y-%m-%d", _t.localtime(now))
    week = _t.strftime("%Y-%m-%d", _t.localtime(now - 6 * 86400))
    span = [_t.strftime("%Y-%m-%d", _t.localtime(now - i * 86400)) for i in range(days - 1, -1, -1)]
    rows = usage_rows(machines)
    f = (filt or "").strip().lower()
    hit = [r for r in rows if not f or f in r[1].lower() or f in r[0].lower() or f in short(r[0]).lower()]
    deep = bool(f) and not hit                 # the word names no machine or agent: search models and projects
    if deep:
        hit = [r for r in rows if any(f in str(x.get("model", "")).lower() for x in r[2].get("models") or [])
               or any(f in str(x.get("cwd", "")).lower() for x in r[2].get("projects") or [])]
    out = [(f"Usage · tokens in + out (cache reads apart) · last 30 days{' · ' + filt if f else ''}", "head"), ("", "plain")]
    if not hit:
        return out + [(f"nothing matches '{filt}'. Try an agent (claude, codex, opencode), a machine, a model or a project." if f else
                       "no usage reported yet", "hint")]
    out.append((f"  {'machine':<9}{'agent':<10}{'today':>8}{'7 days':>9}{'30 days':>9}{'cache':>9}{'sessions':>10}   last {days} days", "meta"))
    tot = [0, 0, 0, 0]
    for m, tool, u in sorted(hit, key=lambda r: -sum(_day_tokens(d) for d in r[2].get("days") or [])):
        ds = u.get("days") or []
        t_today = sum(_day_tokens(d) for d in ds if d.get("d", "") >= today)
        t_week = sum(_day_tokens(d) for d in ds if d.get("d", "") >= week)
        t_all = sum(_day_tokens(d) for d in ds)
        cache = sum(int(d.get("cache") or 0) for d in ds)
        by = {d.get("d"): _day_tokens(d) for d in ds}
        peak = max([by.get(x, 0) for x in span] + [1])
        spark = "".join(SPARK[max(1, min(8, round(8 * by.get(x, 0) / peak)))] if by.get(x, 0) else "·" for x in span)
        sess = int((u.get("totals") or {}).get("sessions") or 0)
        out.append((f"  {short(m)[:8]:<9}{tool[:9]:<10}{fmt_tokens(t_today):>8}{fmt_tokens(t_week):>9}{fmt_tokens(t_all):>9}{fmt_tokens(cache):>9}{sess:>10}   {spark}",
                    "row"))
        for i, v in enumerate((t_today, t_week, t_all, cache)):
            tot[i] += v
        if u.get("skipped"):
            out.append((f"  {'':<19}({u['skipped']} compressed Codex records can't be read here, so Codex is undercounted)", "hint"))
    if len(hit) > 1:
        out.append((f"  {'all':<19}{fmt_tokens(tot[0]):>8}{fmt_tokens(tot[1]):>9}{fmt_tokens(tot[2]):>9}{fmt_tokens(tot[3]):>9}", "total"))
    models, projects = {}, {}
    for m, tool, u in hit:
        for x in u.get("models") or []:
            k = str(x.get("model") or "?")
            if not deep or f in k.lower():
                models[k] = models.get(k, 0) + int(x.get("tokens") or 0)
        for x in u.get("projects") or []:
            cwd = str(x.get("cwd") or "")
            if deep and f not in cwd.lower():
                continue
            k = (os.path.basename(cwd.rstrip("/")) or cwd or "?") + f" ({short(m)})"
            projects[k] = projects.get(k, 0) + int(x.get("tokens") or 0)
    if models:
        out += [("", "plain"), ("  models", "meta")]
        out += [(f"    {k[:36]:<36}{fmt_tokens(v):>9}", "plain") for k, v in sorted(models.items(), key=lambda kv: -kv[1])[:8]]
    if projects:
        out += [("", "plain"), ("  projects", "meta")]
        out += [(f"    {k[:36]:<36}{fmt_tokens(v):>9}", "plain") for k, v in sorted(projects.items(), key=lambda kv: -kv[1])[:8]]
    if deep:
        out += [("", "plain"), (f"  '{filt}' is a model or project, so the table shows the machines and agents that used it (their whole totals).", "hint")]
    out += [("", "plain"), ("  Tokens only, no dollars: plans are flat-rate and local models are free. /usage <agent | machine | model | project> narrows it.", "hint")]
    return out



def hot_limits(items, at=70):
    """'claude 5h 82%' tags for every plan limit at or past `at` percent, highest first: the dash's early warning."""
    hot = [(pct, f"{name} {win} {pct:.0f}%") for name, win, pct, _ in limit_rows(items) if pct >= at]
    return [t for _, t in sorted(hot, key=lambda x: -x[0])]


def usage_overview(limits, heat, heat_ev, now, filt=""):
    """The top of /usage: plan limits (filtered by agent when a word is given), today's tally and the 7-day busy chart.
    Lines [(text, kind)]; kinds: head, meta, row, bad, warn, ok, hint, plain."""
    f = (filt or "").strip().lower()
    out = []
    rows = [r for r in limit_rows(limits or []) if not f or f in r[0].lower()]
    if rows:
        out += [("  plan limits", "meta")]
        for name, win, pct, resets in rows:
            kind = "bad" if pct >= 80 else "warn" if pct >= 60 else "ok"
            out.append((f"    {name:<14}{win:<4}{bar(pct, 20)} {pct:>3.0f}%" + (f"   resets in {resets}" if resets and resets != "reset" else ""), kind))
        out.append(("", "plain"))
    if f:
        return out
    if heat is not None:
        secs, done, asked = today(heat, heat_ev, now)
        out += [(f"  today · agents worked {hm(secs)} · {done} finished · {asked} needed you", "row"), ("", "plain"),
                ("  busy · last 7 days, by hour (darker = more agents working)", "meta")]
        for label, lv in heat_grid(heat, now):
            out.append((f"    {label} " + "".join(" " if v is None else HEAT[v] * 2 for v in lv), "plain"))
        out += [("        " + "".join(f"{h:<12}" for h in ("12a", "6a", "12p", "6p")), "hint"), ("", "plain")]
    return out


# ---------- the dash preview: the session's chat, readable, instead of a copy of its terminal ----------

_MD_INLINE = [(re.compile(r"\*\*(.+?)\*\*"), r"\1"), (re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])"), r"\1"),
              (re.compile(r"`([^`]+)`"), r"\1"), (re.compile(r"\[([^\]]+)\]\(([^)]+)\)"), r"\1")]


def md_lines(text, width):
    """Markdown as plain (text, style) lines wrapped to width: headings bold (head), bullets with •, code blocks as quote,
    tables kept as they are, inline **, *, ` and links cleaned. Blank runs squeezed to one."""
    import textwrap as _tw
    out, code = [], False
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if line.lstrip().startswith("```"):
            code = not code
            continue
        if code:
            out.append(("  " + line[: max(10, width - 2)], "quote"))
            continue
        if not line.strip():
            if out and out[-1][0]:
                out.append(("", "plain"))
            continue
        if re.match(r"^\s*\|?\s*:?-{3,}", line):           # a table's |---|---| rule
            continue
        for rx, rep in _MD_INLINE:
            line = rx.sub(rep, line)
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            out.append((m.group(2)[:width], "head"))
            continue
        m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)", line)
        if m:
            pad = len(m.group(1))
            mark = "•" if m.group(2) in "-*+" else m.group(2)
            first = " " * pad + mark + " "
            parts = _tw.wrap(m.group(3), max(10, width - len(first)), drop_whitespace=True) or [""]
            out.append((first + parts[0], "bullet"))
            out += [(" " * len(first) + p, "plain") for p in parts[1:]]
            continue
        if line.lstrip().startswith(">"):
            out += [(p, "quote") for p in _tw.wrap(line.lstrip("> "), max(10, width - 2)) or [""]]
            continue
        if line.lstrip().startswith("|"):
            out.append((line[:width], "plain"))
            continue
        out += [(p, "plain") for p in _tw.wrap(line, max(10, width), drop_whitespace=True) or [""]]
    while out and not out[-1][0]:
        out.pop()
    return out


def now_line(screen):
    """What the agent is doing this moment, from its screen: its last tool or spinner line (⏺ Bash(…), ✻ Thinking…), or ''.
    Tool-output lines (⎿) and the agent's tips are skipped."""
    for text, st in reversed(style_screen(screen or [])):
        s = " ".join(text.split())
        if st == "tool" and not s.startswith("⎿") and "Tip:" not in s:
            return s
    return ""


_CONTINUED = "This session is being continued from a previous conversation"


def _last_text(m):
    """A message's last text block: an agent's final words, not the narration between its tool calls."""
    texts = [i.get("text", "") for i in m.get("items") or [] if i.get("t") == "text" and (i.get("text") or "").strip()]
    return texts[-1].strip() if texts else ""


def preview_lines(messages, screen, width, height, tool="agent", status="idle"):
    """The dash's preview of a session, [(text, style)] at most `height` lines: your last message (2 lines), the agent's
    latest answer to it (markdown cleaned, its start; cut with …), and while it works a 'now' line from its screen.
    With no chat to read, its screen without the input box, footer and tips. Styles: you, label, head, bullet, quote,
    plain, now, hint, and style_screen's own."""
    import textwrap as _tw
    msgs = [m for m in messages or [] if _msg_text(m) and not (m.get("role") == "user" and _msg_text(m).startswith(_CONTINUED))]
    if not msgs:
        lines = [(t, st) for t, st in style_screen(screen or []) if st not in ("hint", "prompt")]
        while lines and not lines[-1][0]:
            lines.pop()
        return lines[-height:] if height > 0 else []
    last_user = max((i for i, m in enumerate(msgs) if m.get("role") == "user"), default=-1)
    ask = _msg_text(msgs[last_user]) if last_user >= 0 else ""
    answers = [m for m in msgs[last_user + 1:] if m.get("role") == "assistant"]
    said = next((t for t in (_last_text(m) for m in reversed(answers)) if t), "")
    body_w = max(10, width - 7)
    out = []
    if ask:
        parts = _tw.wrap(" ".join(ask.split()), body_w) or [""]
        if len(parts) > 2:
            parts = parts[:2]
            parts[1] = parts[1][: body_w - 1] + "…"
        out.append(("you    " + parts[0], "you"))
        out += [("       " + p, "you") for p in parts[1:]]
    now = now_line(screen) if status == "working" else ""
    room = height - len(out) - (1 if now else 0) - (1 if ask and said else 0)
    if said and room > 0:
        if ask:
            out.append(("", "plain"))
        md = md_lines(said, body_w)
        if len(md) > room:
            md = md[: max(1, room - 1)] + [(f"… {len(md) - max(1, room - 1)} more lines · enter opens it", "hint")]
        label = (tool or "agent")[:6]
        for i, (t, st) in enumerate(md):
            out.append(((f"{label:<7}" if i == 0 else " " * 7) + t, st if i else ("label:" + st)))
    elif status == "working" and not now and room > 0:
        out.append(("       (working on it…)", "hint"))
    if now:
        out.append(("now    " + now[: body_w], "now"))
    return out[:height] if height > 0 else []

# ---------- /tidy expand: every session in its own window, laid out in the desk's spots; /tidy up closes them again ----------
LG_SPOTS = {"tl": (0, 1664, 540, 896), "tr": (540, 1664, 540, 896), "mid": (0, 970, 1080, 694),
            "bl": (0, 63, 540, 907), "br": (540, 63, 540, 907)}            # same spots as tabnamer's LG zones (1080x2560 design)
POPPED = os.path.join(CACHE, "popped.json")


def read_screens():
    """[{n, x, y, w, h, vx, vy, vw, vh}] from AppKit (bottom-left origin), or []."""
    js = ('ObjC.import("AppKit"); var s=$.NSScreen.screens,o=[]; for(var i=0;i<s.count;i++){var x=s.objectAtIndex(i),f=x.frame,v=x.visibleFrame;'
          'o.push({n:x.localizedName.js,x:f.origin.x,y:f.origin.y,w:f.size.width,h:f.size.height,vx:v.origin.x,vy:v.origin.y,vw:v.size.width,vh:v.size.height})} JSON.stringify(o)')
    try:
        return json.loads(subprocess.run(["osascript", "-l", "JavaScript", "-e", js], capture_output=True, text=True, timeout=10).stdout)
    except Exception:
        return []


def desk_spots(screens, taken=()):
    """Window rects [l, t, r, b] (AppleScript top-left coords), best first, skipping any whose middle is under a rect in `taken`.
    At the desk (a vertical LG): the LG's free corners and middle (top-left is gv's), then the Dell as a 3 x 2 grid.
    Elsewhere: the main display as a 3 x 2 grid."""
    if not screens:
        return []
    main = next((s for s in screens if s["x"] == 0 and s["y"] == 0), screens[0])
    mh = main["h"]
    lg = next((s for s in screens if "LG" in s["n"] and s["h"] > s["w"]), None)
    out = []
    if lg:
        kx, ky = lg["w"] / 1080.0, lg["h"] / 2560.0
        for name in ("tr", "bl", "br", "mid"):
            lx, ly, w, h = LG_SPOTS[name]
            left, top = lg["x"] + lx * kx, mh - (lg["y"] + (ly + h) * ky)
            out.append([round(left), round(top), round(left + w * kx), round(top + h * ky)])
    grid = next((s for s in screens if "Dell" in s["n"] or "AW3418" in s["n"]), None) if lg else main
    if grid:
        vx, vy, vw, vh = grid.get("vx", grid["x"]), grid.get("vy", grid["y"]), grid.get("vw", grid["w"]), grid.get("vh", grid["h"])
        top0 = mh - (vy + vh)
        cw, ch = vw / 3, vh / 2
        for row in range(2):
            for col in range(3):
                out.append([round(vx + col * cw), round(top0 + row * ch), round(vx + (col + 1) * cw), round(top0 + (row + 1) * ch)])
    inside = lambda b, z: z[0] <= (b[0] + b[2]) / 2 <= z[2] and z[1] <= (b[1] + b[3]) / 2 <= z[3]
    return [z for z in out if not any(inside(b, z) for b in taken)]


def iterm_windows():
    """[(window id, [l, t, r, b], tty)] of visible iTerm windows."""
    script = '''set out to ""
tell application "iTerm2"
  repeat with w in windows
    try
      set b to bounds of w
      set out to out & (id of w) & "," & (item 1 of b) & "," & (item 2 of b) & "," & (item 3 of b) & "," & (item 4 of b) & "," & (tty of current session of w) & linefeed
    end try
  end repeat
end tell
return out'''
    try:
        txt = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return []
    out = []
    for ln in txt.splitlines():
        p = ln.split(",")
        if len(p) >= 6 and p[0].strip().isdigit():
            out.append((int(p[0]), [int(float(v)) for v in p[1:5]], p[5].strip()))
    return out


def popped_load():
    try:
        with open(POPPED) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def popped_save(d):
    """Atomically, so two gv processes or a crash mid-write never leave /tidy up with an empty list of its windows."""
    os.makedirs(CACHE, exist_ok=True)
    tmp = f"{POPPED}.{os.getpid()}.{_threading.get_ident()}.tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, POPPED)


def runs_open_script(tty, ps_text=None):
    """True when the terminal on `tty` runs one of gv's open-/view-<session>.sh scripts (so it is a window gv popped out)."""
    t = os.path.basename(tty or "")
    if not t:
        return False
    if ps_text is None:
        try:
            ps_text = subprocess.run(["ps", "-t", t, "-o", "command="], capture_output=True, text=True, timeout=5).stdout
        except Exception:
            return False
    return "/.cache/gv/open-" in ps_text or "/.cache/gv/view-" in ps_text


# ---------- pets grow up: XP from simply using gv, levels, titles, hats, unlocks, a daily streak ----------
XP = {"finished": 5, "answered": 3, "quick": 2, "reply": 2, "wrap": 10, "new_project": 15, "day": 10}
STREAK_BONUS, STREAK_CAP = 2, 20                # +2 per day of streak on the first open of a day, at most +20
TITLES = [(1, "hatchling"), (3, "apprentice"), (5, "helper"), (8, "shift lead"), (12, "foreman"), (16, "overseer"), (20, "legend"), (30, "mythic")]
STAT_NAMES = {"finished": "sessions finished while gv watched", "answered": "requests answered", "quick": "answered within 2 minutes",
              "reply": "replies sent", "wrap": "wrap-ups", "new_project": "projects started", "day": "days with gv"}


def xp_for(level):
    """Total XP needed to reach `level` (1 needs 0, 2 needs 25, 3 needs 75, 10 needs 1125, 20 needs 4750)."""
    return 25 * level * (level - 1) // 2


def pet_level(xp):
    """(level, xp into this level, xp this level needs in all)."""
    lvl = 1
    while xp >= xp_for(lvl + 1):
        lvl += 1
    return lvl, xp - xp_for(lvl), xp_for(lvl + 1) - xp_for(lvl)


def pet_title(level):
    return [t for lv, t in TITLES if level >= lv][-1]


def pet_hat(level):
    """(name, art) of the best hat for this level, or None."""
    got = [(n, a) for lv, n, a in HATS if level >= lv]
    return got[-1] if got else None


def pet_unlocked(pet, level):
    return level >= PET_UNLOCKS.get(pet, 1)


JOURNAL_MAX = 40


def journal_add(state, text, kind="", now=None):
    """Add one line to the pet's care journal: what was done for it or what it just did. Kept newest last, bounded."""
    import time as _t
    life = petlife(state)
    log = life.setdefault("journal", [])
    if not isinstance(log, list):
        log = life["journal"] = []
    entry = {"t": int(now if now is not None else _t.time()), "text": str(text or "")[:140]}
    if kind:
        entry["kind"] = str(kind)[:16]
    log.append(entry)
    if len(log) > JOURNAL_MAX:
        del log[:-JOURNAL_MAX]
    return entry


def pet_why(mood, blocked=0, working=0):
    """Why the pet feels as it does: the same sentence as the hub uses."""
    return petmoves.why_line(mood, blocked, working)


TRUST_RE = re.compile(r"trust this folder|asks whether to trust|folder access|^auto mode blocked", re.I)       # and what the tool's own check blocked: by itself


def allow_once_ok(pr, readable=True):
    """True when a waiting prompt may be answered "Allow once" together with others: not a question or folder-trust prompt,
    offers Allow once and Reject, and (when the caller can see it) has a readable highlight. The hub checks again before
    pressing any key, and never sends Allow always. gv's wall rows don't carry `selected`, so it passes readable=False
    and lets the hub leave any unreadable prompt for the person."""
    if not isinstance(pr, dict) or pr.get("kind") == "question":
        return False
    if readable and pr.get("selected") is None:
        return False
    opts = [str(x) for x in (pr.get("options") or [])]
    if "Allow once" not in opts or "Reject" not in opts:
        return False
    summary = [str(x).strip() for x in (pr.get("summary") or []) if str(x).strip()]
    labels = [str(x) for x in (pr.get("labels") or [])]
    if any(TRUST_RE.search(x) for x in summary + labels) or any("trust" in x.lower() for x in labels):
        return False
    return True


PRESENCE_ONLINE_S = 30
PRESENCE_LAGGING_S = 90


def presence_level(m, local=False):
    """online / lagging / stale, the same rule on every screen: the hub's own computer is always online; a reporter
    heard from in the last 30s is online, up to 90s lagging, older stale. Whether it may be controlled is separate."""
    if local:
        return "online"
    age = (m or {}).get("age") or 0
    return "online" if age <= PRESENCE_ONLINE_S else "lagging" if age <= PRESENCE_LAGGING_S else "stale"


def petlife(state):
    """The pet's lasting record inside gv's state: xp, stats, streak, care journal."""
    life = state.setdefault("petlife", {"xp": 0, "stats": {}, "streak": 0, "best_streak": 0, "last_day": ""})
    if not isinstance(life.get("journal"), list):
        life["journal"] = []
    return life


def _milestones(before, after):
    """What a level change brings: the new level, a new title, a new hat, newly unlocked pets."""
    out = []
    if after > before:
        out.append(f"level {after}")
        if pet_title(after) != pet_title(before):
            out.append(f"title: {pet_title(after)}")
        if pet_hat(after) != pet_hat(before):
            out.append(f"new hat: {pet_hat(after)[0]}")
        out += [f"unlocked the {p} (/ pet {p})" for p, lv in PET_UNLOCKS.items() if before < lv <= after]
    return out


def award(state, kind, n=1):
    """Give XP for something done in gv. Returns (xp gained, milestones like ['level 4', 'new hat: party hat'])."""
    life = petlife(state)
    gain = XP.get(kind, 0) * n
    if not gain:
        return 0, []
    before = pet_level(life["xp"])[0]
    life["xp"] += gain
    life["stats"][kind] = life["stats"].get(kind, 0) + n
    ms = _milestones(before, pet_level(life["xp"])[0])
    what = STAT_NAMES.get(kind, kind) + (f" ×{n}" if n > 1 else "")
    journal_add(state, f"+{gain} xp · {what}", "xp")
    if ms:
        journal_add(state, "level up · " + " · ".join(ms), "level")
    return gain, ms


def award_day(state, now=None):
    """The first open of a day: day XP plus the streak bonus; a missed day starts the streak again. (gain, milestones) or (0, [])."""
    import time as _t
    now = now or _t.time()
    life = petlife(state)
    today = _t.strftime("%Y-%m-%d", _t.localtime(now))
    if life.get("last_day") == today:
        return 0, []
    yesterday = _t.strftime("%Y-%m-%d", _t.localtime(now - 86400))
    life["streak"] = life.get("streak", 0) + 1 if life.get("last_day") == yesterday else 1
    life["best_streak"] = max(life.get("best_streak", 0), life["streak"])
    life["last_day"] = today
    before = pet_level(life["xp"])[0]
    gain = XP["day"] + min(STREAK_CAP, STREAK_BONUS * (life["streak"] - 1))
    life["xp"] += gain
    life["stats"]["day"] = life["stats"].get("day", 0) + 1
    ms = _milestones(before, pet_level(life["xp"])[0])
    journal_add(state, f"day {life['streak']} in a row · +{gain} xp", "day", now=now)
    if ms:
        journal_add(state, "level up · " + " · ".join(ms), "level", now=now)
    return gain, ms


def pet_card(state, width=60, why=""):
    """Lines [(text, kind)] for /pet: name, level bar, why it feels this way, streak, what's next, lifetime stats, care journal, pets and hats."""
    import time as _t
    life = petlife(state)
    pet = state.get("pet", "cat")
    lvl, into, need = pet_level(life["xp"])
    name = state.get("pet_name") or pet
    bar_w = max(10, width - 24)
    fill = round(bar_w * into / max(1, need))
    out = [(f"{name} the {pet} · level {lvl} {pet_title(lvl)}" + (f" · wearing a {pet_hat(lvl)[0]}" if pet_hat(lvl) else ""), "head"),
           (f"[{'█' * fill}{'░' * (bar_w - fill)}] {into}/{need} xp", "bar"),
           (f"streak {life.get('streak', 0)} day{'s' if life.get('streak', 0) != 1 else ''} (best {life.get('best_streak', 0)}) · {life['xp']} xp in all", "plain")]
    if why:
        out.append((f"why: {why}"[:max(20, width)], "accent"))
    out.append(("", "plain"))
    nxt = [(lv, f"the {n}") for lv, n, _ in HATS if lv > lvl] + [(lv, f"the {p}") for p, lv in PET_UNLOCKS.items() if lv > lvl] + \
          [(lv, f"title {t}") for lv, t in TITLES if lv > lvl]
    if nxt:
        lv, what = min(nxt)
        out.append((f"next: {what} at level {lv} ({xp_for(lv) - life['xp']} xp to go)", "accent"))
    out += [("", "plain"), ("earned by", "meta")]
    out += [(f"  {life['stats'].get(k, 0):>5}  {v}  (+{XP[k]} each)", "plain") for k, v in STAT_NAMES.items()]
    out += [("", "plain"), ("care journal", "meta")]
    journal = life.get("journal") or []
    if journal:
        for e in journal[-8:]:
            day = _t.strftime("%b %d", _t.localtime(e.get("t") or 0))
            out.append((f"  {day}  {e.get('text', '')}"[:max(24, width)], "plain"))
    else:
        out.append(("  nothing yet · answer, reply or finish something and it goes here", "meta"))
    pets = " ".join(p if pet_unlocked(p, lvl) else f"{p}🔒{PET_UNLOCKS[p]}" for p in PET_NAMES)
    out += [("", "plain"), (f"pets: {pets}", "plain"), ("/ pet <name> switches · /pet name <word> names it · the streak adds +2 xp a day (up to +20)", "meta")]
    return out


# ---------- /later: tasks queued for a session, sent when it is free ----------
LATER_GAP = 30                  # seconds after sending one before the next may go (it needs time to start working)


def later_due(rows, queue, last_sent, now):
    """[(row, text)] to send now: a session that is idle or done (never one waiting on you), with something queued, not just sent to."""
    out = []
    for r in rows:
        q = queue.get(r["id"]) or []
        if q and r["status"] in ("idle", "done") and not r.get("view_only") and now - last_sent.get(r["id"], 0) >= LATER_GAP:
            out.append((r, q[0]))
    return out


# ---------- session timeline: its status changes, your prompts, its answers and its commits, in order ----------
def _secs(tm):
    """A transcript time (epoch seconds or ms, or an ISO string) as epoch seconds, or None."""
    if isinstance(tm, (int, float)):
        return tm / 1000 if tm > 1e11 else float(tm)
    if isinstance(tm, str) and tm:
        try:
            from datetime import datetime
            return datetime.fromisoformat(tm.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _msg_text(m):
    return " ".join(i.get("text", "") for i in m.get("items") or [] if i.get("t") == "text").strip()


def timeline_lines(log, messages, commits, now, width=100):
    """[(text, kind)] newest last. log: [[t, from, to]] status changes; messages: transcript messages; commits: [(t, hash, subject)]."""
    import time as _t
    ev = []
    word = {"working": ("started working", "warn"), "blocked": ("needs you", "bad"), "idle": ("finished · waiting for you", "ok"),
            "done": ("finished", "ok"), "unknown": ("went quiet", "meta")}
    for t, frm, to in log or []:
        w, k = word.get(to, (to, "meta"))
        if frm == "blocked" and to == "working":
            w, k = "got its answer, working", "warn"
        ev.append((t, w, k))
    for m in messages or []:
        t, txt = _secs(m.get("time")), _msg_text(m)
        if t and txt:
            one = " ".join(txt.split())
            ev.append((t, ("you: " if m.get("role") == "user" else "it said: ") + one[: max(20, width - 12)],
                       "you" if m.get("role") == "user" else "said"))
    for t, h, s in commits or []:
        ev.append((t, f"committed {h[:7]} {s}"[: width - 8], "commit"))
    ev.sort(key=lambda e: e[0])
    out, day = [], None
    for t, text, k in ev:
        d = _t.strftime("%a %d %b", _t.localtime(t))
        if d != day:
            out.append((d, "day"))
            day = d
        out.append((f"  {_t.strftime('%H:%M', _t.localtime(t))}  {text}", k))
    if ev:
        out.append((f"  now    ({_t.strftime('%H:%M', _t.localtime(now))})", "meta"))
    return out or [("nothing recorded for this session yet", "meta")]


# ---------- hand-off: a brief so another agent can carry on the task ----------
def gist(messages, width=110):
    """One line on what a session is doing, from its chat: your latest request and the start of its last answer."""
    asks = [" ".join(_msg_text(m).split()) for m in messages or [] if m.get("role") == "user" and _msg_text(m)]
    says = [" ".join(_msg_text(m).split()) for m in messages or [] if m.get("role") == "assistant" and _msg_text(m)]
    if not asks and not says:
        return ""
    ask = asks[-1] if asks else ""
    said = re.split(r"(?<=[.!?])\s", says[-1], maxsplit=1)[0] if says else ""   # its first sentence
    room = max(20, width - 16)
    a_room = min(len(ask), room // 2) if said else room
    out = (f"asked: {ask[:a_room - 1] + '…' if len(ask) > a_room else ask}" if ask else "") + \
          (" · " if ask and said else "") + (f"last: {said}" if said else "")
    return out if len(out) <= width else out[: width - 1] + "…"


def handoff_brief(row, messages, changes=None, screen=None, limit=3900):
    """The first prompt for the agent taking over: where, what was asked, where it got to, what changed. At most `limit` characters."""
    asks = [" ".join(_msg_text(m).split()) for m in messages or [] if m.get("role") == "user" and _msg_text(m)]
    says = [" ".join(_msg_text(m).split()) for m in messages or [] if m.get("role") == "assistant" and _msg_text(m)]
    folder = (changes or {}).get("top") or row.get("cwd") or "this folder"
    parts = [f"You are taking over a task from another coding agent ({row.get('tool', 'agent')}) that worked in {folder}. "
             "Carry it on from where it stopped. Read PROGRESS.md and BACKLOG.md there first if they exist. Do not push."]
    if asks:
        parts.append("What it was asked (from its recent history):\n" + asks[0][:900])
        if len(asks) > 1:
            parts.append("The latest requests:\n" + "\n".join("- " + a[:400] for a in asks[-3:] if a != asks[0]))
    if says:
        parts.append("Its last words:\n" + says[-1][:900])
    elif screen:
        tail = [l for l in screen if l.strip()][-12:]
        parts.append("Its screen when it stopped:\n" + "\n".join(tail)[:900])
    if changes:
        parts.append(f"Its folder now: {changes_text(changes)}. Check `git status` and `git log` to see exactly what it did.")
    text = "\n\n".join(parts)
    return text if len(text) <= limit else text[: limit - 20] + "\n… (cut short)"


def switch_doubts(row, messages, home=False):
    """Why gv should ask before another agent takes over a session: [] when nothing speaks against it."""
    out, tool = [], row.get("tool", "agent")
    if row.get("status") == "working":
        out.append(f"{tool} is still working: both could edit the same files (s stops it)")
    elif row.get("status") == "blocked":
        out.append(f"{tool} is waiting on you: once answered, both could edit the same files")
    if not any(_msg_text(m) for m in messages or []):
        out.append("its conversation can't be read: the note would say little")
    if home:
        out.append("it works in your home folder, not in a project")
    return out


# ---------- the pet reacts to what happens: a commit, a failing test, a long quiet ----------
FAIL_RE = re.compile(r"(\b\d+ failed\b|\bFAILED\b|Traceback \(most recent call last\)|AssertionError|\bTests?: .*\bfail|npm ERR!|error\[E\d+\])")


def failure_lines(lines):
    """The lines of a screen that look like a failing test or a crash."""
    return [l for l in lines or [] if FAIL_RE.search(l)]


def react(lines, event, t):
    """The pet's three lines changed for an event: 'dance' (a commit landed), 'hide' (a test failed), 'sleep' (quiet for an hour)."""
    lines = list(lines)
    if event == "dance":
        lines = [(" " if int(t * 4) % 2 else "") + l for l in lines]
        lines[0] = lines[0] + ("  ♪" if int(t * 2) % 2 else " ♫")
    elif event == "hide":
        face = lines[1]
        i, j = face.find("-"), face.rfind("-")
        for a, b in (("o", "O"), ("^", "^")):
            if i < 0:
                i, j = face.find(a), face.rfind(a)
            if i < 0:
                i, j = face.find(b), face.rfind(b)
        if 0 <= i < j:
            face = face[:i] + ">" + face[i + 1:j] + "<" + face[j + 1:]
        lines[1] = face + (" !" if int(t * 3) % 2 else "  ")
    elif event == "sleep":
        z = ("z", "zZ", "zZz")[int(t * 0.8) % 3]
        lines[0] = lines[0].rstrip() + "   " + z
        lines[1] = lines[1].rstrip() + "  Z"
    return lines


# ------------------------------------------------------------------------------------- the pet, for read-only displays (the Pi)

PET_FPS, PET_FRAMES = 5, 30          # six seconds of animation per mood, looped by the display


def pet_frames(pet, hat=None, fps=PET_FPS, n=PET_FRAMES):
    """Every mood (and reaction) of one pet as ready-drawn frames: {mood: [[line, ...], ...]}. A display only loops them."""
    if pet not in PETS:
        return {}
    out = {}
    for mood, args in (("idle", (0, 0, False, False)), ("working", (0, 1, False, False)), ("blocked", (1, 0, False, False)),
                       ("cheer", (0, 0, True, False)), ("yawn", (0, 0, False, True))):
        need, work, cheer, night = args
        out[mood] = [petmoves.with_hat(mascot(need, work, i / fps, pet=pet, cheer=cheer, night=night)[0], hat) for i in range(n)]
    for ev, base in (("dance", "cheer"), ("hide", "idle"), ("sleep", "idle")):
        out[ev] = [petmoves.with_hat(react(PETS[pet][base], ev, i / fps), hat) for i in range(n)]
    return out


def pet_profile(state, event=None, event_until=0, cheer_until=0, now=None):
    """What gv tells the hub about its pet, so a display (the Pi kiosk) can show the same one: which pet, its name, level, title,
    hat, streak, any reaction going on, and its frames. Nothing else from gv's state leaves the laptop."""
    import time as _t
    now = now or _t.time()
    pet = state.get("pet", "cat")
    life = petlife(state)
    lvl, into, need = pet_level(life.get("xp", 0))
    hat = pet_hat(lvl)
    prof = {"pet": pet if pet in PETS else "off", "name": state.get("pet_name") or "", "level": lvl, "title": pet_title(lvl),
            "xp": life.get("xp", 0), "xp_into": into, "xp_need": need, "streak": life.get("streak", 0),
            "hat": hat[0] if hat else "", "event": "", "event_until": 0, "utc_offset": _t.localtime(now).tm_gmtoff, "fps": PET_FPS}
    if event and event_until > now:
        prof.update(event=event, event_until=event_until)
    elif cheer_until > now:
        prof.update(event="cheer", event_until=cheer_until)
    nxt = [(lv, f"the {n}") for lv, n, _ in HATS if lv > lvl] + [(lv, f"the {p}") for p, lv in PET_UNLOCKS.items() if lv > lvl]
    prof.update(best_streak=life.get("best_streak", 0), stats={k: (life.get("stats") or {}).get(k, 0) for k in STAT_NAMES},
                next=f"{min(nxt)[1]} at level {min(nxt)[0]}" if nxt else "",
                journal=[{"t": int(e.get("t") or 0), "text": str(e.get("text") or "")[:140], **({"kind": str(e["kind"])[:16]} if e.get("kind") else {})}
                         for e in (life.get("journal") or [])[-12:] if isinstance(e, dict)],
                kinds=[{"pet": p, "level": PET_UNLOCKS.get(p, 1), "face": list(PETS[p]["idle"])} for p in PET_NAMES])
    prof["frames"] = pet_frames(pet, hat) if pet in PETS else {}
    return prof


def pet_profile_sig(prof):
    """What counts as a change worth sending (frames follow from pet and hat)."""
    j = prof.get("journal") or []
    return tuple(prof.get(k) for k in ("pet", "name", "level", "xp", "streak", "hat", "event", "event_until")) + (len(j), (j[-1].get("t"), j[-1].get("text")) if j else None)


def take_inbox(state, items):
    """Take over what was done for the pet in the app: [{seq, kind, value, n}]. Each is taken once. Returns (its newest seq or None,
    milestones)."""
    done, ms = state.get("app_seq", 0), []
    new = sorted((x for x in items if x["seq"] > done), key=lambda x: x["seq"])
    for x in new:
        if x["kind"] == "pet" and x["value"] in PETS and pet_unlocked(x["value"], pet_level(petlife(state)["xp"])[0]):
            state["pet"] = x["value"]
            journal_add(state, f"switched to the {x['value']}", "pet")
        elif x["kind"] == "name":
            state["pet_name"] = x["value"]
            if not x["value"]:
                state.pop("pet_name")
                journal_add(state, "name cleared", "name")
            else:
                journal_add(state, f"named {x['value']}", "name")
        elif x["kind"] == "xp":
            ms += award(state, x["value"], max(0, int(x["n"])))[1]
    if new:
        state["app_seq"] = new[-1]["seq"]
    return (max(x["seq"] for x in items) if items else None), ms


def report_limits(items):
    """gv's plan-limit readings [(label, {"5h": (pct, resets), "week": ..., "age": s})] as plain JSON for the hub."""
    out = []
    for name, d in items or []:
        row = {"name": str(name), "age_s": None}
        if d:
            for k in ("5h", "week"):
                if isinstance(d.get(k), (list, tuple)) and len(d[k]) == 2:
                    row[k] = {"pct": round(float(d[k][0]), 1), "resets": str(d[k][1])}
            row["age_s"] = round(d["age"]) if isinstance(d.get("age"), (int, float)) else None
        out.append(row)
    return out


def report_theme(state, themes=None):
    """The theme gv shows (the same list as the web page): id, label, light, and its colors."""
    themes = themes or load_themes()
    tid = state.get("theme") or "black"
    t = next((x for x in themes if x["id"] == tid), None) or themes[0]
    return {k: t[k] for k in ("id", "label", "light", *THEME_KEYS) if k in t}


def gv_report(state, limits=None, themes=None, event=None, event_until=0, cheer_until=0, now=None):
    """What gv tells the hub for read-only displays (the Pi kiosk): its pet, the plan limits gv reads, and its theme."""
    return {"pet": pet_profile(state, event, event_until, cheer_until, now), "limits": report_limits(limits),
            "theme": report_theme(state, themes)}


def gv_report_sig(rep):
    """A change worth sending: the pet, a limit moving by a whole percent, or another theme."""
    lim = tuple((r["name"], *(int(r.get(k, {}).get("pct", -1)) for k in ("5h", "week"))) for r in rep.get("limits") or [])
    return (pet_profile_sig(rep.get("pet") or {}), lim, (rep.get("theme") or {}).get("id"))


def idle_request(word):
    """/idle's words -> the body for POST /api/display, or None when they make no sense.
    '' toggles; on/off; lock (no waking when you come back); '30m', '2h', '90' (minutes) turn it on for that long."""
    w = (word or "").strip().lower()
    if not w:
        return {"toggle": True}
    if w in ("on", "yes"):
        return {"idle": True}
    if w in ("lock", "hold", "stay"):
        return {"idle": True, "lock": True}
    if w in ("off", "no", "wake"):
        return {"idle": False}
    m = re.fullmatch(r"(?:on\s+)?(\d+(?:\.\d+)?)\s*(m|min|mins|h|hr|hrs|hours?)?", w)
    if not m:
        return None
    n = float(m.group(1)) * (60 if (m.group(2) or "m").startswith("h") else 1)
    return {"idle": True, "minutes": round(n)} if 1 <= n <= 7 * 24 * 60 else None


def idle_say(disp, now=None):
    """The line gv shows after /idle."""
    if not disp.get("idle"):
        return "displays: awake (showing agents again)"
    if disp.get("until"):
        left = max(0, disp["until"] - (now or time.time()))
        say = f"displays: idle screen for {int(left // 3600)}h{int(left % 3600 // 60):02d}" if left >= 3600 else f"displays: idle screen for {max(1, round(left / 60))}m"
    else:
        say = "displays: idle screen"
    return say + (" or until you're back" if disp.get("auto") else " (locked: /idle off wakes them)" if not disp.get("until") else "")
