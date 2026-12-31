"""Find Claude Code and Codex terminals running outside herdr, so the God View can show them (view-only). Standard library only.

A terminal is found by its process (`claude` or `codex`) and its working folder. Status comes from the session transcript the tool writes:
written in the last 30 seconds means working; a tool call with no result yet and nothing written for 20 seconds means it waits on the person
(a permission prompt, or a very long command), shown as blocked; otherwise idle. Headless runs (`claude -p`, `codex exec`, `codex app-server`), terminals herdr
already tracks, and this program's own controller runs are skipped. Reads only; never touches a process or a transcript.
"""
import json
import os
import re
import tempfile
import time
from pathlib import Path

import opencode_scan

WORKING_WITHIN_S = 30
WAITING_AFTER_S = 20
CODEX_CALLS = {"function_call", "custom_tool_call", "local_shell_call"}
CLAUDE_HEADLESS = {"-p", "--print"}
CLAUDE_NON_TUI = {"daemon", "bg-pty-host", "bg-spare"}        # Claude Code's own helpers for background sessions; background() lists those
BUSY = {"busy": "working", "shell": "working", "waiting": "blocked", "idle": "idle"}
CODEX_NON_TUI = {"exec", "e", "app-server", "login", "logout", "mcp", "mcp-server", "proto", "completion", "debug", "apply", "a", "help", "review", "cloud", "sandbox"}
TOOL_PREFIX = {"claude": "cc", "codex": "cx"}


def _procs(ps_lines):
    procs = {}
    for ln in ps_lines():
        parts = ln.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            procs[int(parts[0])] = (int(parts[1]), parts[2])
    return procs


def _under_herdr(procs, pid):
    seen = set()
    while pid in procs and pid not in seen:
        seen.add(pid)
        ppid, cmd = procs[pid]
        argv = cmd.split()
        if argv and os.path.basename(argv[0]) == "herdr":
            return True
        pid = ppid
    return False


def live_terminals(ps_lines=opencode_scan._ps_lines, cwd_of=opencode_scan._cwd_of):
    """[{tool, pid, cwd}] for interactive claude / codex processes that herdr is not hosting."""
    procs, out = _procs(ps_lines), []
    brain = os.path.join(tempfile.gettempdir(), "godview-brain")
    for pid, (_, cmd) in sorted(procs.items()):
        argv = cmd.split()
        tool = os.path.basename(argv[0]) if argv else ""
        if tool not in TOOL_PREFIX:
            continue
        rest = argv[1:]
        if tool == "claude" and (CLAUDE_HEADLESS & set(rest) or (rest and rest[0] in CLAUDE_NON_TUI)):
            continue
        if tool == "codex" and rest and rest[0] in CODEX_NON_TUI:
            continue
        if _under_herdr(procs, pid):
            continue
        cwd = cwd_of(pid)
        if not cwd or cwd.startswith(brain):
            continue
        out.append({"tool": tool, "pid": pid, "cwd": cwd})
    return out


def _encode(cwd):
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)               # Claude Code names a project's folder after its path, every symbol as "-"


def _claude_records(home):
    """What Claude Code writes down about each of its running processes: {pid: record}. Its own files, so anything odd is left out."""
    out = {}
    for f in (home / ".claude" / "sessions").glob("*.json"):
        try:
            d = json.loads(f.read_text())
            if int(d["pid"]) == int(f.stem) and re.fullmatch(r"[0-9a-f-]{36}", str(d["sessionId"])) and str(d.get("cwd") or "").startswith("/"):
                out[int(f.stem)] = d
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def background(home=None, alive=None):
    """[{tool, pid, cwd, record}] for Claude Code sessions that run in the background and that no terminal shows right now."""
    def runs(pid):
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    recs = _claude_records(Path(home) if home else Path.home())
    recs = {pid: d for pid, d in recs.items() if (alive or runs)(pid)}
    shown = {d.get("parkedJobId") for d in recs.values() if d.get("kind") != "bg" and d.get("parkedJobId")}
    return [{"tool": "claude", "pid": pid, "cwd": d["cwd"], "record": d} for pid, d in sorted(recs.items())
            if d.get("kind") == "bg" and d.get("jobId") and d["jobId"] not in shown]


