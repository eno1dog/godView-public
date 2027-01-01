"""Find OpenCode sessions on this computer, including ones that are not running inside herdr.

Standard library only; read-only (the database is opened with mode=ro). A live `opencode` terminal
process is matched to its session exactly when it was started with `--session <id>`, otherwise to the
newest session in its working folder. When an `opencode serve` is running, sessions active in the last
30 minutes are reported too. Processes running under the herdr server are skipped (herdr already
reports them). OpenCode stores sessions in `session` (older versions) and/or `session_v2` (newer): both
are read and merged by session id. Works on macOS and Linux.
"""
import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path

import transcripts

NON_TUI = {"serve", "run", "web", "acp", "auth", "agent", "upgrade", "uninstall", "mcp", "export", "import",
           "github", "stats", "models", "session", "debug", "completion"}
WORKING_WITHIN_S = 45
RECENT_WINDOW_S = 1800
TABLES = ("session", "session_v2")
COLS = "id,title,model,tokens_input,tokens_output,tokens_reasoning,time_updated"


def find_db():
    for p in (os.environ.get("OPENCODE_DB"), Path.home() / ".local/share/opencode/opencode.db"):
        if p and Path(p).exists():
            return Path(p)
    return None


def _ps_lines():
    try:
        return subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, timeout=5).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return []


def _cwd_of(pid):
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        pass
    for lsof in ("lsof", "/usr/sbin/lsof"):          # launchd/systemd services often have no /usr/sbin on PATH
        try:
            out = subprocess.run([lsof, "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        return next((ln[1:] for ln in out.splitlines() if ln.startswith("n")), None)
    return None


def live_tuis(ps_lines=_ps_lines, cwd_of=_cwd_of):
    """Running `opencode` terminal UIs: [{pid, cwd, session (from --session, else None), under_herdr}]."""
    procs = {}
    for ln in ps_lines():
        parts = ln.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            procs[int(parts[0])] = (int(parts[1]), parts[2])

    def under_herdr(pid):
        seen = set()
        while pid in procs and pid not in seen:
            seen.add(pid)
            ppid, cmd = procs[pid]
            argv = cmd.split()
            if argv and os.path.basename(argv[0]) == "herdr":
                return True
            pid = ppid
        return False

    found = []
    for pid, (_, cmd) in sorted(procs.items()):
        argv = cmd.split()
        if not argv or os.path.basename(argv[0]) != "opencode" or (len(argv) > 1 and argv[1] in NON_TUI):
            continue
        cwd = cwd_of(pid)
        if not cwd:
            continue
        sid = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("--session", "-s")), None)
        found.append({"pid": pid, "cwd": cwd, "session": sid, "under_herdr": under_herdr(pid)})
    return found


def live_servers(ps_lines=_ps_lines):
    """PIDs of running `opencode serve` processes (a web/API server that hosts sessions without a terminal UI)."""
    pids = []
    for ln in ps_lines():
        parts = ln.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit():
            argv = parts[2].split()
            if len(argv) > 1 and os.path.basename(argv[0]) == "opencode" and argv[1] == "serve":
                pids.append(int(parts[0]))
    return pids


def _model(raw):
    try:
        return json.loads(raw or "{}").get("id")
    except (ValueError, AttributeError):
        return None


def _open(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.5)
    con.row_factory = sqlite3.Row
    return con


def _query(con, template, params):
    """Run `template` (with a {t} table placeholder) against every session table that exists and merge rows by id,
    keeping the most recently updated copy."""
    have = {r[0] for r in con.execute("select name from sqlite_master where type='table' and name in (?,?)", TABLES)}
    merged = {}
    for t in TABLES:
        if t not in have:
            continue
        try:
            rows = con.execute(template.format(t=t), params).fetchall()
        except sqlite3.Error:
            continue                                  # a table with an unexpected layout is skipped, not fatal
        for r in rows:
            if r["id"] not in merged or (r["time_updated"] or 0) > (merged[r["id"]]["time_updated"] or 0):
                merged[r["id"]] = r
    return sorted(merged.values(), key=lambda r: -(r["time_updated"] or 0))


