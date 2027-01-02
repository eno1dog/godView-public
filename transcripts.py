"""Read Claude Code and Codex session transcripts as chat messages, for the God View chat view. Standard library only.

Runs on the hub for its own panes and on a reporter for that machine's panes (the `read_chat` command), so a transcript
never leaves its computer unless someone opens the chat. Read-only: files are opened for reading and nothing else.

Returns the same message shape as server.load_conversation (OpenCode): {id, role, time, items: [{t: text|tool, ...}]}.
Tool OUTPUT is never returned, only a one-line label of each call; text passes through `redact` as a second net.
Reads are incremental: `next` is a byte offset to pass back as `since`, so a poll only parses what was appended.
"""
import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

TAIL_BYTES = 600_000          # first open: parse only the end of a long transcript
MAX_READ = 2_000_000          # one poll never parses more than this
TEXT_MAX = 20_000
KEEP = 60                     # messages returned on first open

SECRET_RES = [
    re.compile(r"(?i)\b((?:[a-z0-9_]*(?:api[_-]?key|token|secret|passw(?:or)?d|credential)[a-z0-9_]*)\s*[=:]\s*)(\S+)"),
    re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{12,})"),
    re.compile(r"\b(sk-|ghp_|gho_|xox[bap]-|AKIA)([A-Za-z0-9_-]{10,})"),
    re.compile(r"""(?i)(["'][a-z0-9_-]*(?:api[_-]?key|token|secret|passw(?:or)?d|credential)[a-z0-9_-]*["']\s*:\s*["'])([^"'\n]+)"""),
]
HEXKEY_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")
SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


def redact(text):
    if not text:
        return text
    for r in SECRET_RES:
        text = r.sub(lambda m: m.group(1) + "<redacted>", text)
    return HEXKEY_RE.sub("<redacted>", text)


def encode_cwd(cwd):
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)        # Claude Code names a project's folder after its path, every symbol as "-"


def _ms(ts):
    try:
        return int(datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, TypeError):
        return None


def _label(inp):
    """A short label for a tool call: its main input, never its output."""
    if isinstance(inp, str):
        try:
            inp = json.loads(inp)
        except ValueError:
            return redact(inp.replace("\n", " "))[:160]
    if not isinstance(inp, dict):
        return ""
    for k in ("file_path", "filePath", "path", "command", "cmd", "pattern", "url", "query", "description", "prompt", "skill"):
        v = inp.get(k)
        if isinstance(v, list):
            v = " ".join(str(x) for x in v)
        if isinstance(v, str) and v.strip():
            return redact(v.strip().replace("\n", " "))[:160]
    return ""


AWAY = ("Command running in background", "Command was moved to the background", "Command did not complete within")      # started, not ended


def _whole(inp):
    """{"whole": True} when a step's label is its entire command, on one line: only then can the label tell what the result belongs to."""
    if isinstance(inp, str):
        try:
            inp = json.loads(inp)
        except ValueError:
            return {}
    c = (inp.get("command") or inp.get("cmd")) if isinstance(inp, dict) else None
    c = c[-1] if isinstance(c, list) and c else c            # ["bash", "-lc", "…"]
    return {"whole": True} if isinstance(c, str) and "\n" not in c.strip() and len(_label(inp)) < 160 else {}


def _away(content):
    text = content if isinstance(content, str) else next((x.get("text") for x in content or [] if isinstance(x, dict) and x.get("type") == "text"), "")
    return str(text or "").startswith(AWAY)


def _skip_user_text(t):
    s = t.lstrip()
    return not s or s.startswith(("<command-", "<local-command", "<system-reminder", "<environment_context", "<user_instructions",
                                  "<task-notification", "Caveat:", "<bash-", "[Request interrupted"))


# ---------- files ----------

def claude_file(session_id, cwd, home=None):
    if not session_id or not SAFE_ID.match(session_id):
        return None
    home = Path(home) if home else Path.home()
    f = home / ".claude" / "projects" / encode_cwd(cwd or "") / f"{session_id}.jsonl"
    if f.is_file():
        return f
    try:                                                 # cwd moved or unknown: look for the id in any project folder
        return next((home / ".claude" / "projects").glob(f"*/{session_id}.jsonl"), None)
    except OSError:
        return None


