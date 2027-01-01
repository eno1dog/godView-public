"""The chats of Antigravity, Copilot, Pi, Qwen Code and Grok Build, from the files they keep themselves. Standard library only, and only ever read.

Each tool needs three things here: the file of a chat id, what a line in it means, and which chat a terminal shows. The last one is never
guessed from the folder or the time, because two agents in one folder would then show each other's chats:
    agy      holds presence/<chat id>.lock open for exactly the chat on its screen, also after /clear (seen with agy 1.5.26 on macOS)
    pi       tells herdr, when herdr's own Pi extension is installed
    copilot  names its process in the chat's folder, inuse.<pid>.lock, also after /clear (seen with 1.0.129)
    qwen     names its process in <chat id>.runtime.json, also after /clear and /resume (seen with 0.35.1)
    grok     lists its chats with its process in active_sessions.json, but keeps the earlier ones there after /new and /resume, and herdr's integration
             doesn't follow /resume either (seen with 1.0.122): so only while there is exactly one
"""
import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from transcripts import SAFE_ID, TEXT_MAX, _label, _ms, _whole, redact

TOOLS = ("agy", "copilot", "pi", "qwen", "grok", "kimi")
AGY = Path(".gemini") / "antigravity-cli"
COPILOT = Path(".copilot") / "session-state"
PI = Path(".pi") / "agent" / "sessions"
QWEN = Path(".qwen") / "projects"
GROK = Path(".grok")
KIMI = Path(".kimi-code") / "sessions"                        # its folders are called session_<id>; the id here is the part after that
ASKED = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)


def _home(home):
    return Path(home) if home else Path.home()


def file(tool, sid, home=None):
    """The file of one chat, or None. Without an id there is no chat: never the newest one instead."""
    if not isinstance(sid, str) or not SAFE_ID.match(sid) or ".." in sid:
        return None
    if tool == "agy":
        f = _home(home) / AGY / "brain" / sid / ".system_generated" / "logs" / "transcript_full.jsonl"
    elif tool == "copilot":
        f = _home(home) / COPILOT / sid / "events.jsonl"
    elif tool in ("pi", "qwen", "grok", "kimi"):
        where, name = {"pi": (PI, f"*/*_{sid}.jsonl"), "qwen": (QWEN, f"*/chats/{sid}.jsonl"), "grok": (GROK / "sessions", f"*/{sid}/updates.jsonl"),
                       "kimi": (KIMI, f"*/session_{sid}/agents/main/wire.jsonl")}[tool]
        try:
            f = next((_home(home) / where).glob(name), None)
        except OSError:
            f = None
    else:
        f = None
    return f if f and f.is_file() else None


# ---------- what a line means: [(key, role, time, item)], as in transcripts.py
def _text(s):
    return {"t": "text", "text": redact(s.strip())[:TEXT_MAX]}


def _step(name, label, call=None):
    """label: the step's input in the words _label knows (command, path, query), so it is cut and cleaned like every other tool's."""
    return {"t": "tool", "name": str(name or "tool")[:40], "summary": _label(label), **_whole(label), **({"_call": str(call)} if call else {})}


def _agy(r):
    tm, said = _ms(r.get("created_at")), r.get("content")
    if r.get("type") == "USER_INPUT" and isinstance(said, str):
        hit = ASKED.search(said)                             # the rest of it is what the tool itself adds
        return [(r.get("step_index"), "user", tm, _text(hit[1]))] if hit and hit[1] else []
    if r.get("type") != "PLANNER_RESPONSE":
        return []                                            # what a step printed: never shown
    out = [("turn", "assistant", tm, _text(said))] if isinstance(said, str) and said.strip() else []
    for c in r.get("tool_calls") or []:
        if isinstance(c, dict):
            a = c.get("args") if isinstance(c.get("args"), dict) else {}
            label = {"command": a["CommandLine"]} if a.get("CommandLine") else {"path": a["Path"]} if a.get("Path") else {"query": a.get("query")}
            out.append(("turn", "assistant", tm, _step(c.get("name"), label)))        # how it ended isn't tied to the step in this file, so it isn't claimed
    return out