PAST_WINDOW_DAYS = 60


def past_sessions(exclude_ids=(), days=PAST_WINDOW_DAYS, limit=40, db=None, now_ms=None):
    """Top-level OpenCode sessions that are not running anywhere any more (most recent first): id, title, cwd, updated, tokens, model."""
    db = db or find_db()
    if not db:
        return []
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    skip = set(x for x in exclude_ids if x)
    try:
        con = _open(db)
        try:
            rows = _query(con, f"select {COLS},directory from {{t}} where parent_id is null and time_archived is null and time_updated > ? "
                               "order by time_updated desc limit 200", (now_ms - days * 86_400_000,))
        finally:
            con.close()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        if r["id"] in skip or not r["directory"]:
            continue
        out.append({"id": r["id"], "title": r["title"] or "(untitled)", "cwd": r["directory"], "updated": r["time_updated"] or 0,
                    "tokens": (r["tokens_input"] or 0) + (r["tokens_output"] or 0) + (r["tokens_reasoning"] or 0), "model": _model(r["model"])})
        if len(out) >= limit:
            break
    return out


USAGE_DAYS = 30


def usage_summary(db=None, days=USAGE_DAYS, now_ms=None):
    """Token usage across ALL of this computer's OpenCode sessions, running or not. Read-only.

    totals   every session ever, summed once per session id (OpenCode keeps old and new storage formats side by side)
    days     per local calendar day for the last `days`: input, output, reasoning, cached-input reads, messages
    models   tokens per model over those days;  projects  tokens per folder over all time
    Tokens = input + output + reasoning; cached reads are reported separately because they are re-reads of the same context and dwarf the rest.
    """
    db = db or find_db()
    if not db:
        return None
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    cutoff = now_ms - days * 86_400_000
    out = {"totals": {"sessions": 0, "input": 0, "output": 0, "reasoning": 0, "cache_read": 0}, "days": [], "models": [], "projects": [], "since": days}
    try:
        con = _open(db)
        try:
            have = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
            sess = {}
            for t in TABLES:
                if t in have:
                    try:
                        for r in con.execute(f"select id,directory,tokens_input,tokens_output,tokens_reasoning,tokens_cache_read,time_updated from {t}"):
                            if r["id"] not in sess or (r["time_updated"] or 0) > (sess[r["id"]]["time_updated"] or 0):
                                sess[r["id"]] = r
                    except sqlite3.Error:
                        continue
            proj = {}
            for r in sess.values():
                tk = (r["tokens_input"] or 0) + (r["tokens_output"] or 0) + (r["tokens_reasoning"] or 0)
                tot = out["totals"]
                tot["sessions"] += 1
                tot["input"] += r["tokens_input"] or 0
                tot["output"] += r["tokens_output"] or 0
                tot["reasoning"] += r["tokens_reasoning"] or 0
                tot["cache_read"] += r["tokens_cache_read"] or 0
                if r["directory"] and tk:
                    proj[r["directory"]] = proj.get(r["directory"], 0) + tk
            out["projects"] = [{"cwd": k, "tokens": v} for k, v in sorted(proj.items(), key=lambda kv: -kv[1])[:8]]
            day, model = {}, {}

            def add(rows):
                for r in rows:
                    d = day.setdefault(r[0], [0, 0, 0, 0, 0])
                    for i in range(5):
                        d[i] += r[1 + i] or 0
                    if r[6]:
                        model[r[6]] = model.get(r[6], 0) + (r[1] or 0) + (r[2] or 0) + (r[3] or 0)

            sel = ("date(time_created/1000,'unixepoch','localtime'), sum(coalesce(json_extract(data,'$.tokens.input'),0)),"
                   "sum(coalesce(json_extract(data,'$.tokens.output'),0)), sum(coalesce(json_extract(data,'$.tokens.reasoning'),0)),"
                   "sum(coalesce(json_extract(data,'$.tokens.cache.read'),0)), count(*), {m}")
            if "session_message" in have:
                try:
                    add(con.execute("select " + sel.format(m="json_extract(data,'$.model.id')") + " from session_message where type='assistant' and time_created>? "
                                    "group by 1, 7", (cutoff,)).fetchall())
                except sqlite3.Error:
                    pass
            if "message" in have:
                skip = "and session_id not in (select distinct session_id from session_message)" if "session_message" in have else ""
                try:
                    add(con.execute("select " + sel.format(m="json_extract(data,'$.modelID')") + " from message where json_extract(data,'$.role')='assistant' and time_created>? "
                                    + skip + " group by 1, 7", (cutoff,)).fetchall())
                except sqlite3.Error:
                    pass
            out["days"] = [{"d": k, "in": v[0], "out": v[1], "reason": v[2], "cache": v[3], "msgs": v[4]} for k, v in sorted(day.items()) if k]
            out["models"] = [{"model": k, "tokens": v} for k, v in sorted(model.items(), key=lambda kv: -kv[1])[:8]]
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return out