def _claude_session(cwd, home, session=None):
    d = home / ".claude" / "projects" / _encode(cwd)
    try:
        files = [d / f"{session}.jsonl"] if session else sorted(d.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return None
    if not files:
        return None
    f, title = files[0], None
    try:
        with open(f, "rb") as fh:                          # the title is written near the end; read only the tail
            fh.seek(max(0, f.stat().st_size - 200_000))
            for ln in fh.read().decode("utf-8", "ignore").splitlines():
                if '"ai-title"' in ln:
                    try:
                        rec = json.loads(ln)
                        title = rec.get("aiTitle") or rec.get("title") or rec.get("text") or title
                    except ValueError:
                        pass
        mt = f.stat().st_mtime
    except OSError:
        return None
    return {"session": f.stem, "title": title, "updated": int(mt * 1000), "file": f}


def _codex_session(cwd, home, limit=40):
    root = home / ".codex" / "sessions"
    try:
        files = sorted(root.glob("*/*/*/rollout-*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:limit]
    except OSError:
        return None
    for f in files:
        try:
            with open(f, "r", errors="ignore") as fh:
                meta = json.loads(fh.readline())
            if (meta.get("payload") or meta).get("cwd") == cwd:
                return {"session": f.stem, "title": None, "updated": int(f.stat().st_mtime * 1000), "file": f}
        except (OSError, ValueError, AttributeError):
            continue
    return None


def _open_call(f, tool):
    """True if the transcript ends with a tool call that has no result yet (the agent is waiting for it). Reads only the tail."""
    try:
        with open(f, "rb") as fh:
            start = max(0, f.stat().st_size - 300_000)
            fh.seek(start)
            lines = fh.read().decode("utf-8", "ignore").splitlines()[1 if start else 0:]      # from the middle of a file: the first line is cut
    except OSError:
        return False
    open_ids = set()
    for ln in lines:
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        if tool == "codex":
            p = rec.get("payload") or {}
            if not isinstance(p, dict):
                continue
            t = p.get("type")
            if rec.get("type") == "response_item" and t in CODEX_CALLS and p.get("call_id"):
                open_ids.add(p["call_id"])
            elif rec.get("type") == "response_item" and str(t).endswith("_output") and p.get("call_id"):
                open_ids.discard(p["call_id"])
            elif rec.get("type") == "event_msg" and t in ("task_complete", "turn_aborted"):
                open_ids.clear()
        else:
            content = (rec.get("message") or {}).get("content") if isinstance(rec.get("message"), dict) else None
            for c in content if isinstance(content, list) else []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("id"):
                    open_ids.add(c["id"])
                elif isinstance(c, dict) and c.get("type") == "tool_result":
                    open_ids.discard(c.get("tool_use_id"))
    return bool(open_ids)


def known_dirs(home=None, limit=40):
    """Folders Claude Code and Codex have been used in, most recent first (from their own session records). Folders that no longer exist are dropped."""
    home = Path(home) if home else Path.home()
    found = []                                            # (mtime, folder)
    try:
        for f in sorted((home / ".codex" / "sessions").glob("*/*/*/rollout-*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:60]:
            try:
                with open(f, "r", errors="ignore") as fh:
                    meta = json.loads(fh.readline())
                cwd = (meta.get("payload") or meta).get("cwd")
                if cwd:
                    found.append((f.stat().st_mtime, cwd))
            except (OSError, ValueError, AttributeError):
                continue
    except OSError:
        pass
    try:
        for d in sorted((home / ".claude" / "projects").iterdir(), key=lambda d: d.stat().st_mtime, reverse=True)[:60]:
            files = sorted(d.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
            if not files:
                continue
            try:
                with open(files[0], "r", errors="ignore") as fh:
                    for _ in range(40):
                        ln = fh.readline()
                        if not ln:
                            break
                        if '"cwd"' in ln:
                            cwd = json.loads(ln).get("cwd")
                            if cwd:
                                found.append((files[0].stat().st_mtime, cwd))
                                break
            except (OSError, ValueError, AttributeError):
                continue
    except OSError:
        pass
    out, seen = [], set()
    for _, cwd in sorted(found, reverse=True):
        if cwd not in seen and os.path.isdir(cwd):
            seen.add(cwd)
            out.append(cwd)
    return out[:limit]


def discover(terminals=None, home=None, now_ms=None):
    """Claude Code and Codex terminals outside herdr, shaped like the OpenCode ones plus `tool`."""
    home = Path(home) if home else Path.home()
    terminals = live_terminals() + background(home) if terminals is None else terminals
    recs = _claude_records(home) if any(t["tool"] == "claude" for t in terminals) else {}
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    out, taken = [], set()
    for t in terminals:
        rec = t.get("record") or (recs.get(t["pid"]) if t["tool"] == "claude" else None)
        if rec:                                           # the process itself says which chat it has
            sess = _claude_session(rec["cwd"], home, rec["sessionId"]) or {"session": rec["sessionId"]}
        else:
            sess = (_claude_session if t["tool"] == "claude" else _codex_session)(t["cwd"], home) or {}
        if sess.get("session") in taken:                  # several terminals in one folder: the newest transcript is only one of them
            sess = {}
        taken.add(sess.get("session"))
        updated = sess.get("updated")
        quiet = not updated or now_ms - updated >= WORKING_WITHIN_S * 1000
        waiting = bool(sess.get("file")) and updated and now_ms - updated >= WAITING_AFTER_S * 1000 and _open_call(sess["file"], t["tool"])
        name = os.path.basename(t["cwd"].rstrip("/")) or t["cwd"]
        status = "blocked" if waiting else "idle" if quiet else "working"
        if t.get("record") and not waiting:               # a long step writes nothing for a while: Claude Code says itself that it works
            status = BUSY.get(t["record"].get("status"), status)
        out.append({
            "id": f"oc:{TOOL_PREFIX[t['tool']]}{t['pid']}", "pid": t["pid"], "tool": t["tool"], "session": sess.get("session"), "cwd": t["cwd"],
            "title": (t.get("record") or {}).get("name") or sess.get("title") or f"{'Claude Code' if t['tool'] == 'claude' else 'Codex'} · {name}", "model": None, "tokens": 0,
            "updated": updated, "status": status, **({"background": True} if t.get("record") else {})})
    return out