def _copilot(r):
    d, tm = r.get("data") if isinstance(r.get("data"), dict) else {}, _ms(r.get("timestamp"))
    said = d.get("content")
    if r.get("type") in ("user.message", "assistant.message") and isinstance(said, str) and said.strip():
        user = r["type"] == "user.message"
        return [(r.get("id") if user else "turn", "user" if user else "assistant", tm, _text(said))]
    if r.get("type") == "tool.execution_start":
        return [("turn", "assistant", tm, _step(d.get("toolName"), d.get("arguments"), d.get("toolCallId")))]
    if r.get("type") == "tool.execution_complete" and d.get("toolCallId") and isinstance(d.get("success"), bool):
        code = (d.get("shellExecution") or {}).get("exitCode") if isinstance(d.get("shellExecution"), dict) else None
        return [(None, "ended", tm, {"t": "ended", "call": str(d["toolCallId"]), "bad": not d["success"] or bool(code)})]
    return []


def _pi(r):
    m, tm = r.get("message") if isinstance(r.get("message"), dict) else {}, _ms(r.get("timestamp"))
    if r.get("type") != "message":
        return []
    if m.get("role") == "toolResult":
        return [(None, "ended", tm, {"t": "ended", "call": str(m["toolCallId"]), "bad": m["isError"]})] if m.get("toolCallId") and isinstance(m.get("isError"), bool) else []
    if m.get("role") not in ("user", "assistant"):
        return []
    body, key, out = m.get("content"), r.get("id") if m["role"] == "user" else "turn", []
    for x in [{"type": "text", "text": body}] if isinstance(body, str) else body or []:
        if isinstance(x, dict) and x.get("type") == "text" and str(x.get("text") or "").strip():
            out.append((key, m["role"], tm, _text(str(x["text"]))))
        elif isinstance(x, dict) and x.get("type") == "toolCall":
            out.append((key, "assistant", tm, _step(x.get("name"), x.get("arguments"), x.get("id"))))
    return out


def _qwen(r):
    m, tm = r.get("message") if isinstance(r.get("message"), dict) else {}, _ms(r.get("timestamp"))
    if r.get("type") == "tool_result":
        d = r.get("toolCallResult") if isinstance(r.get("toolCallResult"), dict) else {}
        show = d.get("resultDisplay") if isinstance(d.get("resultDisplay"), dict) else {}
        code = show.get("exitCode")
        if not d.get("callId") or d.get("status") not in ("success", "error") or d["status"] == "success" and show.get("type") == "shell_result" and not isinstance(code, int):
            return []                                        # a command without an exit code hasn't ended, as far as this file says
        return [(None, "ended", tm, {"t": "ended", "call": str(d["callId"]), "bad": d["status"] == "error" or bool(code)})]
    user = r.get("type") == "user" and r.get("provenance", "real_user") == "real_user"
    if not user and r.get("type") != "assistant":
        return []                                            # what the tool itself adds
    key, who, out = r.get("uuid") if user else "turn", "user" if user else "assistant", []
    for x in m.get("parts") or []:
        if isinstance(x, dict) and isinstance(x.get("text"), str) and x["text"].strip() and not x.get("thought"):
            out.append((key, who, tm, _text(x["text"])))
        elif isinstance(x, dict) and isinstance(x.get("functionCall"), dict) and not user:
            c = x["functionCall"]
            out.append((key, who, tm, _step(c.get("name"), c.get("args"), c.get("id"))))
    return out


def _grok(r):
    p = r.get("params") if isinstance(r.get("params"), dict) else {}
    u, about = p.get("update") if isinstance(p.get("update"), dict) else {}, p.get("_meta") if isinstance(p.get("_meta"), dict) else {}
    kind, tm, call = u.get("sessionUpdate"), int(r["timestamp"] * 1000) if isinstance(r.get("timestamp"), (int, float)) else None, u.get("toolCallId")
    if kind in ("user_message_chunk", "agent_message_chunk"):
        said, user = (u.get("content") or {}).get("text") if isinstance(u.get("content"), dict) else None, kind == "user_message_chunk"
        return [(about.get("eventId") if user else "turn", "user" if user else "assistant", tm, _text(said))] if isinstance(said, str) and said.strip() else []
    if kind == "tool_call":
        return [("turn", "assistant", tm, _step(u.get("title"), u.get("rawInput"), call))]
    if kind == "tool_call_update" and call and u.get("status") in ("completed", "failed"):
        d = u.get("rawOutput") if isinstance(u.get("rawOutput"), dict) else {}
        if u["status"] == "completed" and d.get("type") == "Bash" and not isinstance(d.get("exit_code"), int):
            return []                                        # still running in the background
        return [(None, "ended", tm, {"t": "ended", "call": str(call), "bad": u["status"] == "failed" or bool(d.get("exit_code")) or bool(d.get("timed_out"))})]
    return []