def known_dirs(limit=40, db=None):
    """Folders OpenCode has been used in, most recently used first. Projects found this way need no configured search folder."""
    db = db or find_db()
    if not db:
        return []
    try:
        con = _open(db)
        try:
            rows = _query(con, "select id,title,model,tokens_input,tokens_output,tokens_reasoning,time_updated,directory from {t} "
                               "where time_archived is null and directory is not null order by time_updated desc limit 400", ())
        finally:
            con.close()
    except sqlite3.Error:
        return []
    seen, out = set(), []
    for r in rows:
        d = r["directory"]
        if d and d not in seen:
            seen.add(d)
            out.append(d)
        if len(out) >= limit:
            break
    return out


def session_info(session_ids, db=None, now_ms=None):
    """{session_id: {title, model, tokens, updated, subagents}} for the given sessions. `subagents` counts children updated in the last 90 s."""
    ids = [s for s in session_ids if s]
    db = db or find_db()
    if not ids or not db:
        return {}
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    q = ",".join("?" * len(ids))
    try:
        con = _open(db)
        try:
            rows = _query(con, f"select {COLS} from {{t}} where id in ({q})", ids)
            kids = {}
            for r in _query(con, f"select parent_id as id, count(*) as n, max(time_updated) as time_updated from {{t}} "
                                 f"where parent_id in ({q}) and time_updated > ? group by parent_id", [*ids, now_ms - 90_000]):
                kids[r["id"]] = max(kids.get(r["id"], 0), r["n"])
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    return {r["id"]: {"title": r["title"], "model": _model(r["model"]), "updated": r["time_updated"],
                      "tokens": (r["tokens_input"] or 0) + (r["tokens_output"] or 0) + (r["tokens_reasoning"] or 0),
                      "subagents": kids.get(r["id"], 0)} for r in rows}


def turns(session_ids, db=None):
    """{session_id: (when its last turn began, when it ended, when it last did something)} in ms, 0 for never. OpenCode writes this
    down itself since 2.5; empty for one that doesn't."""
    ids = [s for s in session_ids if s]
    db = db or find_db()
    if not ids or not db:
        return {}
    try:
        con = _open(db)
        try:
            rows = _query(con, f"select id,time_busy,time_idle,time_updated from {{t}} where id in ({','.join('?' * len(ids))})", ids)
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    return {r["id"]: (r["time_busy"] or 0, r["time_idle"] or 0, r["time_updated"] or 0) for r in rows if r["time_busy"] or r["time_idle"]}