def _pane_of(pid):
    """The herdr pane a process was started in, or None, also when it belongs to another herdr session: each one counts its panes from the
    beginning, so two can have the same name. Only these two values are taken from its environment."""
    try:
        f = Path(f"/proc/{int(pid)}/environ")
        if f.parent.parent.is_dir() and f.parent.parent.joinpath("self").exists():
            words = f.read_bytes().decode("utf-8", "ignore").split("\0")
        else:
            words = subprocess.run(["ps", "-E", "-ww", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5).stdout.split()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return _own_pane(words, os.environ.get("HERDR_SESSION"))


def _own_pane(words, session):
    """The pane named in a process's environment, if that is in the herdr session we ask ourselves (None or "default": the normal one)."""
    pane, other = (next((w[len(k):] for w in reversed(words) if w.startswith(k)), None) for k in ("HERDR_PANE_ID=", "HERDR_SESSION="))
    return pane if (other or "default") == (session or "default") else None


_PANE_OF = {}                                         # (who tells, pid, when it started) -> (the pane it was started in, when to ask again if none)


def _claude_running(home, pane_of):
    """[(pane or "", session record)] of the Claude Code processes on this computer that a person can look at: terminals inside herdr, and
    every background session. Claude keeps ~/.claude/sessions/<pid>.json for each."""
    out, seen = [], set()
    for f in (home / ".claude" / "sessions").glob("*.json"):
        try:
            d = json.loads(f.read_text())
            pid, sid = int(d["pid"]), str(d["sessionId"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not SAFE_ID.match(sid) or str(d.get("entrypoint") or "").startswith("sdk"):      # `claude -p`, run by an agent: it has no screen
            continue
        key = (pane_of, pid, str(d.get("procStart") or d.get("startedAt")))
        seen.add(key)
        pane, again = _PANE_OF.get(key) or ("", 0)
        if not pane and time.time() > again:             # not in a pane, or `ps` failed: asked again in a minute
            pane = pane_of(pid) or ""
            _PANE_OF[key] = (pane, time.time() + 60)
        if pane or d.get("kind") == "bg":
            out.append((pane, d))
    for gone in [k for k in _PANE_OF if k[0] is pane_of and k not in seen]:
        del _PANE_OF[gone]
    return out


def _shown_name(screen):
    """The name Claude Code writes in the line above its input box ("──── fix the tests ─"), or None."""
    for line in reversed(str(screen or "").splitlines()):
        m = re.match(r"^\s*─{8,}\s(\S.*?)\s─{1,8}\s*$", line)
        if m:
            return m[1]
    return None


def _on_screen(pane, running, screen=None, said=None):
    """(session record or None, whether that is sure) of the Claude session a pane shows. (None, True): nothing is known here about it.

    The terminal's own process says it: its record names its chat (also after /clear), and when it shows a background session, that one's
    job. A background session can be shown in any terminal, not only in the one it was started from, whose pane it still names; so what
    herdr last heard (`said`) and where a session came from count for nothing here. The name on the screen has the last word.
    """
    back = [d for _, d in running if d.get("kind") == "bg"]
    front = [d for at, d in running if at == pane and d.get("kind") != "bg"]
    if not front:
        own = [d for at, d in running if at == pane]
        if not own:
            return None, True
        name = _shown_name(screen() if screen else "")
        hit = [d for d in back if d.get("name") == name] if name else [d for d in own if str(d["sessionId"]) == said and len(own) == 1]
        return (hit[0], True) if len(hit) == 1 else (None, False)
    top = max(front, key=lambda d: d.get("startedAt") or 0)
    parked = top.get("parkedJobId")
    if not parked and len(front) == 1 and not any(at == pane for at, d in running if d.get("kind") == "bg"):
        return top, True
    pick = next((d for d in back if d.get("jobId") == parked), None) if parked else top
    name = _shown_name(screen() if screen else "")
    if name:
        named = [d for d in [*front, *back] if d.get("name") == name]
        if len(named) == 1:
            return named[0], True
        if not (pick and pick in named):
            return None, False
    elif len(front) > 1 and not parked:
        return None, False
    return (pick, True) if pick else (None, False)


def claude_pane_session(pane, home=None, pane_of=_pane_of, screen=None):
    """The session a pane's Claude Code shows, or None when nothing says so. Never a guess."""
    if not pane:
        return None
    d, _ = _on_screen(pane, _claude_running(Path(home) if home else Path.home(), pane_of), screen)
    return str(d["sessionId"]) if d else None


def claude_on_screen(panes, screen=None, home=None, pane_of=_pane_of):
    """Put the session each Claude pane really shows in its record, instead of the last one herdr heard of. When it can't be told, the pane
    gets no session and `session_unclear`: showing no chat beats showing someone else's."""
    claudes = [p for p in panes if isinstance(p, dict) and p.get("agent") == "claude" and p.get("pane_id")]
    if not claudes:
        return panes
    running = _claude_running(Path(home) if home else Path.home(), pane_of)
    for p in claudes:
        said = (p.get("agent_session") or {}).get("value")
        d, sure = _on_screen(p["pane_id"], running, (lambda pid=p["pane_id"]: screen(pid)) if screen else None, said)
        if not sure:
            p["agent_session"], p["session_unclear"] = None, True
        elif d:
            p["agent_session"] = {**(p.get("agent_session") or {}), "agent": "claude", "kind": "id", "value": str(d["sessionId"])}
            if str(d["sessionId"]) != said or sum(at == p["pane_id"] for at, _ in running) > 1:      # herdr's status may be another session's too
                if d.get("status") == "busy" and p.get("agent_status") in ("idle", "done"):
                    p["agent_status"] = "working"
                elif d.get("status") == "idle" and p.get("agent_status") == "working":
                    p["agent_status"] = "idle"
    return panes


def _codex_recent(home=None, limit=80):
    """The newest Codex chat files."""
    try:
        return sorted(((Path(home) if home else Path.home()) / ".codex" / "sessions").glob("*/*/*/rollout-*.jsonl"),
                      key=lambda f: f.stat().st_mtime, reverse=True)[:limit]
    except OSError:
        return []


def codex_file(session_id, cwd, home=None, limit=80):
    """The file of a Codex chat. An id that isn't there (yet) is never another chat, and without an id only the folder's single
    chat will do: the newest one may be someone else's."""
    if session_id and not SAFE_ID.match(session_id):
        return None
    files = _codex_recent(home, limit)
    if session_id:
        root = (Path(home) if home else Path.home()) / ".codex" / "sessions"
        hit = next((f for f in files if session_id in f.name), None) or next(root.glob(f"*/*/*/rollout-*{session_id}*.jsonl"), None)
        if hit:
            return hit
    mine = []
    for f in files:
        try:
            with open(f, "r", errors="ignore") as fh:
                meta = json.loads(fh.readline())
            p = meta.get("payload") or meta
            if session_id:
                if session_id in (p.get("id"), p.get("session_id")):
                    return f
            elif cwd and p.get("cwd") == cwd:
                mine.append(f)
        except (OSError, ValueError, AttributeError):
            continue
    return mine[0] if len(mine) == 1 else None


def codex_id(f):
    """The chat id in a rollout file's name (rollout-<time>-<id>.jsonl)."""
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", f.stem)
    return m[1] if m else f.stem


def codex_since(cwd, start, home=None):
    """(the ids of this folder's Codex chats written to since `start`, whether the folder has any chat at all)."""
    mine = [f for f in _codex_recent(home) if cwd and _codex_cwd(f) == cwd]
    return [codex_id(f) for f in mine if start and f.stat().st_mtime >= start], bool(mine)


def codex_names(panes, home=None):
    """Say which chat each Codex terminal shows, when herdr can't. Several can run in one folder, and one Codex server may hold
    them all, but Codex puts the chat's name in the terminal's title and keeps the names in its own index. Two chats with
    one name in one folder: the one named last. No name yet: left as it was."""
    left = [p for p in panes if p.get("agent") == "codex" and not (p.get("agent_session") or {}).get("value")]
    if not left:
        return panes
    names = {}
    try:
        with open((Path(home) if home else Path.home()) / ".codex" / "session_index.jsonl", errors="ignore") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    names.pop(r["id"], None)                    # the last line about a chat counts
                    names[r["id"]] = str(r["thread_name"]).strip()
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        return panes
    for p in left:
        parts = {x.strip() for x in re.sub(r"^\W+ (?=\w)", "", str(p.get("terminal_title") or "")).split(" | ")}
        for sid in reversed([i for i, n in names.items() if n and n in parts and SAFE_ID.match(i)]):
            f = codex_file(sid, None, home)
            if f and sid in f.name and _codex_cwd(f) == p.get("cwd"):
                p["agent_session"] = {"value": sid}
                break
    return panes


def _codex_cwd(f):
    try:
        with open(f, errors="ignore") as fh:
            meta = json.loads(fh.readline())
        return (meta.get("payload") or meta).get("cwd")
    except (OSError, ValueError, AttributeError):
        return None


ASKED, ANSWERED = "request_user_input_async", "<send_user_message_question_reply>"


def _asked(p):
    """The questions in one of Codex's calls to ask while it works: [{"title", "options"}]."""
    try:
        got = json.loads(p.get("arguments") or "")["questions"]
        return [{"title": q["title"], "options": [o for o in q.get("options") or [] if isinstance(o, str)]} for q in got if isinstance(q.get("title"), str)]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def _answered(text):
    """The answers in one of the messages Codex writes when such a question is answered: [{"answer", "question", "call", "n"}]."""
    s = text.strip()
    try:
        out = []
        for a in json.loads(s[len(ANSWERED):].split("</send_user", 1)[0]):
            tool, call, n = json.loads(a["questionItemId"])
            out.append({"answer": str(a["answer"]), "question": str(a.get("question") or ""), "call": call, "n": n})
        return out
    except (ValueError, KeyError, TypeError):
        return []


def codex_waiting(session_id, cwd, home=None, tail=4_000_000):
    """The questions Codex asked and still has no answer to, oldest first."""
    f = codex_file(session_id, cwd, home)
    if not f:
        return []
    asked, done = [], set()
    try:
        with open(f, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - tail))
            for raw in fh:
                if ASKED.encode() not in raw and ANSWERED.encode() not in raw:
                    continue
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue
                p = r.get("payload") or {}
                if r.get("type") != "response_item":
                    continue
                if p.get("name") == ASKED:
                    asked += [dict(q, call=p.get("call_id"), n=n) for n, q in enumerate(_asked(p))]
                elif p.get("role") == "user":
                    done |= {(a["call"], a["n"]) for x in p.get("content") or [] if (x.get("text") or "").startswith(ANSWERED) for a in _answered(x["text"])}
    except OSError:
        return []
    return [q for q in asked if (q["call"], q["n"]) not in done]


# ---------- parsers: one JSON record -> list of (msg_key, role, time, item) ----------

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _claude_command(r):
    """A / command typed in Claude Code, as what you said, and what it printed, as the answer. None: this record is neither."""
    m = r.get("message") if isinstance(r.get("message"), dict) else r
    c = m.get("content")
    s = c if isinstance(c, str) else next((x.get("text") for x in c or [] if isinstance(x, dict) and x.get("type") == "text"), None) if isinstance(c, list) else None
    if not isinstance(s, str) or r.get("isSidechain") or r.get("type") not in ("user", "system"):
        return None
    key, tm, s = r.get("uuid") or id(r), _ms(r.get("timestamp")), s.lstrip()
    if s.startswith("<command-") and not r.get("isMeta"):
        name = re.search(r"<command-name>\s*(/?[^<\s]{1,100})\s*</command-name>", s)
        args = re.search(r"<command-args>(.*?)</command-args>", s, re.S)
        words = " ".join(x for x in (name and "/" + name[1].lstrip("/"), args and args[1].strip()) if x)
        return [(key, "user", tm, {"t": "text", "text": redact(words)[:TEXT_MAX]})] if name else []
    if s.startswith("<local-command-stdout>") and not r.get("isMeta"):
        out = s[len("<local-command-stdout>"):].split("</local-command-stdout>")[0]
        drawn = len(_ANSI.findall(out)) > 12                 # a picture for the terminal, not words
        out = _ANSI.sub("", out).strip()
        return [] if drawn or not out else [(key, "assistant", tm, {"t": "text", "text": redact(out)[:2000]})]
    if r.get("isMeta") and s.startswith("## Context Usage"):     # the same as the picture, in words
        return [(key, "assistant", tm, {"t": "text", "text": s.strip()[:TEXT_MAX]})]      # only sizes and names, and "Tokens:" would look like a secret
    return None


def _between(r):
    """A turn that nobody typed (another session wrote, a background task ended) as a short note, so the answer before it and the one
    after it stay two answers. What it said is not shown. None: this record is not one."""
    if r.get("type") != "user" or r.get("isSidechain"):
        return None
    c = (r.get("message") or {}).get("content") if isinstance(r.get("message"), dict) else None
    s = c if isinstance(c, str) else next((x.get("text") for x in c or [] if isinstance(x, dict) and x.get("type") == "text"), None) if isinstance(c, list) else None
    o = r.get("origin")
    kind = o.get("kind") if isinstance(o, dict) else None
    s = s.lstrip() if isinstance(s, str) else ""
    if kind == "peer" or r.get("isMeta") and s.startswith("Another Claude session sent a message"):
        said = "message from another session"
    elif kind == "task-notification" or s.startswith("<task-notification"):
        said = "a background task ended"
    else:
        return None
    return [(r.get("uuid") or id(r), "note", _ms(r.get("timestamp")), {"t": "text", "text": said})]


def _claude_items(r):
    t = r.get("type")
    between = _between(r)
    if between is not None:
        return between
    said = _claude_command(r)
    if said is not None:
        return said
    if t == "attachment" and not r.get("isSidechain"):   # sent while it was working: never written as a normal message
        a = r.get("attachment") or {}
        if not isinstance(a, dict) or a.get("type") != "queued_command" or a.get("commandMode") != "prompt" or a.get("isMeta"):
            return []
        p = a.get("prompt")
        s = p if isinstance(p, str) else "\n".join(str(x.get("text") or "") for x in p or [] if isinstance(x, dict) and x.get("type") == "text")
        return [] if _skip_user_text(s) else [(r.get("uuid") or id(r), "user", _ms(r.get("timestamp") or a.get("timestamp")), {"t": "text", "text": redact(s.strip())[:TEXT_MAX]})]
    if t not in ("user", "assistant") or r.get("isSidechain") or r.get("isMeta") or r.get("isCompactSummary"):   # Claude's own summary: nobody typed that
        return []
    m = r.get("message") or {}
    if not isinstance(m, dict):
        return []
    tm, out = _ms(r.get("timestamp")), []
    c = m.get("content")
    if t == "user":
        texts = [c] if isinstance(c, str) else [x.get("text", "") for x in (c or []) if isinstance(x, dict) and x.get("type") == "text"]
        for s in texts:
            if isinstance(s, str) and not _skip_user_text(s):
                out.append((r.get("uuid") or id(r), "user", tm, {"t": "text", "text": redact(s.strip())[:TEXT_MAX]}))
        for x in c if isinstance(c, list) else []:           # only how a step ended, where that is written down, never what it printed
            if isinstance(x, dict) and x.get("type") == "tool_result" and isinstance(x.get("is_error"), bool) and x.get("tool_use_id") and not _away(x.get("content")):
                out.append((None, "ended", tm, {"t": "ended", "call": str(x["tool_use_id"]), "bad": x["is_error"]}))
        return out
    key = m.get("id") or r.get("uuid")
    for x in c or []:
        if not isinstance(x, dict):
            continue
        if x.get("type") == "text" and (x.get("text") or "").strip():
            out.append((key, "assistant", tm, {"t": "text", "text": redact(x["text"].strip())[:TEXT_MAX]}))
        elif x.get("type") == "tool_use":
            out.append((key, "assistant", tm, {"t": "tool", "name": str(x.get("name", "tool"))[:40], "summary": _label(x.get("input")), **_whole(x.get("input")), "_call": x.get("id")}))
    return out


def _codex_items(r):
    if r.get("type") != "response_item":
        return []
    p = r.get("payload") or {}
    tm, pt = _ms(r.get("timestamp")), p.get("type")
    if pt == "message" and p.get("role") in ("user", "assistant"):
        out = []
        for x in p.get("content") or []:
            s = x.get("text") if isinstance(x, dict) else None
            if p["role"] == "user" and isinstance(s, str) and s.startswith(ANSWERED):
                s = "\n".join(a["answer"] for a in _answered(s))
            if isinstance(s, str) and s.strip() and not (p["role"] == "user" and _skip_user_text(s)):
                out.append((p.get("id") or id(r), p["role"], tm, {"t": "text", "text": redact(s.strip())[:TEXT_MAX]}))
        return out
    if p.get("name") == ASKED and _asked(p):                 # shown as what it is: something it says to you
        said = "\n\n".join("\n".join([q["title"]] + ["- " + o for o in q["options"]]) for q in _asked(p))
        return [("turn", "assistant", tm, {"t": "text", "text": redact(said)[:TEXT_MAX]})]
    if pt in ("function_call", "custom_tool_call", "local_shell_call"):
        inp = p.get("arguments") if pt == "function_call" else p.get("input") if pt == "custom_tool_call" else p.get("action")
        item = {"t": "tool", "name": str(p.get("name") or "shell")[:40], "summary": _label(inp), **_whole(inp), **({"_call": p["call_id"]} if p.get("call_id") else {})}
        try:
            where = json.loads(inp) if isinstance(inp, str) else inp
            where = (where.get("workdir") or where.get("working_directory")) if isinstance(where, dict) else None
        except ValueError:
            where = None
        if isinstance(where, str) and where:
            item["dir"] = where[:300]                        # the folder it ran in: Codex says it apart from the command
        return [("turn", "assistant", tm, item)]
    if pt in ("function_call_output", "custom_tool_call_output") and p.get("call_id"):
        said = p.get("output")
        said = said if isinstance(said, str) else json.dumps(said) if said else ""
        code = re.search(r'(?:Process exited with code|"exit_code":|Exit code:)\s*(-?\d+)', said[:3000])
        if code:
            return [(None, "ended", tm, {"t": "ended", "call": str(p["call_id"]), "bad": code[1] != "0"})]
    return []


PARSERS = {"claude": _claude_items, "codex": _codex_items}


def _group(rows):
    """Consecutive items of one role become one message (a Claude reply is spread over many records)."""
    msgs, calls = [], {}
    for key, role, tm, item, at in rows:
        if role == "ended":                                  # marks the step it belongs to, if that is here too
            if item["call"] in calls:
                calls[item["call"]]["bad"] = item["bad"]
            continue
        if "_call" in item:
            item = dict(item)
            calls[item.pop("_call")] = item
        last = msgs[-1] if msgs else None
        if role == "note" and last and last["role"] == "note" and last["items"] == [item]:
            continue                                         # several in a row say it once
        if last and last["role"] == role and (role == "assistant" or last["_k"] == key):
            last["items"].append(item)
            continue
        msgs.append({"_k": key, "id": f"{role}-{tm}-{len(msgs)}", "role": role, "time": tm, "at": at, "items": [item]})
    for m in msgs:
        m.pop("_k", None)
    return msgs


def _parse(body, parse, start=0, drop_first=False):
    """The items in these bytes, each with the byte offset of its record in the file. `start` is where the bytes begin."""
    rows, at = [], start
    for i, ln in enumerate(body.split(b"\n")):
        here, at = at, at + len(ln) + 1
        if not ln.strip() or (drop_first and i == 0):      # tail read: the first line is cut in half
            continue
        try:
            rec = json.loads(ln.decode("utf-8", "ignore"))
        except ValueError:
            continue
        if isinstance(rec, dict):
            rows.extend((*row, here) for row in parse(rec))
    return rows


def read(tool, session_id, cwd, since=None, home=None, before=None):
    """{tool, session, messages, next, more} for a Claude or Codex pane; {"error"} if there is nothing to read.

    since=None: the last KEEP messages. since=<offset>: only messages appended after that byte offset.
    before=<the `at` of a message>: the KEEP messages before that one.
    """
    import otherchats                                     # it uses this module
    parse = PARSERS.get(tool) or otherchats.PARSERS.get(tool)
    if not parse:
        return {"error": f"no transcript reader for {tool or 'this terminal'}", "tool": tool}
    f = claude_file(session_id, cwd, home) if tool == "claude" else codex_file(session_id, cwd, home) if tool == "codex" else otherchats.file(tool, session_id, home)
    if not f:
        return {"error": "transcript not found yet", "tool": tool}
    try:
        size = f.stat().st_size
    except OSError:
        return {"error": "transcript unreadable", "tool": tool}
    if before is not None:
        since, size = None, max(0, min(int(before), size))
    window = TAIL_BYTES
    while True:                                          # first open: widen the tail until there are enough messages
        try:
            start = max(0, size - window) if since is None else max(0, min(int(since), size))
        except ValueError:
            return {"error": "bad offset", "tool": tool}
        if size - start > MAX_READ * (4 if since is None else 1):
            start = size - MAX_READ * (4 if since is None else 1)
        try:
            with open(f, "rb") as fh:
                fh.seek(start)
                data = fh.read(size - start)
        except OSError:
            return {"error": "transcript unreadable", "tool": tool}
        end = data.rfind(b"\n") + 1                      # keep a half-written last line for the next poll
        msgs = _group(_parse(data[:end], parse, start, drop_first=bool(start and since is None)))
        if since is not None or start == 0 or len(msgs) >= KEEP or window >= MAX_READ * 4:
            break
        window *= 3
    more = since is None and (start > 0 or len(msgs) > KEEP)
    if since is None:
        msgs = msgs[-KEEP:]
    return {"tool": tool, "session": session_id or f.stem, "messages": msgs, "next": start + end, "more": more,
            "updated": int(os.path.getmtime(f) * 1000)}