def _kimi(r):
    tm = int(r["time"]) if isinstance(r.get("time"), (int, float)) else None
    if r.get("type") == "turn.prompt" and (r.get("origin") or {}).get("kind") == "user":          # its own reminders come as messages, not as prompts
        said = "\n".join(x["text"] for x in r.get("input") or [] if isinstance(x, dict) and isinstance(x.get("text"), str))
        return [(r.get("promptId"), "user", tm, _text(said))] if said.strip() else []
    e = r.get("event") if r.get("type") == "context.append_loop_event" and isinstance(r.get("event"), dict) else {}
    part = e.get("part") if isinstance(e.get("part"), dict) else {}
    if e.get("type") == "content.part" and part.get("type") == "text" and str(part.get("text") or "").strip():
        return [("turn", "assistant", tm, _text(str(part["text"])))]
    if e.get("type") == "tool.call":
        return [("turn", "assistant", tm, _step(e.get("name"), e.get("args"), e.get("toolCallId")))]
    if e.get("type") == "tool.result" and e.get("toolCallId"):
        return [(None, "ended", tm, {"t": "ended", "call": str(e["toolCallId"]), "bad": bool((e.get("result") or {}).get("isError"))})]
    return []


PARSERS = {"agy": _agy, "copilot": _copilot, "pi": _pi, "qwen": _qwen, "grok": _grok, "kimi": _kimi}


# ---------- which chat a terminal shows
def _open_files(pid):
    """The files a process holds open, or None when that can't be read."""
    try:
        return [os.readlink(f"/proc/{int(pid)}/fd/{n}") for n in os.listdir(f"/proc/{int(pid)}/fd")]
    except OSError:
        if os.path.isdir("/proc/self"):
            return None
    for lsof in ("lsof", "/usr/sbin/lsof"):                  # a service often has no /usr/sbin on its PATH
        try:
            out = subprocess.run([lsof, "-p", str(int(pid)), "-Fn"], capture_output=True, text=True, timeout=5).stdout
            return [x[1:] for x in out.splitlines() if x.startswith("n/")]
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _named(tool, pids, home):
    """The chats whose own record names one of these processes."""
    ids = set()
    try:
        for f in (home / QWEN).glob("*/chats/*.runtime.json") if tool == "qwen" else [home / GROK / "active_sessions.json"]:
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            ids |= {str(x.get("session_id")) for x in (d if isinstance(d, list) else [d]) if isinstance(x, dict) and x.get("pid") in pids}
    except OSError:
        pass
    return ids


def _shown(tool, pids, home, open_files):
    if tool == "agy":
        where = os.path.realpath(_home(home) / AGY / "presence") + os.sep
        ids = {os.path.basename(f)[:-5] for pid in pids for f in open_files(pid) or [] if f.startswith(where) and f.endswith(".lock")}
    elif tool == "copilot":
        try:
            ids = {f.parent.name for pid in pids for f in (_home(home) / COPILOT).glob(f"*/inuse.{int(pid)}.lock")}
        except OSError:
            ids = set()
    elif tool == "kimi":                                     # moves its file along with /new and /sessions
        try:
            ids = {f.parent.parent.name[len("session_"):] for pid in pids for f in (_home(home) / KIMI).glob(f"*/session_*/presence/{int(pid)}-*.json")}
        except OSError:
            ids = set()
    elif tool in ("qwen", "grok"):
        ids = _named(tool, {int(x) for x in pids}, _home(home))
    else:
        ids = set()
    ids = {i for i in ids if SAFE_ID.match(i)}
    return ids.pop() if len(ids) == 1 else None