def pane_sessions(panes, db=None):
    """{pane_id: OpenCode session id} for OpenCode panes on this computer.

    herdr supplies `agent_session` for some agents but not always for OpenCode. When it is missing, the pane's
    `OC | <title>` names a top-level session in the pane's folder (OpenCode cuts a long title off). Where the title names
    none, the folder has to have just one session that can be meant. Read-only; never guesses, not across folders and not
    for the newest one, and never gives two panes the same session. Give it every OpenCode pane, not only the one you want:
    otherwise it can't know that a chat belongs to another.
    """
    panes = [p for p in (panes or []) if isinstance(p, dict) and p.get("pane_id")]
    out = {}
    for p in panes:
        sid = (p.get("agent_session") or {}).get("value")
        if sid and p.get("agent") == "opencode":
            out[p["pane_id"]] = sid
    todo = [p for p in panes if p.get("agent") == "opencode" and p["pane_id"] not in out]
    if not todo:
        return out
    db = db or find_db()
    if not db or not Path(db).exists():
        return out
    taken = {(p.get("agent_session") or {}).get("value") for p in panes} | set(out.values())
    try:
        con = _open(db)
        try:
            cols = "id,parent_id,directory,title,time_updated,time_archived"

            everything = _query(con, f"select {cols} from {{t}} where parent_id is null and time_archived is null order by time_updated desc limit 5000", ())
            in_folder, left = {}, []
            for r in everything:
                if r["directory"]:
                    in_folder.setdefault(os.path.realpath(r["directory"]), []).append(r)
            shows = {}
            for p in todo:
                rows = in_folder.get(os.path.realpath(str(p.get("cwd") or "") or "/nowhere"), [])
                title = str(p.get("terminal_title_stripped") or p.get("terminal_title") or "").strip()
                title = re.sub(r"^OC\s*\|\s*", "", title).strip()
                cut = title[:-3] if title.endswith("...") and len(title) >= 40 else None
                shows[p["pane_id"]] = rows, [r for r in rows if title and (r["title"] == title or (cut and str(r["title"] or "").startswith(cut)))]
            for p in todo:                               # the titles first, for all of them
                named = [r for r in shows[p["pane_id"]][1] if r["id"] not in taken]
                if len(named) == 1:
                    out[p["pane_id"]] = named[0]["id"]
                    taken.add(named[0]["id"])
                elif not shows[p["pane_id"]][1]:
                    left.append(p)
            for p in left:                               # no title to go by: only when nothing else can be meant
                rows = shows[p["pane_id"]][0]
                same = [q for q in left if os.path.realpath(str(q.get("cwd") or "")) == os.path.realpath(str(p.get("cwd") or ""))]
                if len(rows) == 1 and len(same) == 1 and rows[0]["id"] not in taken:
                    out[p["pane_id"]] = rows[0]["id"]
                    taken.add(rows[0]["id"])
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        pass
    return out


def discover(mapped_session_ids=(), db=None, now_ms=None, tuis=None, servers=None):
    """OpenCode sessions that herdr does not already track: running terminal UIs, plus (when an `opencode serve` is running)
    top-level sessions active in the last 30 minutes. Each: id, pid, session, title, cwd, model, tokens, updated, status."""
    tuis = live_tuis() if tuis is None else tuis
    # herdr's own panes are ground truth for what is already tracked: a session behind a pane is never also reported by the
    # serve branch. Their --session ids when present, and always their folders (some installs report neither id nor flag,
    # and herdr's snapshot can lag a brand-new pane by a push or two)
    pane_dirs = {t["cwd"] for t in tuis if t["under_herdr"]}
    mapped_session_ids = set(mapped_session_ids) | {t["session"] for t in tuis if t["under_herdr"] and t["session"]}
    tuis = [t for t in tuis if not t["under_herdr"] and t["session"] not in mapped_session_ids]
    servers = live_servers() if servers is None else servers
    if not tuis and not servers:
        return []
    db = db or find_db()
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    by_id, by_dir, recent = {}, {}, []
    if db:
        try:
            con = _open(db)
            try:
                for t in tuis:
                    if t["session"]:
                        for r in _query(con, f"select {COLS} from {{t}} where id=?", (t["session"],)):
                            by_id[t["session"]] = r
                    elif t["cwd"] not in by_dir:
                        by_dir[t["cwd"]] = _query(con, f"select {COLS} from {{t}} where directory=? and parent_id is null and time_archived is null "
                                                       "order by time_updated desc limit 8", (t["cwd"],))[:8]
                if servers:
                    recent = _query(con, f"select {COLS},directory from {{t}} where parent_id is null and time_archived is null and time_updated > ? "
                                         "order by time_updated desc limit 10", (now_ms - RECENT_WINDOW_S * 1000,))[:10]
            finally:
                con.close()
        except sqlite3.Error:
            by_id, by_dir, recent = {}, {}, []
    mapped, taken, out = set(mapped_session_ids), set(), []
    for t in sorted(tuis, key=lambda t: t["pid"]):
        sess = by_id.get(t["session"]) or next((s for s in by_dir.get(t["cwd"], []) if s["id"] not in mapped and s["id"] not in taken), None)
        if sess:
            taken.add(sess["id"])
        updated = sess["time_updated"] if sess else None
        out.append({
            "id": f"oc:{t['pid']}", "pid": t["pid"], "session": sess["id"] if sess else None, "cwd": t["cwd"],
            "title": (sess["title"] if sess else None) or "(new session)", "model": _model(sess["model"]) if sess else None,
            "tokens": ((sess["tokens_input"] or 0) + (sess["tokens_output"] or 0) + (sess["tokens_reasoning"] or 0)) if sess else 0,
            "updated": updated, "status": "working" if updated and now_ms - updated < WORKING_WITHIN_S * 1000 else "idle",
        })
    for s in recent:                                 # sessions hosted by `opencode serve`: no terminal to find, so go by recent activity
        if s["id"] in mapped or s["id"] in taken or any(s["id"] == t["session"] for t in tuis):
            continue
        if (s["directory"] or "") in pane_dirs:      # a herdr pane is running opencode in that very folder: its session, not a discovery
            continue
        out.append({
            "id": f"oc:s{s['id'][-8:]}", "pid": servers[0], "session": s["id"], "cwd": s["directory"] or "",
            "title": s["title"] or "(untitled session)", "model": _model(s["model"]),
            "tokens": (s["tokens_input"] or 0) + (s["tokens_output"] or 0) + (s["tokens_reasoning"] or 0),
            "updated": s["time_updated"], "status": "working" if now_ms - s["time_updated"] < WORKING_WITHIN_S * 1000 else "idle",
        })
    return out


