#!/usr/bin/env python3
"""herdr-web: a small local web UI for the herdr CLI. Standard library only.

Run:  python3 server.py [--port 8787]
Open: http://127.0.0.1:8787

Everything goes through the `herdr` CLI, so the UI always reflects what herdr
reports. Nothing is cached or stored on disk.
"""
import argparse
import base64
import errno
import getpass
import gzip
import hashlib
import ipaddress
import tempfile
import shutil
import sqlite3
import textwrap
import threading
import time
import json
import math
import os
import re
import secrets
import subprocess
import socketserver
import sys
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).parent                               # the code and web pages
DATA = Path(os.environ["GODVIEW_DATA"]).expanduser() if os.environ.get("GODVIEW_DATA") else ROOT     # keys, settings and history (default: beside the code)
import auth  # noqa: E402  (sibling modules)
import manager  # noqa: E402
import beacon  # noqa: E402
import agent_scan
import agentcmds
import agents as kinds
import alerts
import apns
import appsync
import budgets
import herdr_cli
import later
import webpush
import proxmox
import loops
import rules as rules_mod
import toolinfo
import opencode_scan  # noqa: E402
import controllers  # noqa: E402
import godclient  # noqa: E402
import gitview  # noqa: E402
import projects  # noqa: E402
import chatsearch  # noqa: E402
import pulls  # noqa: E402
import ghwork  # noqa: E402
import checkback  # noqa: E402
import wtsetup  # noqa: E402
import tries  # noqa: E402
import computers  # noqa: E402
import limits
import chatmodel
import running
import files
import groups
import joining
import pictures
import proof
import stuck
import petmoves
import homecheck  # noqa: E402
import sites
import servicestatus  # noqa: E402
import hwstats  # noqa: E402
import transcripts  # noqa: E402
import ideas  # noqa: E402
import router  # noqa: E402
import controller  # noqa: E402
import diskstats  # noqa: E402
import starts  # noqa: E402
import spinup  # noqa: E402
import box  # noqa: E402
import hmac  # noqa: E402
import socket  # noqa: E402
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None
LEASE = manager.Lease()
REG = controllers.Registry([DATA / "controllers.json", ROOT / "controllers.example.json"], DATA / "controller_state.json")
GIT_REMOTE = {}                    # machine -> {"t": epoch, "repos": [...]} pushed by other machines (godctl git-push)
GIT_LOCAL = {"t": 0.0, "n": 0, "data": None}
AGENT_KEY_FILE = DATA / "agent.key"
AGENT_KEY = None                   # bearer key for agent managers; lives in agent.key (0600, gitignored)
BEACON_KEY_FILE = DATA / "beacon.key"
BEACON_KEY = None                  # push-only key for other machines: may only report status and git, never control
BRAIN_KEY_FILE = DATA / "brain.key"
BRAIN_KEY = None                   # the manager-brain runner's key: may watch and act as ctl-..., never start work or speak as an assistant
BEACON_STRICT = DATA / "beacon.strict"   # present: the shared beacon key is refused; each machine must use its own (beacon_key_for)
BRAIN_STRICT = DATA / "brain.strict"     # present: ctl-... names are refused on the agent key (brains must use brain.key)
BRAIN_POSTS = ("/api/agent/claim", "/api/agent/heartbeat", "/api/agent/release", "/api/agent/runner", "/api/agent/act")


KEYS = computers.Keys(DATA / "removed.json")     # how often each computer was removed: an older key of it never works again


def beacon_key_for(machine, master=None):
    """A machine's own reporter key: m1.<machine>.<hmac of the name under the hub's beacon key>. It only works for that machine, until it is removed."""
    master, n = master if master is not None else BEACON_KEY, KEYS.number(machine)
    mac = hmac.new(master.encode(), b"beacon:" + machine.encode() + (b"\0%d" % n if n else b""), "sha256").hexdigest()[:40]
    return f"m1.{machine}.{mac}"


def beacon_machine_of(tok, master=None):
    """The machine a per-machine key belongs to, or None if it isn't a valid one."""
    master = master if master is not None else BEACON_KEY
    if KEYS.broken or not master or not tok.startswith("m1.") or tok.count(".") < 2:
        return None
    machine = tok[3:tok.rindex(".")]
    if not beacon.NAME_RE.match(machine):
        return None
    try:
        same = hmac.compare_digest(tok.encode(), beacon_key_for(machine, master).encode())
    except (TypeError, ValueError):
        same = False
    return machine if same else None
MACHINES = {}                      # machine -> {"t": epoch, "data": cleaned beacon payload}
MACH_LOCK = threading.RLock()      # guards MACHINES itself; never held across network or herdr calls


def machines_items():
    """A snapshot of MACHINES as (name, record) pairs, safe to iterate while reporters update."""
    with MACH_LOCK:
        return list(MACHINES.items())
STALE_S = 120                      # a machine silent this long is shown as stale
DISC_LOCAL = {"t": 0.0, "data": []}   # OpenCode terminals on this computer that herdr does not track (cached)
COMMANDS = {}                      # machine -> [command dicts waiting to be picked up by that machine's beacon]
PENDING = {}                       # command id -> {"event": Event, "ok": bool|None, "result": str}
CMD_LOCK = threading.Lock()
CMD_READY = {}                     # machine -> Event set when a command is queued (wakes the reporter's long-poll)
CMD_LONGPOLL_MAX = 30
APP_WAIT_MAX = 25                  # how long the app's request for changes is held
APP_SYNC_SLOTS = threading.BoundedSemaphore(32)   # long-polls held at once; more get the current state at once
CMD_WAIT_S = 10                    # how long a human click waits for the remote machine to report back
CMD_QUEUE_MAX = 32                 # queued commands kept per machine; the oldest are dropped (and their waiters told) beyond this
CMD_ARGS_MAX = 200_000             # serialized args size cap for one remote command
REMOTE_OPS = ("send_prompt", "send_keys", "send_text", "permission", "close_pane", "focus_terminal", "rename_session", "end_agent", "force_end_agent")
GIT_VIEW_OPS = ("git_show", "git_diff")
GIT_MAX_REPOS = 40                 # per computer: enough for a machine with many projects, newest first
AUTH_ON = False                    # password login; off for plain loopback use
LOCAL_TRUSTED = False              # a loopback listener runs beside a network bind and skips the password (this computer only)
AUTH_RECORD = None
SESSIONS = auth.Sessions()
DEVICES = auth.Devices()           # phones and tablets signed in with the app
NAMED = appsync.Named()
GROUPS = groups.Groups()
SHARED = appsync.Shared()          # what those devices keep the same: read, hidden, half-written messages
LIMITER = auth.LoginLimiter()
JOIN_LIMIT, JOIN_LOCK = auth.LoginLimiter(), threading.Lock()
JOIN_REPLAY, JOIN_REPEAT_S = {}, 120             # code hash -> name, address, until: the same lost answer for two minutes after a code was used
DOOR = joining.Door(lambda: SHARED.touch())      # computers that ask to join; only a signed-in person can open it or allow one
BOUND = ["127.0.0.1", 8787]             # where this hub listens
from urllib.parse import parse_qs as _pq  # noqa: E402
AUDIT_FILE = DATA / "actions.log"
BOX_FILE = DATA / "box.json"
AUDIT_MAX = 1_000_000                # bytes; the oldest half is dropped when it grows past this
HISTORY_FILE = DATA / "history.json"
HIST_SAMPLE_S = 5      # one dot per sample
HIST_LEN = 36          # dots kept per pane (3 minutes)
HIST = {}              # pane_id -> [status, ...]
HIST_LOCK = threading.Lock()
SINCE = {}             # pane_id -> [status, epoch_seconds_when_it_entered_that_status]
PANE_SESSIONS = {}     # pane_id -> OpenCode session id, refreshed by sample_loop
OC_DB = Path.home() / ".local/share/opencode/opencode.db"
SESS_CACHE = {"t": 0.0, "data": None}
ACTIVITY_FILE = DATA / "activity.json"
ACTIVITY_MAX = 300
ACTIVITY = []          # state-change events, oldest first: {seq, t, pane, agent, workspace, title, from, to}
ACT_SEQ = [0]          # last assigned event number
TOKEN = secrets.token_urlsafe(24)  # per-run; injected into the page, required on POST
ID_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,64}$")
KINDS = set(kinds.ALL)
KEY_RE = re.compile(r"^(?:[a-z0-9]|enter|tab|esc|backspace|left|right|up|down|f(?:[1-9]|1[0-2])|"
                    r"(?:ctrl|alt|shift)\+[a-z0-9]|minus|plus|backtick)$")
# Terminal UI chrome that is not "what the agent is doing" (OpenCode footer, borders, prompts).
CHROME_RE = re.compile(r"^\s*\d{1,2}:\d{2}\s?[AaPp][Mm]\s*$|ctrl\+[a-z]|esc interrupt|^\s*(Build|Plan)\b.*·|▣|Parent up|^\S+ \(\d+ of \d+\)|^\s*[~/][^ ]*\s+[\d.]+K?\s|Allow once|^\s*[$%>]\s*$")
LAST_CACHE = {}  # pane_id -> (screen key, lines)
POOL = ThreadPoolExecutor(max_workers=6)
SOURCES = {"visible", "recent", "recent-unwrapped", "detection"}


def atomic_write_text(path, text, mode=None):
    """Replace a file in one step with a uniquely named temporary beside it (no torn state, no temp collisions)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        if mode is not None:
            try:
                os.fchmod(fd, mode)
            except OSError:
                pass
        with os.fdopen(fd, "w") as f:
            f.write(text)
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, data, mode=None, **kw):
    atomic_write_text(path, json.dumps(data, **kw), mode=mode)


ACT_SEEN = {}                      # request id -> time: short replay window for idempotent actions (a retried /later task after a lost reply)
ACT_SEEN_LOCK = threading.Lock()
ACT_SEEN_TTL = 12 * 3600           # a phone may only find out much later that its message had arrived
ACT_BUSY = set()                   # request ids being carried out right now
ACT_SEEN_MAX = 512


def request_id_of(body):
    """An optional client request id for idempotent actions; plain bounded token or None."""
    if not isinstance(body, dict):
        return None
    rid = body.get("request_id")
    return rid if isinstance(rid, str) and re.match(r"^[A-Za-z0-9_.:-]{1,80}$", rid) else None


def action_seen(rid, now=None):
    if not rid:
        return False
    now = time.time() if now is None else now
    with ACT_SEEN_LOCK:
        for k, t in list(ACT_SEEN.items()):
            if now - t > ACT_SEEN_TTL:
                ACT_SEEN.pop(k, None)
        return rid in ACT_SEEN


def mark_action_seen(rid, now=None):
    if not rid:
        return
    now = time.time() if now is None else now
    with ACT_SEEN_LOCK:
        ACT_SEEN[rid] = now
        if len(ACT_SEEN) > ACT_SEEN_MAX:
            for k, _ in sorted(ACT_SEEN.items(), key=lambda kv: kv[1])[:len(ACT_SEEN) - ACT_SEEN_MAX]:
                ACT_SEEN.pop(k, None)


def claim_action(rid, wait=45):
    """True when this request may be carried out now (then release_action it), False when it already was. The same request
    sent again while the first is still on its way waits for that one."""
    end = time.monotonic() + wait
    while True:
        if action_seen(rid):
            return False
        with ACT_SEEN_LOCK:
            if rid in ACT_SEEN:
                return False
            if rid not in ACT_BUSY:
                ACT_BUSY.add(rid)
                return True
        if time.monotonic() > end:
            return False
        time.sleep(0.1)


def release_action(rid):
    with ACT_SEEN_LOCK:
        ACT_BUSY.discard(rid)


HEALTH_LOCK = threading.Lock()
HEALTH = {"started": time.time(), "tasks": {}, "loop_errors": {}}
HEALTH_MAX_AGE = {"sample": 45, "watch": 180, "loops": 90, "blocked": 180, "unread": 180, "stuck": 900, "check_back": 1500, "limits": 180, "finished": 30, "ideas": 180, "ideas_daily": 90100}


def health_record(name, ok, error=None, now=None):
    """Remember the last run, last success and consecutive failures of a background task."""
    now = time.time() if now is None else now
    with HEALTH_LOCK:
        r = HEALTH["tasks"].setdefault(name, {"last_t": 0.0, "last_ok_t": 0.0, "ok": None, "failures": 0, "last_error": None})
        r["last_t"] = now
        if ok:
            r["ok"], r["last_ok_t"], r["failures"], r["last_error"] = True, now, 0, None
        else:
            r["ok"] = False
            r["failures"] += 1
            r["last_error"] = str(error)[:200] if error else "failed"
        return dict(r)


def health_snapshot(now=None):
    now = time.time() if now is None else now
    with HEALTH_LOCK:
        tasks, loop_errors = {k: dict(v) for k, v in HEALTH["tasks"].items()}, dict(HEALTH["loop_errors"])
    problems = []
    for name, rec in tasks.items():
        limit = HEALTH_MAX_AGE.get(name, 300)
        if now - rec["last_t"] > limit:
            problems.append(f"{name} has not run for {int(now - rec['last_t'])}s")
        if rec["ok"] is False:
            problems.append(f"{name} last run failed: {rec.get('last_error') or 'failed'}")
        rec["age"] = round(now - rec["last_t"], 1)
    return {"ok": not problems, "problems": problems, "uptime": round(now - HEALTH["started"], 1),
            "now": now, "tasks": tasks, "loop_errors": loop_errors}


def herdr(*args, timeout=15):
    """Run the herdr CLI (no shell) and return (ok, parsed-json-or-text)."""
    try:
        p = herdr_cli.run(*args, timeout=timeout)
    except FileNotFoundError:
        return False, "herdr not found on PATH"
    except subprocess.TimeoutExpired:
        return False, "herdr timed out"
    out = (p.stdout or "").strip()
    try:
        data = json.loads(out)
    except ValueError:
        data = out or (p.stderr or "").strip()
    if args[:2] == ("api", "snapshot") and p.returncode == 0:
        try:
            beacon.mark_waiting(data["result"]["snapshot"])
        except (KeyError, TypeError):
            pass
    return p.returncode == 0, data


def herdr_screen(pane, timeout=8):
    """What a pane shows right now, exactly as herdr prints it (with colour codes; not stripped, so the first line keeps its indent), or None."""
    for extra in (("--ansi",), ()):
        try:
            p = herdr_cli.run("pane", "read", pane, "--source", "visible", "--lines", "60", *extra, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if p.returncode == 0:
            return p.stdout
    return None


BORDER_RE = re.compile(r"[┃╹▀▄█│╭╮╰╯─━┏┓┗┛■⬝↳⠀-⣿]")
TAIL_LINES = 14


def tail_lines(text, n=None):
    """Last lines that look like agent output: borders stripped, terminal chrome dropped."""
    out = []
    for raw in text.splitlines():
        line = BORDER_RE.sub(" ", raw).rstrip()
        if line.strip() and re.search(r"[A-Za-z0-9]", line) and not CHROME_RE.search(line) and not CHROME_RE.search(raw) \
                and not (spinup.LABEL and spinup.LABEL in raw):          # OpenCode names the model service under its input box
            out.append(line[:200])
    return textwrap.dedent("\n".join(out[-(n or TAIL_LINES):])).splitlines()


ANSI_RE = re.compile(r"\x1b\[([0-9;]*)m")
import prompts as prompts_mod  # noqa: E402
from prompts import (OPTION_NAMES, parse_opencode_prompt, classify_claude, parse_claude_prompt, parse_prompt,  # noqa: E402,F401
                     keys_for_choice, CLAUDE_Q_RE, CLAUDE_OPT_RE, CLAUDE_RULE_RE)


def read_prompt(pane):
    if (local_pane(pane) or {}).get("agent", "claude") not in kinds.FULL:       # another tool's screen: what looks like Allow could mean anything
        return None
    ok1, plain = herdr("pane", "read", pane, "--source", "visible", "--lines", "40", timeout=8)
    ok2, ansi = herdr("pane", "read", pane, "--source", "visible", "--lines", "40", "--ansi", timeout=8)
    if not (ok1 and ok2 and isinstance(plain, str) and isinstance(ansi, str)):
        return None
    return parse_prompt(plain, ansi, lambda: beacon.codex_waiting(pane))


def pane_last(p):
    pid, key = p["pane_id"], beacon.screen_key(p, p.get("agent_status"), time.time())
    hit = LAST_CACHE.get(pid)
    if hit and hit[0] == key:
        return pid, hit[1]
    ok, d = herdr("pane", "read", pid, "--source", "recent-unwrapped", "--lines", "60", timeout=8)
    lines = tail_lines(d) if ok and isinstance(d, str) else []
    LAST_CACHE[pid] = (key, lines)
    return pid, lines


def load_history():
    """Resume the dot trails after a restart, unless the file is stale (pane ids may have been reused)."""
    try:
        if time.time() - HISTORY_FILE.stat().st_mtime < 600:
            data = json.loads(HISTORY_FILE.read_text())
            hist = data.get("hist", data) if isinstance(data, dict) else {}   # older files were just the trails
            HIST.update({k: v[-HIST_LEN:] for k, v in hist.items() if isinstance(v, list)})
            for k, v in (data.get("since") or {}).items():
                if isinstance(v, list) and len(v) == 2:
                    SINCE[k] = v
            for m, rows in (data.get("remote") or {}).items():
                REMOTE_SINCE[m] = {k: v for k, v in rows.items() if isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v[1:])}
    except (OSError, ValueError, AttributeError):
        pass


def sample_loop():
    """Record every pane's state on a fixed tick, so trails keep filling while no page is open."""
    while True:
        try:
            ok, d = herdr("api", "snapshot", timeout=10)
            sample_ok = bool(ok and isinstance(d, dict))
            if sample_ok:
                snap = ((d.get("result") or {}).get("snapshot") or {}) if isinstance(d, dict) else {}
                panes = snap.get("panes") if isinstance(snap.get("panes"), list) else []
                panes = [p for p in panes if isinstance(p, dict) and isinstance(p.get("pane_id"), str)]
                try:
                    open_sessions = opencode_scan.pane_sessions([p for p in panes if p.get("agent") == "opencode"], db=OC_DB)
                except Exception:
                    open_sessions = {}
                snapshot_workspaces = snap.get("workspaces") if isinstance(snap.get("workspaces"), list) else []
                with HIST_LOCK:
                    live = {p["pane_id"] for p in panes}
                    for k in [k for k in HIST if k not in live]:
                        del HIST[k]
                    now = time.time()
                    prev = {k: v[0] for k, v in SINCE.items()}
                    evs = activity_events(prev, panes, snapshot_workspaces, now)
                    record_activity(evs)
                    auto_idle_tick(panes, evs, now)            # quiet timer for the displays (5 minutes, see MANAGER.md)
                    try:
                        alert_events(evs)
                    except Exception:                              # an alert error must not stop the trail sampler
                        pass
                    for k in [k for k in SINCE if k not in live]:
                        del SINCE[k]
                    for p in panes:
                        st = p.get("agent_status") or "unknown"
                        a = HIST.setdefault(p["pane_id"], [])
                        a.append(st)
                        del a[:-HIST_LEN]
                        if SINCE.get(p["pane_id"], [None])[0] != st:
                            SINCE[p["pane_id"]] = [st, now]
                        sid = (p.get("agent_session") or {}).get("value")
                        if not sid and p.get("agent") == "opencode":
                            sid = open_sessions.get(p["pane_id"])
                        if sid:
                            PANE_SESSIONS[p["pane_id"]] = sid
                        else:
                            PANE_SESSIONS.pop(p["pane_id"], None)
                    trail = json.dumps({"hist": HIST, "since": SINCE, "remote": dict(REMOTE_SINCE)})
                try:
                    atomic_write_text(HISTORY_FILE, trail)
                except OSError:
                    pass
            health_record("sample", sample_ok, None if sample_ok else "herdr snapshot failed")
        except Exception as e:                                  # the sampler must never die on one bad snapshot or disk error
            health_record("sample", False, e)
        time.sleep(HIST_SAMPLE_S)


HOME = Path.home().resolve()
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")


def home_dir(p):
    """Resolve a user-supplied directory; it must exist and live under the home directory."""
    q = Path(os.path.expanduser(str(p or "~"))).resolve()
    if q != HOME and HOME not in q.parents:
        raise ValueError("folder must be inside your home directory")
    if not q.is_dir():
        raise ValueError(f"not a folder: {q}")
    return q


def list_dirs(path, hidden=False):
    d = home_dir(path)
    names = []
    try:
        for e in os.scandir(d):
            if e.is_dir(follow_symlinks=False) and (hidden or not e.name.startswith(".")):
                names.append(e.name)
    except OSError as e:
        raise ValueError(str(e))
    names.sort(key=str.lower)
    return {"path": str(d), "home": str(HOME), "parent": str(d.parent) if d != HOME else None, "dirs": names[:300]}


AGENTS_TEMPLATE = """# {name}

Guidance for coding agents working in this repo.

## Goals
- (what this project is for)

## Conventions
- (language, style, test command)

## Rules
- Ask before deleting files or adding dependencies.
"""


def new_project(a):
    """Create a project folder (never overwrites), optional git/README/AGENTS.md, then open a workspace."""
    name = str(a.get("name", "")).strip()
    if not NAME_RE.match(name) or name.endswith("."):
        raise ValueError("name: letters, numbers, space . _ - only (max 64, must start with a letter or number)")
    parent = home_dir(a.get("parent") or "~/Desktop")
    target = parent / name
    if target.exists():
        raise ValueError(f"{target} already exists; pick another name")
    count = int(a.get("count", 0))
    if not 0 <= count <= 6:
        raise ValueError("agents must be 0-6")
    notes = []
    target.mkdir()
    if a.get("readme"):
        (target / "README.md").write_text(f"# {name}\n")
    if a.get("agents_md"):
        (target / "AGENTS.md").write_text(AGENTS_TEMPLATE.format(name=name))
    if a.get("git"):
        if shutil.which("git"):
            p = subprocess.run(["git", "init", "-q"], cwd=target, capture_output=True, text=True, timeout=20)
            notes.append("git initialised" if p.returncode == 0 else f"git init failed: {p.stderr.strip()[:120]}")
        else:
            notes.append("git not found; skipped git init")
    label = (a.get("label") or name).strip()[:80]
    if count:
        r = spinup.spinup(str(target), count, a.get("model") or spinup.DEFAULT_MODEL, label)
        notes.append(f"{len(r['agents'])} OpenCode agent(s) on {r['model']}")
        ws = r["workspace"]
    else:
        ok, d = herdr("workspace", "create", "--cwd", str(target), "--label", label, "--no-focus")
        if not ok:
            raise ValueError(f"project created at {target} but workspace failed: {str(d)[:150]}")
        ws = d["result"]["workspace"]["workspace_id"]
        notes.append("terminal workspace opened")
    return {"path": str(target), "workspace": ws, "notes": notes}


def summarize_todos(rows):
    """Task-list progress from OpenCode's `todo` rows [(status, content, position), ...]."""
    rows = sorted(rows, key=lambda r: r[2])
    done = sum(1 for r in rows if r[0] == "completed")
    active = [r for r in rows if r[0] == "in_progress"]
    pending = sum(1 for r in rows if r[0] == "pending")
    total = done + len(active) + pending                 # cancelled/unknown items are not part of the plan
    if not total:
        return None
    return {"done": done, "active": len(active), "pending": pending, "total": total,
            "now": (active[0][1] or "")[:140] if active else ""}


def load_sessions(pane_sessions, max_children=12):
    """Real OpenCode session data for the panes' sessions and their subagent descendants.

    Read-only: opens opencode.db with mode=ro and never writes. Returns {} if OpenCode isn't
    installed, the DB is missing/locked, or its schema differs.
    """
    ids = set(pane_sessions.values())
    if not ids or not OC_DB.exists():
        return {}
    cols = "id,parent_id,title,model,cost,tokens_input,tokens_output,tokens_reasoning,tokens_cache_read,time_created,time_updated,time_archived"
    rows, frontier, seen = {}, set(ids), set()
    try:
        con = sqlite3.connect(f"file:{OC_DB}?mode=ro", uri=True, timeout=1.5)
        con.row_factory = sqlite3.Row
        have = {r[0] for r in con.execute("select name from sqlite_master where name in ('session','session_v2')")}
        tbl = "session" if "session" in have or "session_v2" not in have else "session_v2"     # newer OpenCode versions only have session_v2
        try:
            for _ in range(3):                       # panes' sessions, children, grandchildren
                frontier -= seen
                if not frontier or len(rows) > 300:
                    break
                seen |= frontier
                q = ",".join("?" * len(frontier))
                got = con.execute(f"select {cols} from {tbl} where id in ({q}) or parent_id in ({q}) "
                                  f"order by time_updated desc", [*frontier, *frontier]).fetchall()
                frontier = set()
                for r in got:
                    if r["id"] not in rows:
                        rows[r["id"]] = r
                        frontier.add(r["id"])
            todos = {}
            try:                                     # older OpenCode versions have no todo table: progress is then just absent
                q = ",".join("?" * len(rows))
                for r in con.execute(f"select session_id,status,content,position from todo where session_id in ({q})", list(rows)):
                    todos.setdefault(r["session_id"], []).append((r["status"], r["content"], r["position"]))
            except sqlite3.Error:
                todos = {}
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    out, kids = {}, {}
    for sid, r in rows.items():      # keep only the newest few children per parent
        if r["parent_id"]:
            kids.setdefault(r["parent_id"], []).append(sid)
    drop = {sid for lst in kids.values() for sid in lst[max_children:]}
    for sid, r in rows.items():
        if sid in drop:
            continue
        try:
            model = json.loads(r["model"] or "{}").get("id")
        except ValueError:
            model = None
        out[sid] = {
            "parent": r["parent_id"], "title": r["title"], "model": model, "cost": r["cost"],
            "tokens": {"in": r["tokens_input"], "out": r["tokens_output"], "reasoning": r["tokens_reasoning"], "cache": r["tokens_cache_read"]},
            "created": r["time_created"], "updated": r["time_updated"], "archived": bool(r["time_archived"]),
            "todos": summarize_todos(todos.get(sid, [])),
        }
    return out


SECRET_RES = [
    re.compile(r"(?i)\b((?:[a-z0-9_]*(?:api[_-]?key|token|secret|passw(?:or)?d|credential)[a-z0-9_]*)\s*[=:]\s*)(\S+)"),
    re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{12,})"),
    re.compile(r"\b(sk-|ghp_|gho_|xox[bap]-|AKIA)([A-Za-z0-9_-]{10,})"),
    re.compile(r"""(?i)(["'][a-z0-9_-]*(?:api[_-]?key|token|secret|passw(?:or)?d|credential)[a-z0-9_-]*["']\s*:\s*["'])([^"'\n]+)"""),
]
HEXKEY_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")


def redact(text):
    """Mask things that look like credentials. Not a guarantee: history shows no tool OUTPUT at all, this is a second net."""
    if not text:
        return text
    for r in SECRET_RES:
        text = r.sub(lambda m: m.group(1) + "<redacted>", text)
    return HEXKEY_RE.sub("<redacted>", text)


def load_conversation(session_id, before=None, limit=30, turn=False):
    """One page of a session's conversation from OpenCode's database, oldest to newest.

    Read-only. Returns text, reasoning, and tool-call labels; never tool output. {} if unavailable.
    """
    return opencode_scan.conversation(session_id, before, limit, db=OC_DB, turn=turn)


def activity_events(prev, panes, workspaces, now):
    """Events for panes whose agent status changed since `prev` ({pane_id: status}).

    Panes seen for the first time, and moves to or from 'unknown' (plain shells, undetected agents),
    are not events: they are noise rather than something an agent did.
    """
    names = {w["workspace_id"]: w.get("label", w["workspace_id"]) for w in workspaces}
    out = []
    for p in panes:
        old, new = prev.get(p["pane_id"]), p.get("agent_status") or "unknown"
        if old is None or old == new or "unknown" in (old, new):
            continue
        out.append({"t": now, "pane": p["pane_id"], "agent": p.get("agent") or "pane",
                    "workspace": names.get(p.get("workspace_id"), ""),
                    "title": (p.get("terminal_title_stripped") or p.get("terminal_title") or "")[:120],
                    "from": old, "to": new})
    return out


def record_activity(events):
    """Append events to the ring buffer and persist it. Caller holds HIST_LOCK."""
    for e in events:
        ACT_SEQ[0] += 1
        ACTIVITY.append({"seq": ACT_SEQ[0], **e})
    del ACTIVITY[:-ACTIVITY_MAX]
    if events:
        try:
            atomic_write_json(ACTIVITY_FILE, ACTIVITY)
        except OSError:
            pass


def load_activity():
    try:
        data = json.loads(ACTIVITY_FILE.read_text())
        if isinstance(data, list):
            ACTIVITY[:] = [e for e in data if isinstance(e, dict) and "seq" in e][-ACTIVITY_MAX:]
            ACT_SEQ[0] = max((e["seq"] for e in ACTIVITY), default=0)
    except (OSError, ValueError):
        pass


def since_for(panes, since, now):
    """Seconds-since-epoch each pane entered its *current* status. The sampler only runs every few
    seconds, so if the live status differs from what it last recorded, the change is brand new: say now."""
    out = {}
    for p in panes:
        rec = since.get(p["pane_id"])
        out[p["pane_id"]] = rec[1] if rec and rec[0] == (p.get("agent_status") or "unknown") else now
    return out


BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,80}$")


def need_branch(v, what="branch"):
    """A conservative git ref name: no leading dash (option injection), '..', '@{', trailing '/', '.', '.lock'."""
    if (not isinstance(v, str) or not BRANCH_RE.match(v) or ".." in v or v.endswith(("/", ".", ".lock"))
            or "//" in v or "/." in v):
        raise ValueError(f"{what}: letters, numbers and . _ - / only (no '..', must not start with '-' or '.')")
    return v


def pane_statuses():
    """{pane_id: agent_status} from herdr, or None if herdr can't be asked."""
    ok, d = herdr("api", "snapshot")
    if not ok or not isinstance(d, dict):
        return None
    return {p["pane_id"]: p.get("agent_status") or "unknown" for p in d["result"]["snapshot"]["panes"]}


def blocked_guard(panes, statuses):
    """Typing text + Enter into a pane that is waiting on a permission prompt would press Enter on the
    highlighted option (often "Allow once"). Return the panes where that would happen."""
    return [p for p in panes if (statuses or {}).get(p) == "blocked"]


LOGIN_SLOTS = threading.Semaphore(1)
STOP_KEYS = {"esc", "ctrl+c"}   # the only keys a broadcast sends to a pane waiting on a permission prompt (they decline or stop)


def broadcast(args, statuses=None, runner=None):
    """Send one message (or one set of keys) to many panes. Blocked panes are skipped for text, because
    Enter there would approve a request nobody looked at."""
    panes = args.get("panes")
    if not isinstance(panes, list) or not 1 <= len(panes) <= 30:
        raise ValueError("choose between 1 and 30 panes")
    panes = [need_id(p) for p in dict.fromkeys(panes)]
    runner = runner or herdr
    statuses = statuses if statuses is not None else pane_statuses()
    if statuses is None:
        raise ValueError("herdr is not reachable")
    keys = args.get("keys")
    if keys is not None:
        if not isinstance(keys, list) or not 1 <= len(keys) <= 12 or not all(isinstance(k, str) and KEY_RE.match(k) for k in keys):
            raise ValueError("bad key")
    else:
        need_text(args.get("text"))
    sent, skipped = [], []
    for p in panes:
        if p not in statuses:
            skipped.append({"pane": p, "reason": "no longer exists"})
        elif statuses[p] == "blocked" and (keys is None or not all(k in STOP_KEYS for k in keys)):
            skipped.append({"pane": p, "reason": "waiting on a permission prompt: answer it first"})   # Enter, y, 1 there would approve it
        else:
            argv = ["pane", "send-keys", p, *keys] if keys is not None else ["pane", "run", p, args["text"]]
            ok, d = runner(*argv)
            (sent if ok else skipped).append(p if ok else {"pane": p, "reason": str(d)[:120]})
    return {"sent": sent, "skipped": skipped}


def worktree_create(a, runner=None, starter=None):
    """New git worktree + workspace for a branch (herdr puts it under ~/.herdr/worktrees), optionally with OpenCode agents."""
    runner = runner or herdr
    argv = ["worktree", "create", "--workspace", need_id(a["workspace"]), "--branch", need_branch(a["branch"]), "--no-focus"]
    if a.get("base"):
        argv += ["--base", need_branch(a["base"], "base")]
    if a.get("label"):
        argv += ["--label", need_text(a["label"], 80)]
    count = int(a.get("count", 0))
    if not 0 <= count <= 6:
        raise ValueError("agents must be 0-6")
    ok, d = runner(*argv)                                   # never --trust-repository: that is the user's call, made in a terminal
    if not ok:
        raise ValueError(f"herdr refused: {str(d)[:200]}")
    res = d["result"]
    out = {"workspace": res["workspace"]["workspace_id"], "path": res["worktree"]["path"], "branch": res["worktree"]["branch"], "agents": []}
    if count:
        starter = starter or spinup.start_agents
        out["agents"] = starter(res["root_pane"]["pane_id"], res["worktree"]["path"], count,
                                a.get("model") or spinup.DEFAULT_MODEL, spinup.slug(a.get("label") or res["worktree"]["branch"]))
    return out


AUDIT_LOCK = threading.Lock()


def _audit_append(rec):
    """Append one JSON line, rotating the log atomically while holding the audit lock."""
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    with AUDIT_LOCK:
        try:
            if AUDIT_FILE.exists() and AUDIT_FILE.stat().st_size > AUDIT_MAX:
                raw = AUDIT_FILE.read_text(errors="replace")
                lines = raw.splitlines()
                kept = "\n".join(lines[len(lines) // 2:]) + ("\n" if lines[len(lines) // 2:] else "")
                atomic_write_text(AUDIT_FILE, kept)
            with AUDIT_FILE.open("a") as f:
                f.write(line)
        except OSError:
            pass


def audit(op, args, handler):
    """Append one line per action: who/what/when, never message text. For tracing "who approved that?"."""
    try:
        a = args if isinstance(args, dict) else {}
        rec = {"t": round(time.time(), 2), "op": op, "ip": handler.client_address[0],
               "ua": (handler.headers.get("User-Agent") or "")[:60], "ref": (handler.headers.get("Referer") or "")[:60]}
        if getattr(handler, "_actor", None):
            rec["actor"] = handler._actor
        dev = handler._device() if isinstance(handler, Handler) else None
        if dev:
            rec["device"] = dev["name"]                      # which phone it came from
        for k in ("pane", "workspace", "choice", "sig", "name", "kind", "branch", "model", "project", "rule"):
            if k in a and isinstance(a[k], (str, int)):
                rec[k] = str(a[k])[:60]
        if isinstance(a.get("panes"), list):
            rec["panes"] = [str(p)[:20] for p in a["panes"][:30]]
        if isinstance(a.get("text"), str):
            rec["text_len"] = len(a["text"])                 # the text itself is not logged
        if isinstance(a.get("keys"), list):
            rec["keys"] = [str(k)[:12] for k in a["keys"][:12]]
        _audit_append(rec)
    except OSError:
        pass
    if op != "display" and not getattr(handler, "_actor", None) and not str(getattr(handler, "path", "")).startswith("/api/agent/"):
        LAST_ACTIVE[0] = time.time()                       # a person acting resets the quiet timer (auto idle, see auto_idle_tick)
        display_wake()                                     # a person acting through God View: the desk displays wake up


def need_id(v):
    if not isinstance(v, str) or not ID_RE.match(v):
        raise ValueError("bad id")
    return v


def need_text(v, limit=20000):
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise ValueError("bad text")
    return v


def opt_cwd(a):
    return ["--cwd", os.path.expanduser(a["cwd"])] if a.get("cwd") else []


# op -> function(args) -> herdr argv. Strict whitelist; argv list, never a shell.
OPS = {
    "send_prompt": lambda a: ["pane", "run", need_id(a["pane"]), need_text(a["text"])],
    "send_text": lambda a: ["pane", "send-text", need_id(a["pane"]), need_text(a["text"])],
    "send_keys": lambda a: ["pane", "send-keys", need_id(a["pane"]), *[
        k if KEY_RE.match(k) else (_ for _ in ()).throw(ValueError("bad key")) for k in a["keys"][:12]]],
    "worktree_remove": lambda a: ["worktree", "remove", "--workspace", need_id(a["workspace"])],   # never --force
    "focus_pane": lambda a: ["pane", "focus", "--pane", need_id(a["pane"])],
    "rename_pane": lambda a: ["pane", "rename", need_id(a["pane"]), need_text(a["label"], 80)],
    "split_pane": lambda a: ["pane", "split", need_id(a["pane"]), "--direction",
                             "down" if a.get("direction") == "down" else "right", *opt_cwd(a), "--no-focus"],
    "close_pane": lambda a: ["pane", "close", need_id(a["pane"])],
    "workspace_create": lambda a: ["workspace", "create", *opt_cwd(a),
                                   *(["--label", need_text(a["label"], 80)] if a.get("label") else []), "--no-focus"],
    "workspace_rename": lambda a: ["workspace", "rename", need_id(a["workspace"]), need_text(a["label"], 80)],
    "workspace_close": lambda a: ["workspace", "close", need_id(a["workspace"])],
    "tab_create": lambda a: ["tab", "create", "--workspace", need_id(a["workspace"]), *opt_cwd(a),
                             *(["--label", need_text(a["label"], 80)] if a.get("label") else []), "--no-focus"],
    "tab_rename": lambda a: ["tab", "rename", need_id(a["tab"]), need_text(a["label"], 80)],
    "tab_close": lambda a: ["tab", "close", need_id(a["tab"])],
    "agent_start": lambda a: ["agent", "start", need_id(a["name"]), "--kind",
                              a["kind"] if a.get("kind") in KINDS else (_ for _ in ()).throw(ValueError("bad kind")),
                              "--pane", need_id(a["pane"])],
}


def _load_key(path):
    try:
        key = path.read_text().strip()
    except OSError:
        key = ""
    if len(key) < 32:
        key = secrets.token_urlsafe(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(key + "\n")
    return key


def load_agent_key():
    global AGENT_KEY, BEACON_KEY, BRAIN_KEY
    AGENT_KEY = _load_key(AGENT_KEY_FILE)
    BEACON_KEY = _load_key(BEACON_KEY_FILE)
    BRAIN_KEY = _load_key(BRAIN_KEY_FILE)


def herdr_missing(d):
    return isinstance(d, str) and "not found on PATH" in d


def empty_state():
    """A hub that has no herdr of its own (for example on a Linux server) still serves the God View: it just has no local panes."""
    return {"panes": [], "workspaces": [], "tabs": [], "layouts": [], "history": {}, "since": {}, "now": time.time(), "herdr": False}


def discovered_local():
    """OpenCode terminals on this computer that herdr does not track, cached for 10 s."""
    now = time.time()
    if now - DISC_LOCAL["t"] > 10:
        with HIST_LOCK:
            mapped = set(PANE_SESSIONS.values())
        data = []
        for fn in (lambda: opencode_scan.discover(mapped), agent_scan.discover):          # one tool failing never hides the others
            try:
                data += fn()
            except Exception:
                pass
        DISC_LOCAL.update(t=now, data=data)
    return DISC_LOCAL["data"]


REMOTE_SINCE = {}                       # machine -> {pane id: [state, when it began as its reporter says, when it really began]}


def keep_ages(machine, panes, now):
    """A reporter counts how long a session has been in its state from its own start, so after a restart every session looked just
    as old as the reporter. All of them beginning again at once is a restart, not news: then what was known before goes on."""
    old = REMOTE_SINCE.get(machine) or {}
    restarted = bool(panes) and all(p.get("since_s", 0) <= 2 for p in panes)
    new = {}
    for p in panes:
        own = began = now - p.get("since_s", 0)
        was = old.get(p["pane_id"])
        if was and was[0] == p["agent_status"] and was[2] < own and (restarted or abs(was[1] - own) <= 5):
            began = was[2]
            p["since_s"] = max(0, int(now - began))
        new[p["pane_id"]] = [p["agent_status"], own, began]
    REMOTE_SINCE[machine] = new


def remote_panes(now):
    """Agents reported by other machines (and OpenCode terminals found outside herdr), shaped like local panes.
    Ids are 'machine/pane' so they never collide. Returns (panes, last, since, labels, sessions, pane_sessions)."""
    panes, last, since, labels, sessions, psess = [], {}, {}, {}, {}, {}

    def add_disc(items, prefix, name, have=()):
        for x in items:
            if x.get("session") and x["session"] in have:
                continue                  # that session already shows as a pane: one agent, one row
            pid, wid = f"{prefix}{x['id']}", f"{prefix}discovered"
            panes.append({"pane_id": pid, "workspace_id": wid, "agent": x.get("tool", "opencode"), "cwd": x["cwd"], "discovered": True,
                          "agent_status": x["status"], "terminal_title_stripped": x["title"], "remote": bool(name), "machine": name})
            sessions[pid], psess[pid] = {"title": x["title"], "model": x.get("model"), "parent": None, "updated": x.get("updated") or 0,
                                         "tokens": {"in": x.get("tokens", 0), "out": 0, "reasoning": 0}}, pid
            labels[wid] = f"{name} / discovered" if name else "discovered (outside herdr)"

    with HIST_LOCK:
        local_have = set(PANE_SESSIONS.values())
    add_disc(discovered_local(), "", None, local_have)
    for name, rec in sorted(machines_items()):
        d, stale = rec["data"], now - rec["t"] > STALE_S
        wl = {w["workspace_id"]: w["label"] for w in d["workspaces"]}
        for p in d["panes"]:
            pid, wid = f"{name}/{p['pane_id']}", f"{name}/{p['workspace_id']}"
            panes.append({"pane_id": pid, "workspace_id": wid, "agent": p["agent"], "cwd": p["cwd"],
                          "agent_status": "unknown" if stale else p["agent_status"],
                          "terminal_title_stripped": p["title"], "remote": True, "machine": name, "control": d["control"]})
            last[pid] = p["last_lines"]
            since[pid] = rec["t"] - p["since_s"]
            labels[wid] = f"{name} / {wl.get(p['workspace_id']) or p['workspace_id']}"
            if p.get("session"):
                s = p["session"]
                sessions[pid], psess[pid] = {"title": s["title"], "model": s["model"], "parent": None, "updated": s["updated"],
                                             "tokens": {"in": s["tokens"], "out": 0, "reasoning": 0}, "subagents": s["subagents"]}, pid
        add_disc(d["discovered"], f"{name}/", name, {p.get("session_id") for p in d["panes"] if p.get("session_id")})
    return panes, last, since, labels, sessions, psess


def remote_prompts():
    """Permission prompts waiting on agents of control-enabled machines that are reporting right now, keyed 'machine/pane'."""
    now, out = time.time(), {}
    for name, rec in machines_items():
        if not rec["data"]["control"] or now - rec["t"] > STALE_S:
            continue
        for p in rec["data"]["panes"]:
            if p["agent_status"] == "blocked" and p.get("prompt"):
                out[f"{name}/{p['pane_id']}"] = dict(p["prompt"], remote=True)
    return out


def live_signature():
    """Every agent's state right now, for telling the app about a change. None when this computer's herdr didn't answer."""
    ok, d = herdr("api", "snapshot", timeout=5)
    if not ok and not herdr_missing(d):
        return None
    now = time.time()
    snap = d["result"]["snapshot"] if ok else {}
    here = appsync.signature(snap.get("panes"), names=snap.get("workspaces")) if ok else ()
    return here, tuple((name, now - rec["t"] <= STALE_S, appsync.signature(rec["data"].get("panes"), names=rec["data"].get("workspaces"))) for name, rec in sorted(machines_items())), \
        appsync.signature([], remote_prompts())


LIVE = appsync.Live(live_signature, SHARED)
LATER = later.Later()               # tasks the app queued for busy sessions
ALERTS = alerts.Alerts(DATA / "alerts.json")
ALERTS.relay = lambda machine, title, text: remote_op(machine, "notify_text", {"text": f"{title}: {text}"}, wait=70)
PUSH = webpush.WebPush(DATA / "push.json")
APNS = apns.Apns(DATA / "apns.json", relay=apns.Relay(DATA / "relay.json"))


class AppPhones:
    """The phones signed in with the app, for webpush.py to send to beside the browsers."""

    def targets(self, event=None):
        """Phones that want this event, or every phone with notifications on."""
        return [t for t in DEVICES.push_targets(time.time()) if event is None or event in self.events(t[1])] if AUTH_ON else []

    @staticmethod
    def events(target):
        got = target.get("events")
        return webpush.validate_events(got if isinstance(got, list) else webpush.APP_DEFAULT_EVENTS)

    @staticmethod
    def front():
        return FRONT.devices(time.time()) if AUTH_ON else set()

    def send(self, phone, payload, ttl, urgency):
        sid = chat_of(payload.get("pane"))                 # a reply typed in the alert goes to the chat it was about, or nowhere
        return APNS.send(phone[1], {**payload, "session": sid} if sid else payload, ttl, urgency)

    def gone(self, phone):
        try:
            DEVICES.drop_push(*phone)
        except OSError:                                    # forgotten for now; Apple will say so again after a restart
            pass


FRONT = appsync.Front()
PUSH.apps = AppPhones()
PVE = proxmox.Proxmox(DATA / "proxmox.json")


def notify_alert(event, key, name="", workspace="", detail="", machine="", force=False, generic="", pane="", url=""):
    """Send one alert event to the configured channels: phone Web Push goes at once, legacy text/ntfy keeps its
    own event choices and delayed blocked fallback. Both use the same event names and quiet-period limits."""
    sent = False
    try:
        if PUSH.notify_event(event, key, name=name, workspace=workspace, detail=detail, machine=machine,
                             force=force, generic=generic, pane=pane, url=url):
            sent = True
    except Exception:                                      # push must never hurt the hub or the other channel
        pass
    try:
        if ALERTS.notify(event, key, name=name, workspace=workspace, detail=detail, force=force, generic=generic):
            sent = True
    except Exception:                                      # a failed legacy alert must never hurt the hub
        pass
    return sent


TEXT_AFTER_S = 180              # an agent waiting on you is texted only if it is STILL waiting this long: at the desk you answer first (God View notifies at once)
BLOCKED_SINCE = {}              # pane id (local, or machine/pane) -> {"t", "name", "workspace", "sent"}
BLOCKED_LOCK = threading.Lock()
FINISH_AFTER_S = 6              # an agent often stops for a moment and carries on: only work that stays finished this long is news
FINISH_MIN_S = 10               # and only if it worked at least this long
WORKING_SINCE = {}              # agent id -> when this stretch of work began, across short stops
FINISHING = {}                  # agent id -> {"t", "name", "workspace", "machine"}: just finished, not announced yet
FINISH_LOCK = threading.Lock()


STATE_LOG = {}            # session id ("machine/pane", or a hub pane) -> [[t, from, to], ...] over the last few hours: gv's timeline strips
STATE_EVENTS = []         # the latest changes, newest last: gv's "recent" list
STATE_KEEP_S, STATE_LOCK, STATE_SAVED = 3 * 3600, threading.Lock(), [0.0]
STATE_FILE = Path(os.path.expanduser("~/.cache/herdr-web/states.json"))
HEAT, HEAT_OPEN, HEAT_EV = {}, {}, {}   # HEAT_EV: hour -> [finished, needed you]
HEAT_SEEN = set()          # hour index (unix s // 3600, as str) -> agent-seconds working; session -> when it started working
HEAT_KEEP_H, HEAT_OPEN_MAX = 8 * 24, 6 * 3600


def add_heat(start, end, heat=None):
    """Spread a working stretch over the hours it covered."""
    heat = HEAT if heat is None else heat
    end = min(end, start + HEAT_OPEN_MAX)       # a session that vanished mid-work doesn't count forever
    t = start
    while t < end:
        h = int(t // 3600)
        nxt = min(end, (h + 1) * 3600)
        heat[str(h)] = round(heat.get(str(h), 0) + (nxt - t), 1)
        t = nxt


def heat_view(now=None):
    now = now if now is not None else time.time()
    with STATE_LOCK:
        out = dict(HEAT)
        for start in HEAT_OPEN.values():
            add_heat(start, now, out)
    return out


def note_states(events, machine="", now=None):
    now = now if now is not None else time.time()
    changed = False
    with STATE_LOCK:
        for e in events:
            frm, to = e.get("from"), e.get("to")
            if to is None or frm == to or to == "unknown":
                continue
            key = f"{machine}/{e.get('pane')}" if machine else str(e.get("pane"))
            log = STATE_LOG.setdefault(key, [])
            log.append([now, frm, to])
            old = [i for i, x in enumerate(log) if x[0] < now - STATE_KEEP_S]
            if len(old) > 1:
                del log[:old[-1]]                                  # keep one older change: it says what the strip starts as
            STATE_EVENTS.append({"t": now, "id": key, "title": str(e.get("title") or "")[:80], "from": frm, "to": to})
            ev = HEAT_EV.setdefault(str(int(now // 3600)), [0, 0])
            if to in ("idle", "done") and frm == "working":
                ev[0] += 1
            elif to == "blocked":
                ev[1] += 1
            if to == "working":
                HEAT_OPEN.setdefault(key, now)
            elif key in HEAT_OPEN:
                add_heat(HEAT_OPEN.pop(key), now)
            changed = True
        del STATE_EVENTS[:-80]
        for k in [k for k, v in STATE_LOG.items() if v and v[-1][0] < now - STATE_KEEP_S - 3600]:
            del STATE_LOG[k]
        for k in [k for k, v in HEAT_OPEN.items() if v < now - 2 * HEAT_OPEN_MAX]:
            del HEAT_OPEN[k]
        for h in [h for h in HEAT if int(h) < now // 3600 - HEAT_KEEP_H]:
            del HEAT[h]
        for h in [h for h in HEAT_EV if int(h) < now // 3600 - HEAT_KEEP_H]:
            del HEAT_EV[h]
        if changed and now - STATE_SAVED[0] > 15:
            STATE_SAVED[0] = now
            try:
                atomic_write_json(STATE_FILE, {"log": STATE_LOG, "events": STATE_EVENTS, "heat": HEAT, "heat_open": HEAT_OPEN, "heat_ev": HEAT_EV})
            except OSError:
                pass


def load_states():
    try:
        d = json.loads(STATE_FILE.read_text())
        STATE_LOG.update({k: v for k, v in (d.get("log") or {}).items() if isinstance(v, list)})
        STATE_EVENTS[:] = [e for e in d.get("events") or [] if isinstance(e, dict)][-80:]
        HEAT.update({str(k): float(v) for k, v in (d.get("heat") or {}).items()})
        HEAT_OPEN.update({str(k): float(v) for k, v in (d.get("heat_open") or {}).items()})
        HEAT_EV.update({str(k): [int(v[0]), int(v[1])] for k, v in (d.get("heat_ev") or {}).items()})
        fresh = not HEAT                                            # first time: start the week from the 3 h of changes already kept
        for key, log in STATE_LOG.items():
            for (t0, _, to), nxt in zip(log, log[1:] + [None]):
                if to == "working" and nxt and fresh:
                    add_heat(t0, nxt[0])
                elif to == "working" and not nxt:
                    HEAT_OPEN.setdefault(key, t0)                   # still working when the hub stopped: keep counting
    except (OSError, ValueError, AttributeError, TypeError):
        pass


def timeline_view(now=None):
    now = now if now is not None else time.time()
    with STATE_LOCK:
        view = {"now": now, "keep": STATE_KEEP_S, "log": {k: list(v) for k, v in STATE_LOG.items()}, "events": STATE_EVENTS[-40:]}
    view["heat"] = heat_view(now)
    with STATE_LOCK:
        view["heat_ev"] = {k: list(v) for k, v in HEAT_EV.items()}
    return view


def notes_for(pid, wait=8):
    """BACKLOG Now / newest PROGRESS for the folder a session works in: read on the machine it runs on."""
    machine, sep, pane = pid.partition("/")
    if not sep:
        machine, pane = "", pid
    if not beacon.ID_RE.match(pane):
        return 400, {"ok": False, "error": "bad pane id"}
    if not machine or machine == gitview.machine_name():
        ok, msg = beacon.read_notes(pane)
    else:
        rec = MACHINES.get(machine)
        if not rec or time.time() - rec["t"] > STALE_S:
            return 409, {"ok": False, "error": f"{machine} is not reporting right now"}
        cid = enqueue_command(machine, "read_notes", {"pane": pane})
        r, _ = await_command(cid, machine, wait)
        if r is None:
            return 504, {"ok": False, "error": "no answer"}
        ok, msg = r["ok"], r["result"]
    if not ok:
        return 400, {"ok": False, "error": msg}
    try:
        return 200, {"ok": True, "notes": json.loads(msg)}
    except ValueError:
        return 502, {"ok": False, "error": "unreadable answer"}


def alert_events(events, machine="", now=None):
    """Note agents that start or stop waiting on the person. Web Push goes out at once, once per wait; the text
    itself goes out from blocked_tick, once, only after TEXT_AFTER_S."""
    now = now if now is not None else time.time()
    display_machine = machine or gitview.machine_name()
    note_states(events, machine, now)
    note_finished(events, machine, display_machine, now)
    fresh = []
    with BLOCKED_LOCK:
        for e in events:
            key = f"{machine}/{e.get('pane')}" if machine else str(e.get("pane"))
            if e.get("to") == "blocked":
                if key not in BLOCKED_SINCE:
                    BLOCKED_SINCE[key] = {"t": now, "name": e.get("title") or "", "workspace": e.get("workspace") or "",
                                          "machine": display_machine, "sent": False}
                    fresh.append((key, dict(BLOCKED_SINCE[key])))
            elif e.get("to") is not None:
                BLOCKED_SINCE.pop(key, None)
    for key, rec in fresh:
        hold_alert("blocked", key, rec, now)
        try:
            PUSH.notify_blocked(key, name=rec["name"], workspace=rec["workspace"], machine=display_machine, now=now)
        except Exception:                                  # push must never hurt the hub
            pass


def note_finished(events, machine, display_machine, now):
    with FINISH_LOCK:
        for e in events:
            key, frm, to = f"{machine}/{e.get('pane')}" if machine else str(e.get("pane")), e.get("from"), e.get("to")
            if frm == to:
                continue
            if to in ("idle", "done") and frm == "working":
                FINISHING[key] = {"t": now, "name": e.get("title") or "", "workspace": e.get("workspace") or "", "machine": display_machine}
            else:                                          # carried on, asks something, was looked at (done -> idle), or is gone
                FINISHING.pop(key, None)
                if to == "working":
                    WORKING_SINCE.setdefault(key, now)
                elif to != "blocked":
                    WORKING_SINCE.pop(key, None)


def helpers_run(key):
    """Its helper agents still work, and it goes on when they are done: that isn't finished. A command may run for good, like a site, so it doesn't count."""
    return any(j["kind"] == "agent" for j in RUNNING.get(key) or ())


def finished_tick(now=None):
    """Announce work that stayed finished, unless someone has the agent open in the app or a loop is running it."""
    now = now if now is not None else time.time()
    with FINISH_LOCK:
        due = {k: r for k, r in FINISHING.items() if now - r["t"] >= FINISH_AFTER_S and not (helpers_run(k) and now - r["t"] < HELPERS_MOST_S)}
        since = {k: WORKING_SINCE.pop(k, None) for k in due}
        for k in due:
            del FINISHING[k]
    if not due:
        return
    opened = SHARED.view()["opened"]
    with LOOP_LOCK:
        looping = {f"{x['machine']}/{x['pane']}" if x["machine"] else x["pane"] for x in LOOPS.values() if x["state"] == "running"}
    for key, r in due.items():
        if since[key] is not None and r["t"] - since[key] < FINISH_MIN_S or opened.get(key, 0) >= r["t"] or key in looping or SHARED.is_snoozed(key, now):
            continue
        hold_alert("finished", key, r, now)
        PUSH.notify_event("finished", key, name=r["name"], workspace=r["workspace"], machine=r["machine"], now=now)


STUCK = {}                            # agent id -> {"kind", "why", "t", "fine"}: working, but maybe not getting anywhere (see stuck.py)
STUCK_LOOK = {}                       # agent id -> {"since", "at"}: when it began to work, and when it was last looked at
STUCK_EVERY_S, STUCK_AT_ONCE = 150, 4


def stuck_tick(now=None, rows=None, chat=None):
    """Look at a few of the agents that have been working for a while. Tells the person once each time one seems stuck, and only that."""
    now = now if now is not None else time.time()
    rows = rows if rows is not None else later_rows()
    for k in [k for k in STUCK_LOOK if (rows.get(k) or ("",))[0] != "working"]:
        STUCK_LOOK.pop(k, None)
        STUCK.pop(k, None)
    for k, r in rows.items():
        if r[0] == "working":
            STUCK_LOOK.setdefault(k, {"since": now, "at": 0.0})
    with LOOP_LOCK:
        looping = {f"{x['machine']}/{x['pane']}" if x["machine"] else x["pane"] for x in LOOPS.values() if x["state"] == "running"}
    due = sorted((k for k, v in STUCK_LOOK.items() if now - v["since"] >= stuck.AFTER_S and now - v["at"] >= STUCK_EVERY_S and k not in looping), key=lambda k: STUCK_LOOK[k]["at"])
    for key in due[:STUCK_AT_ONCE]:
        look = STUCK_LOOK.get(key)
        if look is None:
            continue
        look["at"] = now
        st, body = (chat or chat_view)({"pane": [key]})
        if st != 200 or not isinstance(body, dict):
            continue
        up = body.get("updated")
        found = stuck.look(body.get("messages"), now, up / 1000 if isinstance(up, (int, float)) else None, look["since"])
        old = STUCK.get(key)
        if not found:
            if old:
                STUCK.pop(key, None)
                SHARED.touch()
            continue
        if old:
            old.update(found)                              # the same trouble goes on: said once
            continue
        STUCK[key] = {**found, "t": now, "fine": False}
        SHARED.touch()
        if not SHARED.is_snoozed(key, now):
            machine, _, pid = key.rpartition("/")
            PUSH.notify_event("stuck", key, name=NAMED.view().get(key) or "", workspace=os.path.basename(rows[key][1]), machine=machine or gitview.machine_name(), now=now)


BACK = checkback.Back(DATA / "checkback.json", lambda d: atomic_write_json(DATA / "checkback.json", d))
BUDGETS = budgets.Budgets(DATA / "budgets.json", lambda d: atomic_write_json(DATA / "budgets.json", d))


def budget_stop(key, tool):
    """Esc, once (twice for OpenCode, which only then stops). Only while it works: Esc on a question would answer it."""
    machine, _, pane = key.rpartition("/")
    for i in range(2 if tool == "opencode" else 1):
        if i:
            time.sleep(0.5)
        if _pane_status(key) != "working":                    # re-checked before every Esc: it may be waiting on a question now
            return False
        if machine:
            rec = MACHINES.get(machine)
            if not rec or not rec["data"]["control"]:
                return False
            r, _ = await_command(enqueue_command(machine, "send_keys", {"pane": pane, "keys": ["esc"]}), machine, 12)
            ok = bool(r and r.get("ok"))
        else:
            ok = herdr("pane", "send-keys", pane, "esc", timeout=10)[0]
        if not ok:
            return False
    return True


def budget_tick(now=None, rows=None, stop=None):
    """Agents over their time limit: stop them and tell the person. One that couldn't be stopped is tried again at the next look."""
    if not BUDGETS.d:
        return
    now = now if now is not None else time.time()
    rows = rows if rows is not None else later_rows()
    for key in BUDGETS.tick(rows, now):
        machine, _, pane = key.rpartition("/")
        there = next((p for p in MACHINES.get(machine, {"data": {"panes": []}})["data"]["panes"] if p["pane_id"] == pane), None) if machine else local_pane(pane)
        if not (stop or budget_stop)(key, (there or {}).get("agent")):
            continue
        minutes = BUDGETS.d[key]["minutes"]
        BUDGETS.stopped(key, now)
        audit_system("limit_reached", {"pane": key, "minutes": minutes}, actor="limit")
        SHARED.touch()
        PUSH.notify_event("stuck", key, name=NAMED.view().get(key) or "", workspace=os.path.basename(rows[key][1]), machine=machine or gitview.machine_name(),
                          detail=f"Stopped at your limit of {minutes} minutes", now=now)


def set_budget(b, rows=None):
    pane, minutes = b.get("pane"), b.get("minutes")
    if not isinstance(pane, str) or not ID_RE.match(pane.rpartition("/")[2]):
        raise ValueError("bad pane id")
    row = (rows if rows is not None else later_rows()).get(pane)
    if minutes and not row:
        raise ValueError("that agent can't be stopped from here")
    BUDGETS.set(pane, minutes, row[2] if row else "")
    SHARED.touch()
    return BUDGETS.view(pane, row[2]) if row else None


HELD = {}                             # (event, agent id) -> an alert that only went to the device in use
HELD_AFTER_S = 60                     # after you put that device down, this long to have dealt with it


def hold_alert(event, key, rec, now):
    front = FRONT.devices(now) if AUTH_ON else set()
    if front:
        HELD[(event, key)] = {**rec, "t": now, "had": front, "free": None}


def held_tick(now=None):
    """Nobody uses the app any more: the other devices hear what is still open. A request that still waits, always. Work that finished
    only if nobody touched the device after it did: otherwise you saw it."""
    now = now if now is not None else time.time()
    if not HELD:
        return
    using, touched, opened = FRONT.devices(now), FRONT.touched(now), SHARED.view()["opened"]
    with BLOCKED_LOCK:
        waiting = set(BLOCKED_SINCE)
    with FINISH_LOCK:
        busy = set(WORKING_SINCE)
    for (event, key), r in list(HELD.items()):
        done = key not in waiting if event == "blocked" else touched > r["t"] or opened.get(key, 0) >= r["t"] or key in busy
        if done or now - r["t"] > 6 * 3600:
            HELD.pop((event, key), None)
        elif using:
            r["free"] = None
            r["had"] = r["had"] | using
        elif r["free"] is None:
            r["free"] = now
        elif now - r["free"] >= HELD_AFTER_S:
            HELD.pop((event, key), None)
            if event == "blocked":
                PUSH.notify_blocked(key, name=r["name"], workspace=r["workspace"], machine=r["machine"], now=now, skip=r["had"])
            else:
                PUSH.notify_event(event, key, name=r["name"], workspace=r["workspace"], machine=r["machine"], now=now, skip=r["had"])


LIVE_MAX_S = 8 * 3600                 # Apple ends a live status after this
LIVE_QUIET_S = 15 * 60                # nobody works or waits for this long: take it off the Lock Screen
LIVE_GAP_S = 4                        # at most one update in this many seconds


def _live_name(a):
    if a.get("given"):
        return str(a["given"])[:40]
    name = str(a.get("name") or "")
    return re.sub(r"^\W+", "", name if name != a.get("id") and not re.fullmatch(r"(?i)\W*(claude( code)?|codex|opencode|oc)?", name) else str(a.get("workspace") or a.get("tool") or "agent"))[:40] or "agent"


LIVE_HARM_RE = re.compile(r"\b(rm|rmdir|unlink|shred|delete[sd]?|deleting|destroy|erase|wipe|prune|truncate|drop|push|publish|deploy\w*|release|merge|rebase|sudo|mkfs\w*|dd|chmod|chown|kill|killall|pkill|shutdown|reboot|systemctl|launchctl|ssh|scp|rsync|post|put|patch|e-?mail|pay|payment|purchase|transfer)\b|--force|--hard|\bgit\s+(clean|restore|checkout\s+(--|\.))|\bstash\s+(clear|pop)|\bbranch\s+-D|\|\s*(ba|z)?sh\b|>\s*/dev/", re.I)


def live_state(agents, now, last=None):
    """What the Lock Screen shows: how many wait and work, and the first few by name, as in the alerts. Never what they say."""
    rows = []
    for want in ("blocked", "working"):
        some = [a for a in agents if a.get("status") == want]
        rows += [{"name": _live_name(a), "asks": want == "blocked", "since": int(now - (a.get("since_s") or 0)), "id": str(a.get("id") or "")[:120]}
                 for a in sorted(some, key=lambda a: -(a.get("since_s") or 0))]
    return {"waiting": sum(r["asks"] for r in rows), "working": sum(not r["asks"] for r in rows), "rows": rows[:4], "finished": last, "at": int(now)}


class LiveBoard:
    """Keeps the live status on the phones' Lock Screens current. Looks at the agents only while a phone shows one."""

    def __init__(self):
        self.was, self.last, self.sent = {}, None, {}

    def tick(self, agents, now=None):
        now = now if now is not None else time.time()
        targets = DEVICES.live_targets(now) if AUTH_ON else []
        self.sent = {i: s for i, s in self.sent.items() if any(i == d and s["token"] == t["token"] for d, t in targets)}
        if not targets:
            self.was, self.last = {}, None
            return
        found = agents()
        if found is None:                                      # this look failed, which is not news
            return
        for a in found:
            if self.was.get(a["id"]) == "working" and a.get("status") in ("idle", "done"):
                self.last = {"name": _live_name(a), "at": int(now)}
        self.was = {a["id"]: a.get("status") for a in found}
        state = live_state(found, now, self.last)
        shows = (state["waiting"], state["working"], tuple((r["name"], r["asks"], r["id"]) for r in state["rows"]), self.last and tuple(self.last.items()))
        for dev, target in targets:
            s = self.sent.setdefault(dev, {"token": target["token"], "shows": None, "t": 0.0, "waiting": 0, "busy": now})
            if state["rows"]:
                s["busy"] = now
            over = now - s["busy"] >= LIVE_QUIET_S or now - target["t"] >= LIVE_MAX_S
            if not over and (now - s["t"] < LIVE_GAP_S or (shows == s["shows"] and now - s["t"] < apns.LIVE_STALE_S / 2)):
                continue
            ok, gone, _, _ = APNS.send_live(target, state, "high" if state["waiting"] > s["waiting"] or over else "low", end=over)
            s["t"] = now
            if ok:
                s.update(shows=shows, waiting=state["waiting"])
            if gone or over:
                DEVICES.drop_live(dev, target)


LIVE_BOARD = LiveBoard()


# ---------- tasks the app queued for a busy session ----------
def later_look():
    """({pane id as the app knows it: (status, folder, the agent's session id)} of every session that can be typed into right now,
    the computers whose list is known: "" is this one)."""
    ok, d = herdr("api", "snapshot")
    panes = d["result"]["snapshot"]["panes"] if ok and isinstance(d, dict) else []
    rows = {p["pane_id"]: ("unknown" if p.get("session_unclear") else p.get("agent_status") or "unknown", p.get("cwd") or "", str((p.get("agent_session") or {}).get("value") or "")[:80])
            for p in panes if p.get("agent") and not p.get("restore_error")}
    reporting = {""} if ok and isinstance(d, dict) else set()
    for m, rec in machines_items():
        if time.time() - rec["t"] <= STALE_S and rec["data"]["control"]:
            reporting.add(m)
            rows.update({f"{m}/{p['pane_id']}": ("unknown" if p.get("session_unclear") else p.get("agent_status") or "unknown", p.get("cwd") or "", str(p.get("session_id") or "")[:80]) for p in rec["data"]["panes"] if p.get("agent") not in (None, "", "shell")})
    return rows, reporting


def later_rows():
    return later_look()[0]


LIMITS = {}                        # pane id as the app knows it -> {"until", "auto"}: the plan limit it stopped at
LIMIT_LOOK_S, LIMIT_AFTER_S, LIMIT_LATE_S = 15, 90, 1800
_limit_state = {"t": 0.0, "st": {}}
GO_ON = "The plan limit has been reset. Continue where you stopped."


def limits_now(read=None):
    """The plan limits agents are stopped at, on every computer that reports."""
    out = {m + "/" + p["pane_id"]: p["limit"] for m, rec in machines_items() if time.time() - rec["t"] <= STALE_S for p in rec["data"]["panes"] if p.get("limit")}
    ok, d = herdr("api", "snapshot")
    panes = [p for p in d["result"]["snapshot"]["panes"] if p.get("agent") in ("claude", "codex") and p.get("agent_status") != "working"] if ok and isinstance(d, dict) else []
    with HIST_LOCK:
        since = since_for(panes, SINCE, time.time())
    for p in panes:
        ok, txt = (read or (lambda i: herdr("pane", "read", i, "--source", "recent-unwrapped", "--lines", "60", timeout=8)))(p["pane_id"])
        stop = beacon.plan_limit(p, p.get("agent_status") or "unknown", beacon.tail_lines(txt, beacon.SCREEN_LINES), since[p["pane_id"]], _limit_state["st"]) if ok and isinstance(txt, str) else None
        if stop:
            out[p["pane_id"]] = stop
    return out


def limit_tick(now=None, found=None, rows=None):
    """Look which agents stopped at a plan limit. When you asked for it, those that don't carry on by themselves get one message after the
    reset: once for each reset, and not when it was taken off the queue or the session was busy in between."""
    t = time.time() if now is None else now
    if found is None:
        if t - _limit_state["t"] < LIMIT_LOOK_S:
            return
        _limit_state["t"] = t
        found = limits_now()
    if found != LIMITS:
        LIMITS.clear()
        LIMITS.update(found)
        SHARED.touch()
    todo = {k: v for k, v in found.items() if not v["auto"] and v["until"] > t - LIMIT_LATE_S} if SHARED.carry_on else {}
    rows = (later_rows() if rows is None else rows) if todo else {}
    for pane, v in todo.items():
        row, tid = rows.get(pane), f"limit-{hashlib.sha256(pane.encode()).hexdigest()[:12]}-{int(v['until'])}"
        if row and row[0] in later.FREE and LATER.state(tid) is None:
            try:
                LATER.add(pane, row[1], GO_ON, tid, t, *row[2:], at=v["until"] + LIMIT_AFTER_S, limit=True)
            except later.LaterError:                          # its queue is full: that goes on by itself anyway
                pass


def flag_limits(agents):
    for a in agents or []:
        if a.get("id") in LIMITS:
            a["limit"] = dict(LIMITS[a["id"]])


RUNNING = {}                       # pane id as the app knows it -> what still runs in the background of its chat, see running.py
RUNNING_HERE = running.Watch()
MODELS = {}                        # pane id as the app knows it -> the model its chat uses now, see chatmodel.py
MODELS_HERE = chatmodel.Watch()
HELPERS_MOST_S = 3 * 3600          # work that waits for its helpers this long is announced anyway


def running_tick(snap=None):
    """Gather what runs in the background of the chats, on every computer that reports."""
    ok, d = snap or herdr("api", "snapshot")
    if not ok:
        return                                                # one failed look doesn't make it all disappear
    with HIST_LOCK:
        mapped = dict(PANE_SESSIONS)
    here = {p["pane_id"]: (p.get("agent"), (p.get("agent_session") or {}).get("value") or mapped.get(p["pane_id"]), p.get("cwd") or "")
            for p in d["result"]["snapshot"]["panes"] if p.get("pane_id")} if isinstance(d, dict) else {}
    found = {m + "/" + p["pane_id"]: p["running"] for m, rec in machines_items() if time.time() - rec["t"] <= STALE_S for p in rec["data"]["panes"] if p.get("running")}
    found.update(RUNNING_HERE.look(here, helpers=lambda sid: opencode_scan.subagents(sid, db=OC_DB)))
    models = {m + "/" + p["pane_id"]: p["model"] for m, rec in machines_items() if time.time() - rec["t"] <= STALE_S for p in rec["data"]["panes"] if p.get("model")}
    models.update(MODELS_HERE.look(here))
    if found != RUNNING or models != MODELS:
        RUNNING.clear()
        RUNNING.update(found)
        MODELS.clear()
        MODELS.update(models)
        SHARED.touch()


def flag_running(agents):
    for a in agents or []:
        if a.get("id") in RUNNING:
            a["running"] = [dict(j) for j in RUNNING[a["id"]]]
        if a.get("id") in MODELS and not a.get("model"):      # OpenCode's own word for it comes first
            a["model"] = MODELS[a["id"]]


def later_send(pane, text, sid=""):
    """Type one queued task. Returns True, False (certainly not typed: it may be tried again) or None (nobody knows)."""
    machine, sep, there = pane.partition("/")
    if not sep:
        if _pane_status(pane) not in later.FREE:              # looked at again right before typing: Enter must never answer a request
            return False
        if sid and wrong_chat(pane, sid):                     # the chat on that screen changed since the task was queued
            return False
        ok, d = type_line(pane, need_text(text))
        return True if ok else None
    args = {"pane": there, "text": need_text(text)}
    if sid:
        args["session"] = sid                                 # the reporter checks which chat is on screen before typing
    cid = enqueue_command(machine, "send_prompt", args)
    rec, still = await_command(cid, machine, 20)
    if rec is None:
        return False if still else None
    return True if rec["ok"] else False if "waiting on a permission" in str(rec["result"]) else None


def later_tick(now=None, rows=None, send=None):
    """Send the next queued task whose session is free, at most one per look."""
    if not LATER:
        return None
    now = time.time() if now is None else now
    rows, reporting = later_look() if rows is None else (rows, ())
    got = LATER.take(rows, now, reporting)
    if not got:
        return None
    pane, task, cwd = got
    out = send(pane, task["text"]) if send is not None else later_send(pane, task["text"], task.get("sid") or "")
    if out is False:
        LATER.put_back(pane, cwd, task)
    elif out is None:                                         # it may or may not be in there: the person decides, it is never typed twice
        LATER.put_back(pane, cwd, {**task, "why": "it may not have been sent: look at the chat"})
    LIVE.acted()
    return out


def later_forever():
    while True:
        try:
            limit_tick()
            running_tick()
            later_tick()
            health_record("later", True)
        except Exception as e:                                # one bad look must not end it
            health_record("later", False, e)
        time.sleep(3)


def live_forever():
    while True:
        try:
            LIVE_BOARD.tick(lambda: (digest_now() or {}).get("agents"))
            health_record("live", True)
        except Exception as e:                             # one bad look must not end it
            health_record("live", False, e)
        time.sleep(2)


def finished_forever():
    while True:
        try:
            finished_tick()
            held_tick()
            health_record("finished", True)
        except Exception as e:                             # one bad look must not end the alerts
            health_record("finished", False, e)
        time.sleep(1)


def blocked_tick(now=None, status=None):
    """Text about agents that have waited on the person for TEXT_AFTER_S and still do. One text per wait (and the alert module's 10-minute
    per-agent dedupe on top), so an agent that asks again right after an answer does not buzz again."""
    now = now if now is not None else time.time()
    status = status or _pane_status
    with BLOCKED_LOCK:
        items = list(BLOCKED_SINCE.items())
    for key, rec in items:
        if rec["sent"] or now - rec["t"] < TEXT_AFTER_S:
            continue
        if status(key) != "blocked":                    # answered, gone, or its computer went quiet: nothing to text
            with BLOCKED_LOCK:
                BLOCKED_SINCE.pop(key, None)
            continue
        rec["sent"] = True
        ALERTS.notify("blocked", key, name=rec["name"], workspace=rec["workspace"])


UNREAD_LOOKS = 2                # looks in a row (30 s apart) without a readable question before you hear of it


def unreadable(key):
    """Whether this agent waits on something God View should be able to read and can't: Claude or Codex may look different after an update."""
    if "/" in key:
        m, pid = key.split("/", 1)
        rec = MACHINES.get(m)
        if not rec or time.time() - rec["t"] > STALE_S or not rec["data"].get("control"):
            return False
        p = next((x for x in rec["data"].get("panes") or [] if x.get("pane_id") == pid), None)
        return bool(p) and p.get("agent") in kinds.FULL and not p.get("prompt")
    p = local_pane(key)
    return bool(p) and p.get("agent") in kinds.FULL and not read_prompt(key)


def unread_tick(now=None, status=None, blind=None):
    """An agent that waits while God View can't read why: say that too, once per wait. The alert that it waits has already gone out, and this
    one takes its place on the phone."""
    now = now if now is not None else time.time()
    with BLOCKED_LOCK:
        items = list(BLOCKED_SINCE.items())
    for key, rec in items:
        if rec.get("told") or (status or _pane_status)(key) != "blocked":
            continue
        rec["blind"] = rec.get("blind", 0) + 1 if (blind or unreadable)(key) else 0
        if rec["blind"] >= UNREAD_LOOKS:
            rec["told"] = True
            PUSH.notify_blocked(key, name=rec["name"], workspace=rec["workspace"], machine=rec.get("machine") or "", now=now, unread=True)


# ---------- self-improvement loops (rules in loops.py; this is the part that touches herdr) ----------
RULES_FILE = DATA / "rules.json"              # standing approvals the person created (see rules.py); no defaults, ever
RULES_LOCK = threading.RLock()
RULES_FIRED = {}                             # agent id -> {request, project, rule, t}: a rule answered it just now (shown on its row)
RULES_TRIED = {}                             # agent id -> prompt sig a rule is already answering (so one prompt is never sent twice)
RULE_NOTE_S = 300                            # how long "rule ✓ …" stays on a row
RULES_TICK_S = 2


def rules_list():
    with RULES_LOCK:
        return rules_mod.load(RULES_FILE)


def rules_add(project, request, now=None):
    with RULES_LOCK:
        items, rule = rules_mod.add(rules_mod.load(RULES_FILE), project, request, now)
        rules_mod.save(RULES_FILE, items)
        return items, rule


def rules_remove(rid=None, project=None, request=None):
    with RULES_LOCK:
        left, hit = rules_mod.remove(rules_mod.load(RULES_FILE), rid, project, request)
        if hit:
            rules_mod.save(RULES_FILE, left)
        return left, hit


def rules_annotate(agents, now=None):
    """Attach recent rule firings to the agents they answered, so the row can say which rule did it."""
    now = time.time() if now is None else now
    cutoff = now - RULE_NOTE_S
    with RULES_LOCK:
        for k in [k for k, v in RULES_FIRED.items() if v["t"] < cutoff]:
            RULES_FIRED.pop(k, None)
        for a in agents or []:
            hit = RULES_FIRED.get(a.get("id"))
            if hit:
                a["rule_fired"] = {"request": hit["request"], "project": hit["project"], "rule": hit["rule"], "t": hit["t"]}
    return agents


def _rule_fire(aid, pr, cwd, rule, now, remote=None):
    """Answer one matched prompt with "Allow once" on the hub's own behalf. Returns 1 when it was sent, else 0.
    Local panes get keys directly; other machines get a permission command (the same road as a click, still checked there)."""
    sig = pr.get("sig") if isinstance(pr, dict) else None
    with RULES_LOCK:
        if not sig or RULES_TRIED.get(aid) == sig:
            return 0
        RULES_TRIED[aid] = sig
    keys, why = prompts_mod.keys_for_choice(pr, "once")
    ok, detail = False, ""
    if not keys:
        detail = str(why or "not answerable")
    elif remote:
        try:
            cid = enqueue_command(remote, "permission", {"pane": aid.split("/", 1)[1], "choice": "once", "sig": sig})
            rec, _ = await_command(cid, remote, 3)
            ok = bool(rec and rec.get("ok"))
            detail = "" if ok else str((rec or {}).get("result") or "no answer from that computer")[:120]
        except ValueError as e:
            detail = str(e)
    else:
        ok, d = herdr("pane", "send-keys", aid, *keys)
        detail = "" if ok else str(d)[:120]
    if not ok:
        with RULES_LOCK:
            RULES_TRIED.pop(aid, None)
        health_record("rules_fire", False, detail or "could not answer")
        return 0
    with RULES_LOCK:
        cur = rules_mod.load(RULES_FILE)
        try:
            rules_mod.save(RULES_FILE, rules_mod.bump(cur, rule["id"], now))
        except OSError:
            pass
        RULES_FIRED[aid] = {"request": rule["request"], "project": rule["project"], "rule": rule["id"], "t": now}
    audit_system("rule_fired", {"name": rule["id"], "pane": aid, "project": rule["project"], "request": rule["request"], "choice": "once"}, actor="hub")
    return 1


def rule_tick(now=None):
    """One pass over every waiting prompt (this computer and reporters): a standing rule that matches the exact request text
    answers "Allow once". Nothing else is ever touched: questions, folder-trust prompts, unreadable highlights and prompts
    without a rule are left for the person. Returns how many rules fired."""
    now = time.time() if now is None else now
    rules = rules_list()
    if not rules:                                            # no standing approvals: nothing to do, no prompts to read
        if RULES_TRIED:
            with RULES_LOCK:
                RULES_TRIED.clear()
        return 0
    active, fired = set(), 0
    ok, d = herdr("api", "snapshot", timeout=10)
    snap = ((d.get("result") or {}).get("snapshot") or {}) if ok and isinstance(d, dict) else {}
    for p in snap.get("panes") or []:
        if not isinstance(p, dict) or p.get("restore_error") or p.get("agent_status") != "blocked":
            continue
        aid = p.get("pane_id")
        if not isinstance(aid, str):
            continue
        pr = read_prompt(aid)
        if not pr:
            continue
        active.add((aid, pr.get("sig")))
        if rules_mod.is_eligible(pr):
            rule = rules_mod.match(rules, p.get("cwd") or "", pr)
            if rule:
                fired += _rule_fire(aid, pr, p.get("cwd") or "", rule, now)
    for name, rec in machines_items():
        if not rec["data"].get("control") or now - rec["t"] > STALE_S:
            continue
        for p in rec["data"].get("panes") or []:
            if p.get("agent_status") != "blocked" or not isinstance(p.get("prompt"), dict):
                continue
            aid = f"{name}/{p['pane_id']}"
            pr = p["prompt"]
            active.add((aid, pr.get("sig")))
            if rules_mod.is_eligible(pr):
                rule = rules_mod.match(rules, p.get("cwd") or "", pr)
                if rule:
                    fired += _rule_fire(aid, pr, p.get("cwd") or "", rule, now, remote=name)
    with RULES_LOCK:
        for k in [k for k, sig in RULES_TRIED.items() if (k, sig) not in active]:
            RULES_TRIED.pop(k, None)
    return fired


def rules_loop():
    while True:
        try:
            rule_tick()
            health_record("rules", True)
        except Exception as e:                                  # a rule tick must never stop; waiting prompts simply stay for the person
            health_record("rules", False, e)
        time.sleep(RULES_TICK_S)


LOOPS = {}                                   # id -> loop
LOOPS_FILE = DATA / "loops.json"
HANDOFF_FILE = DATA / "handoffs.json"          # sessions the person handed to the manager: {pane id: {note, t}}
HANDOFF_LOCK = threading.Lock()
HANDOFF_ID = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,39}/)?w[0-9A-Za-z]{1,8}:p[0-9]{1,6}$")      # a herdr pane, on this computer or machine/pane


def load_handoffs():
    try:
        d = json.loads(HANDOFF_FILE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


HANDOFFS = load_handoffs()
ENDING = {}                        # pane id -> when an End was accepted: lists flag it "ending" until its pane is gone
ENDING_S = 600


def group_panes():
    """Every open session as groups.py wants it."""
    me, ok_d = gitview.machine_name(), herdr("api", "snapshot")
    here = ok_d[1]["result"]["snapshot"]["panes"] if ok_d[0] and isinstance(ok_d[1], dict) else []
    out = [{"id": p["pane_id"], "machine": me, "cwd": p.get("cwd") or "", "main": groups.main_folder(p.get("cwd"))} for p in here if p.get("agent") and not p.get("restore_error")]
    for m, rec in machines_items():
        out += [{"id": f"{m}/{p['pane_id']}", "machine": m, "cwd": p.get("cwd") or "", "main": p.get("main") or ""} for p in rec["data"]["panes"] if p.get("agent") not in (None, "", "shell")]
    return out


def groups_view():
    panes = group_panes()
    out = GROUPS.view(panes)
    known = [(p["machine"], p["main"] or p["cwd"]) for p in panes]
    try:
        known += [(p.get("machine") or gitview.machine_name(), p.get("path") or p.get("cwd") or "") for p in projects_now() if not p.get("build")]
    except Exception:                                      # suggestions are an extra
        pass
    return {**out, "rev": SHARED.view()["rev"], "suggested": groups.suggest([k for k in known if k[1] and "/gv-worktrees/" not in k[1]], out["groups"])}


def groups_change(b):
    """(status, body) for one change to the projects: save, delete, or put a chat in one."""
    try:
        op = b.get("op")
        if op == "save":
            gid = GROUPS.save(b.get("id"), b.get("name"), b.get("folders"))
            return 200, {"ok": True, "id": gid, **groups_view()}
        if op == "delete":
            GROUPS.delete(b.get("id"))
            return 200, {"ok": True, **groups_view()}
        if op == "put":
            p = next((x for x in group_panes() if x["id"] == b.get("pane")), None)
            if not p:
                return 404, {"ok": False, "error": "that session is not open any more"}
            GROUPS.put(p["id"], b.get("group"), p["cwd"])
            return 200, {"ok": True, **groups_view()}
        return 400, {"ok": False, "error": "op must be save, delete or put"}
    except groups.GroupError as e:
        return 400, {"ok": False, "error": str(e)}
    except OSError:
        return 500, {"ok": False, "error": "the hub could not save that"}


# ---------- files on every computer (files.py does the work, on the computer they are on) ----------
def file_op(machine, op, args, wait=20):
    """(status, answer) of one request about the files of a computer."""
    if not machine or machine == gitview.machine_name():
        ok, said = files.run(op, args)
        return (200, said) if ok else (409, {"error": said})
    rec = MACHINES.get(machine)
    if not rec:
        return 404, {"error": "unknown computer"}
    if not rec["data"].get("control"):
        return 403, {"error": f"{machine} only shows its sessions: start its reporter with --allow-control to see its files"}
    if time.time() - rec["t"] > STALE_S:
        return 409, {"error": f"{machine} is not reporting right now"}
    if machine in starts.RELAY_MACHINES and op in files.CHANGE:
        return 403, {"error": starts.relay_why(machine)}
    r, err, status = _remote_chat(machine, op, {"pane": "w0:p0", **args}, wait)
    if err:
        return (409, {"error": f"{machine}'s reporter is too old for this: update it"}) if "is not allowed" in err or "bad pane id" in err else (409 if status == 502 else status, {"error": err})
    return 200, r


def file_bytes(machine, path, ask=None):
    """(bytes, None) of a whole file, or (None, why not)."""
    ask = ask or file_op
    st, first = ask(machine, "file_part", {"path": path, "at": 0})
    if st != 200:
        return None, first.get("error") or "that file can't be read"
    try:
        size, when, data = first["size"], first["time"], [base64.b64decode(first["data"])]
        if not isinstance(size, int) or not 0 <= size <= files.SEND_MAX:
            return None, "that computer sent something unreadable"
        with ThreadPoolExecutor(4) as pool:
            for st, r in pool.map(lambda at: ask(machine, "file_part", {"path": path, "at": at}), range(files.PART, size, files.PART)):
                if st != 200:
                    return None, r.get("error") or "that file can't be read"
                if r.get("time") != when:
                    return None, "that file changed while it was sent, try again"
                data.append(base64.b64decode(r["data"]))
    except (KeyError, TypeError, ValueError):
        return None, "that computer sent something unreadable"
    whole = b"".join(data)
    return (whole, None) if len(whole) == size else (None, "that file changed while it was sent, try again")


def file_send(machine, path, to, folder, ask=None):
    """Copy a file to a folder on another computer. The original stays."""
    ask = ask or file_op
    data, why = file_bytes(machine, path, ask)
    if data is None:
        return 409, {"error": why}
    fid, name = secrets.token_urlsafe(12), os.path.basename(path)
    for at in range(0, max(1, len(data)), files.PART):
        piece = data[at:at + files.PART]
        st, r = ask(to, "file_put", {"id": fid, "at": at, "data": base64.b64encode(piece).decode(), "folder": folder, "name": name, "last": at + files.PART >= len(data)})
        if st != 200:
            return st, r
    return 200, r


def sessions_in(machine, path):
    """Who works in this folder, or below it, right now."""
    return [p["id"] for p in group_panes() if p["machine"] == (machine or gitview.machine_name()) and groups.inside(p["cwd"], path)]


def file_change(b):
    """(status, body): one change to files, asked for in the app."""
    machine, op = str(b.get("machine") or ""), b.get("op")
    args = {k: b[k] for k in ("path", "folder", "name") if isinstance(b.get(k), str)}
    if op != "send" and any(starts.is_protected(x) for x in (args.get("path"), args.get("folder")) if x) or op == "send" and starts.is_protected(args.get("folder") or ""):
        return 403, {"ok": False, "error": "that folder is protected: nothing is changed there from here"}
    if op in ("move", "trash") and sessions_in(machine, args.get("path") or "\0"):
        return 409, {"ok": False, "error": "a session works in that folder: end it first"}
    if op == "send":
        st, r = file_send(machine, args.get("path") or "", str(b.get("to") or ""), args.get("folder") or "")
    elif op in ("mkdir", "move", "trash"):
        st, r = file_op(machine, "file_" + op, args)
    else:
        return 400, {"ok": False, "error": "op must be mkdir, move, trash or send"}
    return (200, {"ok": True, **r}) if st == 200 else (st, {"ok": False, "error": r.get("error") or "that didn't work"})


def forget_pane(pane):
    """An agent is being ended. Forget what is kept about its pane id (hidden, snoozed, read, drafts, its name, tasks queued for it)."""
    SHARED.forget(pane)
    NAMED.forget(pane)
    GROUPS.forget(pane)
    STUCK.pop(pane, None)
    try:
        LATER.remove(pane)
    except Exception:
        pass
    ENDING[pane] = time.time()


def flag_ending(agents, now):
    """Mark the agents whose End was accepted a little while ago; forget the ones that are gone or long past."""
    here = {a.get("id") for a in agents or []}
    for k in [k for k, t in ENDING.items() if now - t > ENDING_S or k not in here]:
        ENDING.pop(k, None)
    for a in agents or []:
        if a.get("id") in ENDING and "ending" not in a.setdefault("flags", []):
            a["flags"].append("ending")


def set_handoff(pane, on, note=""):
    """Hand a session to the manager (on) or take it back. Returns the current hand-offs."""
    if not isinstance(pane, str) or not HANDOFF_ID.match(pane):
        raise ValueError("bad pane id")
    with HANDOFF_LOCK:
        if on:
            HANDOFFS[pane] = {"note": str(note or "")[:400], "t": time.time()}
        else:
            HANDOFFS.pop(pane, None)
        try:
            atomic_write_json(HANDOFF_FILE, HANDOFFS)
        except OSError:
            pass
        return dict(HANDOFFS)
LOOP_LOCK = threading.RLock()
LOOP_TICK_S = 5


def loops_load():
    try:
        d = json.loads(LOOPS_FILE.read_text())
        LOOPS.clear()
        LOOPS.update({k: v for k, v in d.items() if isinstance(v, dict) and v.get("id") == k})
    except (OSError, ValueError, AttributeError):
        pass


def loops_save():
    keep = sorted(LOOPS.values(), key=lambda x: (x["state"] == "stopped", -(x.get("ended") or x["started"])))
    for stale in keep[40:]:
        LOOPS.pop(stale["id"], None)                          # remember the last few finished loops, not all of them
    atomic_write_json(LOOPS_FILE, LOOPS, indent=1)


def audit_system(op, args, actor="loop"):
    """An audit line for something the hub did on its own (a loop typed a prompt, a loop ended, a computer went silent), never message text."""
    try:
        rec = {"t": round(time.time(), 2), "op": op, "actor": actor}
        rec.update({k: str(v)[:80] for k, v in (args or {}).items() if isinstance(v, (str, int, float))})
        _audit_append(rec)
        if op in ("loop_stopped", "loop_paused"):
            pane = str(args.get("pane") or "")
            notify_alert("loop", f"{args.get('name')}:{op}", name=str(args.get("name") or ""),
                         detail=("stopped: " if op == "loop_stopped" else "paused: ") + str(args.get("reason") or ""),
                         machine=pane.split("/", 1)[0] if "/" in pane else "", pane=pane)
    except OSError:
        pass


MANAGER_PANE_OPS = {"send_prompt", "send_text", "send_keys", "broadcast", "permission", "rename_pane"}
MANAGER_NEVER_OPS = {"focus_pane", "focus_terminal"}          # moving the person's windows or view is never a manager's call


def _pane_status(full):
    """agent_status of a local pane id or a 'machine/pane' id, or None if unknown."""
    if "/" in full:
        m, pid = full.split("/", 1)
        rec = MACHINES.get(m)
        p = next((x for x in (rec or {}).get("data", {}).get("panes", []) if x.get("pane_id") == pid), None)
        return p.get("agent_status") if p else None
    return (pane_statuses() or {}).get(full)


def _prompt_shown(full):
    if "/" in full:
        m, pid = full.split("/", 1)
        return next((p.get("prompt") for p in (MACHINES.get(m) or {}).get("data", {}).get("panes", []) if p.get("pane_id") == pid), None)
    return read_prompt(full)


def manager_guard(name, op, args, handoffs=None, status=None, prompt=None):
    """(ok, why) for a manager brain (ctl-...) acting on a session. Enforced here in the hub, not by the brain's instructions:
    - it may only act on sessions the person handed to it (the hand-off list); everything else it may suggest in its report;
    - it may never press keys or type into a session that is waiting on a prompt: that question is the person's to answer;
    - it never moves the person's windows or view.
    Named assistants (hermes-text and the like) are not limited by these. What Claude Code's own check blocked, none of them may allow:
    an agent must never be the one that clears another agent's block, so that takes the person, in the app, on a page or in gv."""
    if op == "permission" and isinstance(args, dict) and args.get("choice") != "reject" and prompts_mod.is_block((prompt or _prompt_shown)(str(args.get("pane") or ""))):
        return False, "Claude Code's own check blocked that: only the person can allow it, on their own screen"
    if not (isinstance(name, str) and name.startswith("ctl-")):
        return True, "ok"
    if op in MANAGER_NEVER_OPS:
        return False, "managers never move the person's windows or view"
    if op not in MANAGER_PANE_OPS:
        return True, "ok"
    args = args if isinstance(args, dict) else {}
    handoffs = HANDOFFS if handoffs is None else handoffs
    status = status or _pane_status
    targets = [t for t in [args.get("pane")] + list(args.get("panes") or []) if isinstance(t, str) and t]
    not_mine = [t for t in targets if t not in handoffs]
    if not_mine:
        return False, (f"{', '.join(not_mine[:3])} was not handed to the manager: suggest it in your report instead, "
                       "the person decides (hand a session over from the God View to let the manager act on it)")
    if op != "permission":
        waiting = [t for t in targets if status(t) == "blocked"]
        if waiting:
            return False, f"{', '.join(waiting[:3])} is waiting on a question for the person: leave it, and say so in your report"
    return True, "ok"


def active_loops_by_pane():
    """{pane id as shown everywhere: loop view} for loops that are still running."""
    with LOOP_LOCK:
        return {loop_full_pane(x): loops.view(x) for x in LOOPS.values() if x["state"] != "stopped"}


def loop_full_pane(lp):
    return f"{lp['machine']}/{lp['pane']}" if lp["machine"] else lp["pane"]


def loop_observe(lp, snap=None):
    """What an agent is doing right now: {status, tail, kind}. status None means the pane is gone; "unknown" means we cannot tell (carry on later)."""
    if lp["machine"]:
        rec = MACHINES.get(lp["machine"])
        if not rec or time.time() - rec["t"] > STALE_S:
            return {"status": "unknown", "tail": [], "kind": None}
        p = next((x for x in rec["data"]["panes"] if x["pane_id"] == lp["pane"]), None)
        return {"status": p["agent_status"] if p else None, "tail": (p or {}).get("last_lines", []), "kind": p["agent"] if p else None}
    if snap is None:
        ok, d = herdr("api", "snapshot", timeout=10)
        if not ok:
            return {"status": "unknown", "tail": [], "kind": None}
        snap = d["result"]["snapshot"]
    p = next((x for x in snap["panes"] if x["pane_id"] == lp["pane"] and not x.get("restore_error")), None)
    if not p:
        return {"status": None, "tail": [], "kind": None}
    tail = []
    if lp["state"] == "running" and p.get("agent_status") in ("idle", "done"):        # a phase just ended: read what the agent said last
        ok, txt = herdr("pane", "read", lp["pane"], "--source", "recent-unwrapped", "--lines", "60", timeout=8)
        tail = tail_lines(txt) if ok and isinstance(txt, str) else []
    return {"status": p.get("agent_status") or "unknown", "tail": tail, "kind": p.get("agent")}


def loop_interrupt(lp):
    """Stop what the loop's agent is doing right now: Esc twice, half a second apart (OpenCode ignores two keys sent together). Returns (ok, message)."""
    def press():
        if not lp["machine"]:
            return herdr("pane", "send-keys", lp["pane"], "esc", timeout=10)
        rec = MACHINES.get(lp["machine"])
        if not rec or not rec["data"]["control"]:
            return False, "that computer does not allow controlling its agents"
        cid = enqueue_command(lp["machine"], "send_keys", {"pane": lp["pane"], "keys": ["esc"]})
        r, _ = await_command(cid, lp["machine"], 12)
        if r is None:
            return False, "the computer did not answer in time"
        return bool(r["ok"]), str(r["result"])[:100]
    ok, why = press()
    if ok:
        time.sleep(0.5)
        ok, why = press()
    return ok, ("" if ok else str(why)[:100])


def loop_send(lp, text):
    """Type one prompt into the agent's pane (here or on another computer). Returns (ok, message)."""
    if not lp["machine"]:
        ok, d = type_line(lp["pane"], need_text(text))
        return ok, ("" if ok else str(d)[:120])
    rec = MACHINES.get(lp["machine"])
    if not rec:
        return False, "unknown machine"
    if not rec["data"]["control"]:
        return False, f"{lp['machine']} does not allow controlling agents (its reporter needs --allow-control)"
    cid = enqueue_command(lp["machine"], "send_prompt", {"pane": lp["pane"], "text": need_text(text)})
    rec2, _ = await_command(cid, lp["machine"], 20)
    if rec2 is None:
        return False, "the computer did not pick it up in time"
    return bool(rec2["ok"]), ("" if rec2["ok"] else str(rec2["result"])[:120])


def loop_tick(now=None, observe=None, send=None):
    """One pass over every active loop. Injectable so the rules can be tested without herdr."""
    now = now if now is not None else time.time()
    observe, send = observe or loop_observe, send or loop_send
    with LOOP_LOCK:
        before = json.dumps(LOOPS, sort_keys=True)
        snap = None
        for lp in list(LOOPS.values()):
            if lp["state"] == "stopped":
                continue
            was = (lp["state"], lp["paused"], lp["phase"], lp["iter"])
            try:
                if not lp["machine"] and observe is loop_observe and snap is None:
                    ok, d = herdr("api", "snapshot", timeout=10)
                    snap = d["result"]["snapshot"] if ok else {"panes": []}
                obs = observe(lp, snap) if observe is loop_observe else observe(lp)
                acts = loops.step(lp, obs, now)
            except Exception as e:                                                  # one bad loop must never stop the others
                with HEALTH_LOCK:
                    HEALTH["loop_errors"][lp["id"]] = HEALTH["loop_errors"].get(lp["id"], 0) + 1
                loops.on_send_failed(lp, f"internal error: {e}")
                continue
            else:
                with HEALTH_LOCK:
                    HEALTH["loop_errors"].pop(lp["id"], None)
            for a in acts:
                ok, msg = send(lp, a["text"])
                audit_system("loop_prompt", {"name": lp["id"], "pane": loop_full_pane(lp), "phase": lp["phase"], "round": lp["iter"], "ok": int(bool(ok))})
                if not ok:
                    loops.on_send_failed(lp, msg)
            if lp["state"] == "stopped":
                audit_system("loop_stopped", {"name": lp["id"], "pane": loop_full_pane(lp), "reason": lp["stop_reason"], "rounds": lp["iter"] - 1})
            elif (lp["state"], lp["paused"], lp["phase"], lp["iter"]) != was and lp["paused"] and not was[1]:
                audit_system("loop_paused", {"name": lp["id"], "pane": loop_full_pane(lp), "reason": lp["pause_reason"]})
        if json.dumps(LOOPS, sort_keys=True) != before:
            try:
                loops_save()
            except OSError:
                pass


# ---------- watching the other computers: silence, reachability and the services they report ----------
WATCH = {"silent": {}, "svc": {}, "known": None, "infra": {}, "boot": time.time()}   # boot: right after a hub start, computers that have not reported yet are not called silent   # machine -> when it was first seen silent; "machine/service" -> last state; machine -> {last, addr} remembered across restarts
KNOWN_FILE = DATA / "known_machines.json"
INFRA_FILE = DATA / "infra.json"
TEXT_CHANNEL_FILE = DATA / "text-channel.json"


PET_FILE = DATA / "pet.json"
PET = {"profile": None, "busy": 0.0}                    # gv's pet as gv last sent it; when agents last worked (for the sleep pose)
PET_MOODS = ("idle", "working", "blocked", "cheer", "yawn", "dance", "hide", "sleep")


def clean_pet_profile(b):
    """gv's pet profile, checked: plain fields, frames of short text lines only. Raises ValueError."""
    if not isinstance(b, dict):
        raise ValueError("not a pet profile")
    s = lambda k, n: str(b.get(k) or "")[:n]
    i = lambda k: int(b.get(k) or 0) if isinstance(b.get(k), (int, float)) else 0
    frames = {}
    for mood, fl in (b.get("frames") or {}).items() if isinstance(b.get("frames"), dict) else ():
        if mood not in PET_MOODS or not isinstance(fl, list):
            continue
        frames[mood] = [[str(x)[:40] for x in f[:6]] for f in fl[:60] if isinstance(f, list)]
    journal = []
    for e in b.get("journal") if isinstance(b.get("journal"), list) else ():
        if isinstance(e, dict) and isinstance(e.get("text"), str):
            row = {"t": int(e["t"]) if isinstance(e.get("t"), (int, float)) and not isinstance(e.get("t"), bool) else 0, "text": e["text"][:160]}
            if isinstance(e.get("kind"), str):
                row["kind"] = e["kind"][:16]
            journal.append(row)
    return {"pet": s("pet", 20), "name": s("name", 20), "level": i("level"), "title": s("title", 30), "xp": i("xp"),
            "xp_into": i("xp_into"), "xp_need": i("xp_need"), "streak": i("streak"), "hat": s("hat", 30),
            "event": s("event", 10) if b.get("event") in PET_MOODS else "", "event_until": float(i("event_until")),
            "utc_offset": max(-50400, min(50400, i("utc_offset"))), "fps": max(1, min(10, i("fps") or 5)),
            "best_streak": i("best_streak"), "next": s("next", 80), "journal": journal[-20:],
            "stats": {str(k)[:20]: int(v) for k, v in list((b.get("stats") if isinstance(b.get("stats"), dict) else {}).items())[:12] if isinstance(v, (int, float))},
            "kinds": [{"pet": str(k["pet"])[:20], "level": int(k["level"]), "face": [str(x)[:40] for x in k["face"][:6]]} for k in (b.get("kinds") if isinstance(b.get("kinds"), list) else [])[:20]
                      if isinstance(k, dict) and k.get("pet") and isinstance(k.get("level"), int) and isinstance(k.get("face"), list)],
            "frames": frames, "updated": time.time()}


def set_pet_profile(b):
    prof = clean_pet_profile(b)
    PET["profile"] = prof
    atomic_write_json(PET_FILE, prof)
    return prof


def pet_profile():
    if PET["profile"] is None:
        try:
            d = json.loads(PET_FILE.read_text()) if PET_FILE.exists() else {}
            PET["profile"] = d if isinstance(d, dict) and d.get("pet") else {}
        except (OSError, ValueError):
            PET["profile"] = {}
    return PET["profile"]


PET_INBOX_FILE = DATA / "pet-inbox.json"
PET_INBOX = {"items": None}
PET_INBOX_LOCK = threading.Lock()


def _pet_inbox_locked(items=None):
    """What the app did for the pet and gv hasn't taken over yet: [{seq, kind, value, n, seen}]. The pet itself lives in gv."""
    if items is not None:
        atomic_write_json(PET_INBOX_FILE, items)
        PET_INBOX["items"] = items
    elif PET_INBOX["items"] is None:
        try:
            d = json.loads(PET_INBOX_FILE.read_text())
            PET_INBOX["items"] = [x for x in d if isinstance(x, dict) and isinstance(x.get("seq"), int)] if isinstance(d, list) else []
        except (OSError, ValueError):
            PET_INBOX["items"] = []
    return PET_INBOX["items"]


def pet_inbox_add(kind, value):
    """kind: pet, name (the newest one counts) or xp (counted up until gv has seen it)."""
    with PET_INBOX_LOCK:
        items = [dict(x) for x in _pet_inbox_locked()]
        same = next((x for x in items if kind == "xp" and x["kind"] == "xp" and x["value"] == value and not x.get("seen")), None)
        if same:
            same["n"] += 1
        else:
            if kind != "xp":
                items = [x for x in items if x["kind"] != kind]
            seq = max([int(time.time() * 1000)] + [x["seq"] + 1 for x in items])
            items.append({"seq": seq, "kind": kind, "value": value, "n": 1, "seen": False})
        _pet_inbox_locked(items[-200:])


def pet_inbox_view():
    """For gv. What it has seen is not added to any more, so nothing is counted twice."""
    with PET_INBOX_LOCK:
        items = _pet_inbox_locked()
        if any(not x.get("seen") for x in items):
            items = _pet_inbox_locked([{**x, "seen": True} for x in items])
        return [{k: x[k] for k in ("seq", "kind", "value", "n")} for x in items]


def pet_inbox_took(seq):
    with PET_INBOX_LOCK:
        items = _pet_inbox_locked()
        left = [x for x in items if x["seq"] > seq]
        if len(left) != len(items):
            _pet_inbox_locked(left)


def pet_wish():
    """The pet or name picked in the app that gv hasn't taken over yet."""
    with PET_INBOX_LOCK:
        return {x["kind"]: x["value"] for x in _pet_inbox_locked() if x["kind"] != "xp"}


PET_SHOW = {"move": None, "t": 0.0}                       # the move the pet was last told to do, and when it began


def pet_play(name, now=None):
    """Someone, on any screen, or gv for something good, has the pet do a move: every screen plays it from the same moment."""
    if name not in petmoves.MOVES:
        raise ValueError("the pet doesn't know that one")
    PET_SHOW.update(move=name, t=now or time.time())
    if SHARED is not None:
        SHARED.touch()                                      # the apps hear of it at once
    return pet_show(now)


def pet_show(now=None):
    """What the pet is up to: {move, t, ago, secs, say, own}, or None. `ago`: seconds since it began, so no two clocks need to agree. `own`: something it does by itself, which only shows while it is idle;
    that is told a little ahead, so every screen can begin on time."""
    now = now or time.time()
    name, t, own = PET_SHOW["move"], PET_SHOW["t"], False
    if not name or not now < t + petmoves.MOVES[name][0]:
        name, t = petmoves.alone(now, ahead=15) or (None, 0)
        if not name:
            return None
        own = True
    secs, say = petmoves.MOVES[name]
    return {"move": name, "t": round(t, 2), "ago": round(now - t, 2), "secs": secs, "say": say, "own": own}


def pet_moves():
    """Every move of the pet as it is now, ready drawn; `key` changes with the pet and its hat."""
    prof = pet_profile()
    if not prof or prof.get("pet") not in petmoves.PETS:
        return {"key": "", "fps": petmoves.FPS, "moves": []}
    hat = petmoves.hat_named(prof.get("hat"))
    return {"key": f"{prof['pet']}/{prof.get('hat') or ''}", "fps": petmoves.FPS,
            "moves": [{"id": n, "secs": secs, "say": say, "frames": petmoves.frames(prof["pet"], n, hat)} for n, (secs, say) in petmoves.MOVES.items()]}


def pet_digest(d, now=None, moving=False):
    """The digest's `pet`: the pet picked on gv (name, level, hat...), its mood from the digest itself (the same rules as gv:
    a flag when something needs you, typing while agents work, a reaction gv saw, asleep after an hour of quiet, a yawn late at
    night on gv's clock) and that mood's frames, to loop at `fps`. None until gv has sent a pet, or when the pet is off."""
    now = now or time.time()
    prof = pet_profile()
    if not prof or prof.get("pet") in ("", "off"):
        return None
    c = d.get("counts") or {}
    need = bool(c.get("blocked"))                             # not `attention`: an agent that works for long is in there too, and wants nothing
    work = bool(c.get("working"))
    if need or work:
        PET["busy"] = now
    hour = time.gmtime(now + prof.get("utc_offset", 0)).tm_hour
    ev = prof.get("event") if prof.get("event_until", 0) > now else ""
    if need:
        mood = "blocked"
    elif ev:
        mood = ev
    elif work:
        mood = "working"
    elif PET["busy"] and now - PET["busy"] > 3600:
        mood = "sleep"
    else:
        mood = "yawn" if hour < 6 else "idle"
    frames = (prof.get("frames") or {}).get(mood) or (prof.get("frames") or {}).get("idle") or []
    out = {k: prof.get(k) for k in ("pet", "name", "level", "title", "xp", "xp_into", "xp_need", "streak", "best_streak", "stats", "next", "kinds", "hat", "fps", "updated", "journal")}
    wish = pet_wish()
    if "name" in wish:
        out["name"] = wish.pop("name")
    out["wish"] = wish or None
    out.update(mood=mood, frames=frames)
    show = pet_show(now) if moving else None                  # for a display that only loops frames
    if show and show["t"] <= now and prof["pet"] in petmoves.PETS and (mood == "idle" or not show["own"]):
        out.update(mood="dance", fps=petmoves.FPS, frames=petmoves.frames(prof["pet"], show["move"], petmoves.hat_named(prof.get("hat"))))
    c = d.get("counts") or {}
    out["why"] = petmoves.why_line(out["mood"], c.get("blocked") or 0, c.get("working") or 0)
    out["journal"] = list(prof.get("journal") or [])
    return out


GV_REPORT_FILE = DATA / "gv-report.json"
GV_REPORT = {"data": None}                                # plan limits and theme as gv last sent them
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def clean_gv_limits(rows):
    out = []
    for r in (rows if isinstance(rows, list) else [])[:8]:
        if not isinstance(r, dict) or not r.get("name"):
            continue
        row = {"name": str(r["name"])[:30], "age_s": int(r["age_s"]) if isinstance(r.get("age_s"), (int, float)) else None}
        for k in ("5h", "week"):
            w = r.get(k)
            if isinstance(w, dict) and isinstance(w.get("pct"), (int, float)):
                row[k] = {"pct": max(0.0, min(100.0, float(w["pct"]))), "resets": str(w.get("resets") or "")[:12]}
        out.append(row)
    return out


def clean_gv_theme(t):
    if not isinstance(t, dict) or not t.get("id"):
        return None
    out = {"id": str(t["id"])[:30], "label": str(t.get("label") or "")[:40], "light": bool(t.get("light"))}
    for k in ("bg", "text", "muted", "working", "blocked", "done", "bad", "panel", "line", "line2"):
        if isinstance(t.get(k), str) and _HEX.match(t[k]):
            out[k] = t[k]
    return out


def set_gv_report(b):
    """gv's report for read-only displays: {pet, limits, theme}. Raises ValueError."""
    if not isinstance(b, dict):
        raise ValueError("not a gv report")
    pet = set_pet_profile(b["pet"]) if isinstance(b.get("pet"), dict) else None
    if isinstance(b.get("took"), int):
        pet_inbox_took(b["took"])
    data = {"limits": clean_gv_limits(b.get("limits")), "theme": clean_gv_theme(b.get("theme")), "updated": time.time()}
    GV_REPORT["data"] = data
    atomic_write_json(GV_REPORT_FILE, data)
    return pet, data


def gv_report():
    if GV_REPORT["data"] is None:
        try:
            d = json.loads(GV_REPORT_FILE.read_text()) if GV_REPORT_FILE.exists() else {}
            GV_REPORT["data"] = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            GV_REPORT["data"] = {}
    return GV_REPORT["data"]


_RESETS = re.compile(r"^(?:(\d+)h(\d\d)|(\d+(?:\.\d+)?)d)$")


def _counted_down(part, since):
    """A limit's window with the time left counted on from when gv sent it. Once it is over, nothing is used as far as we know."""
    m = _RESETS.match(part.get("resets") or "")
    if not m or since < 60:
        return part
    left = (int(m[1]) * 3600 + int(m[2]) * 60 if m[1] else float(m[3]) * 86400) - since
    if left <= 0:
        return {"pct": 0.0, "resets": "reset"}
    return {**part, "resets": f"{int(left // 3600)}h{int(left % 3600 // 60):02d}" if left < 86400 else f"{left / 86400:.1f}d"}


def plan_limits_digest(now=None):
    """The digest's `plan_limits`: Claude's and Codex's 5-hour and weekly use as gv on the laptop reads them, each with how old
    the reading is (age_s) and the time left, both counted to now. [] until gv has sent them."""
    now = now or time.time()
    d = gv_report()
    since = max(0.0, now - (d.get("updated") or now))
    out = []
    for r in d.get("limits") or []:
        r = dict(r)
        r["age_s"] = round(r["age_s"] + since) if isinstance(r.get("age_s"), (int, float)) else None
        for k in ("5h", "week"):
            if isinstance(r.get(k), dict):
                r[k] = _counted_down(r[k], since)
        out.append(r)
    return out


DISPLAY_FILE = DATA / "display.json"
DISPLAY = {"data": None}                                  # gv's /idle: read-only displays (the Pi desk) show their idle screen


def display_state():
    if DISPLAY["data"] is None:
        try:
            d = json.loads(DISPLAY_FILE.read_text()) if DISPLAY_FILE.exists() else {}
            DISPLAY["data"] = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            DISPLAY["data"] = {}
    return DISPLAY["data"]


def display_digest(now=None):
    """The digest's `display`: {idle, until, set}. idle is true while gv's /idle is on; until is when it ends by itself (None:
    until /idle off). A passed until reads as idle false."""
    now = now or time.time()
    d = display_state()
    until = d.get("until") if isinstance(d.get("until"), (int, float)) else None
    idle = bool(d.get("idle")) and (until is None or until > now)
    return {"idle": idle, "until": until if idle else None, "set": d.get("set"), "auto": bool(d.get("auto")) if idle else False}


def set_display(b, now=None):
    """POST /api/display {idle: bool | toggle: true, minutes: n, lock: bool}. Returns the new display_digest. Raises ValueError.
    Going idle wakes by itself when you come back (your next action through God View, after a minute), unless lock."""
    if not isinstance(b, dict):
        raise ValueError("not a display request")
    now = now or time.time()
    if b.get("toggle"):
        idle = not display_digest(now)["idle"]
    elif isinstance(b.get("idle"), bool):
        idle = b["idle"]
    else:
        raise ValueError("give idle (true/false) or toggle")
    mins = b.get("minutes")
    if mins is not None and (not isinstance(mins, (int, float)) or isinstance(mins, bool) or not 0 < mins <= 7 * 24 * 60):
        raise ValueError("minutes must be between 1 and 10080")
    data = {"idle": idle, "until": (now + mins * 60) if (idle and mins) else None, "set": now, "auto": idle and not b.get("lock")}
    DISPLAY["data"] = data
    atomic_write_json(DISPLAY_FILE, data)
    LAST_ACTIVE[0] = now                                  # any display change (manual idle on/off, or the auto idle itself) restarts the quiet clock
    return display_digest(now)


DISPLAY_WAKE_GRACE_S = 60                                 # /idle then one last reply on the way out does not wake it


def display_wake(now=None):
    """You're back: an auto idle (not /idle lock) ends. True when it woke the displays."""
    now = now or time.time()
    d = display_digest(now)
    if not (d["idle"] and d["auto"]) or now - (d.get("set") or 0) < DISPLAY_WAKE_GRACE_S:
        return False
    data = {"idle": False, "until": None, "set": now, "auto": False, "woke": "activity"}
    DISPLAY["data"] = data
    try:
        atomic_write_json(DISPLAY_FILE, data)
    except OSError:
        pass
    return True


AUTO_IDLE_QUIET_S = 300                                  # auto idle: this long with no activity (see auto_idle_tick)
LAST_ACTIVE = [time.time()]                              # last time anything happened: an agent status change, an agent working or blocked, or a person acting


def auto_idle_tick(panes, evs, now=None):
    """Called on every sampler tick. Quiet means: no agent status change, no agent working or blocked, and no person acting
    through God View, for AUTO_IDLE_QUIET_S. Then the displays go idle by themselves (auto, so any activity wakes them again).
    Any activity while an auto idle is on wakes it (display_wake, after its 60 s grace). A manual /idle lock never auto-wakes.
    A manual idle off restarts the quiet clock. Never raises: a failure here must not stop the sampler."""
    try:
        now = now or time.time()
        busy = any((p.get("agent_status") or "") in ("working", "blocked") for p in panes)
        active = bool(evs) or busy
        if active:
            LAST_ACTIVE[0] = now
            display_wake(now)                              # no-op unless an auto idle is on and its grace has passed
            return
        d = display_digest(now)
        if d["idle"]:
            return                                         # already idle (auto or /idle)
        if now - LAST_ACTIVE[0] < AUTO_IDLE_QUIET_S:
            return
        set_display({"idle": True}, now)                   # no lock, so it is an auto idle
        try:
            _audit_append({"t": round(now, 2), "op": "display", "auto": True, "why": "quiet %ds" % AUTO_IDLE_QUIET_S})
        except OSError:
            pass
    except Exception:
        pass


def text_channel_state():
    """The last canary report from the assistant's watchdog: can a text actually reach a person right now."""
    try:
        d = json.loads(TEXT_CHANNEL_FILE.read_text()) if TEXT_CHANNEL_FILE.exists() else {}
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def text_channel_report(ok, err=""):
    """Record a canary result (the watchdog on the brain machine posts it); the digest carries it to any brain."""
    st = text_channel_state()
    st = {"t": time.time(), "ok": bool(ok), "err": str(err or "")[:160], "fails": 0 if ok else min(999, int(st.get("fails") or 0) + 1)}
    try:
        atomic_write_json(TEXT_CHANNEL_FILE, st)
    except OSError:
        pass
    return st


def _known_load():
    if WATCH["known"] is None:
        try:
            d = json.loads(KNOWN_FILE.read_text())
            WATCH["known"] = {k: v for k, v in d.items() if isinstance(v, dict) and beacon.NAME_RE.match(k)} if isinstance(d, dict) else {}
        except (OSError, ValueError):
            WATCH["known"] = {}
    return WATCH["known"]


def _known_save(known):
    try:
        atomic_write_json(KNOWN_FILE, known)
    except OSError:
        pass


def probe_addr(addr, timeout=3.0, port=22):
    """Does this Tailscale address answer at all? 'up' (something answered, even a refusal), 'down' (no answer), or 'unknown' (no address to try).
    Telling a silent reporter from an unreachable computer is the point: a refusal means the computer is alive."""
    if not addr:
        return "unknown"
    try:
        socket.create_connection((addr, port), timeout=timeout).close()
        return "up"
    except ConnectionRefusedError:
        return "up"
    except OSError:
        return "down"


def watch_services(name, services):
    """An alert when a computer's service note turns warn or bad, and one when it is fine again."""
    for svc in services:
        key, st = f"{name}/{svc['name']}", svc["state"]
        prev = WATCH["svc"].get(key)
        WATCH["svc"][key] = st
        if prev is None and st == "ok":
            continue                                                                # first sighting and healthy: nothing to say
        if st in ("warn", "bad") and prev != st:
            audit_system("service_" + st, {"name": svc["name"], "machine": name}, actor="hub")
            notify_alert("service", f"svc:{key}:{st}", name=svc["name"], machine=name,
                         detail=f"{svc['name']} on {name}: {svc['text']}", generic="A service needs attention.")
        elif st == "ok" and prev in ("warn", "bad"):
            audit_system("service_ok", {"name": svc["name"], "machine": name}, actor="hub")
            notify_alert("service", f"svc:{key}:ok", name=svc["name"], machine=name,
                         detail=f"{svc['name']} on {name} is fine again.", generic="A service is fine again.")


def watch_tick(now=None, probe=None):
    """One pass: a computer silent for the configured minutes raises an alert (once, with whether its Tailscale address still answers) and another
    when it is back; a service note that turns warn or bad (or recovers) raises one too. Everything is also written to the activity log."""
    now = now if now is not None else time.time()
    probe = probe or probe_addr
    limit = ALERTS.silent_minutes() * 60
    known = _known_load()
    live = dict(machines_items())
    view = dict(live)
    for n, k in known.items():                                                         # a computer seen before a hub restart that has not reported since still counts
        if n not in view:
            view[n] = {"t": float(k.get("last") or 0), "data": {"addr": k.get("addr") or "", "services": []}}
    changed = False
    for n, rec in live.items():
        if known.get(n, {}).get("addr") != (rec["data"].get("addr") or "") or now - float(known.get(n, {}).get("last") or 0) > 300:
            known[n] = {"last": rec["t"], "addr": rec["data"].get("addr") or ""}
            changed = True
    if changed:
        try:
            KNOWN_FILE.write_text(json.dumps(known))
        except OSError:
            pass
    for name, rec in list(view.items()):
        age = now - rec["t"]
        first = WATCH["silent"].get(name)
        with MACH_LOCK:
            is_live = name in MACHINES
        if not is_live and now - WATCH["boot"] < 120 and first is None:
            continue                                                                    # the hub has only just started: give the reporters a moment to check in before calling one silent
        if age > limit and first is None and known.get(name, {}).get("alerted"):
            WATCH["silent"][name] = float(known[name]["alerted"])                     # reported before a hub restart: the same outage, no second alert
            continue
        if age <= limit and first is None and known.get(name, {}).pop("alerted", None):
            _known_save(known)                                                          # it came back while the hub was down: forget the old outage
        if age > limit and first is None:
            WATCH["silent"][name] = now
            known.setdefault(name, {"last": rec["t"], "addr": rec["data"].get("addr") or ""})["alerted"] = now
            _known_save(known)
            state = probe(rec["data"].get("addr"))
            why = ("its Tailscale address still answers, so the computer is up and only its reporter has stopped" if state == "up" else
                   "its Tailscale address does not answer: the computer or its network looks down" if state == "down" else "its Tailscale address is not known, so it could not be checked")
            m = int(age // 60)
            audit_system("computer_silent", {"name": name, "minutes": m, "reachable": state}, actor="hub")
            notify_alert("computer", f"silent:{name}", name=name, machine=name,
                         detail=f"{name} has not reported for {m} min: {why}.", generic="A computer has stopped reporting.")
        elif age <= limit and first is not None:
            WATCH["silent"].pop(name, None)
            if known.get(name, {}).pop("alerted", None):
                _known_save(known)
            audit_system("computer_back", {"name": name, "minutes": int((now - first) // 60)}, actor="hub")
            notify_alert("computer", f"back:{name}", name=name, machine=name,
                         detail=f"{name} is reporting again.", generic="A computer is reporting again.")
        watch_services(name, (rec["data"].get("services") or []) if age <= limit else [])
    with MACH_LOCK:
        local_live = gitview.machine_name() in MACHINES
    if not local_live:
        watch_services(gitview.machine_name(), local_services())
    for gone in [k for k in WATCH["silent"] if k not in view]:
        WATCH["silent"].pop(gone, None)
    try:                                                                                 # infra.json: {"llm_box": "192.168.1.75:22"} - is that host answering at all? (reported to agents at /api/agent/infra)
        for name, target in (json.loads(INFRA_FILE.read_text()) or {}).items():
            host, _, port = str(target).partition(":")
            state = "up" if probe(host, port=int(port or 22)) == "up" else "down"
            cur = WATCH["infra"].get(name)
            if not cur or cur["state"] != state:
                WATCH["infra"][name] = {"state": state, "since": int(now), "target": str(target)}
                if cur:
                    audit_system("infra_" + state, {"name": name}, actor="hub")
    except (OSError, ValueError, TypeError):
        pass
    w = (PVE.config() or {}).get("watch") or {}                                          # the LLM box: when its VM is truly gone, climb start / reboot / reset
    if w.get("enabled") and w.get("machine") in view:
        rec = view[w["machine"]]
        age = now - rec["t"]
        did = PVE.recover(age, probe(rec["data"].get("addr")) if age > limit else "up")
        if did:
            audit_system("llm_box_recover", {"name": w["machine"], "kind": did}, actor="hub")
            text = (w["machine"] + " stayed gone for " + str(int(age // 60)) + " min: sent '" + did + "' to its Proxmox box.") if did != "gave up" else (w["machine"] + " is still gone after " + str(proxmox.MAX_PER_DAY) + " automatic tries today: it needs a person.")
            notify_alert("computer", "recover:" + w["machine"] + ":" + str(int(now)), name=w["machine"], machine=w["machine"],
                         detail=text, generic="The LLM box needs attention.")


def ideas_tick():
    """A building idea whose branch now has commits is built (it shows under Needs you as [REVIEW])."""
    building = [x for x in IDEAS.items if x["state"] == "building" and x.get("branch")]
    if not building:
        return
    have = set()
    for r in (GIT_LOCAL["data"] or []):
        have |= {(gitview.machine_name(), b["name"]) for b in r.get("review") or []}
    for m, rec in GIT_REMOTE.items():
        for r in rec.get("repos", []):
            have |= {(m, b["name"]) for b in r.get("review") or []}
    for x in building:
        if (x["machine"], x["branch"]) in have:
            IDEAS.update(x["id"], state="built")
            notify_alert("review", f"built:{x['id']}", name=str(x.get("title") or ""), workspace=str(x.get("project") or ""),
                         machine=str(x.get("machine") or ""),
                         detail=f"Idea built: {x['title']} ({x['project']}). Look it over and merge it from Needs you in the God View.",
                         generic="An agent branch is ready to review.")


def watch_forever():
    while True:
        for name, f in (("watch", watch_tick), ("blocked", blocked_tick), ("unread", unread_tick), ("stuck", stuck_tick), ("limits", budget_tick), ("ideas", ideas_tick), ("ideas_daily", ideas_daily)):
            try:
                f()
                health_record(name, True)
            except Exception as e:                                                     # the watcher must never stop
                health_record(name, False, e)
        time.sleep(30)


def loop_forever():
    while True:
        try:
            loop_tick()
            health_record("loops", True)
        except Exception as e:
            health_record("loops", False, e)
        time.sleep(LOOP_TICK_S)


def loop_start(pane_full, opts, now=None, observe=None):
    """Start a loop on an OpenCode agent. Returns the loop; raises loops.LoopError with a message for the person."""
    pane_full = str(pane_full or "")
    if pane_full.startswith("oc:") or ":" not in pane_full:
        raise loops.LoopError("pick an agent that runs inside herdr (terminals found outside herdr cannot be driven)")
    machine, _, pane = pane_full.rpartition("/")
    if not (beacon.ID_RE.match(pane) and (not machine or beacon.NAME_RE.match(machine))):
        raise loops.LoopError("bad agent id")
    if machine:
        rec = MACHINES.get(machine)
        if not rec:
            raise loops.LoopError("unknown computer")
        if not rec["data"]["control"]:
            raise loops.LoopError(f"{machine} does not allow controlling agents; start its reporter with --allow-control")
    lp = loops.new_loop(pane, machine, opts or {}, now)
    with LOOP_LOCK:
        if any(x["pane"] == pane and x["machine"] == machine and x["state"] != "stopped" for x in LOOPS.values()):
            raise loops.LoopError("that agent already has a loop running")
        obs = (observe or loop_observe)(lp)
        if obs["status"] is None:
            raise loops.LoopError("no such agent")
        if obs["kind"] != "opencode":
            raise loops.LoopError("self-improvement loops are only for OpenCode agents")
        if obs["status"] not in ("idle", "done"):
            raise loops.LoopError(f"the agent is {obs['status']}: start the loop when it is idle")
        LOOPS[lp["id"]] = lp
        loops_save()
    audit_system("loop_started", {"name": lp["id"], "kind": lp["kind"], "pane": pane_full, "hours": lp["hours"], "rounds": lp["max_rounds"]})
    return lp


def loop_control(lid, action, hours=0, now=None, interrupt=None):
    with LOOP_LOCK:
        lp = LOOPS.get(str(lid))
        if not lp:
            raise loops.LoopError("unknown loop")
        msg = loops.control(lp, action, now if now is not None else time.time(), hours)
        loops_save()
    audit_system("loop_" + action, {"name": lp["id"], "pane": loop_full_pane(lp)})
    if action == "stop_now":
        ok, why = (interrupt or loop_interrupt)(lp)
        msg += ", and the agent was interrupted" if ok else f", but the agent could not be interrupted ({why})"
    return msg


SCREEN_CACHE = {}


def chats_now(panes):
    """{pane id as the app knows it: the id of the chat on its screen}, for those where it is known. panes: {id: herdr's record} here."""
    out = {pid: str((p.get("agent_session") or {}).get("value") or "") for pid, p in panes.items()}
    with HIST_LOCK:
        out.update({pid: sid for pid, sid in PANE_SESSIONS.items() if pid in panes and not out.get(pid)})
    for name, rec in machines_items():
        if time.time() - rec["t"] <= STALE_S:
            out.update({f"{name}/{p['pane_id']}": str(p.get("session_id") or "") for p in rec["data"]["panes"]})
    return {k: v for k, v in out.items() if v}


def chat_of(pane):
    """The id of the chat on one agent's screen, or None. A bonus for an alert: it never holds the alert up."""
    try:
        machine, _, there = str(pane or "").rpartition("/")
        if machine:
            rec = MACHINES.get(machine)
            return next((p.get("session_id") for p in (rec or {}).get("data", {}).get("panes", []) if p["pane_id"] == there), None)
        return chats_now({there: local_pane(there) or {}}).get(there) if there else None
    except Exception:
        return None


def wall_payload():
    """Every agent with what its terminal shows right now, for the all-terminals view. Local panes are read (cached by herdr's revision so a quiet
    terminal costs nothing); other computers' terminals come from their reporters."""
    d = digest_now()
    available = d is not None                     # a transient local herdr failure is not an empty wall
    d = d or digest_of({"panes": [], "workspaces": []})      # the other computers still report: one of their agents may be waiting
    agents = d["agents"]
    ok, snap = herdr("api", "snapshot", timeout=10) if available else (False, None)
    panes = {p["pane_id"]: p for p in snap["result"]["snapshot"]["panes"]} if ok else {}
    for k in [k for k in SCREEN_CACHE if k not in panes]:
        SCREEN_CACHE.pop(k, None)

    def read(pid):
        p = panes[pid]
        key = beacon.screen_key(p, p.get("agent_status"), time.time()) if p.get("agent") else (int(time.time() // 2),)   # a plain terminal's revision never moves
        hit = SCREEN_CACHE.get(pid)
        if hit and hit[0] == key:
            return pid, hit[1]
        ok2, txt = herdr("pane", "read", pid, "--source", "recent-unwrapped", "--lines", "60", timeout=8)
        lines = tail_lines(txt, 14) if ok2 and isinstance(txt, str) else []
        SCREEN_CACHE[pid] = (key, lines)
        return pid, lines
    screens = dict(POOL.map(read, [a["id"] for a in agents if a["id"] in panes]))
    chats = chats_now(panes)
    now = time.time()
    changes = {}
    for name, rec in machines_items():
        if now - rec["t"] <= STALE_S:
            for p in rec["data"]["panes"]:
                screens[f"{name}/{p['pane_id']}"] = p.get("screen") or p.get("last_lines") or []
                if p.get("changes"):
                    changes[f"{name}/{p['pane_id']}"] = p["changes"]
    with LOOP_LOCK:
        active = {(x["machine"] + "/" if x["machine"] else "") + x["pane"]: loops.view(x, now) for x in LOOPS.values() if x["state"] != "stopped"}
    for a in agents:
        a["screen"] = screens.get(a["id"], [])
        if chats.get(a["id"]):
            a["session"] = chats[a["id"]]                     # the chat on its screen, as /api/chat calls it; left out when that isn't sure
        if a.get("tool") in kinds.ALL:                             # so an app from before a tool was added still knows it
            a["tool_name"] = kinds.name(a["tool"])
            a["chat"] = kinds.is_full(a["tool"]) or a["tool"] in kinds.CHATS and bool(a.get("session"))      # whether the hub can read it now
        a["loop"] = active.get(a["id"])
        limit = BUDGETS.view(a["id"], a.get("session"))
        if limit:
            a["work_limit"] = limit
        if a["id"] in STUCK and a.get("status") == "working" and not STUCK[a["id"]]["fine"]:
            a["stuck"] = {k: STUCK[a["id"]][k] for k in ("kind", "why", "t")}
        if "/" in a["id"]:
            a["changes"] = changes.get(a["id"])
        elif a.get("cwd") and kinds.is_coder(a.get("tool")):
            a["changes"] = gitview.changes_cached(a["cwd"], now)      # what the session's folder has changed (cached, computed in the background)
    return {"agents": agents, "counts": d["counts"], "now": now, "available": available, "no_herdr": not shutil.which("herdr") and not machines_items(), "pet_show": pet_show(now)}


def build_id():
    """A short id of the God View page as it is on disk right now. A page compares it with the one it was loaded with to learn it is out of date."""
    try:
        return hashlib.sha1((ROOT / "godview.html").read_bytes()).hexdigest()[:10]
    except OSError:
        return "unknown"


PUBLIC_STATIC = {
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/manifest-pocket.webmanifest": ("manifest-pocket.webmanifest", "application/manifest+json"),
    "/godview-themes.js": ("godview-themes.js", "application/javascript"),
    "/favicon.ico": ("icons/favicon.ico", "image/x-icon"),
    "/icons/god.svg": ("icons/god.svg", "image/svg+xml"),
    **{f"/icons/{n}": (f"icons/{n}", "image/png") for n in ("favicon-16.png", "favicon-32.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "icon-maskable-512.png")},
}
WINDOWS = {"t": 0, "n": None}


def windows_cached():
    """Terminal windows attached to this computer's herdr (cached 5 s; None if unknown)."""
    if time.time() - WINDOWS["t"] > 5:
        WINDOWS.update(t=time.time(), n=beacon.herdr_windows())
    return WINDOWS["n"]


HERDR_OPENER = Path.home() / ".local" / "share" / "godview" / "open-herdr.command"


def open_herdr_window():
    """Open a terminal window (iTerm2 when it is there, else Terminal) attached to herdr, so agents that run with
    nothing on screen become visible. macOS only. Returns (ok, message)."""
    if sys.platform != "darwin":
        return False, "opening a window from here is only supported on a Mac; run `herdr` in a terminal on that computer"
    if not shutil.which("herdr"):
        return False, "herdr is not installed on this computer"
    ok, msg = beacon._open_herdr_window()
    WINDOWS["t"] = 0
    return ok, msg


ROOTS_FILE = DATA / "project_roots.json"


def load_roots():
    """{machine: [folder, ...]}: extra folders to search for projects, set from the God View. Folders are paths on that machine."""
    try:
        d = json.loads(ROOTS_FILE.read_text())
        return {k: [x for x in v if isinstance(x, str)] for k, v in d.items() if isinstance(v, list)} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def clean_roots(items):
    out = []
    for x in items if isinstance(items, list) else []:
        x = str(x).strip()
        if (x.startswith("/") or x.startswith("~")) and len(x) <= 200 and "\0" not in x and ".." not in x.split("/") and x not in out:
            out.append(x.rstrip("/") or "/")
    return out[:20]


def save_roots(machine, items):
    d = load_roots()
    d[machine] = clean_roots(items)
    atomic_write_json(ROOTS_FILE, d, indent=1)
    GIT_LOCAL["data"] = None                          # search again right away
    return d[machine]


HIDDEN_PAST_FILE = DATA / "hidden_past.json"


def hidden_past():
    """Session ids you chose to forget. They are hidden from the God View only; OpenCode's own records are never touched."""
    try:
        return {x for x in json.loads(HIDDEN_PAST_FILE.read_text()) if isinstance(x, str)}
    except (OSError, ValueError):
        return set()


def hide_past(sid):
    if not re.match(r"^(?:ses_[A-Za-z0-9]{6,40}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", str(sid)):
        raise ValueError("not a session id")
    ids = hidden_past() | {sid}
    atomic_write_json(HIDDEN_PAST_FILE, sorted(ids))
    PAST_LOCAL["t"] = 0


PAST_LOCAL = {"t": 0, "data": []}
USAGE_LOCAL = {"t": 0, "data": None}
TOOLS_LOCAL = {"t": 0, "data": None}
JOBS = {}


def tools_local():
    """Coding tools installed on this computer and their models (first call waits, then refreshed in the background every 10 minutes)."""
    if TOOLS_LOCAL["data"] is None:
        TOOLS_LOCAL.update(t=time.time(), data=toolinfo.detect())
    elif time.time() - TOOLS_LOCAL["t"] > 600 and not TOOLS_LOCAL.get("busy"):
        TOOLS_LOCAL["busy"] = True

        def work():
            TOOLS_LOCAL.update(t=time.time(), data=toolinfo.detect(), busy=False)
        threading.Thread(target=work, daemon=True).start()
    return TOOLS_LOCAL["data"]


def usage_local():
    """OpenCode token usage on this computer across all sessions (cached 60 s)."""
    if time.time() - USAGE_LOCAL["t"] > 60 and not USAGE_LOCAL.get("busy"):
        USAGE_LOCAL["busy"] = True

        def work():                                         # in the background: reading the whole history takes a few seconds
            try:
                data = opencode_scan.usage_summary()
            except Exception:
                data = None
            USAGE_LOCAL.update(t=time.time(), data=data, busy=False)
        threading.Thread(target=work, daemon=True).start()
    return USAGE_LOCAL["data"]


USAGE_OTHER = {"t": 0, "data": None}


def token_stats(agents):
    """Token totals for the digest (read-only, no new scanning): per agent from herdr, plus this computer's Claude/Codex totals."""
    by_model, by_machine, rows = {}, {}, []
    total = 0
    for a in agents:
        t = int(a.get("tokens") or 0)
        total += t
        m = a.get("model") or a.get("tool") or "unknown"
        by_model[m] = by_model.get(m, 0) + t
        mach = a.get("machine") or "this computer"
        by_machine[mach] = by_machine.get(mach, 0) + t
        if t:
            rows.append({"name": a.get("name") or a.get("id"), "machine": mach, "tokens": t, "status": a.get("status")})
    rows.sort(key=lambda r: -r["tokens"])
    local = usage_other_local() or {}
    return {
        "total": total,
        "by_model": sorted(({"model": k, "tokens": v} for k, v in by_model.items()), key=lambda r: -r["tokens"])[:8],
        "by_machine": sorted(({"machine": k, "tokens": v} for k, v in by_machine.items()), key=lambda r: -r["tokens"]),
        "top": rows[:5],
        "local_totals": {k: (v.get("totals") or {}) for k, v in local.items() if isinstance(v, dict)},
    }


def usage_other_local():
    """Claude Code and Codex token usage on this computer (cached 60 s, computed in the background)."""
    if time.time() - USAGE_OTHER["t"] > 60 and not USAGE_OTHER.get("busy"):
        USAGE_OTHER["busy"] = True

        def work():
            try:
                import toolusage
                data = toolusage.summarize() or None
            except Exception:
                data = None
            USAGE_OTHER.update(t=time.time(), data=data, busy=False)
        threading.Thread(target=work, daemon=True).start()
    return USAGE_OTHER["data"]


def past_local():
    """OpenCode sessions on this computer that are not running anywhere (cached 30 s)."""
    now = time.time()
    if now - PAST_LOCAL["t"] > 30:
        with HIST_LOCK:
            mapped = set(PANE_SESSIONS.values())
        mapped |= {d.get("session") for d in discovered_local() if d.get("session")}
        try:
            data = opencode_scan.past_sessions(mapped | hidden_past())
        except Exception:
            data = []
        try:
            import toolusage
            data = sorted(data + toolusage.past_sessions(mapped | hidden_past()), key=lambda x: -x.get("updated", 0))[:60]
        except Exception:
            pass
        PAST_LOCAL.update(t=now, data=data)
    return PAST_LOCAL["data"]


HW_HIST = {}                    # machine -> recent hardware samples for the God View's graphs (about an hour at one push every 10 s)
HW_KEEP = 360


HW_WATCH = [0.0]                # last time a page showing live hardware asked for it (/api/machines?hw=1): reporters then send it every ~2 s
HW_FAST_S = 20


def hw_fast():
    return time.time() - HW_WATCH[0] < HW_FAST_S


def record_hw(machine, hw):
    if not hw:
        return
    h = HW_HIST.setdefault(machine, [])
    s = hwstats.sample(hw)
    if h and h[-1][0] == s[0]:
        return                                  # the reporter resent the same sample
    h.append(s)
    del h[:-HW_KEEP]


DISK_HIST = {}                   # machine -> recent drive/pool samples for the God View's I/O graph (same cadence as hardware)
DISK_KEEP = 360


LOCAL_HW = [None]              # the hub's own stats: it has no reporter of its own, so it samples itself (every 10 s; 2 s while watched)


def local_hw_loop(stop=None, collect=None, sleep=time.sleep):
    collect = collect or hwstats.collect
    while not (stop and stop.is_set()):
        try:
            hw = hwstats.clean(collect())
        except Exception:
            hw = None
        if hw:
            LOCAL_HW[0] = hw
            record_hw(gitview.machine_name(), hw)
        sleep(2 if hw_fast() else 10)


def record_disks(machine, disks):
    if not disks:
        return
    h = DISK_HIST.setdefault(machine, [])
    s = diskstats.sample(disks)
    if h and h[-1][0] == s[0]:
        return                                  # the reporter resent the same sample
    h.append(s)
    del h[:-DISK_KEEP]


def hardware_digest():
    """Per machine: the latest hardware numbers in plain words, for managers and the assistant. Only machines that report hardware."""
    out = {}
    for n, r in sorted(machines_items()):
        h = r["data"].get("hw")
        if not h:
            continue
        gb = lambda b: round((b or 0) / 2**30, 1)       # noqa: E731
        out[n] = {"chip": h["chip"], "cpu_pct": h["cpu"], "gpu_pct": h["gpu"], "mem_used_gb": gb(h["mem_used"]), "mem_total_gb": gb(h["mem_total"]),
                  "memory_pressure_pct": h["pressure"], "swap_used_gb": gb(h["swap_used"]), "gpu_mem_gb": gb(h["gpu_mem"]),
                  "disk_free_gb": gb(h["disk_total"] - h["disk_used"]), "age_s": int(time.time() - h["t"]),
                  "loaded_models": [{"name": m["name"], "mem_gb": gb(m["vram"]), "context": m["ctx"]} for m in h["models"]]}
    return out


# ---------- work started by a person's assistant (the assistant): sessions and loops, capped and recorded ----------
STARTS_FILE = DATA / "starts.json"


def _starts_load():
    try:
        d = json.loads(STARTS_FILE.read_text())
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def _starts_save(items):
    try:
        atomic_write_json(STARTS_FILE, items)
    except OSError:
        pass


LEDGER = starts.Ledger(_starts_load, _starts_save)


def projects_now():
    ok, d = herdr("api", "snapshot", timeout=10)
    snap = d["result"]["snapshot"] if ok else {"panes": [], "workspaces": []}
    return starts.projects(gitview.machine_name(), snap.get("panes"), snap.get("workspaces"), dict(machines_items()),
                           {k: v for k, v in GIT_REMOTE.items()}, GIT_LOCAL["data"] or [], stale_s=STALE_S)


# ---------- ideas: local models brainstorm, the person approves, a local-model agent builds it in its own worktree ----------
IDEAS_FILE = DATA / "ideas.json"


def _ideas_load():
    try:
        d = json.loads(IDEAS_FILE.read_text())
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def _ideas_save(items):
    try:
        atomic_write_json(IDEAS_FILE, items)
    except OSError:
        pass


IDEAS = ideas.IdeaBook(_ideas_load, _ideas_save)
IDEA_JOBS = {"running": set(), "last_daily": 0.0}


def ideas_config():
    cfg = router.load_config(DATA) or {}
    ic = cfg.get("ideas") if isinstance(cfg.get("ideas"), dict) else {}
    return cfg, ic


def remote_op(machine, op, args, wait=60):
    """Run one reporter op on another computer and wait for it. Returns (ok, result text)."""
    rec = MACHINES.get(machine)
    if not rec or time.time() - rec["t"] > STALE_S:
        return False, f"{machine} is not reporting right now"
    if not rec["data"]["control"]:
        return False, f"{machine} does not allow controlling it (start its reporter with --allow-control)"
    cid = enqueue_command(machine, op, {"pane": "w0:p0", **args})
    r, _ = await_command(cid, machine, wait)
    if r is None:
        return False, "the computer did not answer in time"
    return bool(r["ok"]), r["result"]


def _idea_project(machine, path):
    machine = machine or gitview.machine_name()
    return next((p for p in projects_now() if p["machine"] == machine and p["path"] == path), None)


def brainstorm(project, by, n=3):
    """Ask the local model for ideas for one project (background). Returns at once; ideas appear in the inbox when ready."""
    cfg, ic = ideas_config()
    if not cfg:
        raise ideas.IdeaError("no model is set up for ideas (router.json on the hub)")
    key = f"{project['machine']}:{project['path']}"
    if key in IDEA_JOBS["running"]:
        raise ideas.IdeaError(f"already brainstorming for {project['name']}")
    if len([x for x in IDEAS.pending() if x["machine"] == project["machine"] and x["path"] == project["path"]]) >= 6:
        raise ideas.IdeaError(f"{project['name']} already has 6 ideas waiting: approve or deny some first")
    IDEA_JOBS["running"].add(key)

    def run():
        try:
            local = project["machine"] == gitview.machine_name()
            if local:
                top = gitview.toplevel(project["path"])
                ok, brief = (True, gitview.project_brief(top)) if top else (False, "not a git repository")
            else:
                ok, brief = remote_op(project["machine"], "project_brief", {"path": project["path"]}, wait=40)
            if not ok:
                audit_system("ideas_failed", {"name": project["name"], "reason": str(brief)[:120]}, actor=str(by)[:40])
                return
            seen = IDEAS.titles(project["machine"], project["path"])
            be = controller.HttpBackend({**cfg, "model": ic.get("model") or cfg.get("model"), "timeout_s": int(ic.get("timeout_s", 150)),
                                         "extra": ic.get("extra") if isinstance(ic.get("extra"), dict) else {"temperature": 0.7}, "format": "openai"})   # thinking on: ideas are worth a minute
            raw = be.decide(ideas.build_prompt(project, brief, seen, n))
            got = ideas.parse_ideas(raw, seen, n)
            if got:
                IDEAS.add(project, got, by)
                notify_alert("idea", f"ideas:{key}:{int(time.time())}", name=str(project["name"]),
                             machine=str(project.get("machine") or ""),
                             detail=f"{len(got)} new idea{'s' if len(got) > 1 else ''} for {project['name']}: "
                              + "; ".join(g["title"] for g in got) + ". Text back which to build (or no), or answer in the God View.",
                             generic="New ideas are waiting in the God View.")
            audit_system("ideas_proposed", {"name": project["name"], "n": len(got)}, actor=str(by)[:40])
        except Exception as e:                                      # noqa: BLE001  a model that is down only means no ideas this time
            audit_system("ideas_failed", {"name": project["name"], "reason": str(e)[:120]}, actor=str(by)[:40])
        finally:
            IDEA_JOBS["running"].discard(key)
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "project": project["name"], "machine": project["machine"]}


def build_idea(idea, by):
    """An approved idea: a worktree on <branch prefix>/idea-<id>, then a local-model OpenCode agent there with the build task (background)."""
    cfg, ic = ideas_config()
    machine = idea["machine"]
    local = machine == gitview.machine_name()
    branch = f"{starts.BRANCH_PREFIX}/idea-{idea['id']}-{ideas.slug(idea['title'], 20)}"
    name = f"{ideas.slug(idea['project'], 24)}-idea-{idea['id']}"
    model = ((ic.get("build_model") or {}).get(machine) or "") if isinstance(ic.get("build_model"), dict) else ""
    if machine in starts.RELAY_MACHINES:
        IDEAS.update(idea["id"], state="failed", error=starts.relay_why(machine))
        return
    LEDGER.check_session()
    IDEAS.update(idea["id"], state="building", branch=branch)

    def run():
        try:
            if local:
                top = gitview.toplevel(idea["path"])
                ok, wt = gitview.add_worktree(top, branch, name) if top else (False, "not a git repository")
            else:
                ok, wt = remote_op(machine, "git_worktree", {"path": idea["path"], "branch": branch, "name": name}, wait=60)
            if not ok:
                IDEAS.update(idea["id"], state="failed", error=str(wt)[:200])
                return
            rec = LEDGER.add("session", by, machine=machine, path=wt, workspace="", tool="opencode", branch=branch, task=idea["title"][:160])
            code, out = project_exec("create", "" if local else machine, {"mode": "existing", "path": wt, "tool": "opencode", "model": model, "count": 1,
                                                                            "prompt": ideas.build_task(idea, branch), "git": "none", "label": name[:40]})
            if out.get("ok"):
                res = out.get("result") or {}
                panes = [a.get("pane") for a in res.get("agents") or [] if isinstance(a, dict) and a.get("pane")]
                pane = ((machine + "/") if not local else "") + str(panes[0]) if panes else None
                LEDGER.update(rec["id"], state="started", panes=[pane] if pane else [])
                IDEAS.update(idea["id"], worktree=wt, pane=pane, model=model or "default")
                audit_system("idea_build", {"name": idea["project"], "machine": machine, "branch": branch}, actor=str(by)[:40])
            else:
                LEDGER.update(rec["id"], state="failed", error=str(out.get("error"))[:200])
                IDEAS.update(idea["id"], state="failed", error=str(out.get("error") or "could not start the agent")[:200])
        except Exception as e:                                      # noqa: BLE001
            IDEAS.update(idea["id"], state="failed", error=str(e)[:200])
    threading.Thread(target=run, daemon=True).start()
    return IDEAS.get(idea["id"])


def ideas_decide(iid, decision, by):
    x = IDEAS.decide(iid, decision, by)
    audit_system("idea_" + ("approved" if decision == "approve" else "denied"), {"name": x["project"], "id": iid}, actor=str(by)[:40])
    if decision == "approve":
        try:
            return build_idea(x, by)
        except starts.StartError as e:
            IDEAS.update(iid, state="failed", error=str(e)[:200])
            raise ideas.IdeaError(str(e))
    return x


def ideas_for(text_or_none, by):
    """Brainstorm for the project named in the text, or (no text) the three most active projects that can take work."""
    rows = [p for p in projects_now() if p.get("can_start") is not False]
    if text_or_none:
        r = router.route(text_or_none, [{**p, "protected": False} for p in rows])      # builds happen in a separate worktree, so protected folders may get ideas too
        if r["pick"] is None:
            raise ideas.IdeaError("could not tell which project: name it, for example /ideas weatherMaps")
        picks = [rows[r["pick"]]]
    else:
        picks = [p for p in rows if p.get("last_commit")][:3]
    out, errs = [], []
    for p in picks:
        try:
            out.append(brainstorm(p, by))
        except ideas.IdeaError as e:
            errs.append(str(e))
    if not out:
        raise ideas.IdeaError("; ".join(errs) or "no project to brainstorm for")
    return {"ok": True, "started": out, "skipped": errs}


def ideas_daily():
    """Once a day (if ideas.daily is on in router.json): brainstorm for the three most active projects, unless ideas are already piling up."""
    _, ic = ideas_config()
    last = max([IDEA_JOBS["last_daily"]] + [x["t"] for x in IDEAS.items if x.get("by") == "daily-ideas"])   # remembered across hub restarts
    if not ic.get("daily") or time.time() - last < 86400 or len(IDEAS.pending()) >= 8 or not 9 <= time.localtime().tm_hour < 20:   # daytime only: it texts
        return
    IDEA_JOBS["last_daily"] = time.time()
    try:
        ideas_for(None, "daily-ideas")
    except ideas.IdeaError:
        pass


def ideas_view():
    return {"ideas": IDEAS.view(), "running": sorted(IDEA_JOBS["running"])}


ASSISTANTS = {"t": 0.0}


def load_assistants():
    """assistants.json on the hub: {name: ["approve", "close", "commit"]} granted by the user to named assistants (e.g. hermes-text). Re-read every 30 s."""
    if time.time() - ASSISTANTS["t"] < 30:
        return
    ASSISTANTS["t"] = time.time()
    try:
        d = json.loads((DATA / "assistants.json").read_text())
    except (OSError, ValueError):
        d = {}
    LEASE.set_extra({k: v for k, v in d.items() if not k.startswith("_")} if isinstance(d, dict) else {})


def agent_titles():
    """agent id (as in projects_now) -> what that agent is working on, for the router's prompt."""
    out = {}
    ok, d = herdr("api", "snapshot", timeout=10)
    for p in (d["result"]["snapshot"].get("panes", []) if ok else []):
        out[p["pane_id"]] = p.get("terminal_title_stripped") or ""
    for name, rec in machines_items():
        for p in (rec.get("data") or {}).get("panes") or []:
            out[f"{name}/{p['pane_id']}"] = ((p.get("session") or {}).get("title")) or p.get("terminal_title_stripped") or ""
    return out


ROUTER = {"cfg": None, "t": 0.0}


def route_request(b):
    """POST /api/route {text, recent: ["machine:path", ...], tool}: where a plain request should go. Suggests only; starts nothing."""
    text = str(b.get("text") or "")[:2000]
    recent = [str(x)[:500] for x in (b.get("recent") or [])[:5] if isinstance(x, str)]
    rows = projects_now()
    if time.time() - ROUTER["t"] > 30:
        ROUTER["cfg"], ROUTER["t"] = router.load_config(DATA), time.time()
    cfg = ROUTER["cfg"] if b.get("ai", True) else None
    ask = None
    if cfg:
        be = controller.HttpBackend({"timeout_s": 12, **cfg, "format": "openai"})
        ask = be.decide
    t0 = time.time()
    r = router.route(text, rows, titles=agent_titles() if ask else {}, recent=recent, prefer_tool=b.get("tool"), ask=ask)
    r["ms"] = int((time.time() - t0) * 1000)
    r["ai"] = bool(cfg)
    r["projects"] = rows
    return r


def create_project(by, body):
    """Make a new project folder and start an agent in it (the box's 'new' verb). Runs in the background exactly like a started
    session: the ledger record's state moves from starting to started or failed, so progress follows it."""
    machine = str(body.get("machine") or "")
    if machine == gitview.machine_name():
        machine = ""
    if machine and not starts.NAME_RE.match(machine):
        raise starts.StartError("bad computer name")
    if machine in starts.RELAY_MACHINES:
        raise starts.StartError(starts.relay_why(machine))
    name = str(body.get("name") or "").strip()
    if not projects.NAME_RE.match(name) or name.endswith("."):
        raise starts.StartError("project name: letters, numbers, space . _ - only (max 64, must start with a letter or number)")
    parent = str(body.get("parent") or "").strip() or project_homes().get(machine or gitview.machine_name(), "~/Projects")
    tool = "opencode"
    task = " ".join(str(body.get("task") or "").split())[:160]
    LEDGER.check_session()
    branch = starts.branch_name()
    prompt = starts.wrap_task(task, branch, default=starts.NEW_PROJECT_TASK)
    args = {"mode": "new", "name": name, "parent": parent, "git": "init", "readme": True, "agents_md": True,
            "first_commit": True, "tool": tool, "count": 1, "prompt": prompt, "label": name[:40]}
    path = f"{parent.rstrip('/')}/{name}"            # ~ is the far computer's home; the real path arrives when it finishes
    rec = LEDGER.add("session", by, machine=machine or gitview.machine_name(), path=path, workspace="", tool=tool,
                     branch=branch, task=task or f"new project {name}")
    audit_system("assistant_create_project", {"name": rec["id"], "machine": rec["machine"], "project": name, "parent": parent}, actor=str(by)[:40])

    def run():
        code, out = project_exec("create", machine, args)
        if out.get("ok"):
            res = out.get("result") or {}
            panes = [a.get("pane") for a in res.get("agents") or [] if isinstance(a, dict) and a.get("pane")] or ([res["pane"]] if res.get("pane") else [])
            LEDGER.update(rec["id"], state="started", path=res.get("path") or path, workspace=res.get("workspace") or "",
                          panes=[(machine + "/" if machine else "") + str(x) for x in panes][:6])
        else:
            LEDGER.update(rec["id"], state="failed", error=str(out.get("error") or "failed")[:200])
    snapshot = dict(rec)
    threading.Thread(target=run, daemon=True).start()
    return snapshot


def start_session(by, body):
    """Start one agent in a project folder (a new pane in its open workspace, or a new workspace there). Runs in the background;
    returns the ledger record, whose state moves from starting to started or failed."""
    machine = str(body.get("machine") or "")
    if machine == gitview.machine_name():
        machine = ""
    if machine and not starts.NAME_RE.match(machine):
        raise starts.StartError("bad computer name")
    if machine in starts.RELAY_MACHINES:
        raise starts.StartError(starts.relay_why(machine))
    tool = str(body.get("tool") or "opencode")
    if tool not in starts.TOOLS:
        raise starts.StartError("tool must be one of: " + ", ".join(starts.TOOLS))
    path, ws = str(body.get("path") or ""), str(body.get("workspace") or "")
    if not path and not ws:
        raise starts.StartError("say which project: its folder (path) or open workspace")
    if starts.is_protected(path) or (ws and (any(p["workspace"] == ws and p["machine"] == (machine or gitview.machine_name()) and p["protected"] for p in projects_now())
                                             or any(starts.is_protected(c) for c in _folders_of(machine, ws=ws)))):
        raise starts.StartError("that is a protected live folder (household dashboard, Hermes, God View or similar): agents are not started there. "
                                "If the person named it, use codex-run with --allow-protected, which works in a copy.")
    LEDGER.check_session()
    branch = starts.branch_name()
    prompt = starts.wrap_task(body.get("task"), branch)
    # Claude's "trust this folder?" is answered yes only for a folder already among your projects (or a workspace already open).
    # Anywhere else (say a repo an assistant just cloned) the question stays on screen for you: its .claude settings and hooks
    # don't get to run unseen.
    here = machine or gitview.machine_name()
    known = bool(ws) or any(p.get("machine") == here and (p.get("path") or "").rstrip("/") == path.rstrip("/") for p in projects_now())
    trust = tool == "claude" and known
    if ws:
        what, args = "session", {"workspace": ws, "tool": tool, "prompt": prompt, "trust": trust}
    else:
        what, args = "create", {"mode": "existing", "path": path, "tool": tool, "count": 1, "prompt": prompt, "git": "none",
                                "label": os.path.basename(path.rstrip("/")) or path, "trust": trust}
    rec = LEDGER.add("session", by, machine=machine or gitview.machine_name(), path=path, workspace=ws, tool=tool, branch=branch,
                     task=" ".join(str(body.get("task") or "improve this project").split())[:160])
    audit_system("assistant_start_session", {"name": rec["id"], "machine": rec["machine"], "path": path or ws, "tool": tool}, actor=str(by)[:40])

    def run():
        code, out = project_exec(what, machine, args)
        if out.get("ok"):
            res = out.get("result") or {}
            panes = [a.get("pane") for a in res.get("agents") or [] if isinstance(a, dict) and a.get("pane")] or ([res["pane"]] if res.get("pane") else [])
            LEDGER.update(rec["id"], state="started", path=res.get("path") or path, panes=[(machine + "/" if machine else "") + str(x) for x in panes][:6])
        else:
            LEDGER.update(rec["id"], state="failed", error=str(out.get("error") or "failed")[:200])
    snapshot = dict(rec)                         # what the caller sees now; the background job keeps updating the ledger
    threading.Thread(target=run, daemon=True).start()
    return snapshot


def _folders_of(machine, ws=None, pane=None):
    """The folders the panes really work in: every pane of workspace `ws` on `machine` ("" = here), or the one pane `pane`
    (as "w1:p1" or "machine/w1:p1"). What the protected-folder checks look at, besides the project list. Prefers the
    live foreground folder (where a shell is now, not where its tab opened) from a fresh local snapshot and each
    reporting machine's panes; falls back to digest_now() for tests / older reporters."""
    out = []

    def add(c):
        c = str(c or "").strip()
        if c and c not in out:
            out.append(c)

    def consider(pid, wid, cwd, fg, m):
        local = str(pid or "")
        full = f"{m}/{local}" if m else local
        if pane is not None and (full == pane or (not m and local == pane)):
            add(fg or cwd)
        elif ws is not None and (m or "") == (machine or "") and str(wid or "") == ws:
            add(fg or cwd)

    alive_ok, live = False, []
    try:
        ok, d = herdr("api", "snapshot", timeout=10)
        if ok and isinstance(d, dict):
            snap = (d.get("result") or {}).get("snapshot") or {}
            live = snap.get("panes") if isinstance(snap.get("panes"), list) else []
            alive_ok = True
    except Exception:
        live = []
    if alive_ok:
        for p in live:
            if not isinstance(p, dict) or p.get("restore_error"):
                continue
            consider(p.get("pane_id"), p.get("workspace_id"), p.get("cwd"), p.get("foreground_cwd"), "")
    for mname, rec in machines_items():
        data = (rec or {}).get("data") or {}
        for p in data.get("panes") or []:
            if not isinstance(p, dict):
                continue
            consider(p.get("pane_id"), p.get("workspace_id"), p.get("cwd"), p.get("foreground_cwd"), mname)
    try:
        agents = (digest_now() or {}).get("agents") or []
    except Exception:
        agents = []
    for a in agents:
        aid = str(a.get("id") or "")
        m, _, local = aid.rpartition("/")
        if pane is not None and aid == pane:
            add(a.get("foreground_cwd") or a.get("cwd"))
        elif ws is not None and (m or "") == (machine or "") and local.split(":")[0] == ws:
            add(a.get("foreground_cwd") or a.get("cwd"))
    return out


def start_loop(by, body):
    """Start a self-improvement loop on an idle OpenCode agent (on its own branch, never pushed)."""
    with LOOP_LOCK:
        active = [lid for lid, x in LOOPS.items() if x["state"] != "stopped"]
    LEDGER.check_loop(active)
    pane = str(body.get("pane") or "")
    if any(a["id"] == pane and p["protected"] for p in projects_now() for a in p["agents"]) or any(starts.is_protected(c) for c in _folders_of(None, pane=pane)):
        raise starts.StartError("that agent works in a protected live folder (household dashboard, Hermes, God View or similar): no loop there. "
                                "If the person named it, use codex-run with --allow-protected, which works in a copy.")
    goal = " ".join(str(body.get("goal") or "").split()) or "make this project better: fix real bugs, finish half-done features, add missing tests for important code, and keep everything working"
    try:
        hours = float(body.get("hours") or 2)
    except (TypeError, ValueError):
        raise starts.StartError("hours must be a number") from None
    try:
        lp = loop_start(body.get("pane"), {"kind": "improve", "goal": goal[:loops.GOAL_MAX], "hours": hours, "max_rounds": int(body.get("rounds") or 12), "self_stop": True, "branch": True})
    except loops.LoopError as e:
        raise starts.StartError(str(e)) from None
    rec = LEDGER.add("loop", by, machine=lp["machine"] or gitview.machine_name(), pane=str(body.get("pane")), loop=lp["id"], hours=lp["hours"],
                     branch="self-improve/" + lp["id"], task=goal[:160], state="started")
    audit_system("assistant_start_loop", {"name": lp["id"], "pane": str(body.get("pane")), "hours": lp["hours"]}, actor=str(by)[:40])
    return rec


def starts_view():
    """The ledger for the last day, with each loop's live state, for the assistant and its watchdog."""
    with LOOP_LOCK:
        lv = {lid: loops.view(x) for lid, x in LOOPS.items()}
    out = []
    for x in LEDGER.recent(24):
        y = dict(x)
        if x["kind"] == "loop" and x.get("loop") in lv:
            v = lv[x["loop"]]
            y.update(state="running" if v["active"] else "finished", rounds=v.get("iter"), phase=v.get("phase"), last=str(v.get("last_result") or "")[:160])
        out.append(y)
    return out


class _BoxApi:
    """The hub's own functions, handed to box.handle so its verbs run through the same paths the page's buttons use.
    Nothing here is new power: every call is something the page could already do with a click."""

    def agents(self):
        d = digest_now()
        if d is None:
            raise box.BoxError("the herdr snapshot failed on this computer, so agents cannot be read right now")
        return d.get("agents") or []

    def route(self, text, recent):
        return route_request({"text": text, "recent": recent, "tool": "opencode"})

    def projects(self):
        return projects_now()

    def start_session(self, body):
        try:
            return start_session(starts.PERSON, body)
        except starts.StartError as e:
            raise box.BoxError(str(e)) from None

    def create_project(self, body):
        try:
            return create_project(starts.PERSON, body)
        except starts.StartError as e:
            raise box.BoxError(str(e)) from None

    def start_loop(self, body):
        try:
            return start_loop(starts.PERSON, body)
        except starts.StartError as e:
            raise box.BoxError(str(e)) from None

    def ideas(self):
        return _ideas_load()

    def decide(self, iid, decision):
        try:
            return ideas_decide(iid, decision, "page")
        except ideas.IdeaError as e:
            raise box.BoxError(str(e)) from None

    def starts(self):
        return starts_view()

    def recent(self):
        return box.recent_projects(BOX_FILE)


def local_services():
    """What this computer says about itself, as the reporters do for theirs. A computer that runs a hub and a reporter says it twice; the app shows one."""
    return servicestatus.clean_report((servicestatus.collect() + homecheck.WATCH.notes())[:servicestatus.MAX_NOTES])


UPDATE = {"note": ""}               # "update" | "restart": see updater.Watch


def update_wanted():
    """gv's own setting (~/.config/gv/config.json) counts for the hub too: one switch on this computer."""
    try:
        return json.loads(Path(os.path.expanduser("~/.config/gv/config.json")).read_text()).get("check_updates", True) is not False
    except (OSError, ValueError, AttributeError):
        return True


def update_forever():
    """Say on the web page and in gv when a newer godView is ready. Only for a copy made with git; it never installs anything."""
    try:
        import updater
    except ImportError:
        return
    watch = updater.Watch()
    while True:
        try:
            UPDATE["note"] = watch.look(ask=update_wanted())
        except Exception:                                      # it must never hurt the hub
            UPDATE["note"] = ""
        time.sleep(600)


def machines_payload():
    now = time.time()
    return {"local_name": gitview.machine_name(), "tool_names": dict(kinds.NAME), "now": now, "update": UPDATE["note"], "local_discovered": discovered_local(), "local_past": past_local(), "local_usage": usage_local(), "local_usage_other": usage_other_local(), "local_herdr": bool(shutil.which("herdr")), "local_tools": tools_local(), "local_hw": LOCAL_HW[0], "local_services": local_services(), "local_hw_hist": HW_HIST.get(gitview.machine_name(), []), "build": build_id(),
            "machines": [{"machine": n, "age": int(now - r["t"]), "herdr_version": r["data"]["herdr_version"], "control": r["data"]["control"],
                          "workspaces": r["data"]["workspaces"], "panes": r["data"]["panes"], "discovered": r["data"]["discovered"], "windows": r["data"].get("windows"), "past": [x for x in r["data"].get("past", []) if x["id"] not in hidden_past()], "usage": r["data"].get("usage"), "usage_other": r["data"].get("usage_other"), "create": bool(r["data"].get("create")), "tools": r["data"].get("tools"), "previews": r["data"].get("previews") or [], "services": r["data"].get("services") or [], "addr": r["data"].get("addr") or "", "hw": r["data"].get("hw"), "hw_hist": HW_HIST.get(n, []), "disks": r["data"].get("disks"), "disk_hist": DISK_HIST.get(n, [])}
                         for n, r in sorted(machines_items())]}


PANE_META = {"t": 0.0, "panes": {}}       # pane_id -> herdr pane record, cached briefly for chat polls


def local_pane(pane):
    if time.time() - PANE_META["t"] > 3:
        ok, d = herdr("api", "snapshot", timeout=10)
        snap = ((d.get("result") or {}).get("snapshot") or d) if ok and isinstance(d, dict) else {}
        PANE_META["panes"] = {x.get("pane_id"): x for x in transcripts.codex_names([x for x in snap.get("panes", []) if isinstance(x, dict)])}
        PANE_META["t"] = time.time()
    return PANE_META["panes"].get(pane)


CHAT_FLAGS = {beacon.WRONG_CHAT: "wrong_chat", beacon.UNCLEAR_SEND: "unclear"}


def not_sent(why):
    return {"ok": False, "error": why, CHAT_FLAGS[why]: True}


def wrong_chat(pane, session):
    """The answer for a message meant for another chat than the one on this pane's screen, or None. Looked up afresh."""
    if not isinstance(session, str) or not session:
        return None
    PANE_META["t"] = 0
    p = local_pane(pane)
    why = beacon.refuse_chat(p, list(PANE_META["panes"].values()), session, db=OC_DB)
    return not_sent(why) if why else None


def _remote_chat(machine, op, args, wait_s=None):
    """Queue a read-only command for a reporter and wait for its JSON reply. Returns (result, error, status)."""
    cid = enqueue_command(machine, op, args)
    rec, _ = await_command(cid, machine, wait_s or CMD_WAIT_S)
    if rec is None:
        return None, f"{machine} did not answer in time", 504
    if not rec["ok"]:
        return None, rec["result"] or "failed", 502
    try:
        r = json.loads(rec["result"])
    except ValueError:
        return None, f"{machine} sent something unreadable (an older reporter?)", 502
    if not isinstance(r, dict):
        return None, f"{machine} sent something unreadable (an older reporter?)", 502
    return r, None, 200


def chat_view(q):
    """(status, body) for GET /api/chat: a session as chat messages. Read-only; tool output is never included.

    ?pane=<id>|<machine>/<id>&since=<offset>|&before=<a message's `at`>   a pane on this computer or on a reporter (needs --allow-control there)
    ?tool=claude|codex|opencode&session=<id>&cwd=<dir>  a session on this computer or a reporter (view-only)
    """
    one = lambda k: (q.get(k) or [""])[0]
    since = one("since")
    since = int(since) if since.isdecimal() else None
    before = int(one("before")) if one("before").isdecimal() else None
    if one("session"):
        tool, sid = one("tool"), one("session")
        if tool not in kinds.CHATS or not transcripts.SAFE_ID.match(sid):
            return 400, {"error": "bad session"}
        far = one("machine")
        if far and far != gitview.machine_name():                       # a past session on a reporter (resume picker → another agent)
            rec = MACHINES.get(far)
            if not rec:
                return 404, {"error": "unknown machine"}
            if not rec["data"].get("control"):
                return 403, {"error": f"{far} is observer-only: start its reporter with --allow-control to read chats from the God View"}
            if time.time() - rec["t"] > STALE_S:
                return 409, {"error": f"{far} is not reporting right now"}
            r, err, status = _remote_chat(far, "read_past", {"tool": tool, "session": sid, "cwd": one("cwd"), **({"before": before} if before is not None else {})})
            if err:
                return status, {"error": err}
            return (404 if r.get("error") else 200), r
        if tool == "opencode":
            r = load_conversation(sid, before, 60)
            if not r or not r.get("messages"):
                return 404, {"error": "transcript not found yet", "tool": tool}
            return 200, dict(r, tool=tool)
        r = transcripts.read(tool, sid, one("cwd"), since=since, before=before)
        return (404 if r.get("error") else 200), r
    machine, _, pane = one("pane").rpartition("/")
    if not ID_RE.match(pane or ""):
        return 400, {"error": "bad pane id"}
    if machine:
        rec = MACHINES.get(machine)
        if not rec:
            return 404, {"error": "unknown machine"}
        if not rec["data"].get("control"):
            return 403, {"error": f"{machine} is observer-only: start its reporter with --allow-control to read chats from the God View"}
        if time.time() - rec["t"] > STALE_S:
            return 409, {"error": f"{machine} is not reporting right now"}
        r, err, status = _remote_chat(machine, "read_chat", {"pane": pane, **({"since": since} if since is not None else {}), **({"before": before} if before is not None else {})})
        if err:
            return status, {"error": err}
        if not r.get("error") and r.get("tool") == "opencode":
            r["replace"] = True                                 # OpenCode sends the newest page each poll, never a delta
        return (409 if r.get("unclear") else 404 if r.get("error") else 200), r
    p = local_pane(pane)
    if not p:
        return 404, {"error": "no such pane"}
    tool = p.get("agent") or ""
    sid, unclear = beacon.chat_on_screen(p, [p, *(x for i, x in PANE_META["panes"].items() if i != pane)], db=OC_DB)
    if unclear:                                              # no chat beats someone else's
        return 409, {"error": beacon.UNCLEAR, "unclear": True, "tool": tool}
    if tool == "opencode":                                   # OpenCode keeps its chat in its database: newest page, replaced on every poll
        if not sid:
            return 404, {"error": "no OpenCode session found for that pane", "tool": tool}
        r = load_conversation(sid, before, 40, turn=True) or {}
        return 200, {"tool": tool, "session": sid, "messages": [dict(m, at=m.get("time")) for m in r.get("messages", [])], "more": r.get("more", False), "replace": True}
    r = transcripts.read(tool, sid, p.get("cwd") or "", since=since, before=before)
    return (404 if r.get("error") else 200), r


def mark_undone(body):
    """Messages that were taken back say so: the agents keep them in their records."""
    spans = SHARED.undone(str(body.get("session") or "")) if isinstance(body, dict) else []
    for m in body.get("messages") or [] if spans else []:
        if any(a <= (m.get("time") or 0) <= b for a, b in spans):
            m["undone"] = True
    if spans:
        body["undone"] = spans                               # also for messages a device already has
    return body


def undo_turn(pane, sign="", code=True, ask=None, chat=None):
    """(status, body): what taking back an agent's last turn would do, or with the `sign` of that answer, do it."""
    machine, _, p = pane.rpartition("/")
    args = {"pane": p, **({"sign": sign, "code": code} if sign else {})}
    _, talk = (chat or chat_view)({"pane": [pane]})
    talk = mark_undone(talk) if isinstance(talk, dict) else {}
    said = [m for m in talk.get("messages") or [] if m.get("role") == "user" and not m.get("undone") and any(i.get("t") == "text" for i in m.get("items") or [])]
    words = lambda m: "\n".join(i.get("text") or "" for i in m["items"] if i.get("t") == "text")   # noqa: E731
    if ask:
        ok, r = ask(machine, args)
    else:
        ok, r = remote_op(machine, "undo_turn", args, 45) if machine else beacon.execute({"op": "undo_turn", "args": args})
    if not ok:
        r = str(r)
        old = "is not allowed" in r or r == "bad command"
        return 409, {"ok": False, "error": f"{machine}'s reporter is too old for this: update it" if old else r[:300]}
    try:
        r = json.loads(r)
    except ValueError:
        r = None
    if not isinstance(r, dict):
        return 502, {"ok": False, "error": "it answered something unreadable"}
    if not sign:
        shown = "".join(str(r.get("message") or "").split())[:60]
        at = next((m for m in reversed(said) if "".join(words(m).split()).startswith(shown)), None)      # the whole message, where its menu cuts it
        return 200, {"ok": True, "message": words(at) if at else str(r.get("message") or ""), "time": (at or {}).get("time"), "effect": str(r.get("effect") or "")[:400],
                     "warning": str(r.get("warning") or "")[:400], "code": bool(r.get("code")), "sign": str(r.get("sign") or "")[:40]}
    return 200, {"ok": True, "session": str(talk.get("session") or ""), "tool": talk.get("tool")}


SENT_AT = {}                          # machine -> when the hub last sent it something to do


def talk_view(now=None):
    """Seconds since each computer last reported to the hub, and since the hub last sent it something: the lines on the globe."""
    now = now if now is not None else time.time()
    return {m: {"heard": round(max(0.0, now - rec["t"]), 1), "sent": round(max(0.0, now - SENT_AT[m]), 1) if m in SENT_AT else None}
            for m, rec in machines_items()}


APP_API = 1                           # goes up only when an older app could no longer work with this hub
APP_FEATURES = ("sync", "push", "live", "later", "pet", "resume", "repos", "photo", "front", "talk", "shared", "later_handover", "commands", "sites", "search", "pulls", "undo", "end", "pane_names", "later_at", "carry_on", "pictures", "groups", "files", "stuck", "moves", "joins")


def enqueue_command(machine, op, args):
    if not isinstance(args, dict):
        raise ValueError("command args must be an object")
    try:
        if len(json.dumps(args)) > CMD_ARGS_MAX:
            raise ValueError("command is too large")
    except (TypeError, ValueError) as e:
        raise ValueError("command args are not serializable" if isinstance(e, TypeError) else str(e)) from None
    cid = secrets.token_urlsafe(9)
    now = time.time()
    with CMD_LOCK:
        for k in [k for k, v in PENDING.items() if now - v["t"] > 300]:          # forget old ones
            old = PENDING.pop(k, None)
            if old and old.get("machine"):
                COMMANDS[old["machine"]] = [c for c in COMMANDS.get(old["machine"], []) if c["id"] != k]
        PENDING[cid] = {"event": threading.Event(), "ok": None, "result": "", "t": now, "machine": machine}
        q = COMMANDS.setdefault(machine, [])
        while len(q) >= CMD_QUEUE_MAX:
            dropped = q.pop(0)
            rec = PENDING.get(dropped["id"])
            if rec is not None:
                rec.update(ok=False, result="the hub's command queue for that machine was full")
                rec["event"].set()
        q.append({"id": cid, "op": op, "args": args, "t": now})
        SENT_AT[machine] = now
        CMD_READY.setdefault(machine, threading.Event()).set()             # wake that machine's long-poll
    return cid


def await_command(cid, machine, wait):
    """Wait for one queued command's answer; always remove it from PENDING and withdraw it from the queue on timeout.
    Returns (record or None on timeout, still_queued)."""
    with CMD_LOCK:
        rec = PENDING.get(cid)
    if rec is None:
        return None, False
    answered = rec["event"].wait(wait)
    with CMD_LOCK:
        PENDING.pop(cid, None)
        queued = COMMANDS.get(machine, [])
        still = any(c["id"] == cid for c in queued)
        if still:
            COMMANDS[machine] = [c for c in queued if c["id"] != cid]
    return (rec if answered else None), still


def take_commands(machine, wait=0):
    """Commands queued for a machine. wait>0: hold up to that many seconds until one is queued (the reporter's long-poll)."""
    if wait:
        with CMD_LOCK:
            ev = CMD_READY.setdefault(machine, threading.Event())
            ready = bool(COMMANDS.get(machine))
            if not ready:
                ev.clear()                                  # drop a stale wake-up from a command that was withdrawn or timed out
        if not ready:
            ev.wait(wait)
    with CMD_LOCK:
        cmds, COMMANDS[machine] = COMMANDS.get(machine, []), []
        CMD_READY.setdefault(machine, threading.Event()).clear()
    return [c for c in cmds if time.time() - c["t"] < 60]            # a command nobody collected within a minute is dropped


def finish_command(cid, ok, result):
    with CMD_LOCK:
        rec = PENDING.get(cid)
    if not rec:
        return False
    rec["ok"], rec["result"] = bool(ok), str(result)[:60000]          # a folder listing or a project summary is far longer than "ok"
    rec["event"].set()
    return True


def audit_tail(n):
    """The last n audit records, reading only the end of a potentially large log."""
    n = max(1, min(int(n or 0), 300))
    with AUDIT_LOCK:
        try:
            size = AUDIT_FILE.stat().st_size
            with AUDIT_FILE.open("rb") as f:
                want = max(65536, n * 4096)
                if size > want:
                    f.seek(size - want)
                    raw = f.read().decode("utf-8", "replace")
                    raw = raw.split("\n", 1)[1] if "\n" in raw else ""
                else:
                    raw = f.read().decode("utf-8", "replace")
        except OSError:
            return []
    out = []
    for ln in raw.splitlines()[-n:]:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


def local_scan_roots():
    """Development folders to search for repositories: the "scan" list in repos.json."""
    try:
        return [os.path.expanduser(x) for x in json.loads((DATA / "repos.json").read_text()).get("scan", []) if isinstance(x, str)]
    except (OSError, ValueError, AttributeError):
        return []


def local_repo_paths():
    """[(folder, project label)] for this project, every agent's folder, and anything listed in repos.json."""
    items = [(str(ROOT), ROOT.name)]
    ok, d = herdr("api", "snapshot", timeout=10)
    if ok:
        snap = d["result"]["snapshot"]
        labels = {w["workspace_id"]: w.get("label") for w in snap.get("workspaces", [])}
        items += [(p["cwd"], labels.get(p.get("workspace_id"))) for p in snap["panes"] if p.get("cwd") and not p.get("restore_error")]
    try:
        items += [(os.path.expanduser(x), None) for x in json.loads((DATA / "repos.json").read_text()).get("repos", []) if isinstance(x, str)]
    except (OSError, ValueError, AttributeError):
        pass
    return items


def _repo_view(r, n):
    cs = r["commits"][:n]
    return {"name": r["name"], "project": r.get("project") or "", "path": r["path"].replace(str(Path.home()), "~", 1),
            "branch": r["branch"], "dirty": r["dirty"], "remote": r.get("remote") or "", "ahead": r.get("ahead", 0), "behind": r.get("behind", 0), "n": len(cs),
            "last_t": cs[0]["t"] if cs else 0, "rows": gitview.layout(cs), "review": r.get("review") or []}


def git_payload(n=40):
    n, now = max(5, min(n, 120)), time.time()
    if GIT_LOCAL["data"] is None or now - GIT_LOCAL["t"] > 15 or GIT_LOCAL["n"] != n:
        tops = gitview.pick_repos(local_repo_paths(), local_scan_roots() + [os.path.expanduser(x) for x in load_roots().get(gitview.machine_name(), [])], 20, beacon.known_dirs())     # repo folder -> project label
        repos = [r for r in POOL.map(lambda t: gitview.collect_repo(t, n), list(tops)) if r]
        for r in repos:
            r["project"] = tops.get(r["path"]) or ""
        GIT_LOCAL.update(t=now, n=n, data=repos)
    machines = [{"machine": gitview.machine_name(), "local": True, "age": int(now - GIT_LOCAL["t"]),
                 "repos": [_repo_view(r, n) for r in GIT_LOCAL["data"]]}]
    for name, rec in sorted(GIT_REMOTE.items()):
        machines.append({"machine": name, "local": False, "age": int(now - rec["t"]), "repos": [_repo_view(r, n) for r in rec["repos"]]})
    return {"machines": machines, "now": now}


AGENT_REPOS = {}                   # pane -> (when, answer)


def agent_commands(pane, ask=None):
    """(status, body): the / commands a session's agent offers, its own and yours. A computer that can't say (its reporter is older, or
    doesn't answer) still gets the ones every such agent has, with "partial"."""
    machine, _, pid = str(pane or "").rpartition("/")
    if not ID_RE.match(pid):
        return 400, {"error": "bad pane id"}
    if not machine:
        p = local_pane(pid)
        return (200, agentcmds.commands(p.get("agent") or "", p.get("cwd") or "")) if p else (404, {"error": "no such pane"})
    rec = MACHINES.get(machine)
    p = next((x for x in rec["data"]["panes"] if x.get("pane_id") == pid), None) if rec else None
    if not p:
        return 404, {"error": "no such pane"}
    tool = p.get("agent") or ""
    if rec["data"].get("control") and time.time() - rec["t"] <= STALE_S:
        r, err, _ = (ask or _remote_chat)(machine, "read_commands", {"pane": pid})
        if not err and isinstance(r.get("commands"), list):
            return 200, {"tool": str(r.get("tool") or tool)[:20], "commands": clean_commands(r["commands"])}
    return 200, {"tool": tool, "commands": agentcmds.built_in(tool), "partial": True}


def _pane_place(pane):
    """(machine, pane id, its row or None) for an agent the app names."""
    machine, _, pid = str(pane or "").rpartition("/")
    if not ID_RE.match(pid):
        return machine, "", None
    if not machine:
        return "", pid, local_pane(pid)
    rec = MACHINES.get(machine)
    return machine, pid, next((x for x in rec["data"]["panes"] if x.get("pane_id") == pid), None) if rec and rec["data"].get("control") and time.time() - rec["t"] <= STALE_S else None


def agent_pictures(pane, ask=None):
    """(status, body): the pictures an agent made or named, newest first."""
    machine, pid, p = _pane_place(pane)
    if not p or not p.get("agent"):
        return 404, {"error": "that session can't be reached right now"}
    if not machine:
        return 200, pictures.listing(p.get("cwd") or "", beacon.session_record(p))
    r, err, status = (ask or _remote_chat)(machine, "list_pictures", {"pane": pid})
    if err:
        return (409, {"error": f"{machine}'s reporter is too old for this"}) if "not allowed" in err else (status, {"error": err})
    out = []
    for x in (r.get("pictures") or [])[:pictures.MOST]:
        if isinstance(x, dict) and isinstance(x.get("path"), str) and isinstance(x.get("size"), int) and isinstance(x.get("time"), (int, float)):
            out.append({"path": x["path"][:1000], "name": os.path.basename(x["path"])[:200], "size": x["size"], "time": x["time"]})
    return 200, {"pictures": out}


def agent_picture(pane, path, ask=None):
    """(status, type, bytes) of one of them, or (status, None, why)."""
    machine, pid, p = _pane_place(pane)
    if not p or not p.get("agent"):
        return 404, None, "that session can't be reached right now"
    record = None if machine else beacon.session_record(p)

    def piece(at):
        if not machine:
            ok, r = pictures.part(path, at, p.get("cwd") or "", record)
            return (r, None) if ok else (None, r)
        r, err, _ = (ask or _remote_chat)(machine, "get_picture", {"pane": pid, "path": path, "at": at}, 30)
        return r, err
    first, err = piece(0)
    try:
        if err:
            return 409, None, err
        size, what, data = first["size"], first["type"], [base64.b64decode(first["data"])]
        if not isinstance(size, int) or not 0 < size <= pictures.MAX or what not in ("image/jpeg", "image/png", "image/gif", "image/webp"):
            return 502, None, "that computer sent something unreadable"
        with ThreadPoolExecutor(4) as pool:                       # its reporter takes several at a time
            for r, err in pool.map(piece, range(pictures.PART, size, pictures.PART)):
                if err:
                    return 502, None, err
                data.append(base64.b64decode(r["data"]))
    except (KeyError, TypeError, ValueError):
        return 502, None, "that computer sent something unreadable"
    whole = b"".join(data)
    return (200, what, whole) if len(whole) == size and pictures.kind(whole[:16]) == what else (502, None, "that picture changed while it was sent, try again")


def all_pulls(ask=None):
    """Your open pull requests, from the first computers signed in to GitHub. `machine` says which one can merge it."""
    found, why, old, lock, now, me = {}, {}, [], threading.Lock(), time.time(), gitview.machine_name()

    def take(machine, r):
        with lock:
            if r.get("why"):
                why[machine] = str(r["why"])[:200]
            for p in r.get("pulls") or []:
                if isinstance(p, dict) and re.match(r"^https://github\.com/", str(p.get("url") or "")) and p["url"] not in found:
                    found[p["url"]] = {**p, "machine": machine}

    def far(machine):
        r, err, _ = (ask or _remote_chat)(machine, "list_pulls", {"pane": "w0:p0"}, 30)
        if err:
            with lock:
                old.append(machine)
        else:
            take(machine, r)
    jobs = [threading.Thread(target=lambda: take(me, pulls.listing() or {}), daemon=True)]
    jobs += [threading.Thread(target=far, args=(m,), daemon=True) for m, rec in machines_items() if rec["data"].get("control") and now - rec["t"] <= STALE_S]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join(32)
    with lock:
        return 200, {"pulls": sorted(found.values(), key=lambda p: str(p.get("updated") or ""), reverse=True), "why": dict(why), "silent": sorted(old), "back": BACK.view()}


def failing_pull(machine, repo, number):
    """checkback.failing on the computer that is signed in to GitHub. Returns (ok, dict or why)."""
    if not machine or machine == gitview.machine_name():
        return checkback.failing(repo, number)
    ok, said = remote_op(machine, "pull_failing", {"repo": repo, "number": number}, wait=90)
    if not ok:
        return False, f"{machine}'s reporter is too old for this: update it" if "is not allowed" in str(said) else str(said)[:300]
    try:
        d = json.loads(said)
        ok = all(isinstance(d.get(k), str) for k in ("repo", "url", "head", "prompt")) and isinstance(d.get("number"), int)
    except (ValueError, AttributeError):
        ok = False
    return (True, d) if ok else (False, "the answer can't be read")


CHECK_BACK_S = 300


def check_back_tick(ask=None, rows=None, brief=None, tell=None):
    """Later failures of the pull requests a person asked this for. Nothing is asked of GitHub when there are none."""
    if not any(x["on"] for x in BACK.view().values()):
        return

    def listing(machine):
        if not machine or machine == gitview.machine_name():
            return pulls.listing()
        r, err, _ = _remote_chat(machine, "list_pulls", {"pane": "w0:p0"}, 30)
        return None if err else r

    def send(pane, row, text, tid):
        try:
            LATER.add(pane, row[1], text, tid, time.time(), *row[2:])
        except later.LaterError:
            return False
        audit_system("check_back", {"pane": pane, "again": 1})
        return True

    def notify(x, words):
        machine = x["pane"].rpartition("/")[0]
        PUSH.notify_event("stuck", x["pane"], name=NAMED.view().get(x["pane"]) or "", workspace=x["repo"].rpartition("/")[2], machine=machine or gitview.machine_name(), detail=words, now=time.time())
    BACK.tick(ask or listing, rows if rows is not None else later_rows(), brief or failing_pull, send, tell or notify)


def check_back_forever():
    while True:
        time.sleep(CHECK_BACK_S)
        try:
            check_back_tick()
            health_record("check_back", True)
        except Exception as e:                                # one bad look must not end it
            health_record("check_back", False, e)


def check_back_op(b, rows=None):
    """read: what an agent would be told; send: give it to one (a person read it); stop: no later failures. Returns (status, body)."""
    op, machine, pane = b.get("op"), str(b.get("machine") or ""), b.get("pane")
    try:
        if op == "stop":
            BACK.stop(str(b.get("url") or ""))
            return 200, {"ok": True}
        if op not in ("read", "send"):
            return 400, {"ok": False, "error": "bad request"}
        if op == "send" and (not isinstance(pane, str) or not ID_RE.match(pane.rpartition("/")[2])):
            return 400, {"ok": False, "error": "choose which agent gets it"}
        ok, p = failing_pull(machine, b.get("repo"), b.get("number"))
        if not ok:
            return 400, {"ok": False, "error": p}
        if op == "read":
            return 200, {"ok": True, **p}
        if p["head"] != b.get("head"):
            return 409, {"ok": False, "error": "something was pushed to it since you looked: read it again"}
        row = (rows if rows is not None else later_rows()).get(pane)
        if not row:
            return 400, {"ok": False, "error": "that agent can't get messages from here"}
        if b.get("again") is True and not row[2]:
            return 400, {"ok": False, "error": "God View can't tell which chat that terminal shows, so it can't send later failures to it. Take the tick off to send this one."}
        LATER.add(pane, row[1], b.get("text"), "check-" + secrets.token_hex(8), time.time(), *row[2:])
        BACK.put(p, machine, pane, row[2], b.get("again") is True)
        return 200, {"ok": True, "state": "now" if row[0] in later.FREE else "queued"}
    except (checkback.BackError, later.LaterError) as e:
        return 400, {"ok": False, "error": str(e)}


def merge_pull(b):
    machine, args = str(b.get("machine") or ""), {k: b.get(k) for k in ("repo", "number", "head")}
    ok, said = pulls.merge(**args) if not machine or machine == gitview.machine_name() else remote_op(machine, "merge_pull", args, wait=75)
    return (200, {"ok": True, "message": said}) if ok else (409, {"ok": False, "error": str(said)[:300]})


def _clean_found(machine, chats, live):
    out = []
    for c in chats[:chatsearch.MOST_CHATS] if isinstance(chats, list) else []:
        if not isinstance(c, dict) or c.get("tool") not in kinds.FULL or not transcripts.SAFE_ID.match(str(c.get("session") or "")):
            continue
        num = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else 0   # noqa: E731
        hits = [{"role": "user" if h.get("role") == "user" else "assistant", "time": num(h.get("time")), "to": num(h.get("to")), "text": str(h.get("text") or "")[:400]}
                for h in (c.get("hits") or [])[:chatsearch.HITS] if isinstance(h, dict)]
        if hits:
            out.append({"machine": machine, "tool": c["tool"], "session": c["session"], "title": str(c.get("title") or "")[:120], "cwd": str(c.get("cwd") or "")[:300],
                        "updated": num(c.get("updated")), "hits": hits, "pane": live.get(c["session"])})
    return out


def search_chats(q, ask=None):
    """Words in what was said, on every computer that lets the hub read chats: newest first. `pane` is there when that session runs now."""
    if len("".join(chatsearch.words_of(q))) < 2:
        return 400, {"error": "type at least two letters"}
    chats, silent, partial, lock, now = [], [], [], threading.Lock(), time.time()

    def take(machine, r, live):
        with lock:
            chats.extend(_clean_found(machine, r.get("chats"), live))
            if r.get("partial"):
                partial.append(machine)

    def here():
        live = {sid: p for p, sid in list(PANE_SESSIONS.items())}
        local_pane("")
        for p in list(PANE_META["panes"].values()):
            sid = (p.get("agent_session") or {}).get("value")
            if sid:
                live[sid] = p["pane_id"]
        take(gitview.machine_name(), chatsearch.search(q), live)

    def far(machine, panes):
        r, err, _ = (ask or _remote_chat)(machine, "search_chats", {"pane": "w0:p0", "q": q[:200]}, 18)
        if err or not isinstance(r.get("chats"), list):
            with lock:
                silent.append(machine)
        else:
            take(machine, r, {p["session_id"]: f"{machine}/{p['pane_id']}" for p in panes if p.get("session_id")})
    jobs = [threading.Thread(target=here, daemon=True)]
    jobs += [threading.Thread(target=far, args=(m, rec["data"].get("panes") or []), daemon=True) for m, rec in machines_items() if rec["data"].get("control") and now - rec["t"] <= STALE_S]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join(20)
    with lock:
        return 200, {"chats": sorted(chats, key=lambda c: -max(h["time"] for h in c["hits"]))[:60], "silent": sorted(silent), "partial": sorted(partial)}


def all_sites(ask=None):
    """The web sites being built on every computer that lets the hub act, and which computers couldn't say."""
    found, silent, lock, now = [], [], threading.Lock(), time.time()

    def add(machine, rows):
        with lock:
            for x in rows[:sites.MOST]:
                if isinstance(x, dict) and isinstance(x.get("port"), int) and 0 < x["port"] < 65536:
                    found.append({"machine": machine, "port": x["port"], "title": str(x.get("title") or "")[:80], "cwd": str(x.get("cwd") or "")[:300], "by": str(x.get("by") or "")[:40]})

    def far(machine):
        r, err, _ = (ask or _remote_chat)(machine, "list_sites", {"pane": "w0:p0"}, 12)
        if err or not isinstance(r.get("sites"), list):
            with lock:
                silent.append(machine)
        else:
            add(machine, r["sites"])
    jobs = [threading.Thread(target=lambda: add(gitview.machine_name(), sites.running()), daemon=True)]
    jobs += [threading.Thread(target=far, args=(m,), daemon=True) for m, rec in machines_items() if rec["data"].get("control") and now - rec["t"] <= STALE_S]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join(15)
    with lock:
        return 200, {"sites": sorted(found, key=lambda x: (x["machine"], x["port"])), "silent": sorted(silent)}


def open_site(machine, port, who, ask=None):
    """Let the device at `who` reach a site on one computer. (status, body)"""
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        return 400, {"ok": False, "error": "bad port"}
    if not machine or machine == gitview.machine_name():
        ok, said = sites.DOORS.open(port, who)
        return (200, {"ok": True, "url": said}) if ok else (409, {"ok": False, "error": said})
    rec = MACHINES.get(machine)
    if not rec or time.time() - rec["t"] > STALE_S:
        return 409, {"ok": False, "error": f"{machine} is not reporting right now"}
    if not rec["data"].get("control"):
        return 403, {"ok": False, "error": f"{machine} does not allow controlling it"}
    r, err, _ = (ask or _remote_chat)(machine, "open_site", {"pane": "w0:p0", "port": port, "who": who}, 20)
    if err:
        return 409, {"ok": False, "error": f"{machine}'s reporter is too old to open sites: update it" if "is not allowed" in err or err == "bad command" else err[:300]}
    url = str(r.get("url") or "")
    if not re.fullmatch(r"http://[0-9.]{7,15}:\d{2,5}", url):
        return 502, {"ok": False, "error": f"{machine} sent something unreadable"}
    return 200, {"ok": True, "url": url}


def type_line(pane, text, run=None):
    """Type a message into a session here and press Enter. Returns (ok, result) as herdr() does."""
    run = run or herdr
    if text.startswith("/") and beacon.needs_a_pause(text, (local_pane(pane) or {}).get("agent")):
        ok, d = run("pane", "send-text", pane, text, timeout=30)
        time.sleep(beacon.MENU_S)
        return run("pane", "send-keys", pane, "enter", timeout=30) if ok else (ok, d)
    return run("pane", "run", pane, text, timeout=30)


def clean_commands(items):
    """Another computer's list, with only what the app expects."""
    out = []
    for x in items[:agentcmds.MOST + 60]:
        if not isinstance(x, dict) or not re.fullmatch(r"[/$][A-Za-z0-9_.:/-]{1,80}", str(x.get("name") or "")):
            continue
        e = {"name": x["name"], "help": str(x.get("help") or "")[:200], "kind": "yours" if x.get("kind") == "yours" else "built-in"}
        e.update({k: x[k][:200] for k in ("ask", "arg", "note") if isinstance(x.get(k), str) and x[k]})
        if x.get("menu") is True:
            e["menu"] = True
        if isinstance(x.get("pick"), list):
            e["pick"] = [str(v)[:40] for v in x["pick"][:12]]
        out.append(e)
    return out


def agent_repos(pane, now=None, chat=None):
    """The repositories a session works in, the likeliest first: those whose files it touched, and the one its folder is in."""
    now = now or time.time()
    hit = AGENT_REPOS.get(pane)
    if hit and now - hit[0] < 8:
        return hit[1]
    machine, _, pid = str(pane or "").rpartition("/")
    if machine:
        rec = MACHINES.get(machine)
        p = next((x for x in (rec or {"data": {"panes": []}})["data"]["panes"] if x.get("pane_id") == pid), None)
        repos = (GIT_REMOTE.get(machine) or {}).get("repos", [])
    else:
        p = local_pane(pid)
        if p:
            git_payload()
        repos = GIT_LOCAL["data"] or []
    if not p:
        return 404, {"error": "no such pane"}
    cwd, by = p.get("cwd") or "", {r["path"]: r for r in repos}
    try:
        st, said = (chat or chat_view)({"pane": [pane]})
    except Exception:
        st, said = 500, {}
    weight = gitview.worked_in(list(by), cwd, said.get("messages") if st == 200 else [])
    here = max((t for t in by if cwd == t or cwd.startswith(t.rstrip("/") + "/")), key=len, default=None)
    order = sorted(set(weight) | ({here} if here else set()), key=lambda t: -weight.get(t, 0))[:8]
    out = []
    for t in order:
        r = by[t]
        cs = gitview.own_commits(r["commits"]) or r["commits"]
        out.append({"name": r["name"], "path": t, "machine": machine or gitview.machine_name(), "branch": r["branch"], "dirty": r["dirty"],
                    "ahead": r.get("ahead", 0), "behind": r.get("behind", 0), "last_t": cs[0]["t"] if cs else 0, "here": t == here,
                    "rows": [{k: c[k] for k in ("h", "t", "a", "s")} for c in cs[:15]]})
    answer = 200, {"repos": out, "read": st == 200}
    if len(AGENT_REPOS) > 200:
        AGENT_REPOS.clear()
    AGENT_REPOS[pane] = (now, answer)
    return answer


def repo_lookup(machine, shown):
    """The real folder of a repository the git panel lists, found by the path the panel shows. Returns (is_local, path) or (None, None)."""
    home = str(Path.home())
    norm = lambda p: str(p).replace(home, "~", 1)   # noqa: E731
    if not machine or machine == gitview.machine_name():
        for r in GIT_LOCAL["data"] or []:
            if shown in (r["path"], norm(r["path"])):
                return True, r["path"]
        return None, None
    for r in (GIT_REMOTE.get(machine) or {}).get("repos", []):
        if shown in (r["path"], norm(r["path"])):
            return False, r["path"]
    return None, None


def git_view(machine, shown, rev=None):
    """Text of one commit (rev) or of the uncommitted changes, for a repository the git panel lists. Returns (status, body)."""
    local, path = repo_lookup(machine, shown)
    if path is None:
        return 404, {"ok": False, "error": "that repository is not in the git panel"}
    if rev is not None and not gitview.HEX.match(rev):
        return 400, {"ok": False, "error": "bad commit id"}
    if local:
        txt = gitview.show_commit(path, rev) if rev else gitview.worktree_diff(path)
        return (200, {"ok": True, "text": txt}) if txt is not None else (404, {"ok": False, "error": "no such commit"})
    rec = MACHINES.get(machine)
    if not rec or time.time() - rec["t"] > STALE_S:
        return 409, {"ok": False, "error": f"{machine} is not reporting right now"}
    if not rec["data"]["control"]:
        return 403, {"ok": False, "error": f"{machine} does not allow controlling it, so its changes cannot be shown (start its reporter with --allow-control)"}
    cid = enqueue_command(machine, "git_show" if rev else "git_diff", {"pane": "w0:p0", "path": path, "rev": rev})
    r, _ = await_command(cid, machine, CMD_WAIT_S)
    if r is None:
        return 504, {"ok": False, "error": "the computer did not answer in time"}
    return (200, {"ok": True, "text": r["result"]}) if r["ok"] else (502, {"ok": False, "error": r["result"]})


GIT_WRITE_WAIT_S = 110            # a push or pull can take a while on a slow link


def branch_action(machine, shown, kind, branch):
    """diff / merge / set_aside for an agent branch in a repository the git panel lists, here or through a reporter. Returns (status, body)."""
    if kind not in ("diff", "merge", "set_aside") or not gitview.AGENT_BRANCH.match(str(branch or "")):
        return 400, {"ok": False, "error": "bad branch action"}
    local, path = repo_lookup(machine, shown)
    if path is None:
        return 404, {"ok": False, "error": "that repository is not in the git panel"}
    if local:
        if kind == "diff":
            txt = gitview.branch_diff(path, branch)
            return (200, {"ok": True, "text": txt}) if txt is not None else (404, {"ok": False, "error": "no such agent branch"})
        ok, msg = (gitview.merge_branch if kind == "merge" else gitview.set_aside)(path, branch)
        GIT_LOCAL["data"] = None
        return (200 if ok else 400), {"ok": ok, "message": msg, "error": None if ok else msg}
    rec = MACHINES.get(machine)
    if not rec or time.time() - rec["t"] > STALE_S:
        return 409, {"ok": False, "error": f"{machine} is not reporting right now"}
    if not rec["data"]["control"]:
        return 403, {"ok": False, "error": f"{machine} does not allow controlling it (start its reporter with --allow-control)"}
    cid = enqueue_command(machine, {"diff": "git_branch_diff", "merge": "git_merge", "set_aside": "git_set_aside"}[kind], {"pane": "w0:p0", "path": path, "branch": branch})
    r, _ = await_command(cid, machine, GIT_WRITE_WAIT_S)
    if r is None:
        return 504, {"ok": False, "error": "the computer did not answer in time"}
    if kind == "diff":
        return (200, {"ok": True, "text": r["result"]}) if r["ok"] else (404, {"ok": False, "error": r["result"]})
    return (200, {"ok": True, "message": r["result"], "error": None}) if r["ok"] else (400, {"ok": False, "message": r["result"], "error": r["result"]})


TRIES = tries.Tries(DATA / "tries.json")          # one task given to several agents, and which try was kept


def tries_op(b):
    """start / keep / aside / forget for comparing several agents on one task. Returns (status, body)."""
    op, rid = b.get("op"), str(b.get("id") or "")
    try:
        if op == "start":
            machine, path = str(b.get("machine") or ""), str(b.get("path") or "")
            if repo_lookup(machine, path)[1] is None:
                return 404, {"ok": False, "error": "that repository is not in the git panel"}
            machine = "" if machine == gitview.machine_name() else machine

            def go(m, args, step):
                code, out = start_isolated(m, args, step)
                if m and isinstance(out.get("result"), dict):
                    for a in out["result"].get("agents") or []:
                        a["pane"] = f"{m}/{a.get('pane')}"
                return code, out
            return 200, {"ok": True, "id": TRIES.start(machine, path, b.get("task"), b.get("who"), go)}
        if op == "forget":
            TRIES.forget(rid)
            return 200, {"ok": True}
        x = TRIES.get(rid)
        if op == "keep":
            t = TRIES.get(rid, b.get("n"))
            if not t["branch"]:
                return 400, {"ok": False, "error": "it has no branch"}
            if _pane_status(t["pane"]) in ("working", "blocked"):
                return 409, {"ok": False, "error": "it is still working"}
            st, body = branch_action(x["machine"], x["path"], "merge", t["branch"])
            if body.get("ok"):
                TRIES.put(rid, kept=b["n"])
            return st, body
        if op == "aside":                                      # the ones that weren't kept; one that is busy or has work that isn't committed stays
            if x["kept"] is None:
                return 400, {"ok": False, "error": "keep one first"}
            said = []
            for n, t in enumerate(x["tries"]):
                if n == x["kept"] or not t["branch"] or t["state"] == "aside":
                    continue
                if _pane_status(t["pane"]) in ("working", "blocked"):
                    said.append(f"{t['tool']}: still working")
                    continue
                body = branch_action(x["machine"], x["path"], "set_aside", t["branch"])[1]
                if body.get("ok"):
                    TRIES.put(rid, n, state="aside", said="set aside")
                else:
                    said.append(f"{t['tool']}: {body.get('error')}")
            return 200, {"ok": True, "left": said}
    except tries.TryError as e:
        return 400, {"ok": False, "error": str(e)}
    return 400, {"ok": False, "error": "bad request"}


def github_op(op, b):
    """pull_plan / pull_open / issue_list / issue_read for a repository the git panel lists, here or through a reporter. Returns (status, body)."""
    machine, args = str(b.get("machine") or ""), {k: b.get(k) for k in ("branch", "head", "title", "text", "draft", "number")}
    local, path = repo_lookup(machine, str(b.get("path") or ""))
    if path is None:
        return 404, {"ok": False, "error": "that repository is not in the git panel"}
    if local:
        ok, said = ghwork.run(op, path, args)
    else:
        ok, said = remote_op(machine, op, {**args, "path": path}, wait=GIT_WRITE_WAIT_S if op == "pull_open" else 60)
        if ok:
            try:
                said = json.loads(said)
            except ValueError:
                ok, said = False, "the answer can't be read"
        elif "is not allowed" in str(said):
            said = f"{machine}'s reporter is too old for this: update it"
    return (200, {"ok": True, **said}) if ok else (400, {"ok": False, "error": str(said)[:400]})


def git_write(machine, shown, kind, message=None):
    """Commit all, fast-forward pull, or push the current branch of a repository the git panel lists, on this computer or another one
    (through its reporter, which must allow control). Never forces. Returns (status, body)."""
    if kind not in ("commit", "pull", "push"):
        return 400, {"ok": False, "error": "unknown git action"}
    local, path = repo_lookup(machine, shown)
    if path is None:
        return 404, {"ok": False, "error": "that repository is not in the git panel"}
    if local:
        ok, msg = {"commit": lambda: gitview.commit_all(path, message), "pull": lambda: gitview.pull_ff(path), "push": lambda: gitview.push_current(path)}[kind]()
        GIT_LOCAL["data"] = None                                               # show the new state right away
        return (200 if ok else 400), {"ok": ok, "message": msg, "error": None if ok else msg}
    rec = MACHINES.get(machine)
    if not rec or time.time() - rec["t"] > STALE_S:
        return 409, {"ok": False, "error": f"{machine} is not reporting right now"}
    if not rec["data"]["control"]:
        return 403, {"ok": False, "error": f"{machine} does not allow controlling it (start its reporter with --allow-control)"}
    cid = enqueue_command(machine, "git_" + kind, {"pane": "w0:p0", "path": path, "message": message})
    r, _ = await_command(cid, machine, GIT_WRITE_WAIT_S)
    if r is None:
        return 504, {"ok": False, "error": "the computer did not answer in time (the action may still finish there)"}
    return (200, {"ok": True, "message": r["result"], "error": None}) if r["ok"] else (400, {"ok": False, "message": r["result"], "error": r["result"]})


def preview_action(machine, name, action):
    """Start, stop or restart a preview that a computer has set up, by name. Returns (status, body). The command itself lives on that computer."""
    if action not in ("start", "stop", "restart", "reset") or not beacon.NAME_RE.match(machine or "x") or not re.match(r"^[a-z0-9][a-z0-9_-]{0,31}$", name or ""):
        return 400, {"ok": False, "error": "bad request"}
    rec = MACHINES.get(machine)
    if not rec or time.time() - rec["t"] > STALE_S:
        return 409, {"ok": False, "error": f"{machine} is not reporting right now"}
    if not rec["data"]["control"]:
        return 403, {"ok": False, "error": f"{machine} does not allow controlling it (start its reporter with --allow-control)"}
    if name not in [p["name"] for p in (rec["data"].get("previews") or [])]:
        return 404, {"ok": False, "error": f"{machine} has no preview named '{name}' (set it up there with: godctl preview add)"}
    cid = enqueue_command(machine, "preview_" + action, {"pane": "w0:p0", "name": name})
    r, _ = await_command(cid, machine, 45)
    if r is None:
        return 504, {"ok": False, "error": "the computer did not answer in time"}
    return (200, {"ok": True, "message": r["result"]}) if r["ok"] else (400, {"ok": False, "error": r["result"]})


def _clean_subagents(d):
    """A subagent report from this computer or another one, forced into bounded plain strings with credentials masked."""
    out = []
    for c in (d.get("children") if isinstance(d, dict) else None) or []:
        if not isinstance(c, dict):
            continue
        out.append({"id": str(c.get("id", ""))[:60], "title": redact(str(c.get("title", ""))[:120]), "model": str(c.get("model") or "")[:60],
                    "updated": c.get("updated") if isinstance(c.get("updated"), (int, float)) else 0, "working": bool(c.get("working")),
                    "task": redact(str(c.get("task", ""))[:300]), "text": redact(str(c.get("text", ""))[-500:]), "thought": redact(str(c.get("thought", ""))[-260:]),
                    "tools": [{"name": str(t.get("name", ""))[:40], "summary": redact(str(t.get("summary", ""))[:140]), "status": str(t.get("status", ""))[:20]}
                              for t in (c.get("tools") or [])[-6:] if isinstance(t, dict)]})
    return {"ok": True, "children": out[:12], "now": int(time.time() * 1000)}


def subagents_view(pane_full):
    """What the subagents of one OpenCode agent are doing, here or on another computer. Returns (status, body)."""
    machine, _, pane = str(pane_full).rpartition("/")
    if not beacon.ID_RE.match(pane) or (machine and not beacon.NAME_RE.match(machine)) or str(pane_full).startswith("oc:"):
        return 400, {"ok": False, "error": "bad pane id"}
    if not machine:
        with HIST_LOCK:
            sid = PANE_SESSIONS.get(pane)
        if not sid:
            return 200, {"ok": True, "children": [], "note": "no OpenCode session on that pane"}
        return 200, _clean_subagents(opencode_scan.subagents(sid))
    rec = MACHINES.get(machine)
    if not rec or time.time() - rec["t"] > STALE_S:
        return 409, {"ok": False, "error": f"{machine} is not reporting right now"}
    if not rec["data"]["control"]:
        return 403, {"ok": False, "error": f"{machine} does not allow controlling it, so its subagents cannot be read (start its reporter with --allow-control)"}
    cid = enqueue_command(machine, "subagents", {"pane": pane})
    r, _ = await_command(cid, machine, CMD_WAIT_S)
    if r is None:
        return 504, {"ok": False, "error": "the computer did not answer in time"}
    if not r["ok"]:
        return 502, {"ok": False, "error": str(r["result"])[:200]}
    try:
        return 200, _clean_subagents(json.loads(r["result"]))
    except ValueError:
        return 502, {"ok": False, "error": "unreadable answer from that computer"}


def digest_now():
    ok, d = herdr("api", "snapshot", timeout=10)
    if not ok and not herdr_missing(d):
        return None
    return digest_of(d["result"]["snapshot"] if ok else {"panes": [], "workspaces": []})


def digest_of(snap):
    """The digest of this computer's `snap` and what the other computers report."""
    panes = [p for p in snap["panes"] if not p.get("restore_error")]
    last = dict(POOL.map(pane_last, panes))
    blocked = [p["pane_id"] for p in panes if p.get("agent_status") == "blocked"]
    prompts = {pid: pr for pid, pr in zip(blocked, POOL.map(read_prompt, blocked)) if pr}
    for p in panes:
        beacon.watch_asks(p, prompts.get(p["pane_id"]))
    prompts.update(remote_prompts())
    with HIST_LOCK:
        ps = dict(PANE_SESSIONS)
        since = since_for(panes, SINCE, time.time())
        last_seq = ACT_SEQ[0]
    rp, rlast, rsince, rlabels, rsess, rpsess = remote_panes(time.time())
    labels = {w["workspace_id"]: w.get("label") for w in snap.get("workspaces", [])}
    labels.update(rlabels)
    d = manager.build_digest(
        panes=panes + rp, ws_labels=labels,
        sessions={**load_sessions(ps), **rsess}, pane_sessions={**ps, **rpsess}, last={**last, **rlast}, prompts=prompts, since={**since, **rsince},
        now=time.time(), now_ms=int(time.time() * 1000), last_seq=last_seq, loops=active_loops_by_pane(), handoffs=dict(HANDOFFS), named=NAMED.view())
    rules_annotate(d.get("agents"), d.get("now"))
    flag_ending(d.get("agents"), time.time())
    flag_limits(d.get("agents"))
    flag_running(d.get("agents"))
    return d


def shared_view():
    v = SHARED.view()
    return {**{k: v[k] for k in ("rev", "cleared", "opened", "hidden", "snoozed", "pinned", "pin_order", "carry_on", "drafts")}, "later": LATER.view(), "joins": DOOR.view()["waiting"]}


def joins_view():
    """The door, and what to do on the other computer. `address` is None while this hub can't be reached from another one."""
    host = BOUND[0]
    if host in ("0.0.0.0", "::", ""):
        host = joining.tailscale_ip() or ""
    here = f"{host}:{BOUND[1]}" if AUTH_ON and joining.why_not(host) is None else None
    return {**DOOR.view(), "address": here, "command": joining.GET + ("" if BOUND[1] == joining.PORT else " -s -- --no-setup"), "found": BOUND[1] == joining.PORT}


def computers_view():
    """Every computer that reports to this hub or did, with what it allows and how its version compares."""
    now, out = time.time(), []
    known = _known_load()
    with MACH_LOCK:
        names = sorted({*MACHINES, *known})
    for name in names:
        rec = MACHINES.get(name)
        d, last = (rec or {}).get("data") or {}, (rec or {}).get("t") or float((_known_load().get(name) or {}).get("last") or 0)
        b = d.get("build") or {}
        out.append({"name": name, "last": last, "on": now - last < STALE_S, "control": bool(d.get("control")), "create": bool(d.get("create")), "agents": len(d.get("panes") or []),
                    "version": b.get("at") or "", "compared": computers.compare(b.get("at")), "can_update": bool(b.get("git") and d.get("control") and d.get("create"))})
    return {"ok": True, "hub": gitview.machine_name(), "version": computers.build()["at"], "computers": out, "now": now}


def computers_op(b):
    """remove / update one computer. Returns (status, body)."""
    op, name = b.get("op"), b.get("name")
    with MACH_LOCK:
        here = name in MACHINES if isinstance(name, str) else False
    if not isinstance(name, str) or not beacon.NAME_RE.match(name) or not (here or name in _known_load()):
        return 404, {"ok": False, "error": "no computer by that name reports to this hub"}
    if op == "remove":
        try:
            KEYS.remove(name)
        except OSError as e:
            return 500, {"ok": False, "error": f"not removed: {e.strerror or e}"}
        with JOIN_LOCK:
            for h in [h for h, r in JOIN_REPLAY.items() if r["name"] == name]:
                del JOIN_REPLAY[h]
        DOOR.forget(name)
        known = _known_load()
        known.pop(name, None)
        _known_save(known)
        with MACH_LOCK:
            for d in (MACHINES, GIT_REMOTE, COMMANDS, KEY_SEEN, WATCH["silent"]):
                d.pop(name, None)
        return 200, {"ok": True, **computers_view()}
    if op == "update":
        ok, said = remote_op(name, "update_here", {}, wait=180)
        if not ok and ("is not allowed" in str(said) or said == "bad command"):
            said = f"{name} is too old to update itself from here: run  godctl update  there, this once"
        return (200, {"ok": True, "message": str(said)[:300]}) if ok else (409, {"ok": False, "error": str(said)[:300]})
    return 400, {"ok": False, "error": "bad request"}


class Handler(BaseHTTPRequestHandler):
    server_version = "herdr-web"
    timeout = 30                                                # a stalled client cannot hold a worker thread forever

    def log_message(self, *a):  # quiet
        pass

    def _device(self):
        """The app's device this request is signed in as, or None. Looked up every time, so a revoked one stops at once."""
        return DEVICES.check(auth.bearer(self.headers.get("Authorization")), time.time()) if AUTH_ON else None

    def _token_ok(self):
        """The page token shows a POST came from our own page, not another site using the browser's cookie. The app sends
        no cookie: another site can't add its Authorization header, so its token is enough."""
        return self._device() is not None or hmac.compare_digest((self.headers.get("X-Herdr-Web") or "").encode(), TOKEN.encode())

    def _proxied(self):
        """A request that came through Tailscale Serve or another reverse proxy (never treated as the local door)."""
        for k in self.headers.keys():
            kl = str(k).lower()
            if kl.startswith("x-forwarded-") or kl in ("forwarded", "x-real-ip"):
                return True
        return False

    def _device_ip(self):
        """The address of the device asking. Behind Tailscale Serve the connection comes from this computer itself, so the
        device's own tailnet address is the one the proxy wrote last in X-Forwarded-For. Only believed on a loopback connection."""
        peer = self.client_address[0]
        if auth.is_loopback(peer):
            last = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
            try:
                return str(ipaddress.ip_address(last)) if last else peer
            except ValueError:
                pass
        return peer

    def _https(self):
        """True when a reverse proxy says the browser reached it over HTTPS (so cookies get Secure)."""
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto:
            return proto == "https"
        return bool(re.search(r"(?i)(?:^|[;,\s])proto=https(?:$|[;,\s])", self.headers.get("Forwarded") or ""))

    def _local_listener(self):
        """True when this request arrived on the trusted loopback listener that runs beside the network bind."""
        srv = getattr(self, "server", None)
        return bool(LOCAL_TRUSTED and srv and auth.is_loopback(srv.server_address[0]))

    def _local(self):
        """True for direct requests on the trusted loopback listener. Tailscale Serve proxies to loopback, so
        forwarded requests and non-loopback Host names are never trusted as the local door."""
        if not self._local_listener() or self._proxied():
            return False
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return auth.is_loopback(host)

    def _cookie(self, value, max_age):
        secure = "; Secure" if self._https() else ""
        return f"{auth.COOKIE}={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}{secure}"

    def _host_ok(self):
        # Without a password: block DNS-rebinding by accepting only loopback Host headers.
        # With a password the login is the gate (and Tailscale/LAN names must be allowed).
        loopback_host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        loopback_host = loopback_host in ("127.0.0.1", "localhost", "::1") or loopback_host.startswith("127.")
        if AUTH_ON and not self._local():
            # A direct request to the local door with another Host name is DNS rebinding; a proxied one
            # (Tailscale Serve) or a network-listener one still has to pass the login.
            if self._local_listener() and not self._proxied():
                return loopback_host
            return True
        return loopback_host

    def _authed(self):
        return (self._local() or not AUTH_ON or self._device() is not None
                or SESSIONS.valid(auth.session_from_cookie(self.headers.get("Cookie")), time.time()))

    @staticmethod
    def _next_of(query_or_path):
        """Where to go after signing in. Only fixed local pages are allowed, so this can never send someone to another site."""
        nxt = parse_qs(urlparse(query_or_path).query).get("next", [""])[0]
        return nxt if nxt in ("/godview", "/godview/docs", "/godview/desk", "/godview/pocket") else ""

    def _login_page(self, code=200, error="", nxt=""):
        import html as _html
        page = (ROOT / "login.html").read_text().replace("__ERROR__", _html.escape(error)).replace("__NEXT__", "?next=" + nxt if nxt else "")
        return self._send(code, page.encode(), "text/html; charset=utf-8")

    def _send(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self._code = code
        # Only for the app: a page someone else can make a browser load must not have its size give away what is in it.
        if len(raw) > 2000 and "gzip" in (self.headers.get("Accept-Encoding") or "") and self._device() is not None:
            raw = gzip.compress(raw, 5)
            self._extra = [*getattr(self, "_extra", []), ("Content-Encoding", "gzip")]
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        for k, v in getattr(self, "_extra", []):
            self.send_header(k, v)
        self._extra = []
        self.end_headers()
        self.wfile.write(raw)

    def _send_static(self, rel, ctype, cache="public, max-age=86400", extra=None):
        raw = (ROOT / rel).read_bytes()
        self.send_response(200)
        headers = (("Content-Type", ctype), ("Content-Length", str(len(raw))), ("Cache-Control", cache), ("X-Content-Type-Options", "nosniff")) + tuple(extra or ())
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        u = urlparse(self.path)
        if u.path == "/sw.js":                            # root service worker: public code, never cached, handles push only
            return self._send_static("sw.js", "application/javascript", cache="no-cache", extra=(("Service-Worker-Allowed", "/"),))
        if u.path in PUBLIC_STATIC:                       # icons and the web-app manifest: nothing private, and a phone fetches them without your session
            return self._send_static(*PUBLIC_STATIC[u.path])
        if u.path == "/agent.md":
            return self._send(200, (ROOT / "MANAGER.md").read_bytes(), "text/markdown; charset=utf-8")
        if u.path == "/healthz":
            snap = health_snapshot()
            return self._send(200 if snap["ok"] else 503, snap)
        if u.path.startswith("/api/agent/"):
            return self._agent_get(u)
        if u.path == "/api/app/hello":                    # is this a hub, and what can it do? Before sign-in nothing about this computer
            out = {"app": "godview", "api": APP_API, "sign_in": bool(AUTH_ON), "join": True}
            if self._authed():
                out.update(name=gitview.machine_name(), features=[f for f in APP_FEATURES if f != "push" or APNS.problem() is None])
            return self._send(200, out)
        if not self._authed():
            nxt_pages = ("/godview", "/godview/docs", "/godview/desk", "/godview/pocket")
            if u.path in ("/", "/login") or u.path in nxt_pages:
                return self._login_page(nxt=u.path if u.path in nxt_pages else self._next_of(self.path))
            return self._send(401, {"error": "sign in required"})
        if u.path == "/":
            html = (ROOT / "index.html").read_text().replace("__TOKEN__", TOKEN).replace("__AUTH__", "1" if AUTH_ON else "0")
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if u.path == "/api/app/devices":                  # phones and tablets signed in with the app (never their tokens)
            me = (self._device() or {}).get("id")
            return self._send(200, {"devices": [{**d, "this": d["id"] == me} for d in DEVICES.list(time.time())]})
        if u.path == "/api/gv/inbox":                     # what the app did for gv's pet: gv takes it over, and says so in its next report
            return self._send(200, {"items": pet_inbox_view()})
        if u.path == "/api/app/moves":                    # the pet's moves, drawn: the app asks once per pet and hat
            return self._send(200, pet_moves())
        if u.path == "/api/app/home":                     # what the app and its widget show at a glance: the pet, plan limits, counts
            d = digest_now()
            if d is None:
                return self._send(502, {"error": "herdr snapshot failed"})
            return self._send(200, {"pet": pet_digest(d), "limits": plan_limits_digest(), "counts": d.get("counts") or {}, "pet_show": pet_show()})
        if u.path == "/api/computers":                    # the computers that report to this hub
            return self._send(200, computers_view())
        if u.path == "/api/joins":                        # computers that ask to join, for gv, the page and the app
            return self._send(200, joins_view())
        if u.path == "/api/shared":                       # what you have read and hidden, the same for the app, the pages and gv
            return self._send(200, shared_view())
        if u.path == "/api/app/sync":                     # held open until an agent or something shared changes, so every device hears at once
            q = parse_qs(u.query)
            try:
                wait = max(0.0, min(float(q.get("wait", ["0"])[0]), APP_WAIT_MAX))
            except ValueError:
                wait = 0.0
            if not wait >= 0:                             # "nan"
                wait = 0.0
            me = (self._device() or {}).get("id")
            try:
                idle = float(q["idle"][0]) if "idle" in q else None
            except ValueError:
                idle = None
            if me and idle is not None and idle >= 0:         # the app is in front there
                FRONT.seen(me, idle, time.time())
            held = False
            if wait > 0:
                held = APP_SYNC_SLOTS.acquire(blocking=False)
                if not held:
                    wait = 0.0                            # too many waits already: answer now, the app asks again
            try:
                agents, rev = LIVE.wait(q.get("agents", [""])[0], q.get("rev", [""])[0], wait)
            finally:
                if held:
                    APP_SYNC_SLOTS.release()
            if not self._authed():                        # signed out while it waited
                return self._send(401, {"error": "sign in required"})
            out = {"agents": agents, "rev": rev, "device": me, "talk": talk_view(), "pet_show": pet_show(), "joins": DOOR.view()["waiting"]}
            try:
                return self._send(200, out if rev == q.get("rev", [""])[0] else {**out, "shared": {**SHARED.view(), "later": LATER.view()}})
            except (BrokenPipeError, ConnectionResetError):      # the app was put away while it waited
                self.close_connection = True
                return
        if u.path == "/api/app/push":                     # can this hub notify the app, and does this device want it
            me = (self._device() or {}).get("id")
            why = APNS.problem()
            mine = next((t for i, t in DEVICES.push_targets(time.time()) if i == me), None)
            return self._send(200, {"available": why is None, "why": why, "on": mine is not None, "events": AppPhones.events(mine or {}), "event_options": list(webpush.EVENTS), "relay": APNS.relay_state()})
        if u.path == "/api/app/alert":                    # what an alert that came through godviewer.com is about: it carried only this reference
            alert = APNS.relay.look(parse_qs(u.query).get("ref", [""])[0]) if APNS.relay else None
            return self._send(200, alert) if alert else self._send(404, {"error": "not known any more"})
        if u.path == "/api/state":
            ok, d = herdr("api", "snapshot")
            if not ok and herdr_missing(d):
                return self._send(200, {**empty_state(), "named": NAMED.view()})
            if not ok:
                return self._send(502, {"error": d if isinstance(d, str) else "herdr snapshot failed"})
            snap = d["result"]["snapshot"]
            with HIST_LOCK:
                snap["history"] = {k: list(v) for k, v in HIST.items()}
                snap["since"] = since_for(snap["panes"], SINCE, time.time())
            snap["now"] = time.time()
            snap["windows"] = windows_cached()
            snap["named"] = NAMED.view()
            return self._send(200, snap)
        if u.path == "/api/timeline":
            return self._send(200, timeline_view())
        if u.path == "/api/notes":
            code, out = notes_for(parse_qs(u.query).get("pane", [""])[0])
            return self._send(code, out)
        if u.path == "/api/activity":
            q = parse_qs(u.query)
            try:
                since = int(q.get("since", ["0"])[0])
            except ValueError:
                since = 0
            with HIST_LOCK:
                evs = [e for e in ACTIVITY if e["seq"] > since] if since > 0 else ACTIVITY[-50:]
                last = ACT_SEQ[0]
            return self._send(200, {"events": evs[-100:], "last": last, "now": time.time()})
        if u.path == "/api/sessions":
            if time.time() - SESS_CACHE["t"] > 3 or SESS_CACHE["data"] is None:   # DB is cheap but polled often
                with HIST_LOCK:
                    ps = dict(PANE_SESSIONS)
                SESS_CACHE.update(t=time.time(), data={"panes": ps, "sessions": load_sessions(ps), "now": int(time.time() * 1000)})
            return self._send(200, SESS_CACHE["data"])
        if u.path == "/api/manager":
            return self._send(200, {"lease": LEASE.status(), "key_file": AGENT_KEY_FILE.name, "doc": "/agent.md"})
        if u.path == "/api/machines":
            if "hw=1" in (u.query or ""):
                HW_WATCH[0] = time.time()
            return self._send(200, machines_payload())
        if u.path == "/api/box":                          # the box's own history (↑ recall) and its grammar
            return self._send(200, {"history": box.history(BOX_FILE, 20), "help": box.HELP})
        if u.path == "/api/app/repos":                    # the repositories one session works in
            return self._send(*agent_repos(parse_qs(u.query).get("pane", [""])[0]))
        if u.path == "/api/app/pulls":                    # open pull requests and their checks
            return self._send(*all_pulls())
        if u.path == "/api/tries":                        # one task given to several agents
            return self._send(200, {"ok": True, "rounds": TRIES.view()})
        if u.path == "/api/groups":                       # projects: a name, its folders and its chats
            return self._send(200, groups_view())
        if u.path in ("/api/files", "/api/files/text", "/api/files/raw"):
            q = parse_qs(u.query)
            machine, path = q.get("machine", [""])[0], q.get("path", ["~"])[0]
            if u.path.endswith("/raw"):
                data, why = file_bytes(machine, path)
                audit("file_get", {"machine": machine[:40], "path": path[:200], "ok": int(data is not None)}, self)
                return self._send(200, data, "application/octet-stream") if data is not None else self._send(409, {"error": why})
            return self._send(*file_op(machine, "file_text" if u.path.endswith("/text") else "file_list", {"path": path}))
        if u.path == "/api/app/pictures":                 # the pictures a session's agent made
            return self._send(*agent_pictures(parse_qs(u.query).get("pane", [""])[0]))
        if u.path == "/api/app/picture":                  # one of them
            q = parse_qs(u.query)
            st, what, data = agent_picture(q.get("pane", [""])[0], q.get("path", [""])[0])
            return self._send(st, data, what) if what else self._send(st, {"error": data})
        if u.path == "/api/app/search":                   # words in what was said in any session
            return self._send(*search_chats(parse_qs(u.query).get("q", [""])[0]))
        if u.path == "/api/app/sites":                    # web sites being built on any computer
            return self._send(*all_sites())
        if u.path == "/api/app/commands":                 # what a session's agent offers after a /
            return self._send(*agent_commands(parse_qs(u.query).get("pane", [""])[0]))
        if u.path in ("/api/git/show", "/api/git/diff"):
            q = parse_qs(u.query)
            s, body = git_view(q.get("machine", [""])[0], q.get("path", [""])[0], q.get("rev", [""])[0] or None if u.path.endswith("show") else None)
            return self._send(s, body)
        if u.path == "/api/ideas":
            return self._send(200, ideas_view())
        if u.path == "/api/git/branch":
            q = parse_qs(u.query)
            s, body = branch_action(q.get("machine", [""])[0], q.get("path", [""])[0], "diff", q.get("branch", [""])[0])
            return self._send(s, body)
        if u.path == "/api/term":
            return self._term(parse_qs(u.query).get("pane", [""])[0])
        if u.path == "/api/subagents":
            st, body = subagents_view(parse_qs(u.query).get("pane", [""])[0])
            return self._send(st, body)
        if u.path == "/api/alerts":
            return self._send(200, ALERTS.public())
        if u.path == "/api/push":
            return self._send(200, PUSH.public())
        if u.path == "/api/wall":
            return self._send(200, wall_payload())
        if u.path == "/api/handoffs":
            return self._send(200, {"handoffs": dict(HANDOFFS)})
        if u.path == "/api/loops":
            with LOOP_LOCK:
                items = sorted((loops.view(x) for x in LOOPS.values()), key=lambda v: (not v["active"], -(v["ended"] or v["started"])))
            return self._send(200, {"loops": items, "now": time.time()})
        if u.path == "/api/project/job":
            j = JOBS.get(parse_qs(u.query).get("id", [""])[0])
            return self._send(200, {"ok": True, **{k: j[k] for k in ("steps", "done", "ok", "result", "error")}, "elapsed": round(time.time() - j["t0"], 1)} if j else {"ok": False, "error": "unknown job"})
        if u.path == "/api/rules":
            names = sorted({rules_mod.project_from_cwd(a.get("cwd") or "") for a in (digest_now() or {}).get("agents") or []} - {""})
            names += sorted({p["name"] for p in projects_now() if p.get("name") and p["name"] not in names})
            return self._send(200, {"ok": True, "rules": rules_list(), "projects": names[:100], "now": time.time()})
        if u.path == "/api/roots":
            mach = dict(machines_items())
            return self._send(200, {"local": gitview.machine_name(), "roots": load_roots(),
                                    "machines": sorted({gitview.machine_name(), *mach}), "control": {n: bool(r["data"]["control"]) for n, r in mach.items()}})
        if u.path == "/api/proxmox":
            out = PVE.public()
            if out.get("ready"):
                try:
                    out["box"] = PVE.status()
                except proxmox.ProxmoxError as e:
                    out["box"] = {"state": "unreachable", "why": e.message}
            return self._send(200, {"ok": True, **out})
        if u.path == "/api/controllers":
            return self._send(200, {"active": REG.active(), "backends": REG.public(), "runner": REG.runner_status(), "reports": REG.reports(), "request": REG.pending_request(),
                                    "lease": LEASE.status(), **REG.limits()})
        if u.path == "/api/git":
            try:
                n = int(parse_qs(u.query).get("n", ["40"])[0])
            except ValueError:
                n = 40
            return self._send(200, git_payload(n))
        if u.path == "/api/audit":
            try:
                n = min(max(int(parse_qs(u.query).get("n", ["60"])[0]), 1), 300)
            except ValueError:
                n = 60
            return self._send(200, {"entries": audit_tail(n)})
        if u.path == "/docs.html":
            return self._send(200, (ROOT / "docs.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/godview/docs":
            return self._send(200, (ROOT / "godview-docs.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/godview":
            html = (ROOT / "godview.html").read_text().replace("__TOKEN__", TOKEN).replace("__BUILD__", build_id())
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if u.path == "/godview/desk":                           # the desk: every live session as a terminal to type into, for when the person is at the keyboard
            html = (ROOT / "desk.html").read_text().replace("__TOKEN__", TOKEN)
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if u.path == "/godview/pocket":                         # the phone: waiting, ready, working and idle, answer and message from one thumb
            html = (ROOT / "pocket.html").read_text().replace("__TOKEN__", TOKEN).replace("__BUILD__", build_id())
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if u.path == "/api/chat":
            q = parse_qs(u.query)
            st, body = chat_view(q)
            if st == 200 and not q.get("since") and not q.get("before"):      # only the newest messages, whole, show how the last turn ended
                shown = proof.look(body.get("messages"))
                body = {**body, "proof": shown} if shown else body
            return self._send(st, mark_undone(body) if st == 200 else body)
        if u.path == "/api/projects":
            return self._send(200, {"projects": projects_now(), "homes": project_homes()})
        if u.path == "/api/history":
            q = parse_prompt_q = parse_qs(u.query)
            try:
                pane = need_id(q.get("pane", [""])[0])
                before = int(q["before"][0]) if q.get("before") else None
                limit = int(q.get("limit", ["30"])[0])
            except (ValueError, KeyError):
                return self._send(400, {"error": "bad request"})
            with HIST_LOCK:
                sid = PANE_SESSIONS.get(pane)            # only the session of a pane that is open right now
            if not sid:
                return self._send(404, {"error": "no OpenCode session for that pane"})
            return self._send(200, load_conversation(sid, before, limit) or {"session": sid, "messages": [], "more": False, "oldest": None, "total": 0})
        if u.path == "/api/worktrees":
            ws = parse_qs(u.query).get("workspace", [""])[0]
            try:
                ok, d = herdr("worktree", "list", "--workspace", need_id(ws))
            except ValueError:
                return self._send(400, {"error": "bad workspace"})
            if not ok:
                return self._send(502, {"error": str(d)[:200]})
            return self._send(200, d["result"])
        if u.path == "/api/dirs":
            q = parse_qs(u.query)
            try:
                return self._send(200, list_dirs(q.get("path", ["~"])[0], q.get("hidden", ["0"])[0] == "1"))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
        if u.path == "/api/models":
            return self._send(200, {"models": spinup.models(), "default": spinup.DEFAULT_MODEL, "provider": spinup.PROVIDER,
                                    "label": spinup.LABEL, "note": spinup.NOTE})
        if u.path == "/api/prompts":
            res, cwds = {}, {}
            ok, d = herdr("api", "snapshot")
            panes = d["result"]["snapshot"].get("panes") or [] if ok else []
            if ok:
                for p in panes:
                    if isinstance(p, dict) and isinstance(p.get("pane_id"), str):
                        cwds[p["pane_id"]] = p.get("cwd") or ""
                blocked = [p["pane_id"] for p in panes if p.get("agent_status") == "blocked"]
                for pid, pr in zip(blocked, POOL.map(read_prompt, blocked)):
                    if pr:
                        res[pid] = pr
            now = time.time()                            # this computer's herdr not answering doesn't hide what waits on the others
            for name, rec in machines_items():
                if not rec["data"].get("control") or now - rec["t"] > STALE_S:
                    continue
                for p in rec["data"].get("panes") or []:
                    if isinstance(p, dict) and isinstance(p.get("pane_id"), str):
                        cwds[f"{name}/{p['pane_id']}"] = p.get("cwd") or ""
            res.update(remote_prompts())
            for pid, pr in list(res.items()):
                if not isinstance(pr, dict):
                    continue
                pr = dict(pr)
                reqs = rules_mod.requests_of(pr)
                pr["rule_requests"] = reqs if (reqs and rules_mod.is_eligible(pr)) else []
                pr["rule_project"] = rules_mod.project_from_cwd(cwds.get(pid) or "")
                res[pid] = pr
            return self._send(200, res)
        if u.path == "/api/last":
            ok, d = herdr("api", "snapshot")
            if not ok and herdr_missing(d):
                return self._send(200, {})
            if not ok:
                return self._send(502, {"error": "herdr snapshot failed"})
            panes = d["result"]["snapshot"]["panes"]
            live = {p["pane_id"] for p in panes}
            for k in [k for k in LAST_CACHE if k not in live]:
                LAST_CACHE.pop(k, None)
            return self._send(200, dict(POOL.map(pane_last, panes)))
        m = re.match(r"^/api/pane/([A-Za-z0-9:_.-]+)/read$", unquote(u.path))  # browsers send ":" as %3A
        if m:
            q = parse_qs(u.query)
            src = q.get("source", ["recent"])[0]
            try:
                pane = need_id(m.group(1))
                lines = min(max(int(q.get("lines", ["80"])[0]), 1), 500)
            except (ValueError, TypeError):
                return self._send(400, {"error": "bad request"})
            if pane.startswith("-") or ".." in pane:
                return self._send(400, {"error": "bad pane id"})
            if src not in SOURCES:
                return self._send(400, {"error": "bad source"})
            ok, d = herdr("pane", "read", pane, "--source", src, "--lines", str(lines))
            # `pane read` prints the terminal text itself, not a JSON envelope.
            text = d if isinstance(d, str) else json.dumps(d)
            return self._send(200 if ok else 502, {"ok": ok, "text": text})
        self._send(404, {"error": "not found"})

    def _term(self, pane_full):
        """The live terminal's screen: what the pane shows right now (this computer: read directly; another computer: asked of its reporter)."""
        machine, _, pane = str(pane_full).rpartition("/")
        if not beacon.ID_RE.match(pane) or (machine and not beacon.NAME_RE.match(machine)) or pane_full.startswith("oc:"):
            return self._send(400, {"ok": False, "error": "bad pane id"})
        if machine:
            rec = MACHINES.get(machine)
            if not rec or time.time() - rec["t"] > STALE_S:
                return self._send(409, {"ok": False, "error": f"{machine} is not reporting right now"})
            if not rec["data"]["control"]:
                rp = next((p for p in rec["data"]["panes"] if p["pane_id"] == pane), None)
                return self._send(200, {"ok": True, "text": "\n".join((rp or {}).get("screen") or []), "readonly": True})
            cid = enqueue_command(machine, "read_screen", {"pane": pane})
            rec2, _ = await_command(cid, machine, CMD_WAIT_S)
            if rec2 is None:
                return self._send(504, {"ok": False, "error": "the computer did not answer in time"})
            return self._send(200 if rec2["ok"] else 502, {"ok": bool(rec2["ok"]), "text": rec2["result"] if rec2["ok"] else "", "error": None if rec2["ok"] else rec2["result"]})
        txt = herdr_screen(pane)
        if txt is None:
            return self._send(404, {"ok": False, "error": "no such pane"})
        return self._send(200, {"ok": True, "text": txt[-40000:], "status": (pane_statuses() or {}).get(pane)})

    def _check_password(self, read):
        """Check the password `read()` returns, one at a time and rate limited: None if it is right, else (code, message)."""
        key = self._device_ip()
        now = time.time()
        if not LOGIN_SLOTS.acquire(blocking=False):           # one password check at a time (each takes ~16 MB of scrypt): no parallel guessing
            return 429, "Another sign-in is being checked. Try again in a moment."
        try:
            ok, wait = LIMITER.check(key, now)
            if not ok:
                return 429, f"Too many attempts. Try again in {wait} seconds."
            pw = read()
            good = bool(pw) and auth.verify_password(pw, AUTH_RECORD)
            if not good:
                LIMITER.fail(key, now)
                time.sleep(0.5)                              # slows guessing; held inside the slot so attempts can't overlap
            else:
                LIMITER.success(key)
        finally:
            LOGIN_SLOTS.release()
        return None if good else (401, "Incorrect password.")

    def _login(self):
        form = {}

        def read():
            try:
                raw = self.rfile.read(min(max(int(self.headers.get("Content-Length", 0)), 0), 4096)).decode("utf-8", "replace")
                form.update(_pq(raw))
            except (ValueError, UnicodeError):
                return ""
            return form.get("password", [""])[0][:256]
        refused = self._check_password(read)
        if refused:
            return self._login_page(*refused, self._next_of(self.path))
        remember = form.get("remember", [""])[0].lower() in ("1", "on", "true", "yes")
        tok = SESSIONS.create(time.time(), remember=remember)
        self._extra = [("Set-Cookie", self._cookie(tok, auth.REMEMBER_TTL if remember else auth.SESSION_TTL)),
                       ("Location", self._next_of(self.path) or "/")]
        return self._send(303, b"", "text/plain")

    def _join(self):
        """Another computer trades the code from `godctl add` for a reporter key that only works for its own name. For two minutes after a
        code was used, the same code from the same address for the same name gets the same answer again: the reply may have been lost."""
        who, b = self._device_ip(), self._read_json()
        ok, wait = JOIN_LIMIT.check(who, time.time())
        if not ok:
            return self._send(429, {"ok": False, "error": f"Too many wrong codes. Try again in {wait} seconds."})
        if not isinstance(b, dict) or not isinstance(b.get("machine"), str) or not beacon.NAME_RE.match(b["machine"]):
            return self._send(400, {"ok": False, "error": "That name can't be used: letters, digits, . _ - and at most 40 of them. Choose one with --machine NAME."})
        name, now, key = b["machine"], time.time(), joining._hash(b.get("code"))
        with JOIN_LOCK:
            for h in [h for h, r in JOIN_REPLAY.items() if r["until"] <= now]:
                del JOIN_REPLAY[h]
            was = JOIN_REPLAY.get(key)
            replay = bool(was and was["name"] == name and was["address"] == who)
            if not replay:
                if not joining.is_right(DATA, b.get("code")):
                    JOIN_LIMIT.fail(who, now)
                    time.sleep(0.3)
                    return self._send(401, {"ok": False, "error": "This code is wrong, already used, or older than 15 minutes. Get a new one on the hub's computer:  godctl add"})
                if name == gitview.machine_name() or now - (MACHINES.get(name) or {}).get("t", 0) < STALE_S:
                    return self._send(409, {"ok": False, "error": f"A computer called {name} is there already. Give this one another name: add  --machine NAME  to the command. The code still works."})
                if not joining.spend(DATA):
                    return self._send(401, {"ok": False, "error": "This code was just used. Get a new one on the hub's computer:  godctl add"})
                JOIN_REPLAY[key] = {"name": name, "address": who, "until": now + JOIN_REPEAT_S}
        JOIN_LIMIT.success(who)
        if not replay:
            audit("computer_joined", {"name": name}, self)
        return self._send(200, {"ok": True, "key": beacon_key_for(name), "user": getpass.getuser()})

    def _asker(self):
        """The private address a computer asks from, or None: never through a proxy, which could be open to the internet."""
        who = self.client_address[0]
        return None if self._proxied() or not (auth.is_loopback(who) or joining.why_not(who) is None) else who

    def _join_ask(self):
        """Another computer asks to join. It gets a number to compare; a signed-in person sees the same one and decides."""
        who, b = self._asker(), self._read_json()
        if who is None:
            return self._send(400, {"ok": False, "error": "only from your private network"})
        if not isinstance(b, dict) or not isinstance(b.get("machine"), str) or not beacon.NAME_RE.match(b["machine"]):
            return self._send(400, {"ok": False, "error": "That name can't be used: letters, digits, . _ - and at most 40 of them. Choose one with --machine NAME."})
        name, seen = b["machine"], (MACHINES.get(b["machine"]) or {}).get("t")
        if not DOOR.view()["open"]:
            return self._send(409, {"ok": False, "closed": True, "error": "this hub isn't adding a computer right now"})
        if name == gitview.machine_name() or time.time() - (seen or 0) < STALE_S:
            return self._send(400, {"ok": False, "error": f"A computer called {name} is there already. Give this one another name with --machine NAME."})
        try:
            got = DOOR.ask(name, b.get("watch") is True, who, again=seen is not None)
        except joining.JoinError as e:
            return self._send(429, {"ok": False, "error": str(e)})
        if got is None:
            return self._send(409, {"ok": False, "closed": True, "error": "this hub isn't adding a computer right now"})
        audit("computer_asked", {"name": name}, self)
        return self._send(200, {"ok": True, **got})

    def _join_wait(self):
        who, b = self._asker(), self._read_json()
        if who is None or not isinstance(b, dict):
            return self._send(400, {"ok": False, "error": "bad request"})
        state, name, first = DOOR.look(b.get("id"), b.get("ticket"), who)
        if state != "allowed":
            return self._send(200, {"ok": True, "state": state})
        if first:
            audit("computer_joined", {"name": name}, self)
        return self._send(200, {"ok": True, "state": state, "key": beacon_key_for(name), "user": getpass.getuser()})

    def _joins(self):
        """A person opens or closes the door, or answers a request: {op: open|close|allow|refuse, id, number}."""
        b = self._read_json()
        op = b.get("op") if isinstance(b, dict) else None
        if op == "open":
            if joins_view()["address"] is None:
                return self._send(409, {"ok": False, "error": "Other computers can't reach this hub yet. On its computer, type  godctl add  once: it opens the hub to your private network."})
            DOOR.open()
        elif op == "close":
            DOOR.close()
        elif op in ("allow", "refuse"):
            name = DOOR.answer(b.get("id"), b.get("number"), op == "allow")
            if name is None:
                return self._send(409, {"ok": False, "error": "that computer isn't asking any more"})
            audit("computer_" + ("allowed" if op == "allow" else "refused"), {"name": name}, self)
        else:
            return self._send(400, {"ok": False, "error": "bad request"})
        return self._send(200, {"ok": True, **joins_view()})

    def _app_login(self):
        """The app signs in with the hub's password once and gets a token of its own, which it keeps in the Keychain."""
        if not AUTH_ON:
            return self._send(409, {"ok": False, "error": "this hub has no password: set one and start it with --auth to use the app"})
        body = {}

        def read():
            body.update(self._read_json() or {})
            pw = body.get("password")
            return pw[:256] if isinstance(pw, str) else ""
        refused = self._check_password(read)
        if refused:
            return self._send(refused[0], {"ok": False, "error": refused[1]})
        try:
            token, dev = DEVICES.create(body.get("device"), time.time())
        except auth.DevicesFull:
            return self._send(409, {"ok": False, "error": f"{auth.MAX_DEVICES} devices are signed in already: sign one out first"})
        except OSError:
            return self._send(500, {"ok": False, "error": "the hub could not save this device"})
        audit("device_signed_in", {"name": dev["name"]}, self)
        return self._send(200, {"ok": True, "token": token, "device": dev})

    def _app_push(self):
        """Turn this device's notifications on (with the address Apple gave it), choose what it hears about (events, kept
        when not given), or turn them off (neither)."""
        b, me = self._read_json(), self._device()
        if b is None or me is None:
            return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this"})
        try:
            old = next((t for i, t in DEVICES.push_targets(time.time()) if i == me["id"]), None)
            target = apns.clean_target(b["token"], b.get("env")) if b.get("token") else None
            if target is None and "events" in b:
                if old is None:
                    return self._send(409, {"ok": False, "error": "turn notifications on first"})
                target = {"token": old["token"], "env": old["env"]}
            if target:
                target["events"] = webpush.validate_events(b["events"]) if "events" in b else AppPhones.events(old or {})
            if target and APNS.problem():
                return self._send(409, {"ok": False, "error": APNS.problem()})
            if not DEVICES.set_push(me["id"], target):
                return self._send(404, {"ok": False, "error": "no such device"})
        except (apns.ApnsError, webpush.PushError) as e:
            return self._send(400, {"ok": False, "error": str(e)})
        except OSError:
            return self._send(500, {"ok": False, "error": "the hub could not save that"})
        audit("push_config", {"choice": "app_on" if target else "app_off"}, self)
        return self._send(200, {"ok": True, "on": bool(target)})

    def _app_relay(self):
        """Send this hub's app alerts through godviewer.com, or stop that. Only a person signed in with the app decides it, for the whole hub."""
        b = self._read_json()
        if not isinstance(b, dict) or not isinstance(b.get("on"), bool) or self._device() is None:
            return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this"})
        if APNS.relay_state() is None:
            return self._send(409, {"ok": False, "error": "this hub has its own Apple key and sends alerts itself"})
        try:
            APNS.relay.set(b["on"])
        except OSError:
            return self._send(500, {"ok": False, "error": "the hub could not save that"})
        audit("push_config", {"choice": "relay_on" if b["on"] else "relay_off"}, self)
        return self._send(200, {"ok": True, "relay": b["on"]})

    def _app_live(self):
        """This device shows the live status on its Lock Screen (with the address Apple gave it), or doesn't any more (none)."""
        b, me = self._read_json(), self._device()
        if not isinstance(b, dict) or me is None:
            return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this"})
        began = b.get("began")
        if began is not None:
            try:
                good = not isinstance(began, bool) and isinstance(began, (int, float)) and math.isfinite(float(began))
            except (OverflowError, ValueError):
                good = False
            if not good:
                return self._send(400, {"ok": False, "error": "bad request"})
        try:
            target = {**apns.clean_target(b["token"], b.get("env")), "t": time.time()} if b.get("token") else None
            if target and APNS.key_problem():
                return self._send(409, {"ok": False, "error": APNS.key_problem()})
            old = next((t for i, t in DEVICES.live_targets(time.time()) if i == me["id"]), None)
            if old and target and began is not None:      # a new address for the one it already shows
                target["t"] = min(target["t"], max(old["t"], float(began)))
            if not DEVICES.set_live(me["id"], target):
                return self._send(404, {"ok": False, "error": "no such device"})
        except apns.ApnsError as e:
            return self._send(400, {"ok": False, "error": str(e)})
        except OSError:
            return self._send(500, {"ok": False, "error": "the hub could not save that"})
        return self._send(200, {"ok": True})

    def _app_photo(self, u):
        """Take a photo from the app and put it on the computer the agent runs on. Answers with its path there, for the
        message to name. The hub keeps nothing of a photo that goes to another computer."""
        self.close_connection = True                           # a refused one is not read to its end
        if self._device() is None:
            return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this"})
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            size = 0
        if not 0 < size <= beacon.PHOTO_MAX:
            return self._send(413, {"ok": False, "error": "the photo is too large"})
        machine, _, pane = parse_qs(u.query).get("pane", [""])[0].rpartition("/")
        if not beacon.ID_RE.match(pane):
            return self._send(400, {"ok": False, "error": "bad pane id"})
        data = self.rfile.read(size)
        if len(data) != size or not beacon.photo_kind(data):
            return self._send(400, {"ok": False, "error": "only JPEG and PNG photos"})
        audit("photo", {"pane": f"{machine}/{pane}" if machine else pane}, self)
        pid, step, msg = secrets.token_urlsafe(12), beacon.PHOTO_PART, ""
        for at in range(0, size, step):
            part, last = data[at:at + step], at + step >= size
            if machine:
                ok, msg = remote_op(machine, "put_photo", {"pane": pane, "id": pid, "at": at, "last": last, "data": base64.b64encode(part).decode()}, wait=20)
            else:
                ok, msg = beacon.save_photo(pid, at, part, last)
            if not ok:
                old = "put_photo" in str(msg)                      # "op 'put_photo' is not allowed"
                return self._send(502, {"ok": False, "error": f"{machine}'s reporter is too old for photos: update it" if old else msg})
        return self._send(200, {"ok": True, "path": msg})

    def _shared(self):
        """Take in what was read, hidden or half-written on a page or in gv; the app, gv and every page share drafts."""
        b = self._read_json()
        if not isinstance(b, dict):
            return self._send(400, {"ok": False, "error": "bad changes"})
        by = b.get("by") if b.get("by") in ("phone", "web", "gv") else None
        try:
            SHARED.merge({k: b.get(k) for k in ("cleared", "opened", "hidden", "drafts")}, by, time.time())
        except appsync.SyncError as e:
            return self._send(400, {"ok": False, "error": str(e)})
        except OSError:
            return self._send(500, {"ok": False, "error": "the hub could not save that"})
        return self._send(200, {"ok": True, **shared_view()})

    def _app_sync(self):
        """Take in what changed on one device: read, hidden, half-written messages. Never logged."""
        b, me = self._read_json(), self._device()
        if not isinstance(b, dict) or me is None:
            return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this"})
        if b.get("away") is True:                             # put down: alerts may go to the other devices again
            FRONT.left(me["id"])
            return self._send(200, {"ok": True})
        try:
            SHARED.merge(b, me["id"], time.time())
        except appsync.SyncError as e:
            return self._send(400, {"ok": False, "error": str(e)})
        except OSError:
            return self._send(500, {"ok": False, "error": "the hub could not save that"})
        return self._send(200, {"ok": True})

    def _later(self, app):
        """Queue a task for a session that is busy, or take one off: {op: add|remove, pane, text, id, cwd}. Asked again with the
        same id, `state` says what became of it. With `cwd`, only a session that works there gets it."""
        b = self._read_json()
        if not isinstance(b, dict) or app and self._device() is None:
            return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this" if app else "bad request"})
        pane, tid = b.get("pane"), b.get("id")
        if not isinstance(pane, str) or not beacon.ID_RE.match(pane.rpartition("/")[2]) or not (tid is None or isinstance(tid, str) and 0 < len(tid) <= 80):
            return self._send(400, {"ok": False, "error": "bad request"})
        audit("later_" + ("add" if b.get("op") == "add" else "remove"), {"pane": pane}, self)
        try:
            if b.get("op") == "remove":
                return self._send(200, {"ok": True, "removed": LATER.remove(pane, tid)})
            if b.get("op") != "add" or not tid:
                return self._send(400, {"ok": False, "error": "bad request"})
            state = LATER.state(tid)                          # asked again after a lost answer
            if state is None:
                if not claim_action(tid, wait=5):             # gv may have sent this very task itself
                    if not action_seen(tid):
                        return self._send(503, {"ok": False, "error": "that task is being sent right now"})
                    LATER.was_sent(tid)                       # what was sent directly is forgotten in a restart, this isn't
                else:
                    try:
                        row, cwd = later_rows().get(pane), b.get("cwd")
                        if row is None:
                            return self._send(404, {"ok": False, "error": "that session can't be messaged right now"})
                        if cwd and row[1] and cwd != row[1]:
                            return self._send(409, {"ok": False, "error": "another session has its place now"})
                        if isinstance(b.get("session"), str) and b["session"] and row[2] and b["session"] != row[2]:      # the chat the person was reading
                            return self._send(409, not_sent(beacon.WRONG_CHAT))
                        LATER.add(pane, row[1], b.get("text"), tid, time.time(), *row[2:], at=b.get("at") or 0)
                        return self._send(200, {"ok": True, "state": "queued", "waiting": len(LATER.view().get(pane) or []), "went": False})
                    finally:
                        release_action(tid)
                state = LATER.state(tid)
            return self._send(200, {"ok": True, "state": state, "waiting": len(LATER.view().get(pane) or []), "went": state != "queued"})
        except later.LaterError as e:
            return self._send(400, {"ok": False, "error": str(e)})
        except OSError:
            return self._send(500, {"ok": False, "error": "the hub could not save that"})

    def _app_pet(self):
        """Pick another pet, or name it: {pet} or {name}. gv owns the pet, and takes this over when it is open."""
        b, prof = self._read_json(), pet_profile()
        if not isinstance(b, dict) or not prof:
            return self._send(400, {"ok": False, "error": "gv has not sent a pet to this hub yet"})
        if isinstance(b.get("pet"), str):
            kind = next((k for k in prof.get("kinds") or [] if k["pet"] == b["pet"]), None)
            if not kind:
                return self._send(400, {"ok": False, "error": "gv doesn't know that pet, or needs updating"})
            if kind["level"] > prof["level"]:
                return self._send(400, {"ok": False, "error": f"the {kind['pet']} unlocks at level {kind['level']}"})
            pet_inbox_add("pet", kind["pet"])
        elif isinstance(b.get("name"), str):
            pet_inbox_add("name", re.sub(r"[^\w .'-]", "", b["name"]).strip()[:20])
        else:
            return self._send(400, {"ok": False, "error": "bad request"})
        return self._send(200, {"ok": True})

    def _app_site(self):
        """Open a door to a site for the device asking, and for no other: {machine, port}."""
        b = self._read_json()
        if not isinstance(b, dict) or self._device() is None:
            return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this"})
        machine, who = str(b.get("machine") or ""), self._device_ip()
        audit("site", {"machine": machine[:40], "port": b.get("port")}, self)
        return self._send(*open_site(machine, b.get("port"), who))

    def _app_resume(self):
        """Carry on a session that ended: {machine, session}. Which folder and tool comes from that computer's own list."""
        b = self._read_json()
        if not isinstance(b, dict):
            return self._send(400, {"ok": False, "error": "bad request"})
        machine, sid = str(b.get("machine") or ""), str(b.get("session") or "")
        audit("resume", {"machine": machine, "session": sid}, self)
        if not machine or machine == gitview.machine_name():
            return self._resume({"session": sid})
        past = ((MACHINES.get(machine) or {}).get("data") or {}).get("past") or []
        if not any(x["id"] == sid for x in past):
            return self._send(404, {"ok": False, "error": "that session is not in the past-sessions list"})
        ok, res = remote_op(machine, "resume_session", {"session": sid}, wait=45)
        if not ok:
            old = "is not allowed" in str(res)
            return self._send(400, {"ok": False, "error": f"{machine}'s reporter is too old to resume sessions: update it" if old else str(res)[:300]})
        return self._send(200, {"ok": True, "result": json.loads(res)})

    def _app_revoke(self):
        """Sign out the device with this id, or the one asking when no id is given."""
        b = self._read_json()
        if not isinstance(b, dict):
            return self._send(400, {"ok": False, "error": "invalid request: bad JSON"})
        me = self._device() or {}
        if "id" in b:
            did = b["id"]
            if did is not None and (not isinstance(did, str) or not 0 < len(did) <= 200):
                return self._send(400, {"ok": False, "error": "bad device id"})
        else:
            did = me.get("id")
        name = next((d["name"] for d in DEVICES.list(time.time()) if d["id"] == did), "")
        audit("device_signed_out", {"name": name}, self)
        try:
            if not DEVICES.revoke(did):
                return self._send(404, {"ok": False, "error": "no such device"})
        except OSError:
            return self._send(500, {"ok": False, "error": "signed out, but the hub could not save that: it may come back after a restart"})
        return self._send(200, {"ok": True})

    def do_POST(self):
        self._actor = None
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        if self.path.startswith("/api/agent/"):
            return self._agent_post()
        if urlparse(self.path).path == "/login" and AUTH_ON:
            return self._login()
        if self.path == "/api/app/login":
            return self._app_login()
        if self.path == "/api/join":
            return self._join()
        if self.path in ("/api/join/ask", "/api/join/wait"):
            return self._join_ask() if self.path.endswith("ask") else self._join_wait()
        if not self._authed():
            return self._send(401, {"error": "sign in required"})
        if not self._token_ok():
            return self._send(403, {"error": "forbidden"})
        if self.path == "/api/joins":
            return self._joins()
        if self.path == "/api/app/push":
            return self._app_push()
        if self.path == "/api/app/relay":
            return self._app_relay()
        if self.path == "/api/shared":
            return self._shared()
        if self.path == "/api/app/sync":
            return self._app_sync()
        if self.path == "/api/app/live":
            return self._app_live()
        if self.path == "/api/app/later":
            return self._later(app=True)
        if self.path == "/api/limit":                         # stop this agent after so many minutes of work; 0: no limit
            b = self._read_json()
            if not isinstance(b, dict):
                return self._send(400, {"ok": False, "error": "bad request"})
            try:
                now_is = set_budget(b)
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            audit("limit", {"pane": b.get("pane"), "minutes": b.get("minutes")}, self)
            return self._send(200, {"ok": True, "limit": now_is})
        if self.path == "/api/later":                         # the same for gv and the pages
            return self._later(app=False)
        if self.path in ("/api/app/move", "/api/pet/move"):   # the pet does a move, on every screen (the second is for gv and the pages)
            try:
                return self._send(200, {"ok": True, "now": time.time(), "show": pet_play(str((self._read_json() or {}).get("move") or ""))})
            except (ValueError, AttributeError) as e:
                return self._send(400, {"ok": False, "error": str(e) if isinstance(e, ValueError) else "bad request"})
        if self.path == "/api/app/pet":
            return self._app_pet()
        if self.path == "/api/app/undo":
            b = self._read_json()
            pane = b.get("pane") if isinstance(b, dict) else None
            if self._device() is None or not isinstance(pane, str) or not ID_RE.match(pane.rpartition("/")[2]):
                return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this"})
            sign, at = str(b.get("sign") or ""), b.get("time")
            st, body = undo_turn(pane, sign, b.get("code") is not False)
            if sign:
                audit("undo_turn", {"pane": pane, "ok": int(st == 200)}, self)
                if st == 200 and body.get("session") and body.get("tool") == "claude" and isinstance(at, (int, float)) and not isinstance(at, bool) and at > 0:
                    SHARED.take_back(body["session"], at, time.time() * 1000)         # OpenCode's own records say it
            return self._send(st, body)
        if self.path == "/api/app/merge":
            b = self._read_json()
            if not isinstance(b, dict) or self._device() is None:
                return self._send(400, {"ok": False, "error": "only a device signed in with the app can do this"})
            st, body = merge_pull(b)
            audit("merge_pull", {"repo": str(b.get("repo") or "")[:140], "number": b.get("number"), "ok": int(st == 200)}, self)
            return self._send(st, body)
        if self.path == "/api/computers":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json()
            if not isinstance(b, dict):
                return self._send(400, {"ok": False, "error": "bad request"})
            st, body = computers_op(b)
            audit("computer_" + str(b.get("op"))[:8], {"name": str(b.get("name") or "")[:40], "ok": int(st == 200)}, self)
            return self._send(st, body)
        if self.path == "/api/checks":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json()
            if not isinstance(b, dict):
                return self._send(400, {"ok": False, "error": "bad request"})
            st, body = check_back_op(b)
            if b.get("op") != "read":
                audit("checks_" + str(b.get("op"))[:8], {"pane": str(b.get("pane") or "")[:60], "repo": str(b.get("repo") or "")[:140], "ok": int(st == 200)}, self)
            return self._send(st, body)
        if self.path == "/api/tries":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json()
            if not isinstance(b, dict):
                return self._send(400, {"ok": False, "error": "bad request"})
            st, body = tries_op(b)
            audit("tries_" + str(b.get("op"))[:8], {"name": Path(str(b.get("path") or b.get("id") or "x")).name[:80], "ok": int(st == 200)}, self)
            return self._send(st, body)
        if self.path == "/api/groups":
            b = self._read_json()
            if not isinstance(b, dict):
                return self._send(400, {"ok": False, "error": "bad request"})
            st, body = groups_change(b)
            audit("project_" + str(b.get("op"))[:8], {"name": str(b.get("name") or b.get("pane") or b.get("id") or "")[:80], "ok": int(st == 200)}, self)
            return self._send(st, body)
        if self.path == "/api/files":
            b = self._read_json()
            if not isinstance(b, dict):
                return self._send(400, {"ok": False, "error": "bad request"})
            st, body = file_change(b)
            audit("file_" + str(b.get("op"))[:8], {"machine": str(b.get("machine") or "")[:40], "path": str(b.get("path") or b.get("folder") or "")[:200],
                                                   "to": (str(b.get("to") or "") + ":" + str(b.get("folder") or b.get("name") or ""))[:200], "ok": int(st == 200)}, self)
            return self._send(st, body)
        if self.path == "/api/app/stuck":                 # "it's fine": say nothing more about it for this turn
            b = self._read_json()
            hit = STUCK.get(b.get("pane")) if isinstance(b, dict) and isinstance(b.get("pane"), str) else None
            if hit:
                hit["fine"] = True
                SHARED.touch()
            return self._send(200, {"ok": True})
        if self.path == "/api/app/site":
            return self._app_site()
        if self.path == "/api/app/resume":
            return self._app_resume()
        if self.path.startswith("/api/app/photo?"):
            return self._app_photo(urlparse(self.path))
        if self.path == "/api/app/revoke":
            return self._app_revoke()
        if self.path == "/api/route":
            b = self._read_json() or {}
            return self._send(200, route_request(b))
        if self.path == "/api/box":                      # the One Box: the header input speaking the assistant's grammar
            b = self._read_json() or {}
            text = str(b.get("text") or "")
            audit("box", {"text": text[:120], "confirm": int(bool(b.get("confirm")))}, self)
            try:
                out = box.handle(text, bool(b.get("confirm")), _BoxApi())
            except box.BoxError as e:
                box.log(BOX_FILE, {"t": time.time(), "text": text[:200], "ok": False, "say": str(e)[:200]})
                return self._send(400, {"ok": False, "error": str(e), "say": str(e)})
            rec = {"t": time.time(), "text": text[:200], "verb": out.get("verb") or "", "ok": True}
            if out.get("kind") == "act":                 # the same road the buttons take: prompts, guards, audit and all
                box.log(BOX_FILE, {**rec, "say": str(out.get("say") or "")[:200]})
                return self._action({"op": out["op"], "args": out["args"]})
            if out.get("project"):
                rec["project"] = out["project"]
            box.log(BOX_FILE, {**rec, "say": str(out.get("say") or "")[:300]})
            return self._send(200, {"ok": True, **{k: v for k, v in out.items() if k != "kind"}})
        if self.path == "/api/gv/report":                   # gv's pet, plan limits and theme, for read-only displays (the Pi kiosk)
            try:
                pet, data = set_gv_report(self._read_json())
            except (ValueError, TypeError) as e:
                return self._send(400, {"ok": False, "error": str(e)})
            return self._send(200, {"ok": True, "pet": (pet or {}).get("pet"), "limits": len(data["limits"]), "theme": (data["theme"] or {}).get("id")})
        if self.path == "/api/display":                     # gv's /idle: tell read-only displays to show their idle screen
            try:
                disp = set_display(self._read_json())
            except (ValueError, TypeError) as e:
                return self._send(400, {"ok": False, "error": str(e)})
            audit("display", {"idle": disp["idle"], "until": disp["until"]}, self)
            return self._send(200, {"ok": True, "display": disp})
        if self.path == "/api/pet":                         # gv's pet (pick, name, level, hat, frames) for read-only displays
            try:
                prof = set_pet_profile(self._read_json())
            except (ValueError, TypeError) as e:
                return self._send(400, {"ok": False, "error": str(e)})
            return self._send(200, {"ok": True, "pet": prof["pet"], "level": prof["level"]})
        if self.path == "/api/handoff":                     # hand a session to the manager, or take it back (the desk's m)
            b = self._read_json() or {}
            audit("handoff", {"pane": b.get("pane"), "on": bool(b.get("on")), "note": str(b.get("note") or "")[:120]}, self)
            try:
                return self._send(200, {"ok": True, "handoffs": set_handoff(b.get("pane"), bool(b.get("on")), b.get("note"))})
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
        if self.path == "/logout":
            self._extra = [("Set-Cookie", self._cookie("", 0))]
            try:
                SESSIONS.revoke(auth.session_from_cookie(self.headers.get("Cookie")))
            except OSError:
                return self._send(500, {"ok": False, "error": "signed out, but the hub could not save that: it may come back after a restart"})
            return self._send(200, {"ok": True})
        if self.path in ("/api/manager/revoke", "/api/manager/policy", "/api/controllers/select"):
            return self._manager_ui()
        if self.path in ("/api/preview/start", "/api/preview/stop", "/api/preview/restart", "/api/preview/reset"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            action = self.path.rsplit("/", 1)[1]
            st, body = preview_action(str(b.get("machine") or ""), str(b.get("name") or ""), action)
            audit("preview_" + action, {"name": str(b.get("name") or "")[:32], "machine": str(b.get("machine") or "")[:40], "ok": int(bool(body.get("ok")))}, self)
            return self._send(st, body)
        if self.path in ("/api/ideas/brainstorm", "/api/ideas/decide"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            try:
                if self.path.endswith("brainstorm"):
                    if b.get("machine") is not None and b.get("path"):
                        pr = _idea_project(str(b["machine"]), str(b["path"]))
                        if not pr:
                            raise ideas.IdeaError("that project is not in the list")
                        res = {"ok": True, "started": [brainstorm(pr, "page")]}
                    else:
                        res = ideas_for(str(b.get("text") or "").strip() or None, "page")
                else:
                    res = {"ok": True, "idea": ideas_decide(str(b.get("id") or ""), str(b.get("decision") or ""), "page")}
            except (ideas.IdeaError, starts.StartError) as e:
                return self._send(400, {"ok": False, "error": str(e)})
            return self._send(200, res)
        if self.path in ("/api/git/merge", "/api/git/set_aside"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            kind = self.path.rsplit("/", 1)[1]
            st, body = branch_action(str(b.get("machine") or ""), str(b.get("path") or ""), kind, str(b.get("branch") or ""))
            audit("git_" + kind, {"name": Path(str(b.get("path") or "x")).name, "branch": str(b.get("branch") or "")[:80], "ok": int(bool(body.get("ok")))}, self)
            return self._send(st, body)
        if self.path in ("/api/git/pull_plan", "/api/git/pull_open", "/api/git/issue_list", "/api/git/issue_read"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b, op = self._read_json(), self.path.rsplit("/", 1)[1]
            if not isinstance(b, dict):
                return self._send(400, {"ok": False, "error": "bad request"})
            st, body = github_op(op, b)
            if op == "pull_open":
                audit("git_pull_open", {"name": Path(str(b.get("path") or "x")).name, "branch": str(b.get("branch") or "")[:80], "ok": int(st == 200)}, self)
            return self._send(st, body)
        if self.path in ("/api/git/commit", "/api/git/pull", "/api/git/push"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            kind = self.path.rsplit("/", 1)[1]
            st, body = git_write(str(b.get("machine") or ""), str(b.get("path") or ""), kind, b.get("message"))
            audit("git_" + kind, {"name": Path(str(b.get("path") or "x")).name, "machine": str(b.get("machine") or "")[:40], "ok": int(bool(body.get("ok")))}, self)
            return self._send(st, body)
        if self.path == "/api/proxmox/restart":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            try:
                res = PVE.restart(b.get("confirm"), str(b.get("mode") or "reboot"))
                audit("llm_box_restart", {"name": str(res["vmid"]), "kind": res["mode"], "choice": "ok"}, self)
                return self._send(200, res)
            except proxmox.ProxmoxError as e:
                audit("llm_box_restart", {"kind": str(b.get("mode") or "reboot"), "choice": "refused %d" % e.status}, self)
                return self._send(e.status, {"ok": False, "error": e.message})
        if self.path in ("/api/alerts/config", "/api/alerts/test"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            try:
                if self.path.endswith("/test"):
                    return self._send(200, {"ok": True, **ALERTS.test()})
                pub = ALERTS.set(url=b.get("url") if b.get("url") else None, include_names=b.get("include_names") if "include_names" in b else None,
                                 events=b.get("events") if isinstance(b.get("events"), list) else None, clear=bool(b.get("clear")),
                                 silent_minutes=b.get("silent_minutes") if "silent_minutes" in b else None)
            except alerts.AlertError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            audit("alerts_config", {"choice": "on" if pub["enabled"] else "off"}, self)
            return self._send(200, {"ok": True, **pub})
        if self.path in ("/api/push/subscribe", "/api/push/unsubscribe", "/api/push/test", "/api/push/config"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            try:
                if self.path == "/api/push/subscribe":
                    sub = b.get("subscription") if isinstance(b.get("subscription"), dict) else b
                    pub = PUSH.subscribe(sub)
                    audit("push_config", {"choice": "subscribe"}, self)
                    return self._send(200, {"ok": True, **pub})
                if self.path == "/api/push/unsubscribe":
                    if b.get("all"):
                        pub = PUSH.unsubscribe_all()
                        audit("push_config", {"choice": "unsubscribe_all"}, self)
                        return self._send(200, {"ok": True, **pub})
                    ep = b.get("endpoint")
                    if not ep and isinstance(b.get("subscription"), dict):
                        ep = b["subscription"].get("endpoint")
                    pub = PUSH.unsubscribe(ep)
                    audit("push_config", {"choice": "unsubscribe"}, self)
                    return self._send(200, {"ok": True, **pub})
                if self.path == "/api/push/config":
                    if "events" not in b and "quiet_minutes" not in b:
                        return self._send(400, {"ok": False, "error": "events or quiet_minutes is required"})
                    if "events" in b and not isinstance(b.get("events"), list):
                        return self._send(400, {"ok": False, "error": "events must be a list"})
                    if "events" in b:
                        pub = PUSH.set_events(b["events"])
                        audit("push_config", {"choice": "events"}, self)
                    if "quiet_minutes" in b:
                        pub = PUSH.set_quiet(b.get("quiet_minutes"))
                        audit("push_config", {"choice": "quiet", "minutes": str(b.get("quiet_minutes"))}, self)
                    if "events" not in b and "quiet_minutes" not in b:
                        pub = PUSH.public()
                    return self._send(200, {"ok": True, **pub})
                res = PUSH.test()
                audit("push_config", {"choice": "test", "ok": int(bool(res.get("sent")))}, self)
                if not res.get("sent"):
                    return self._send(502, {**res, "ok": False, "error": res.get("error") or "push service did not accept the test"})
                return self._send(200, {"ok": True, **res})
            except webpush.PushError as e:
                return self._send(400, {"ok": False, "error": str(e)})
        if self.path == "/api/controllers/ask":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            if REG.active() in ("none", "external"):
                return self._send(400, {"ok": False, "error": "no brain is selected: pick one first (/brain <name>)"})
            req = REG.ask(b.get("note"))
            audit("controller_ask", {"name": "with an instruction" if req and req["note"] else "look now"}, self)      # the instruction text itself is not logged
            return self._send(200, {"ok": True, "request": req})
        if self.path == "/api/controllers/limits":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            try:
                lim = REG.set_limits(b.get("paused") if "paused" in b else None, b.get("max_wakes_per_hour") if "max_wakes_per_hour" in b else None)
            except (TypeError, ValueError):
                return self._send(400, {"ok": False, "error": "max wakes per hour must be a number"})
            audit("controller_limits", {"choice": "paused" if lim["paused"] else "running", "name": str(lim["max_wakes_per_hour"])}, self)
            return self._send(200, {"ok": True, **lim})
        if self.path == "/api/rules":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            op = str(b.get("op") or "").strip().lower()
            try:
                if op == "add":
                    _, rule = rules_add(b.get("project"), b.get("request"))
                    audit("rule_add", {"project": rule["project"], "rule": rule["id"]}, self)
                    return self._send(200, {"ok": True, "rule": rule, "rules": rules_list()})
                if op == "remove":
                    left, hit = rules_remove(b.get("id"), b.get("project"), b.get("request"))
                    if not hit:
                        return self._send(404, {"ok": False, "error": "no such rule"})
                    audit("rule_remove", {"project": hit["project"], "rule": hit["id"]}, self)
                    return self._send(200, {"ok": True, "removed": hit, "rules": left})
                return self._send(400, {"ok": False, "error": "op must be add or remove"})
            except rules_mod.RuleError as e:
                return self._send(400, {"ok": False, "error": str(e)})
        if self.path == "/api/roots":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            body = self._read_json() or {}
            machine = str(body.get("machine") or "")
            with MACH_LOCK:
                known_machine = machine in MACHINES
            if not machine or not (machine == gitview.machine_name() or known_machine):
                return self._send(400, {"ok": False, "error": "unknown machine"})
            audit("set_project_folders", {"machine": machine, "n": len(body.get("roots") or [])}, self)
            return self._send(200, {"ok": True, "roots": save_roots(machine, body.get("roots"))})
        if self.path == "/api/past/hide":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            sid = (self._read_json() or {}).get("id")
            try:
                hide_past(sid)
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            audit("forget_session", {"name": sid}, self)
            return self._send(200, {"ok": True})
        if self.path in ("/api/loops/start", "/api/loops/control"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            b = self._read_json() or {}
            try:
                if self.path.endswith("/start"):
                    lp = loop_start(b.get("pane"), b)
                    return self._send(200, {"ok": True, "loop": loops.view(lp)})
                return self._send(200, {"ok": True, "message": loop_control(b.get("id"), str(b.get("action")), b.get("hours") or 0)})
            except loops.LoopError as e:
                return self._send(400, {"ok": False, "error": str(e)})
        if self.path in ("/api/project/dirs", "/api/project/home", "/api/project/move", "/api/project/create", "/api/project/start", "/api/project/session"):
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            if self.path.endswith("/start"):
                return self._project_start(self._read_json() or {})
            if self.path.endswith("/session"):
                return self._project_start(self._read_json() or {}, "session")
            return self._project(self.path.rsplit("/", 1)[1], self._read_json() or {})
        if self.path == "/api/open-herdr":
            if not self._token_ok():
                return self._send(403, {"ok": False, "error": "forbidden"})
            audit("open_herdr", {}, self)
            ok, msg = open_herdr_window()
            return self._send(200 if ok else 400, {"ok": ok, "message": msg})
        if self.path != "/api/action":
            return self._send(404, {"error": "not found"})
        body = self._read_json()
        if body is None:
            return self._send(400, {"ok": False, "error": "invalid request: bad JSON"})
        try:
            self._action(body)
            self._note_name(body)
            self._note_end(body)
        finally:
            LIVE.acted()

    def _note_end(self, body):
        """An End or a forced End that was accepted: nothing kept about that pane id may reach the next session that gets it, and lists say
        it is ending until the pane is gone. (The first step of a force end only describes it: it changes nothing.)"""
        a = body.get("args")
        op = body.get("op")
        if getattr(self, "_code", 0) != 200 or not isinstance(a, dict) or not isinstance(a.get("pane"), str):
            return
        if op == "end_agent" or (op == "force_end_agent" and a.get("sign")):
            forget_pane(a["pane"])

    def _note_name(self, body):
        """A rename that worked: whoever did it, from any page, gv or the app, it is a name now."""
        a = body.get("args")
        if getattr(self, "_code", 0) != 200 or not isinstance(a, dict) or not isinstance(a.get("label"), str):
            return
        if body.get("op") == "workspace_rename" and isinstance(a.get("workspace"), str):
            NAMED.set(a["workspace"], a["label"])
        elif body.get("op") == "rename_session" and isinstance(a.get("pane"), str):
            NAMED.set(a["pane"], a["label"])                  # this session only: two sessions in one workspace keep two names

    def _read_json(self):
        limit = 4_000_000 if self.path == "/api/agent/git" else 100_000        # a full git history is much larger than a status update
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n < 0:
                return None
            if n > limit:
                self._too_big = n
                return None
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, TypeError):
            return None
        return body if isinstance(body, dict) else None

    def _action(self, body):
        req_id = request_id_of(body)
        if not req_id:
            return self._act(body, None)
        if not claim_action(req_id):
            return self._send(200, {"ok": True, "result": "already sent", "duplicate": True})
        try:
            if LATER.state(req_id):                           # a gv that was open before the queue moved here: the hub has this task already
                return self._send(200, {"ok": True, "result": "already sent", "duplicate": True})
            self._act(body, req_id)
            kind = {"permission": "answered", "send_prompt": "reply"}.get(body.get("op"))
            if kind and getattr(self, "_code", 0) == 200 and self._device() is not None:
                pet_inbox_add("xp", kind)
        finally:
            release_action(req_id)

    def _act(self, body, req_id):
        try:
            args = body.get("args") if isinstance(body.get("args"), dict) else {}
            audit_args = args
            if body.get("op") == "permission_all" and isinstance(args.get("items"), list):
                audit_args = {"choice": "once", "panes": [x.get("pane") for x in args["items"][:30] if isinstance(x, dict)]}
            audit(body.get("op"), audit_args, self)
            if isinstance(args.get("pane"), str) and args["pane"].startswith("oc:"):
                return self._send(400, {"ok": False, "error": "OpenCode sessions found outside herdr are view-only: there is no pane to type into"})
            if isinstance(args.get("pane"), str) and "/" in args["pane"]:
                return self._remote_action(body)
            if any("/" in str(x) for x in (args.get("panes") or [])):
                return self._send(400, {"ok": False, "error": "messaging several agents is only available for agents on this computer"})
            if body.get("op") == "permission":
                return self._permission(body.get("args") or {})
            if body.get("op") == "permission_all":
                return self._permission_all(body.get("args") or {})
            if body.get("op") == "send_keys":
                ks = (body.get("args") or {}).get("keys")
                if not isinstance(ks, list) or len(ks) > 12 or not all(isinstance(k, str) and k in beacon.TERM_KEYS for k in ks):
                    return self._send(400, {"ok": False, "error": "that key is not allowed from the God View"})
                if not set(ks) <= beacon.ALLOWED_KEYS and (body.get("args") or {}).get("ack") is not True and blocked_guard([need_id((body.get("args") or {}).get("pane"))], pane_statuses()):
                    return self._send(409, {"ok": False, "blocked": True, "error": "This agent is waiting on a permission prompt. Enter or arrows could approve it."})
            if body.get("op") in ("send_prompt", "send_text") and not (body.get("args") or {}).get("force") and not (body.get("op") == "send_text" and (body.get("args") or {}).get("ack") is True):
                pane = need_id((body.get("args") or {}).get("pane"))
                if blocked_guard([pane], pane_statuses()):
                    return self._send(409, {"ok": False, "blocked": True, "error": "This agent is waiting on a permission prompt. Text plus Enter could approve it."})
            if body.get("op") == "broadcast":
                try:
                    return self._send(200, {"ok": True, "result": broadcast(body.get("args") or {})})
                except ValueError as e:
                    return self._send(400, {"ok": False, "error": str(e)})
            if body.get("op") == "worktree_create":
                try:
                    return self._send(200, {"ok": True, "result": worktree_create(body.get("args") or {})})
                except (ValueError, KeyError, TypeError, spinup.SpinupError) as e:
                    return self._send(400, {"ok": False, "error": str(e)})
            if body.get("op") == "new_project":
                try:
                    return self._send(200, {"ok": True, "result": new_project(body.get("args") or {})})
                except (ValueError, spinup.SpinupError, OSError) as e:
                    return self._send(400, {"ok": False, "error": str(e)})
            if body.get("op") == "spinup":
                return self._spinup(body.get("args") or {})
            if body.get("op") == "loop_control":
                a = body.get("args") or {}
                if a.get("action") not in ("pause", "stop"):
                    return self._send(400, {"ok": False, "error": "action must be pause or stop"})
                try:
                    return self._send(200, {"ok": True, "message": loop_control(a.get("id"), a["action"])})
                except loops.LoopError as e:
                    return self._send(400, {"ok": False, "error": str(e)})
            if body.get("op") == "resume_session":
                return self._resume(body.get("args") or {})
            if body.get("op") in ("end_agent", "force_end_agent", "rename_session"):     # on this computer: the same code the reporters run
                a_ = body.get("args") or {}
                pane_ = need_id(a_.get("pane"))
                cmd_ = {"op": body["op"], "args": {"pane": pane_, **({"sign": a_["sign"]} if isinstance(a_.get("sign"), str) and len(a_["sign"]) <= 64 else {}),
                                                    **({"label": a_["label"]} if isinstance(a_.get("label"), str) else {})}}
                ok, msg = beacon.execute(cmd_)
                return self._send(200 if ok else 409, {"ok": ok, "result": msg} if ok else {"ok": False, "error": msg})
            if body.get("op") == "focus_terminal":                 # jump to a terminal on this computer: raise its window here (a hub on a Mac with its own panes)
                ok, msg = beacon.focus_terminal(need_id((body.get("args") or {}).get("pane")))
                return self._send(200 if ok else 400, {"ok": ok, "result": msg})
            op = OPS.get(body.get("op"))
            if not op:
                raise ValueError("unknown op")
            argv = op(body.get("args") or {})
            if body.get("op") == "send_prompt":
                why = wrong_chat(argv[2], args.get("session"))
                if why:
                    return self._send(409, why)
        except (ValueError, KeyError, TypeError) as e:
            return self._send(400, {"ok": False, "error": f"invalid request: {e}"})
        began = time.time()
        ok, d = type_line(argv[2], argv[3]) if body.get("op") == "send_prompt" else herdr(*argv, timeout=30)
        if ok and body.get("op") == "send_prompt":
            SHARED.sent(argv[2], argv[3], began, time.time())
        if ok and req_id and body.get("op") in ("send_prompt", "send_text"):
            mark_action_seen(req_id)
        self._send(200 if ok else 502, {"ok": ok, "result": d})


def _permission(self, a):
    """Answer a permission prompt: verify it is still the one the user saw, move the
    highlight to the chosen option, then confirm."""
    try:
        pane, choice, sig = need_id(a["pane"]), a["choice"], a["sig"]
    except (KeyError, ValueError):
        return self._send(400, {"ok": False, "error": "invalid request"})
    if choice not in OPTION_NAMES and choice not in ("option", "options", "text"):
        return self._send(400, {"ok": False, "error": "bad choice"})
    pr = read_prompt(pane)
    if not pr:
        return self._send(409, {"ok": False, "error": "No permission prompt is showing in that pane any more."})
    if pr["sig"] != sig:
        return self._send(409, {"ok": False, "error": "The prompt changed since you looked. Review it and try again."})
    why = prompts_mod.second_yes(pr, a)
    if why:
        return self._send(409, {"ok": False, "risky": why, "error": f"This {why}. It needs a second yes."})
    if choice in ("option", "options", "text"):
        ok, d = beacon.answer_question(lambda *argv: herdr(*argv), pane, pr, a, read=lambda: read_prompt(pane))
        return self._send(200, {"ok": True, "result": d}) if ok else self._send(409, {"ok": False, "error": d if isinstance(d, str) else "herdr failed"})
    ok, d = beacon.answer_choice(lambda *argv: herdr(*argv), pane, pr, choice, lambda: read_prompt(pane))
    return self._send(200, {"ok": True, "result": d}) if ok else self._send(409, {"ok": False, "error": d if isinstance(d, str) and d else "herdr failed"})


def _permission_all(self, a):
    """Allow once every waiting approval the person just confirmed, each only if its prompt is still exactly the one they
    saw (same sig), offers Allow once + Reject, has a readable highlight, and is not a question or folder-trust prompt. What looks
    like it deletes, sends or changes something for good is left to be answered by itself.
    Never Allow always. Local panes are answered directly; other machines get a once-only permission command."""
    if a.get("choice", "once") != "once":
        return self._send(400, {"ok": False, "error": "allow all only answers once; never always"})
    items = a.get("items")
    if not isinstance(items, list) or not items or len(items) > 30:
        return self._send(400, {"ok": False, "error": "items: a list of 1-30 waiting requests"})
    clean, seen = [], set()
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("pane"), str) or not isinstance(it.get("sig"), str) or not it["sig"]:
            return self._send(400, {"ok": False, "error": "each item needs a pane and a sig"})
        pane = it["pane"]
        if "/" in pane:
            machine, _, local = pane.partition("/")
            if not beacon.NAME_RE.match(machine) or not beacon.ID_RE.match(local) or ".." in pane:
                return self._send(400, {"ok": False, "error": "bad pane id"})
        else:
            try:
                need_id(pane)
            except ValueError:
                return self._send(400, {"ok": False, "error": "bad pane id"})
            if ".." in pane:
                return self._send(400, {"ok": False, "error": "bad pane id"})
        if pane in seen:
            continue
        seen.add(pane)
        clean.append({"pane": pane, "sig": it["sig"]})

    answered, failed, remote_pending = [], [], []
    not_eligible = "only approvals that offer Allow once and Reject (not questions or trust prompts, and with a readable highlight) can be allowed here"
    looks_risky = "this one looks like it deletes, sends or changes something for good: answer it by itself"
    for it in clean:
        pane, sig = it["pane"], it["sig"]
        if "/" in pane:
            machine, _, local = pane.partition("/")
            rec = MACHINES.get(machine)
            if not rec:
                failed.append({"pane": pane, "error": "unknown machine"})
                continue
            if not rec["data"].get("control"):
                failed.append({"pane": pane, "error": f"{machine} is observer-only. Start its beacon with --allow-control to enable this."})
                continue
            if time.time() - rec["t"] > STALE_S:
                failed.append({"pane": pane, "error": f"{machine} is not reporting right now"})
                continue
            rpane = next((p for p in rec["data"].get("panes") or [] if p.get("pane_id") == local), None)
            pr = rpane.get("prompt") if rpane and rpane.get("agent_status") == "blocked" else None
            if not pr:
                failed.append({"pane": pane, "error": "No permission prompt is showing in that pane any more."})
                continue
            if pr.get("sig") != sig:
                failed.append({"pane": pane, "error": "The prompt changed since you looked. Review it and try again."})
                continue
            if prompts_mod.risk(pr) or LIVE_HARM_RE.search(" ".join(str(x) for x in [*(pr.get("summary") or []), *(pr.get("labels") or [])])):
                failed.append({"pane": pane, "error": looks_risky})
                continue
            if not rules_mod.is_eligible(pr):
                failed.append({"pane": pane, "error": not_eligible})
                continue
            try:
                cid = enqueue_command(machine, "permission", {"pane": local, "choice": "once", "sig": sig})
                remote_pending.append((pane, sig, machine, cid))
            except ValueError as e:
                failed.append({"pane": pane, "error": str(e)})
            continue
        pr = read_prompt(pane)
        if not pr:
            failed.append({"pane": pane, "error": "No permission prompt is showing in that pane any more."})
            continue
        if pr.get("sig") != sig:
            failed.append({"pane": pane, "error": "The prompt changed since you looked. Review it and try again."})
            continue
        if prompts_mod.risk(pr) or LIVE_HARM_RE.search(" ".join(str(x) for x in [*(pr.get("summary") or []), *(pr.get("labels") or [])])):
            failed.append({"pane": pane, "error": looks_risky})
            continue
        if not rules_mod.is_eligible(pr):
            failed.append({"pane": pane, "error": not_eligible})
            continue
        keys, why = keys_for_choice(pr, "once")
        if not keys:
            failed.append({"pane": pane, "error": why or "could not answer that prompt"})
            continue
        ok, d = herdr("pane", "send-keys", pane, *keys)
        if not ok:
            failed.append({"pane": pane, "error": d if isinstance(d, str) and d else "herdr failed"})
            continue
        audit("permission", {"pane": pane, "choice": "once", "sig": sig}, self)
        answered.append(pane)
    for pane, sig, machine, cid in remote_pending:
        rec2, still = await_command(cid, machine, CMD_WAIT_S)
        if rec2 is None:
            failed.append({"pane": pane, "error": "the machine did not pick it up in time, so it was cancelled" if still else "the machine got it but has not confirmed yet"})
            continue
        if not rec2.get("ok"):
            failed.append({"pane": pane, "error": str(rec2.get("result") or "the machine refused it")})
            continue
        audit("permission", {"pane": pane, "choice": "once", "sig": sig}, self)
        answered.append(pane)
    result = {"answered": answered, "failed": failed}
    if not answered:
        err = failed[0]["error"] if failed else "no waiting requests matched"
        return self._send(409, {"ok": False, "error": err, "result": result})
    return self._send(200, {"ok": True, "result": result})


def _spinup(self, a):
    try:
        cwd = a.get("cwd") or str(Path.home())
        label = a.get("label") or None
        r = spinup.spinup(cwd, int(a.get("count", 1)), a.get("model") or spinup.DEFAULT_MODEL, label)
    except (spinup.SpinupError, ValueError, TypeError) as e:
        return self._send(400, {"ok": False, "error": str(e)})
    return self._send(200, {"ok": True, "result": r})


def _resume(self, a):
    """Continue a past OpenCode session. The folder comes from OpenCode's own record, never from the request."""
    sid = str(a.get("session") or "")
    if not (spinup.SESSION_RE.match(sid) or spinup.UUID_RE.match(sid)):
        return self._send(400, {"ok": False, "error": "not a session id"})
    with HIST_LOCK:
        live = sid in set(PANE_SESSIONS.values())
    PANE_META["t"] = 0.0
    local_pane("")
    live = live or sid in {(p.get("agent_session") or {}).get("value") for p in PANE_META["panes"].values()}
    if live or sid in {d.get("session") for d in discovered_local()}:
        return self._send(409, {"ok": False, "error": "that session is already running"})
    PAST_LOCAL["t"] = 0
    rec = next((x for x in past_local() if x["id"] == sid), None)
    if not rec:
        return self._send(404, {"ok": False, "error": "that session is not in the past-sessions list"})
    try:
        r = spinup.resume(sid, rec["cwd"], rec["title"], rec.get("tool") or "opencode")
    except (spinup.SpinupError, ValueError) as e:
        return self._send(400, {"ok": False, "error": str(e)})
    PAST_LOCAL["t"] = 0
    return self._send(200, {"ok": True, "result": r})


PROJECT_OPS = {"dirs": "list_dirs", "session": "add_session", "create": "create_project", "home": "projects_home", "move": "move_project"}


def project_homes():
    """{computer: the folder its new projects go to}. A reporter from before this says nothing: ~/Projects."""
    me = gitview.machine_name()
    return {me: projects.default_parent(os.path.expanduser("~")),
            **{m: str(rec["data"].get("projects_home") or "~/Projects") for m, rec in machines_items() if m != me}}


def project_moved(machine, r):
    """Whatever the hub keeps by folder follows a project to its new place."""
    old, new = r.get("was_full"), r.get("full")
    if not (r.get("moved") and isinstance(old, str) and isinstance(new, str)):
        return
    try:
        GROUPS.moved(machine or gitview.machine_name(), old, new)
    except OSError:
        r.setdefault("notes", []).append("the hub could not save its new place in your projects: add the folder there again")
    GIT_LOCAL["data"] = None                                  # look for repositories again right away


def project_exec(what, machine, args, progress=None):
    """Folder picker / project creation on this computer or (if its reporter allows it) another one. Returns (http status, body)."""
    op = PROJECT_OPS[what]
    if not machine or machine == gitview.machine_name():
        ok, msg = beacon._project_op(op, args, herdr=spinup.herdr if shutil.which("herdr") else None, progress=progress)
        return (200, {"ok": True, "result": json.loads(msg)}) if ok else (400, {"ok": False, "error": msg})
    if machine in starts.RELAY_MACHINES and what in ("create", "session", "home", "move"):
        return 403, {"ok": False, "error": starts.relay_why(machine)}
    rec = MACHINES.get(machine)
    if not rec:
        return 404, {"ok": False, "error": "unknown machine"}
    if not rec["data"].get("create"):
        return 403, {"ok": False, "error": f"{machine} does not allow creating projects. Start its reporter with --allow-create (godctl install beacon … --allow-create)."}
    if time.time() - rec["t"] > STALE_S:
        return 409, {"ok": False, "error": f"{machine} is not reporting right now"}
    if progress:
        progress(f"sent to {machine}; waiting for it (each agent takes several seconds)")
    cid = enqueue_command(machine, op, args)
    rec2, _ = await_command(cid, machine, 20 if what in ("dirs", "home") else 150)
    if rec2 is None:
        return 504, {"ok": False, "error": "the computer did not answer in time; check it before trying again (a project or session may have been partly created)"}
    if not rec2["ok"]:
        old = what in ("home", "move") and ("is not allowed" in str(rec2["result"]) or rec2["result"] == "bad command")
        return 400, {"ok": False, "error": f"{machine}'s reporter is too old for this: update it" if old else rec2["result"]}
    try:
        return 200, {"ok": True, "result": json.loads(rec2["result"])}
    except ValueError:
        return 502, {"ok": False, "error": "unreadable answer from the computer"}


def _audit_project(self, what, machine, args):
    op = PROJECT_OPS[what]
    audit(op, {"machine": machine or gitview.machine_name(), "name": str(args.get("name") or args.get("path") or args.get("parent") or args.get("workspace") or "")[:80], "tool": args.get("tool")}, self)


def _project(self, what, body):
    """Synchronous form: answers when finished (the folder picker, and scripts)."""
    machine = str(body.get("machine") or "")
    args = {k: v for k, v in body.items() if k != "machine"}
    self._audit_project(what, machine, args)
    code, out = project_exec(what, machine, args)
    if code == 200 and what == "home":
        with MACH_LOCK:
            if MACHINES.get(machine):
                MACHINES[machine]["data"]["projects_home"] = out["result"]["folder"]      # until its next report says so itself
    if code == 200 and what == "move":
        project_moved(machine, out["result"])
    return self._send(code, out)


def start_isolated(machine, args, step):
    """Start an agent in a worktree of its own: made now, set up with the commands the person approved there. Returns (status, body)."""
    step("making its own worktree (a gv/ branch off main)")
    ok, wt = session_worktree(machine, str(args.get("path") or ""), str(args.get("tool") or ""))
    if not ok:
        return 400, {"ok": False, "error": f"no worktree: {wt}"}
    step(f"worktree {wt}")
    ready = worktree_setup(machine, wt)
    said = str(ready.get("say") or "")[:600]
    if said:
        step(said)
    code, out = project_exec("create", machine, {**args, "path": wt, "git": "none"}, progress=step)
    if isinstance(out.get("result"), dict):
        out["result"]["worktree"] = wt
        if said and ready.get("state") != "ok":
            out["result"]["warnings"] = [said, *(out["result"].get("warnings") or [])]
    return code, out


def _project_start(self, body, what="create"):
    """Start creating a project in the background and return a job to poll, so the page can show what is happening."""
    machine = str(body.get("machine") or "")
    args = {k: v for k, v in body.items() if k != "machine"}
    self._audit_project(what, machine, args)
    for k in [k for k, j in JOBS.items() if time.time() - j["t0"] > 1200]:
        JOBS.pop(k, None)
    jid = secrets.token_urlsafe(8)
    job = JOBS[jid] = {"id": jid, "steps": [], "done": False, "ok": None, "result": None, "error": None, "t0": time.time()}

    isolated = bool(args.pop("isolated", False)) and what == "create" and args.get("mode") == "existing"

    def run():
        step = lambda m: job["steps"].append({"t": round(time.time() - job["t0"], 1), "msg": m})
        code, out = start_isolated(machine, args, step) if isolated else project_exec(what, machine, args, progress=step)
        job.update(done=True, ok=bool(out.get("ok")), result=out.get("result"), error=out.get("error"))
    threading.Thread(target=run, daemon=True).start()
    return self._send(200, {"ok": True, "job": jid})


def worktree_setup(machine, wt):
    """Run a new worktree's approved setup commands there. {"state", "say"}; an older reporter has none."""
    if not machine or machine == gitview.machine_name():
        return wtsetup.begin(wt)
    ok, said = remote_op(machine, "worktree_setup", {"path": wt}, wait=wtsetup.WAIT_S + 30)
    try:
        d = json.loads(said) if ok else {}
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def session_worktree(machine, path, tool):
    """An isolated session's checkout on MACHINE (this hub or a reporter with --allow-create). Returns (ok, path or reason)."""
    if not machine or machine == gitview.machine_name():
        top = gitview.toplevel(os.path.expanduser(path))     # the git panel shortens the home folder
        return gitview.session_worktree(top, tool) if top else (False, "not a git repository")
    if machine in starts.RELAY_MACHINES:
        return False, starts.relay_why(machine)
    ok, res = remote_op(machine, "git_worktree", {"path": path, "kind": "session", "tool": tool}, wait=60)
    if not ok and "bad branch or folder name" in str(res):          # a reporter from before isolated sessions
        return False, f"{machine}'s reporter is too old for isolated sessions (update it: godctl bundle reporter)"
    return ok, res


def _key_kind(self):
    """agent (a person's assistant), brain (the manager runner), beacon (a reporter) or None. For a beacon,
    self._beacon_machine is the one machine its key may speak for (None for the old shared key)."""
    h = self.headers.get("Authorization") or ""
    raw = h[7:].strip() if h.lower().startswith("bearer ") else ""
    tok = raw.encode()
    self._beacon_machine = None
    if AGENT_KEY and hmac.compare_digest(tok, AGENT_KEY.encode()):
        return "agent"
    if BRAIN_KEY and hmac.compare_digest(tok, BRAIN_KEY.encode()):
        return "brain"
    m = beacon_machine_of(raw)
    if m:
        self._beacon_machine = m
        KEY_SEEN[m] = "own"
        return "beacon"
    if BEACON_KEY and hmac.compare_digest(tok, BEACON_KEY.encode()) and not BEACON_STRICT.exists():
        return "beacon"
    return None


KEY_SEEN = {}          # machine -> "own" or "shared": which kind of key each reporter used last (shown in /api/agent/keys)


def _beacon_may(self, machine):
    """A reporter may only speak for its own machine. The old shared key may speak for any (until beacon.strict exists)."""
    if self._beacon_machine is None:
        if KEYS.broken or KEYS.number(str(machine)):           # removed once: the key all the old ones share doesn't bring it back
            return False
        if isinstance(machine, str) and machine:
            KEY_SEEN.setdefault(machine, "shared")
            if KEY_SEEN[machine] != "own":
                KEY_SEEN[machine] = "shared"
        return True
    return machine == self._beacon_machine


def _agent_authed(self):
    return self._key_kind() == "agent"


def _remote_action(self, body):
    """A human clicked send/interrupt on an agent that lives on another machine: queue it for that machine's beacon,
    which only runs it if its owner started it with --allow-control, and wait briefly for the answer."""
    op, a = body.get("op"), body.get("args") or {}
    machine, _, pane = str(a.get("pane", "")).partition("/")
    if op not in REMOTE_OPS:
        return self._send(400, {"ok": False, "error": "only messaging and interrupting (esc / ctrl+c) work on agents on other machines"})
    rec = MACHINES.get(machine)
    if not rec:
        return self._send(404, {"ok": False, "error": "unknown machine"})
    if not rec["data"]["control"]:
        return self._send(403, {"ok": False, "error": f"{machine} is observer-only. Start its beacon with --allow-control to enable this."})
    if time.time() - rec["t"] > STALE_S:
        return self._send(409, {"ok": False, "error": f"{machine} is not reporting right now"})
    if not beacon.ID_RE.match(pane):
        return self._send(400, {"ok": False, "error": "bad pane id"})
    rpane = next((p for p in rec["data"]["panes"] if p["pane_id"] == pane), None)
    status = rpane["agent_status"] if rpane else None
    if status is None:
        return self._send(404, {"ok": False, "error": "no such agent on that machine"})
    if op == "permission":
        choice, sig = a.get("choice"), a.get("sig")
        if choice not in ("once", "reject", "option", "options", "text") or not isinstance(sig, str):
            return self._send(400, {"ok": False, "error": "on another machine you can answer once or reject (or pick a question's option), never always"})
        if status != "blocked" or not rpane.get("prompt") or rpane["prompt"]["sig"] != sig:
            return self._send(409, {"ok": False, "error": "The prompt changed since you looked. Review it and try again."})
        why = prompts_mod.second_yes(rpane["prompt"], a)
        if why:
            return self._send(409, {"ok": False, "risky": why, "error": f"This {why}. It needs a second yes."})
        args = {"pane": pane, "choice": choice, "sig": sig}
        if choice != "reject" and prompts_mod.risk(rpane["prompt"]):
            args["sure"] = True                              # the hub checked the second yes; the reporter checks it again
        if choice == "option":
            if not isinstance(a.get("index"), int):
                return self._send(400, {"ok": False, "error": "which option?"})
            args["index"] = a["index"]
        elif choice == "options":
            some = a.get("indexes")
            if not isinstance(some, list) or len(some) > 9 or not all(isinstance(i, int) for i in some):
                return self._send(400, {"ok": False, "error": "which options?"})
            args["indexes"] = some
            if isinstance(a.get("text"), str):
                args["text"] = a["text"][:500]
        elif choice == "text":
            if not isinstance(a.get("text"), str):
                return self._send(400, {"ok": False, "error": "what answer?"})
            args["text"] = a["text"][:500]
    elif op == "close_pane":
        args = {"pane": pane}
    elif op in ("end_agent", "force_end_agent"):
        args = {"pane": pane, **({"sign": a["sign"]} if op == "force_end_agent" and isinstance(a.get("sign"), str) and len(a["sign"]) <= 64 else {})}
        if op == "end_agent" and status == "blocked":
            return self._send(409, {"ok": False, "error": "It is waiting on a permission prompt: answer that first, or use force end."})
    elif op == "rename_session":                              # a name for this session only (the hub keeps it per pane), checked again by the beacon
        label = beacon.clean_label(a.get("label"))
        if not label:
            return self._send(400, {"ok": False, "error": "a name is 1-60 printable characters"})
        args = {"pane": pane, "label": label}
    elif op == "focus_terminal":                              # jump: raise that agent's real terminal window on its machine; types nothing, so it is safe while blocked
        args = {"pane": pane}
    elif op == "send_prompt":
        try:
            args = {"pane": pane, "text": need_text(a.get("text")), **({"session": a["session"]} if isinstance(a.get("session"), str) and 0 < len(a["session"]) <= 80 else {})}
        except ValueError:
            return self._send(400, {"ok": False, "error": "bad text"})
        if status == "blocked":
            return self._send(409, {"ok": False, "blocked": True, "error": "This agent is waiting on a permission prompt. Text plus Enter could approve it."})
    elif op == "send_text":
        t = a.get("text")
        if not isinstance(t, str) or not t or len(t) > beacon.TERM_TEXT_MAX:
            return self._send(400, {"ok": False, "error": "bad text"})
        if status == "blocked" and a.get("ack") is not True:                       # ack: a person deliberately unlocked the terminal for this request (page only)
            return self._send(409, {"ok": False, "blocked": True, "error": "This agent is waiting on a permission prompt. Answer it first."})
        args = {"pane": pane, "text": t, **({"ack": True} if a.get("ack") is True else {})}
    else:
        keys = a.get("keys")
        if not isinstance(keys, list) or not keys or len(keys) > 12 or not set(keys) <= beacon.TERM_KEYS:
            return self._send(400, {"ok": False, "error": "that key is not allowed from the God View"})
        if status == "blocked" and not set(keys) <= beacon.ALLOWED_KEYS and a.get("ack") is not True:
            return self._send(409, {"ok": False, "blocked": True, "error": "This agent is waiting on a permission prompt. Enter or arrows could approve it."})
        args = {"pane": pane, "keys": keys, **({"ack": True} if a.get("ack") is True else {})}
    return _wait_remote(self, machine, op, args, req_id=request_id_of(body))


def _wait_remote(self, machine, op, args, wait_s=None, req_id=None):
    """Queue a command for a machine's reporter and wait for its answer (a human is waiting on the page)."""
    began = time.time()
    cid = enqueue_command(machine, op, args)
    rec2, still = await_command(cid, machine, wait_s or CMD_WAIT_S)
    if rec2 and rec2["ok"] and op == "send_prompt":
        SHARED.sent(f"{machine}/{args['pane']}", args["text"], began, time.time())
    if rec2 is None:
        if not still and req_id and op in ("send_prompt", "send_text"):          # it was handed over: sending it again could type it twice
            mark_action_seen(req_id)
        msg = "the machine did not pick it up in time, so it was cancelled" if still else "the machine got it but has not confirmed yet"
        return self._send(504, {"ok": False, "error": msg})
    if rec2["ok"] and req_id and op in ("send_prompt", "send_text"):
        mark_action_seen(req_id)
    if rec2["result"] in CHAT_FLAGS:                                             # nothing was typed
        return self._send(409, not_sent(rec2["result"]))
    return self._send(200 if rec2["ok"] else 502, {"ok": rec2["ok"], "result": rec2["result"]})


def _agent_get(self, u):
    kind = self._key_kind()
    if kind is None:
        return self._send(401, {"error": "agent key required (Authorization: Bearer <contents of agent.key>)"})
    if kind == "beacon" and u.path != "/api/agent/commands":
        return self._send(401, {"error": "agent key required (Authorization: Bearer <contents of agent.key>)"})
    if kind == "brain" and u.path == "/api/agent/commands":
        return self._send(403, {"error": "the brain key can't collect a machine's commands"})
    q = parse_qs(u.query)
    if u.path == "/api/agent/commands":
        machine = q.get("machine", [""])[0]
        if not beacon.NAME_RE.match(machine):
            return self._send(400, {"error": "bad machine name"})
        if kind == "beacon" and not self._beacon_may(machine):
            return self._send(403, {"error": "this key belongs to another machine"})
        try:
            wait = max(0, min(int(q.get("wait", ["0"])[0]), CMD_LONGPOLL_MAX))
        except ValueError:
            wait = 0
        return self._send(200, {"commands": take_commands(machine, wait)})
    if u.path == "/api/agent/text-channel":                 # whether a text can reach a person; the watchdog's canary keeps it fresh
        return self._send(200, {"text_channel": text_channel_state()})
    if u.path == "/api/agent/digest":
        d = digest_now()
        if d is None:
            return self._send(502, {"error": "herdr snapshot failed"})
        d["lease"] = LEASE.status()
        d["tokens"] = token_stats(d.get("agents") or [])
        d["hardware"] = hardware_digest()
        d["text_channel"] = text_channel_state()
        d["pet"] = pet_digest(d, moving=True)                            # added fields: counts/attention/agents/lease are unchanged (the Pi reads them)
        d["plan_limits"] = plan_limits_digest()
        d["theme"] = gv_report().get("theme")
        d["display"] = display_digest()
        return self._send(200, d)
    if u.path == "/api/agent/keys" and kind == "agent":       # which reporters use their own key yet, and whether the old ways are switched off
        return self._send(200, {"reporters": dict(KEY_SEEN), "beacon_strict": BEACON_STRICT.exists(), "brain_strict": BRAIN_STRICT.exists()})
    if u.path == "/api/agent/infra":
        return self._send(200, {"infra": WATCH["infra"]})
    if u.path == "/api/agent/lease":
        return self._send(200, LEASE.status())
    if u.path == "/api/agent/controller":
        bid = REG.active()
        b = REG.get(bid)
        fb = REG.get(b.get("fallback")) if b and b.get("fallback") and b.get("fallback") != bid else None     # tried only if the chosen brain fails
        return self._send(200, {"active": bid, "backend": b, "fallback": fb, "request": REG.pending_request(), **REG.limits()})
    if u.path == "/api/agent/schema":
        return self._send(200, {"tools": godclient.TOOLS, "ops": manager.OP_CAP, "default_caps": list(manager.DEFAULT_CAPS),
                                "interrupt_keys": sorted(manager.INTERRUPT_KEYS), "manual": "/agent.md"})
    if u.path == "/api/agent/projects":
        return self._send(200, {"projects": projects_now()[:60]})
    if u.path == "/api/agent/ideas":                   # ideas the local model suggested, and what happened to them
        return self._send(200, ideas_view())
    if u.path == "/api/agent/chat":                    # an agent's conversation, the same as the page's chat view (read-only, never tool output)
        return self._send(*chat_view({k: v for k, v in q.items() if k in ("pane", "since")}))
    if u.path == "/api/agent/starts":
        return self._send(200, {"starts": starts_view(), "limits": {"sessions_per_hour": starts.SESSIONS_PER_HOUR, "active_loops": starts.ACTIVE_LOOPS_MAX}})
    if u.path == "/api/agent/loops":
        with LOOP_LOCK:
            items = sorted((loops.view(x) for x in LOOPS.values()), key=lambda v: (not v["active"], -(v["ended"] or v["started"])))
        return self._send(200, {"loops": [{**v, "pane": (v["machine"] + "/" if v["machine"] else "") + v["pane"]} for v in items[:20]]})
    if u.path == "/api/agent/git":
        try:
            n = int(q.get("n", ["40"])[0])
        except ValueError:
            n = 40
        return self._send(200, git_payload(n))
    if u.path == "/api/agent/events":
        try:
            since = int(q.get("since", ["0"])[0])
        except ValueError:
            since = 0
        with HIST_LOCK:
            evs = [e for e in ACTIVITY if e["seq"] > since] if since > 0 else ACTIVITY[-50:]
            last = ACT_SEQ[0]
        return self._send(200, {"events": evs[-100:], "last": last, "now": time.time()})
    if u.path == "/api/agent/read":
        try:
            pane = need_id(q.get("pane", [""])[0])
            lines = min(max(int(q.get("lines", ["80"])[0]), 1), 300)
        except ValueError:
            return self._send(400, {"error": "bad request"})
        ok, d = herdr("pane", "read", pane, "--source", "recent", "--lines", str(lines))
        return self._send(200 if ok else 502, {"ok": ok, "text": d if isinstance(d, str) else json.dumps(d)})
    return self._send(404, {"error": "not found"})


def _agent_post(self):
    kind = self._key_kind()
    if kind is None:
        return self._send(401, {"error": "key required (Authorization: Bearer <contents of agent.key or beacon.key>)"})
    if kind == "beacon" and self.path not in ("/api/agent/machine", "/api/agent/git", "/api/agent/command-result", "/api/agent/hw"):
        return self._send(403, {"error": "this key may only push machine status and git history and collect its own commands"})
    if kind == "brain" and self.path not in BRAIN_POSTS:
        return self._send(403, {"error": "the brain key may only hold the lease, report and act on handed-over sessions"})
    body = self._read_json()
    if body is None:
        if getattr(self, "_too_big", 0):
            return self._send(413, {"ok": False, "error": f"request is {self._too_big} bytes; the limit here is smaller. Send fewer repos or commits (godctl beacon --max-repos N)"})
        return self._send(400, {"ok": False, "error": "invalid request: bad JSON"})
    name = body.get("name")
    p = self.path
    if kind == "brain" and not (isinstance(name, str) and name.startswith("ctl-")) and not (name is None and p == "/api/agent/runner"):
        return self._send(403, {"ok": False, "error": "the brain key always acts as ctl-...: it can't speak as an assistant"})
    if kind == "agent" and isinstance(name, str) and name.startswith("ctl-") and BRAIN_STRICT.exists():
        return self._send(403, {"ok": False, "error": "manager brains use brain.key, not the agent key"})
    if kind == "beacon":
        claimed = (PENDING.get(str(body.get("id", ""))) or {}).get("machine") if p == "/api/agent/command-result" else body.get("machine")
        if not self._beacon_may(claimed):
            return self._send(403, {"ok": False, "error": "this key belongs to another machine"})
    load_assistants()
    if p == "/api/agent/claim":
        ok, res = LEASE.claim(name, body.get("ttl"), body.get("note", ""))
        self._actor = name if ok else None
        audit("agent_claim" if ok else "agent_claim_refused", {"name": name}, self)
        return self._send(200 if ok else 409, {"ok": ok, ("lease" if ok else "error"): res})
    if p == "/api/agent/heartbeat":
        ok, res = LEASE.heartbeat(name, body.get("ttl"))
        return self._send(200 if ok else 409, {"ok": ok, ("lease" if ok else "error"): res})
    if p == "/api/agent/text-channel":                       # the assistant's watchdog reports whether its canary text got through
        return self._send(200, {"text_channel": text_channel_report(bool(body.get("ok")), body.get("err") or "")})
    if p == "/api/agent/release":
        ok, res = LEASE.release(name)
        self._actor = name if ok else None
        if ok:
            audit("agent_release", {"name": name}, self)
        return self._send(200 if ok else 409, {"ok": ok, "result" if ok else "error": res})
    if p == "/api/agent/runner":
        REG.runner_report(body)
        return self._send(200, {"ok": True})
    if p == "/api/agent/command-result":
        return self._send(200, {"ok": finish_command(str(body.get("id", "")), body.get("ok"), body.get("result", ""))})
    if p == "/api/agent/machine":
        d = beacon.clean_machine(body)
        if not d:
            why = beacon.CLEAN_WHY.get("v") or ""
            beacon.CLEAN_WHY["v"] = ""
            return self._send(400, {"ok": False, "error": "bad machine payload" + (f": {why}" if why else "")})
        if d["machine"] == gitview.machine_name():
            return self._send(400, {"ok": False, "error": "that is this hub's own name; pick another with --machine"})
        with MACH_LOCK:
            if d["machine"] not in MACHINES and len(MACHINES) >= 20:
                return self._send(400, {"ok": False, "error": "too many machines"})
            before = {x["pane_id"]: x["agent_status"] for x in (MACHINES.get(d["machine"]) or {"data": {"panes": []}})["data"]["panes"]}
            keep_ages(d["machine"], d["panes"], time.time())
            MACHINES[d["machine"]] = {"t": time.time(), "data": d}
        record_hw(d["machine"], d.get("hw"))
        record_disks(d["machine"], d.get("disks"))
        if before:                                                              # a first push after a restart is not news
            wmap = {w.get("workspace_id"): w.get("label") or w.get("workspace_id") for w in d.get("workspaces") or []}
            alert_events([{"pane": x["pane_id"], "from": before.get(x["pane_id"]), "to": x["agent_status"], "title": x.get("title") or x.get("workspace_id") or "",
                           "workspace": wmap.get(x.get("workspace_id")) or d["machine"]}
                          for x in d["panes"] if x["pane_id"] in before], d["machine"])
        return self._send(200, {"ok": True, "panes": len(d["panes"]), "hw_fast": hw_fast()})
    if p == "/api/agent/hw":                                                   # a quick hardware-only update while someone watches it live
        m, hw = str(body.get("machine") or ""), hwstats.clean(body.get("hw"))
        with MACH_LOCK:
            if m not in MACHINES or not hw:
                return self._send(400, {"ok": False, "error": "unknown machine or bad hardware sample"})
            MACHINES[m]["data"]["hw"] = hw
            MACHINES[m]["t"] = time.time()
        record_hw(m, hw)
        return self._send(200, {"ok": True, "hw_fast": hw_fast()})
    if p == "/api/agent/git":
        machine = body.get("machine")
        if not isinstance(machine, str) or not manager.NAME_RE.match(machine):
            return self._send(400, {"ok": False, "error": "machine must be 1-40 characters of letters, digits, _ . -"})
        if machine not in GIT_REMOTE and len(GIT_REMOTE) >= 20:
            return self._send(400, {"ok": False, "error": "too many machines"})
        sent = (body.get("repos") or [])[:GIT_MAX_REPOS]
        repos = [r for r in (gitview.clean_repo(x) for x in sent) if r]
        GIT_REMOTE[machine] = {"t": time.time(), "repos": repos}
        return self._send(200, {"ok": True, "repos": len(repos), "rejected": len(sent) - len(repos), "roots": load_roots().get(machine, [])})
    if p in ("/api/agent/ideas/brainstorm", "/api/agent/ideas/decide"):     # suggest ideas for a project; approve (build it) or deny one
        try:
            if p.endswith("brainstorm"):
                res = ideas_for(str(body.get("text") or "").strip() or None, name or "assistant")
            else:
                res = {"ok": True, "idea": ideas_decide(str(body.get("id") or ""), str(body.get("decision") or ""), name or "assistant")}
        except (ideas.IdeaError, starts.StartError) as e:
            return self._send(400, {"ok": False, "error": str(e)})
        return self._send(200, res)
    if p == "/api/agent/route":                       # where a plain request would go (the page's Shift+N); suggests only, starts nothing
        r = route_request({"text": body.get("text"), "recent": body.get("recent"), "tool": body.get("tool")})
        rows = r.pop("projects")
        pick = lambda i: {k: rows[i].get(k) for k in ("name", "machine", "path", "workspace", "agents", "can_start", "protected")}
        return self._send(200, {**r, "pick": pick(r["pick"]) if r["pick"] is not None else None, "alternatives": [pick(i) for i in r["alternatives"][:5]]})
    if p == "/api/agent/start":
        # Starting work is for a person's assistant acting on the person's words, not for the manager brain, so it is not a lease op:
        # it never touches an agent the brain is steering (sessions are new panes; loops need an idle agent). Capped and recorded.
        if not (isinstance(name, str) and manager.NAME_RE.match(name)):
            return self._send(400, {"ok": False, "error": "name: who is starting this (e.g. hermes-text)"})
        if name.startswith("ctl-"):
            return self._send(403, {"ok": False, "error": "manager brains may not start work; only a person or their assistant may"})
        self._actor = name
        try:
            what = body.get("what")
            if what == "session":
                rec = start_session(name, body)
            elif what == "loop":
                rec = start_loop(name, body)
            else:
                return self._send(400, {"ok": False, "error": "what must be session or loop"})
        except starts.StartError as e:
            return self._send(400, {"ok": False, "error": str(e)})
        return self._send(200, {"ok": True, "start": rec})
    if p == "/api/agent/act":
        op, args = body.get("op"), body.get("args") or {}
        ok, why = LEASE.authorize(name, op, args)
        if ok:
            ok, why = manager_guard(name, op, args)
        self._actor = name if isinstance(name, str) and manager.NAME_RE.match(name) else None
        if not ok:
            audit("denied:" + str(op)[:30], args, self)
            return self._send(403, {"ok": False, "error": why})
        if op == "git_commit":                       # commit only: pull and push stay with a person
            st, res = git_write(str(args.get("machine") or ""), args["path"], "commit", args["message"].strip()[:500])
            audit("git_commit", {"name": Path(args["path"]).name, "machine": str(args.get("machine") or "")[:40], "ok": int(bool(res.get("ok")))}, self)
            return self._send(st, res)
        return self._action({"op": op, "args": args})
    return self._send(404, {"error": "not found"})


def _manager_ui(self):
    body = self._read_json()
    if body is None:
        return self._send(400, {"ok": False, "error": "invalid request: bad JSON"})
    if self.path == "/api/manager/revoke":
        LEASE.revoke()
        REG.select("none")                       # a revoked runner must not walk straight back in
        audit("manager_revoke", {}, self)
    elif self.path == "/api/controllers/select":
        if not REG.select(body.get("id")):
            return self._send(400, {"ok": False, "error": "unknown controller"})
        audit("controller_select", {"name": body.get("id")}, self)
    else:
        LEASE.set_approve(bool(body.get("approve")))
        audit("manager_policy", {"choice": "approve_on" if body.get("approve") else "approve_off"}, self)
    return self._send(200, {"ok": True, "lease": LEASE.status(), "active": REG.active()})


Handler._permission = _permission
Handler._permission_all = _permission_all
Handler._spinup = _spinup
Handler._resume = _resume
Handler._wait_remote = _wait_remote
Handler._project = _project
Handler._project_start = _project_start
Handler._audit_project = _audit_project
Handler._key_kind = _key_kind
Handler._beacon_may = _beacon_may
Handler._beacon_machine = None
Handler._agent_authed = _agent_authed
Handler._remote_action = _remote_action
Handler._agent_get = _agent_get
Handler._agent_post = _agent_post
Handler._manager_ui = _manager_ui


class HubServer(ThreadingHTTPServer):
    def server_bind(self):
        """Without the standard library's look-up of this computer's full name: nothing uses it, and on some Macs it takes half a minute."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        """Someone who hangs up before the answer is there is no error: a phone does it each time its app is put away."""
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


def serve_network(bind, port, retry_s=15):
    """Serve the password-protected network listener, waiting for the address to exist (for example Tailscale coming up)."""
    announced = False
    while True:
        try:
            srv = HubServer((bind, port), Handler)
        except OSError as e:
            if e.errno == errno.EADDRINUSE:
                print(f"error: {bind}:{port} is already in use by another process; the network listener is off. Local access is unaffected.", file=sys.stderr)
                return
            if e.errno == errno.EADDRNOTAVAIL and not announced:     # usual after a reboot: Tailscale isn't up yet. Keep waiting, never give up
                print(f"waiting for {bind} to exist on this computer (Tailscale starting?); retrying every {retry_s}s. Local access is unaffected.", file=sys.stderr)
                announced = True
            if not announced:
                print(f"waiting for {bind}:{port} ({e.strerror or e}); retrying every {retry_s}s. Local access is unaffected.", file=sys.stderr)
                announced = True
            time.sleep(retry_s)
            continue
        print(f"God View on http://{bind}:{port}/godview (password required)", file=sys.stderr)
        print("note: this is plain HTTP. Use it over Tailscale, an SSH tunnel or a TLS proxy, not the open internet.", file=sys.stderr)
        srv.serve_forever()
        return


INSTANCE_LOCK = [None]


def instance_lock(port):
    """One hub per port: hold an advisory lock for the life of the process (no-op where fcntl is unavailable)."""
    if fcntl is None:
        return None
    try:
        d = Path(os.path.expanduser("~/.cache/herdr-web"))
        d.mkdir(parents=True, exist_ok=True)
        f = open(d / f"hub-{int(port)}.lock", "a+")
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        return f
    except OSError:
        return None


def data_problem():
    """Make the data folder if needed. Returns why the hub must not start, or None. A folder without keys while the code folder
    still has them means the data was never moved: starting would make new keys (locking every machine out) and an empty history."""
    if DATA.resolve() == ROOT.resolve():
        return None
    try:
        DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as e:
        return f"cannot use the data folder {DATA} (GODVIEW_DATA): {e.strerror}"
    if not (DATA / "agent.key").exists() and (ROOT / "agent.key").exists():
        return (f"GODVIEW_DATA is {DATA}, which has no keys, but {ROOT} does. Stop the hub and copy its *.key, *.json, *.strict and "
                "actions.log there first (or unset GODVIEW_DATA)")
    return None


def bind_http(bind, port):
    """Create the HTTP listener with a clear message for a port already in use or an address not on this computer."""
    try:
        return HubServer((bind, port), Handler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            print(f"error: {bind}:{port} is already in use by another process (is another herdr-web or hub running?)", file=sys.stderr)
            sys.exit(1)
        if e.errno == errno.EADDRNOTAVAIL:
            print(f"error: {bind} is not an address on this computer", file=sys.stderr)
            sys.exit(1)
        raise


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--bind", default="127.0.0.1", help="address to listen on (default loopback; anything else requires a password)")
    ap.add_argument("--auth", action="store_true", help="require the password even on loopback")
    ap.add_argument("--set-password", action="store_true", help="set the login password and exit")
    args = ap.parse_args()
    global AUTH_ON, AUTH_RECORD, LOCAL_TRUSTED, SESSIONS, DEVICES, GROUPS, SHARED, LATER, NAMED
    if args.set_password:
        sys.exit(auth.set_password_interactive())
    SESSIONS = auth.Sessions(path=auth.sessions_path())     # kept on disk: a remembered phone stays signed in across restarts
    AUTH_RECORD = auth.load_record()
    DEVICES = auth.Devices(path=auth.devices_path(), record=AUTH_RECORD)
    SHARED = LIVE.shared = appsync.Shared(DATA / "app_shared.json")
    NAMED = appsync.Named(DATA / "app_names.json")
    GROUPS = groups.Groups(DATA / "app_groups.json", SHARED.touch)
    LATER = later.Later(DATA / "app_later.json", SHARED.touch)
    BOUND[:] = [args.bind, args.port]
    problem = auth.check_bind(args.bind, args.auth, AUTH_RECORD is not None)
    if problem:
        print("error: " + problem, file=sys.stderr)
        sys.exit(2)
    AUTH_ON = args.auth or not auth.is_loopback(args.bind) or False
    if args.bind in ("0.0.0.0", "::", "") and not args.auth:
        sys.exit("--bind to every address would cover the no-password loopback door too: bind a specific address "
                 "(e.g. the Tailscale IP), or pass --auth to require the password everywhere")
    problem = data_problem()
    if problem:
        sys.exit("error: " + problem)
    try:
        starts.load_roles(DATA / "roles.json")
        gitview.know_prefixes(starts.BRANCH_PREFIX)
        spinup.load_config(DATA / "models.json")
    except ValueError as e:
        sys.exit(f"error: {e}")
    lock = instance_lock(args.port)
    if lock is False:
        print(f"error: another herdr-web is already running for port {args.port}", file=sys.stderr)
        sys.exit(1)
    INSTANCE_LOCK[0] = lock
    try:
        load_history()
        load_activity()
        load_states()
        load_agent_key()
        threading.Thread(target=sample_loop, daemon=True).start()
        threading.Thread(target=local_hw_loop, daemon=True).start()
        loops_load()
        threading.Thread(target=loop_forever, daemon=True).start()
        threading.Thread(target=rules_loop, daemon=True).start()
        threading.Thread(target=watch_forever, daemon=True).start()
        threading.Thread(target=finished_forever, daemon=True).start()
        threading.Thread(target=update_forever, daemon=True).start()
        threading.Thread(target=live_forever, daemon=True).start()
        threading.Thread(target=later_forever, daemon=True).start()
        threading.Thread(target=check_back_forever, daemon=True).start()
        if not auth.is_loopback(args.bind) and not args.auth:
            # Same process, same state. This computer always keeps its no-password loopback door; the network address
            # needs the password and may come and go (Tailscale off, reboot): it is retried until the address exists.
            srv = bind_http("127.0.0.1", args.port)
            LOCAL_TRUSTED = True
            threading.Thread(target=serve_network, args=(args.bind, args.port), daemon=True).start()
            print(f"God View on http://127.0.0.1:{args.port}/godview (this computer only, no password)", file=sys.stderr)
        else:
            srv = bind_http(args.bind, args.port)
            print(f"God View on http://{args.bind}:{args.port}/godview" + (" (password required)" if AUTH_ON else " (loopback only)"), file=sys.stderr)
            if AUTH_ON and not auth.is_loopback(args.bind):
                print("note: this is plain HTTP. Use it over Tailscale, an SSH tunnel or a TLS proxy, not the open internet.", file=sys.stderr)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    finally:
        if INSTANCE_LOCK[0]:
            try:
                INSTANCE_LOCK[0].close()
            except OSError:
                pass
            INSTANCE_LOCK[0] = None


if __name__ == "__main__":
    main()