SEEN = {}                                                    # pane -> (until, pids, chat): asked again after a moment
AGAIN_S = 3


def on_screen(panes, pids_of, home=None, open_files=_open_files, now=None):
    """Put the chat each of these terminals shows in its record (Pi: see pi_id). Only the program's own lock counts, not what herdr was told: after /clear
    in Copilot 1.0.129 herdr's integration still names the old chat. Can't tell: the record has none."""
    now = now or time.time()
    for p in panes:
        tool, pane = (p.get("agent"), p.get("pane_id")) if isinstance(p, dict) else (None, None)
        if tool not in LOCKS or not pane:
            continue
        hit = SEEN.get(pane)
        if not hit or hit[0] < now or hit[1] != tool:
            hit = SEEN[pane] = (now + AGAIN_S, tool, _shown(tool, pids_of(pane) or [], home, open_files))
        p.pop("agent_session", None)
        if hit[2]:
            p["agent_session"] = {"agent": tool, "kind": "id", "value": hit[2]}
    return panes


def pi_id(panes):
    """herdr's Pi extension may give the chat's file instead of its id."""
    for p in panes:
        s = p.get("agent_session") if isinstance(p, dict) and p.get("agent") == "pi" else None
        m = re.search(r"_([A-Za-z0-9-]{8,80})\.jsonl$", str((s or {}).get("value") or ""))
        if m:
            p["agent_session"] = {**s, "kind": "id", "value": m[1]}
    return panes


# ---------- chats that ended and can be carried on (each seen with the real program, but for Pi)
ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _agy_past(home):
    db = _home(home) / AGY / "conversation_summaries.db"
    if not db.is_file():
        return []
    out = []
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=1)
        try:
            rows = con.execute("select conversation_id, title, workspace_uris from conversation_summaries where step_count > 0 and parent_conversation_id = '' "
                               "order by last_modified_time desc limit 60").fetchall()
        finally:
            con.close()
        for sid, title, where in rows:
            uris, f = json.loads(where), file("agy", sid, home)
            if f and len(uris) == 1 and uris[0].startswith("file:///"):      # several folders: it can't be said where to open it
                out.append({"id": sid, "title": redact(title) or "(untitled)", "cwd": unquote(urlparse(uris[0]).path), "updated": int(f.stat().st_mtime * 1000), "tool": "agy"})
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        pass
    return out


def _pi_past(home):
    out = []
    try:
        files = sorted((_home(home) / PI).glob("*/*.jsonl"), key=lambda f: -f.stat().st_mtime)[:60]
    except OSError:
        return out
    for f in files:
        try:
            first, title = None, ""
            with open(f, errors="replace") as fh:
                for i, line in enumerate(fh):
                    r = json.loads(line)
                    first = first or r
                    said = [x for _, role, _, x in _pi(r) if role == "user"]
                    if said or i > 30:
                        title = " ".join(said[0]["text"].split())[:80] if said else ""
                        break
            if title and first.get("type") == "session" and first.get("cwd"):
                out.append({"id": str(first["id"]), "title": title, "cwd": str(first["cwd"]), "updated": int(f.stat().st_mtime * 1000), "tool": "pi"})
        except (OSError, ValueError, KeyError, AttributeError):
            continue
    return out


def _recent(where, pattern):
    try:
        return sorted(where.glob(pattern), key=lambda f: -f.stat().st_mtime)[:60]
    except OSError:
        return []


def _qwen_past(home):
    out = []
    for f in _recent(_home(home) / QWEN, "*/chats/*.jsonl"):
        try:
            with open(f, errors="replace") as fh:
                for i, line in enumerate(fh):
                    r = json.loads(line)
                    said = [x for _, role, _, x in _qwen(r) if role == "user"]
                    if said and r.get("cwd"):
                        out.append({"id": f.stem, "title": " ".join(said[0]["text"].split())[:80], "cwd": str(r["cwd"]), "updated": int(f.stat().st_mtime * 1000), "tool": "qwen"})
                    if said or i > 30:
                        break
        except (OSError, ValueError, AttributeError):
            continue
    return out