def _tool_label(state):
    """A short label for a tool call: its title, or its main input. Never its output."""
    if not isinstance(state, dict):
        return ""
    inp = state.get("input") if isinstance(state.get("input"), dict) else {}
    pick = state.get("title") or next((inp[k] for k in ("filePath", "path", "command", "pattern", "url", "query", "description") if isinstance(inp.get(k), str)), "")
    return " ".join(str(pick).split())[:140]


def _blocks(row_type, raw):
    """Content blocks [{t: text|reasoning|tool, ...}] of one stored message, for both OpenCode layouts. Unknown shapes give []."""
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return []
    out = []
    for b in (d.get("content") if isinstance(d, dict) and isinstance(d.get("content"), list) else []):
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t in ("text", "reasoning") and isinstance(b.get("text"), str) and b["text"].strip():
            out.append({"t": t, "text": b["text"].strip()})
        elif t == "tool":
            st = b.get("state") if isinstance(b.get("state"), dict) else {}
            out.append({"t": "tool", "name": str(b.get("name") or b.get("tool") or "tool")[:40], "summary": _tool_label(st), "status": str(st.get("status") or "")[:20]})
    return out


def _child_activity(con, sid, per=10):
    """What one subagent session has been doing: its task, its newest text and thought, and its last few tool calls."""
    have = {r[0] for r in con.execute("select name from sqlite_master where type='table' and name in ('session_message','message','part')")}
    task, blocks = "", []
    if "session_message" in have:
        first = con.execute("select data from session_message where session_id=? and type='user' order by seq asc limit 1", (sid,)).fetchone()
        if first:
            try:
                d = json.loads(first[0])
                task = next((b.get("text", "") for b in (d.get("content") or []) if isinstance(b, dict) and b.get("type") == "text"), "") if isinstance(d, dict) else ""
            except (TypeError, ValueError):
                pass
        for r in reversed(con.execute("select type,data from session_message where session_id=? and type='assistant' order by seq desc limit ?", (sid, per)).fetchall()):
            blocks += _blocks(r[0], r[1])
    elif "message" in have and "part" in have:
        for m in con.execute("select id,data from message where session_id=? order by time_created asc, id asc limit 3", (sid,)):
            try:
                if json.loads(m[1]).get("role") != "user":
                    continue
            except (TypeError, ValueError, AttributeError):
                continue
            for p in con.execute("select data from part where message_id=? order by time_created, id", (m[0],)):
                try:
                    d = json.loads(p[0])
                except (TypeError, ValueError):
                    continue
                if d.get("type") == "text" and isinstance(d.get("text"), str):
                    task = d["text"].strip()
                    break
            if task:
                break
        msgs = con.execute("select id,data from message where session_id=? order by time_created desc, id desc limit ?", (sid, per)).fetchall()
        for m in reversed(msgs):
            try:
                if json.loads(m[1]).get("role") != "assistant":
                    continue
            except (TypeError, ValueError, AttributeError):
                continue
            for p in con.execute("select data from part where message_id=? order by time_created, id", (m[0],)):
                try:
                    d = json.loads(p[0])
                except (TypeError, ValueError):
                    continue
                if d.get("type") in ("text", "reasoning") and isinstance(d.get("text"), str) and d["text"].strip():
                    blocks.append({"t": d["type"], "text": d["text"].strip()})
                elif d.get("type") == "tool":
                    st = d.get("state") if isinstance(d.get("state"), dict) else {}
                    blocks.append({"t": "tool", "name": str(d.get("tool") or "tool")[:40], "summary": _tool_label(st), "status": str(st.get("status") or "")[:20]})
    text = next((b["text"] for b in reversed(blocks) if b["t"] == "text"), "")
    thought = next((b["text"] for b in reversed(blocks) if b["t"] == "reasoning"), "")
    tools = [{k: b[k] for k in ("name", "summary", "status")} for b in blocks if b["t"] == "tool"][-6:]
    return {"task": task[:300], "text": text[-500:], "thought": thought[-260:], "tools": tools}


def subagents(session_id, db=None, now_ms=None, limit=10):
    """The subagents (child sessions) of one OpenCode session and what each is doing right now. Read-only; {"children": []} when unavailable.
    Each child: id, title, model, updated (ms), working (updated within 45 s), task, text, thought, tools. Tool output is never read."""
    db = db or find_db()
    if not db or not session_id:
        return {"children": []}
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    try:
        con = _open(db)
        try:
            kids = _query(con, "select id,title,model,time_updated from {t} where parent_id=? order by time_updated desc limit " + str(int(limit)), [session_id])
            out = []
            for k in kids[:limit]:
                a = _child_activity(con, k["id"])
                out.append({"id": k["id"], "title": (k["title"] or "")[:120], "model": _model(k["model"]), "updated": k["time_updated"],
                            "working": bool(k["time_updated"] and now_ms - k["time_updated"] < WORKING_WITHIN_S * 1000), **a})
        finally:
            con.close()
    except sqlite3.Error:
        return {"children": []}
    return {"children": out, "now": now_ms}


def _conv_item(d):
    """One message block/part as a chat item, or None. Text is redacted; tool output is never included."""
    if not isinstance(d, dict):
        return None
    t = d.get("type")
    if t == "text" and isinstance(d.get("text"), str) and d["text"].strip():
        return {"t": "text", "text": transcripts.redact(d["text"].strip())[:20000]}
    if t == "reasoning" and isinstance(d.get("text"), str) and d["text"].strip():
        return {"t": "reasoning", "text": transcripts.redact(d["text"].strip())[:1500]}
    if t == "tool":
        return {"t": "tool", "name": str(d.get("tool") or d.get("name") or "tool")[:40],
                "summary": transcripts.redact(_tool_label(d.get("state")))[:160], **_whole(d.get("state")), **_ended(d.get("state"))}
    if t == "patch":
        files = [os.path.basename(f) for f in (d.get("files") or []) if isinstance(f, str)]
        return {"t": "patch", "files": files[:8], "n": len(files)}
    return None


def _whole(st):
    """See transcripts._whole. OpenCode often labels a step with its title, and then the label isn't the command."""
    inp = st.get("input") if isinstance(st, dict) and isinstance(st.get("input"), dict) else {}
    c = inp.get("command")
    return {"whole": True} if isinstance(c, str) and "\n" not in c.strip() and len(c) < 140 and _tool_label(st) == " ".join(c.split()) else {}