def _grok_past(home):
    out = []
    for f in _recent(_home(home) / GROK / "sessions", "*/*/updates.jsonl"):
        try:
            d = json.loads((f.parent / "summary.json").read_text())
            cwd, title = d["info"]["cwd"], d.get("generated_title") or d.get("session_summary")
            if d.get("num_messages") and not any(v for k, v in d.items() if k.startswith("parent")):       # one that belongs to another chat isn't listed
                out.append({"id": f.parent.name, "title": redact(str(title or "(untitled)"))[:80], "cwd": str(cwd), "updated": int(f.stat().st_mtime * 1000), "tool": "grok"})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def _copilot_past(home):
    out = []
    for f in _recent(_home(home) / COPILOT, "*/events.jsonl"):
        try:
            d = dict(line.split(": ", 1) for line in (f.parent / "workspace.yaml").read_text().splitlines() if re.match(r"(cwd|name): \S", line))
        except (OSError, ValueError):
            continue
        cwd, title = (d.get(k, "").strip().strip("'\"") for k in ("cwd", "name"))
        if os.path.isabs(cwd) and title:                     # without a name nothing was said in it yet
            out.append({"id": f.parent.name, "title": redact(title)[:80], "cwd": cwd, "updated": int(f.stat().st_mtime * 1000), "tool": "copilot"})
    return out


def _kimi_past(home):
    out = []
    for f in _recent(_home(home) / KIMI, "*/session_*/agents/main/wire.jsonl"):
        top = f.parents[2]
        try:
            d = json.loads((top / "state.json").read_text())
            if d.get("lastPrompt") and not d.get("archived"):
                out.append({"id": top.name[len("session_"):], "title": redact(" ".join(str(d.get("title") or d["lastPrompt"]).split()))[:80], "cwd": str(d["cwd"]),
                            "updated": int(f.stat().st_mtime * 1000), "tool": "kimi"})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def past(exclude=(), home=None, now=None, days=14, quiet_s=90):
    """Chats that are not running, as toolusage.past_sessions gives them."""
    now = now or time.time()
    return [{**x, "tokens": 0, "model": None} for x in _agy_past(home) + _pi_past(home) + _qwen_past(home) + _grok_past(home) + _copilot_past(home) + _kimi_past(home)
            if ID.match(x["id"]) and x["id"] not in exclude and quiet_s <= now - x["updated"] / 1000 <= days * 86400]


LOCKS = ("agy", "copilot", "qwen", "grok", "kimi")                  # they write down which chats are open; herdr doesn't know it surely


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (OSError, ValueError, TypeError, OverflowError):
        return True                                          # someone else's, or it can't be told: not free
    return True


def _holders(tool, sid, home):
    """The processes a chat's own record names, or None when that can't be read."""
    if tool == "copilot":
        return [f.name.split(".")[1] for f in (home / COPILOT / sid).glob("inuse.*.lock")]
    if tool == "kimi":
        return [f.name.split("-")[0] for f in (home / KIMI).glob(f"*/session_{sid}/presence/*.json")]
    files = list((home / QWEN).glob(f"*/chats/{sid}.runtime.json")) if tool == "qwen" else [x for x in [home / GROK / "active_sessions.json"] if x.exists()]
    try:
        rows = [x for f in files for d in [json.loads(f.read_text())] for x in (d if isinstance(d, list) else [d])]
        return [x["pid"] for x in rows if x["session_id"] == sid]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def open_now(tool, sid, home=None, run=subprocess.run):
    """Whether a program has this chat open right now. None: that can't be told."""
    if tool not in LOCKS or not ID.match(str(sid)):
        return None
    if tool != "agy":
        pids = _holders(tool, sid, _home(home))
        return None if pids is None else any(_alive(p) for p in pids)
    f = _home(home) / AGY / "presence" / f"{sid}.lock"
    if not f.exists():
        return False
    for lsof in ("lsof", "/usr/sbin/lsof"):
        try:
            return bool(run([lsof, "-t", "--", str(f)], capture_output=True, text=True, timeout=10).stdout.strip())
        except (OSError, subprocess.SubprocessError):
            continue
    return None