def _ended(st):
    """{"bad": whether a step failed}, or nothing when that isn't known."""
    st = st if isinstance(st, dict) else {}
    code = (st.get("metadata") or {}).get("exit") if isinstance(st.get("metadata"), dict) else None
    return {"bad": True} if st.get("status") == "error" else {"bad": code != 0} if isinstance(code, int) else {}


def _conv_model(md):
    m = md.get("modelID")
    if isinstance(m, str) and m:
        return m
    m = md.get("model")
    if isinstance(m, str):
        return m or None
    if isinstance(m, dict):
        return m.get("modelID") or m.get("id")
    return None


def _conv_message(mid, time_created, raw_data, raw_parts, role=None):
    """One stored message as {id, role, time, completed, model, items}, or None when it has no readable content."""
    try:
        md = json.loads(raw_data)
    except (TypeError, ValueError):
        return None
    if not isinstance(md, dict):
        return None
    role = role or ("user" if md.get("role") == "user" else "assistant")
    items = []
    for raw in raw_parts or []:
        try:
            d = json.loads(raw)
        except (TypeError, ValueError):
            continue
        item = _conv_item(d)
        if item:
            items.append(item)
    if not items:                       # newer OpenCode stores a user's words in the message row itself (no parts)
        text = md.get("text")
        if isinstance(text, str) and text.strip():
            item = _conv_item({"type": "text", "text": text})
            if item:
                items.append(item)
        elif isinstance(md.get("content"), list):
            items = [x for x in (_conv_item(b) for b in md["content"]) if x]
    if not items:
        return None
    tm = md.get("time") if isinstance(md.get("time"), dict) else {}
    return {"id": mid, "role": role, "time": time_created, "completed": tm.get("completed"),
            "model": _conv_model(md), "items": items}


def _taken_back(con, session_id, table):
    """When the first message was sent that /undo took back, or None. OpenCode drops them for good with the next message."""
    try:
        r = next(iter(_query(con, "select id,revert,time_updated from {t} where id=?", (session_id,))), None)
        first = json.loads(r["revert"])["messageID"] if r and r["revert"] else None
        row = con.execute(f"select time_created from {table} where id=?", (first,)).fetchone() if first else None
        return row[0] if row else None
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        return None


TURN_ROWS, PAGE_CHARS = 400, 48000


def _fit_page(msgs, cut=False, budget=PAGE_CHARS):
    """The same messages in less room: the oldest thinking goes first, then the oldest step labels, then long answers get
    shorter. What the person wrote always stays, and a line says how many steps are left out.
    `cut`: the answer had more messages than were read."""
    size = [len(json.dumps(m)) for m in msgs]
    left, total = 0, sum(size)
    for kinds in (("reasoning",), ("tool", "patch")):
        for i, m in enumerate(msgs):
            if total <= budget:
                break
            if m["role"] == "user":
                continue
            keep = [x for x in m["items"] if x["t"] not in kinds]
            if len(keep) != len(m["items"]):
                left += sum(x["t"] == "tool" for x in m["items"]) if "tool" in kinds else 0
                msgs[i] = {**m, "items": keep}
                n = len(json.dumps(msgs[i])) if keep else 0
                total, size[i] = total - size[i] + n, n
    for i, m in enumerate(msgs):
        if total <= budget:
            break
        if m["role"] != "user" and any(len(x.get("text") or "") > 2000 for x in m["items"]):
            msgs[i] = {**m, "items": [{**x, "text": x["text"][:2000] + "…"} if len(x.get("text") or "") > 2000 else x for x in m["items"]]}
            n = len(json.dumps(msgs[i]))
            total, size[i] = total - size[i] + n, n
    i = next((i for i, m in enumerate(msgs) if m["role"] != "user"), None)
    if (left or cut) and i is not None:       # said where the first of them was
        many = f"{'more than ' if cut else ''}{left}" if left else "some"
        msgs[i] = {**msgs[i], "items": [{"t": "tool", "name": "steps", "summary": f"{many} earlier steps are not shown here"}, *msgs[i]["items"]]}
    return [m for m in msgs if m["items"]]


def conversation(session_id, before=None, limit=30, db=None, turn=False):
    """One page of a session's conversation from OpenCode's database, oldest to newest.

    Read-only. Reads the newer unified `session_message`/`session_part` layout when present, falling back to the
    older `message`/`part` tables (and to `part` for old sessions whose rows were copied into `session_message`).
    Returns text, reasoning, and tool-call labels; never tool output. {} if unavailable.

    OpenCode stores every step of an answer as a message of its own, so a page can be all steps. With `turn`, such a
    page reaches back to what the person asked, and is kept small enough to send (see _fit_page).
    """
    limit = max(1, min(int(limit), 100))
    db = db or find_db()
    if not db or not Path(db).exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.5)
        con.row_factory = sqlite3.Row
        try:
            have = {r[0] for r in con.execute("select name from sqlite_master where type='table' "
                                              "and name in ('message','part','session_message','session_part')")}
            cols = {r[1] for r in con.execute("pragma table_info(session_message)")} if "session_message" in have else set()
            new_schema = {"id", "type", "time_created", "data"} <= cols
            where, args = " and time_created<?" if before else "", [session_id] + ([int(before)] if before else [])

            def rows(more_where, more_args, n):
                """Newest first."""
                src = ("select id,type,time_created,data from session_message where session_id=? and type in ('user','assistant')" if new_schema
                       else "select id,time_created,data from message where session_id=?")
                return con.execute(src + more_where + " order by time_created desc, id desc limit ?", [*more_args, n]).fetchall()

            def read(found):
                """The messages in these rows that have something to read, oldest first."""
                parts, ids = {}, [m["id"] for m in found]
                for table, order in (("session_part", "ordinal, time_created"), ("part", "time_created, id")):
                    missing = [mid for mid in ids if mid not in parts]
                    if not missing or table not in have:
                        continue
                    q = ",".join("?" * len(missing))
                    try:
                        for p in con.execute(f"select message_id,data from {table} where message_id in ({q}) order by {order}", missing):
                            parts.setdefault(p["message_id"], []).append(p["data"])
                    except sqlite3.Error:
                        if table == "part":
                            raise
                got = [_conv_message(m["id"], m["time_created"], m["data"], parts.get(m["id"], []),
                                     role=("user" if m["type"] == "user" else "assistant") if new_schema else None) for m in reversed(found)]
                return [m for m in got if m]

            try:
                msgs = rows(where, args, limit + 1) if new_schema else None
            except sqlite3.Error:
                msgs = None
            if msgs is None:
                new_schema = False
                if "message" not in have:
                    return {}
                msgs = rows(where, args, limit + 1)
            more, cut = len(msgs) > limit, False
            msgs = msgs[:limit]
            out = read(msgs)
            if turn and more and not any(m["role"] == "user" for m in out):
                asked = " and type='user'" if new_schema else " and data like '%\"role\"%\"user\"%'"
                for ask in rows(" and time_created<=?" + asked, [session_id, msgs[-1]["time_created"]], 20):
                    said = [m for m in read([ask]) if m["role"] == "user"]
                    if said:                                                                 # not one that only carries a note of OpenCode's own
                        msgs = rows(where + " and time_created>?", [*args, ask["time_created"]], TURN_ROWS + 1)
                        cut, msgs = len(msgs) > TURN_ROWS, msgs[:TURN_ROWS]
                        out = said + read(msgs)
                        more = bool(rows(" and time_created<?", [session_id, ask["time_created"]], 1))
                        break
            taken_back = _taken_back(con, session_id, "session_message" if new_schema else "message")
            if new_schema:
                total = con.execute("select count(*) from session_message where session_id=? and type in ('user','assistant')",
                                    [session_id]).fetchone()[0]
            else:
                total = con.execute("select count(*) from message where session_id=?", [session_id]).fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    if turn:
        out = _fit_page(out, cut)
    out = [{**m, "undone": True} if taken_back and m["time"] >= taken_back else m for m in out]
    return {"session": session_id, "messages": out, "more": more, "oldest": out[0]["time"] if out else None, "total": total}
