"""Machine beacon: collects this computer's herdr agents so a God View hub can show them. Standard library only.

Run `godctl beacon` on every other machine. It pushes read-only status (agent, state, folder, title, the
last few output lines) with a push-only key. Nothing here can control an agent.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time

import agentcmds
import agents
import diskstats
import ending
import ghwork
import gitview
import limits
import pictures
import chatsearch
import checkback
import homecheck
import hwstats
import asks
import herdr_cli
import opencode_scan
import otherchats
import othersigns
import transcripts
import previews
import pulls
import projects
import files
import groups
import servicestatus
import sites
import undo
import wtsetup
import computers
import prompts
import chatmodel
import running
import toolinfo

STATUSES = {"working", "blocked", "idle", "done", "unknown"}
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
ID_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,32}$")
NOISE = re.compile(r"Jump to latest|Instructions updated|ctrl\+p|^[│┃╹▀█▄\s]+$")


def _herdr(*args, timeout=10):
    try:
        p = herdr_cli.run(*args, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


CLI_WORDS = {"server", "api", "config", "channel", "workspace", "worktree", "tab", "notification", "agent", "pane", "integration", "machine", "completion", "update", "help"}


def _is_window(argv):
    """True if this `herdr ...` command line is a terminal window showing herdr (as opposed to the background server or a one-off CLI command)."""
    rest = list(argv[1:])
    while rest and rest[0].startswith("-"):
        if rest[0] == "--remote":
            return True
        if rest[0] == "--machine":
            return False                                   # `herdr --machine X <command>` runs a command; it is not a window
        rest = rest[2:] if rest[0] in ("--session", "-s") else rest[1:]
    if not rest:
        return True
    return rest[0] == "session" and len(rest) > 1 and rest[1] == "attach"


def herdr_windows(ps_lines=None):
    """How many terminal windows are attached to herdr on this computer. 0 means its agents are running with nothing on screen."""
    if ps_lines is None:
        try:
            ps_lines = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, timeout=5).stdout.splitlines()
        except (OSError, subprocess.TimeoutExpired):
            return None
    n = 0
    for ln in ps_lines:
        argv = ln.split()
        if argv and os.path.basename(argv[0]) == "herdr" and _is_window(argv):
            n += 1
    return n


def snapshot_from_herdr():
    out = _herdr("api", "snapshot")
    try:
        snap = json.loads(out)["result"]["snapshot"]
    except (TypeError, ValueError, KeyError):
        return None
    transcripts.codex_names(snap.get("panes") or [])
    return mark_waiting(snap)


_WAITS = {}                                         # pane -> (what was looked at, whether it is a question)


_TURNS = {}                                         # pane -> what is known of its OpenCode turns, see mark_opencode
OPENCODE_BUSY_RE = re.compile(r"\besc (?:again to )?interrupt\b")
SHOWN_S = 3                                         # a turn shorter than the time between two looks still counts as one
STALE_TURN_S = 600


def _opencode_turns(panes):
    mine = opencode_scan.pane_sessions(panes)
    known = opencode_scan.turns(mine.values())
    return {pid: known[sid] for pid, sid in mine.items() if sid in known}


def mark_opencode(snap, read, now, turns=None):
    """herdr tells a working OpenCode by its screen, and doesn't know the words of 2.5 ("[⋯] esc interrupt"): it stayed idle all
    along, so nobody was told when it finished. OpenCode writes down when a turn begins and ends; one that doesn't is known by its screen."""
    panes = [p for p in snap.get("panes") or [] if p.get("agent") == "opencode" and p.get("pane_id")]
    for gone in set(_TURNS) - {p["pane_id"] for p in panes}:
        del _TURNS[gone]
    if not panes:
        return
    try:
        its = (turns or _opencode_turns)(panes)
    except Exception:                                           # a bonus: herdr's own word stands
        its = {}
    new = {}

    def busy_screen(pid, st):
        if st.get("look", (None,))[0] != int(now // 4):
            st["look"] = (int(now // 4), any(OPENCODE_BUSY_RE.search(l) for l in [x for x in (read(pid) or "").splitlines() if x.strip()][-4:]))
        return st["look"][1]
    for p in panes:
        pid, said, t = p["pane_id"], p.get("agent_status"), its.get(p["pane_id"])
        st = _TURNS.setdefault(pid, {"ended": t[1] if t else 0, "until": 0, "ready": False, "busy": False})
        if said == "blocked":
            st["busy"] = True
            continue
        if t:
            busy = t[0] > t[1] and (now * 1000 - max(t[0], t[2]) < STALE_TURN_S * 1000 or busy_screen(pid, st))      # one that was killed never wrote an end
            if t[1] > st["ended"]:
                if not st["busy"] and not busy:                 # it began and ended between two looks
                    st["until"] = now + SHOWN_S
                st["ended"], st["ready"] = t[1], True
            busy = busy or now < st["until"]
        else:
            busy = said == "working" or busy_screen(pid, st)
            st["ready"] = st["ready"] or (st["busy"] and not busy)
        st["busy"] = busy
        if busy:
            new[pid] = "working"
        elif said != "done":
            st["ready"] = st["ready"] and not p.get("focused")  # like herdr: ready until it is looked at there
            new[pid] = "done" if st["ready"] else "idle"
    for p in [*panes, *(snap.get("agents") or [])]:
        if p.get("pane_id") in new:
            p["agent_status"] = new[p["pane_id"]]


def mark_waiting(snap, read=None, now=None):
    """herdr calls a Claude idle while it shows a question where several answers may be picked, so nobody heard of it, and a message
    sent then would land in the question. Idle ones are looked at, an open question each time, others only when something moved or a few seconds went by."""
    read = read or (lambda pid: _herdr("pane", "read", pid, "--source", "visible", "--lines", "60", timeout=8))
    now = now if now is not None else time.time()
    mark_opencode(snap, read, now)
    try:
        was = {p.get("pane_id"): p.get("agent_status") for p in snap.get("panes") or []}
        transcripts.claude_on_screen(snap.get("panes") or [], read)
        now_is = {p["pane_id"]: p["agent_status"] for p in snap.get("panes") or [] if p.get("agent_status") != was.get(p.get("pane_id"))}
        for a in snap.get("agents") or [] if now_is else ():
            a["agent_status"] = now_is.get(a.get("pane_id"), a.get("agent_status"))
    except Exception:                                           # herdr's own word stands
        pass
    try:
        otherchats.on_screen(otherchats.pi_id(snap.get("panes") or []), lambda pane: _pane_procs(pane)["pids"])
    except Exception:                                           # no chat is shown then
        pass
    try:
        othersigns.mark(snap, read, now)
    except Exception:                                           # herdr's own word stands
        pass
    waiting = set()
    for p in snap.get("panes") or []:
        pid = p.get("pane_id")
        if p.get("agent") != "claude" or p.get("agent_status") not in ("idle", "done"):
            continue
        key = (p.get("revision"), p.get("agent_status"), int(now // 6))
        if _WAITS.get(pid, (None,))[0] != key or _WAITS[pid][1]:                 # an open question is looked at each time: answered, it is over at once
            _WAITS[pid] = (key, prompts.waits(read(pid)))
        if _WAITS[pid][1]:
            waiting.add(pid)
    for p in [*(snap.get("panes") or []), *(snap.get("agents") or [])] if waiting else ():
        if p.get("pane_id") in waiting:
            p["agent_status"] = "blocked"
    return snap


def read_pane(pane_id):
    return _herdr("pane", "read", pane_id, "--source", "recent-unwrapped", "--lines", "40", timeout=8)


SCREEN_LINES = 14                                  # what the wall view shows per terminal


def tail_lines(text, n=3):
    return [ln.strip()[:200] for ln in (text or "").splitlines() if ln.strip() and not NOISE.search(ln)][-n:]


def _addr(st, now):
    """This computer's Tailscale address, looked up at most every 10 minutes: the hub uses it to tell a silent reporter from an unreachable computer."""
    c = st.get("addr")
    if c and now - c[0] < 600:
        return c[1]
    try:
        a = previews.tailscale_ip() or ""
    except Exception:
        a = ""
    st["addr"] = (now, a)
    return a


_PREVIEWS = {"obj": None, "resumed": False}


def _previews():
    if _PREVIEWS["obj"] is None:
        _PREVIEWS["obj"] = previews.Previews()
    return _PREVIEWS["obj"]


def _previews_report(st, now):
    """Status of this computer's previews (empty if none are set up), refreshed at most every 8 s."""
    c = st.get("previews")
    if c and now - c[0] < 8:
        return c[1]
    try:
        pv = _previews()
        pv.resume()                                                   # reopen the tailnet door of any preview that is running but has none (a restarted reporter, or one started from the command line)
        rows = pv.status()
    except Exception:                                                 # a preview problem must never stop status reports
        rows = []
    st["previews"] = (now, rows)
    return rows


def _scan():
    import opencode_scan
    return opencode_scan


def _tools(st, now):
    """Which coding tools this computer has and their models, refreshed every 10 minutes in the background."""
    import threading
    c = st.get("tools")
    if (not c or now - c[0] >= 600) and not st.get("tools_busy"):
        st["tools_busy"] = True

        def work():
            try:
                data = toolinfo.detect()
            except Exception:
                data = None
            st["tools"] = (time.time(), data)
            st["tools_busy"] = False
        threading.Thread(target=work, daemon=True).start()
    return (st.get("tools") or (0, None))[1]


def _usage_other(st, now):
    """Claude Code and Codex token usage on this computer (read from their own session records), recomputed at most once a minute in the background."""
    import threading
    c = st.get("usage_other")
    if (not c or now - c[0] >= 60) and not st.get("usage_other_busy"):
        st["usage_other_busy"] = True

        def work():
            try:
                import toolusage
                data = toolusage.summarize() or None
            except Exception:
                data = None
            st["usage_other"] = (time.time(), data)
            st["usage_other_busy"] = False
        threading.Thread(target=work, daemon=True).start()
    return (st.get("usage_other") or (0, None))[1]


def _hw(st, now):
    """Hardware stats (CPU, GPU, memory, loaded models), refreshed every 5 s in the background (top samples for a second)."""
    import threading
    c = st.get("hw")
    if (not c or now - c[0] >= 5) and not st.get("hw_busy"):
        st["hw_busy"] = True

        def work():
            try:
                data = hwstats.collect()
            except Exception:
                data = None
            st["hw"] = (time.time(), data)
            st["hw_busy"] = False
        threading.Thread(target=work, daemon=True).start()
    return (st.get("hw") or (0, None))[1]


def _disks(st, now):
    """Drive/pool stats (the storage rack): which pool is working and per-disk read/write, refreshed every 3 s in the
    background. None on a box with no rack, so the hub never renders an empty one."""
    import threading
    c = st.get("disks")
    if (not c or now - c[0] >= 3) and not st.get("disks_busy"):
        st["disks_busy"] = True

        def work():
            try:
                data = diskstats.collect()
            except Exception:
                data = None
            st["disks"] = (time.time(), data)
            st["disks_busy"] = False
        threading.Thread(target=work, daemon=True).start()
    return (st.get("disks") or (0, None))[1]


def _usage(st, now):
    """OpenCode token usage on this computer, recomputed at most once a minute (it reads the whole message history)."""
    import threading
    c = st.get("usage")
    if (not c or now - c[0] >= 60) and not st.get("usage_busy"):
        st["usage_busy"] = True

        def work():                                         # in the background: reading the whole history takes a few seconds
            try:
                data = _scan().usage_summary()
            except Exception:
                data = None
            st["usage"] = (time.time(), data)
            st["usage_busy"] = False
        threading.Thread(target=work, daemon=True).start()
    return (st.get("usage") or (0, None))[1]


def known_dirs():
    """Folders OpenCode, Claude Code and Codex have been used in: where projects actually are, found without any configured folder."""
    import agent_scan
    out = []
    for fn in (lambda: _scan().known_dirs(), agent_scan.known_dirs):
        try:
            out += fn()
        except Exception:
            pass
    return list(dict.fromkeys(out))


def _all_past(exclude):
    """OpenCode, Claude Code and Codex sessions that are not running, newest first."""
    out = list(_scan().past_sessions(exclude))
    try:
        import toolusage
        out += toolusage.past_sessions(exclude)
    except Exception:
        pass
    return sorted(out, key=lambda x: -x.get("updated", 0))[:40]


def _all_terminals(mapped):
    """OpenCode, Claude Code and Codex terminals outside herdr. One tool failing never hides the others."""
    import agent_scan
    found = []
    for fn in (lambda: _scan().discover(mapped), agent_scan.discover):
        try:
            found += fn()
        except Exception:
            pass
    return found


def collect(machine, st, snapshot=None, reader=None, now=None, control=False, sessions=None, discovered=None, prompt_reader=None, past=None, create=False, pane_sessions=None):
    """Build the push payload. `st` is a dict the caller keeps between calls (state times, read cache).
    `sessions(ids)` -> OpenCode session info, `discovered(mapped_ids)` -> OpenCode TUIs outside herdr (both injectable for tests;
    by default they read this computer's OpenCode). Returns None if herdr cannot be reached."""
    now = now if now is not None else time.time()
    snap = snapshot if snapshot is not None else snapshot_from_herdr()
    if snap is None:
        if shutil.which("herdr"):
            return None                      # herdr is installed but not answering: do not report a false "no agents"
        snap = {"panes": [], "workspaces": [], "version": ""}     # no herdr here: still report OpenCode terminals and git
    reader = reader or read_pane
    snap_panes = snap.get("panes", [])
    try:
        mapped = (pane_sessions or (lambda ps: _scan().pane_sessions(ps)))(
            [p for p in snap_panes if p.get("agent") == "opencode"])
    except Exception:                       # OpenCode data is a bonus: never let it stop status reporting
        mapped = {}
    pane_sid = lambda p: (p.get("agent_session") or {}).get("value") or mapped.get(p.get("pane_id"))   # noqa: E731
    sess_ids = [pane_sid(p) for p in snap_panes]
    try:
        info = (sessions or (lambda ids: _scan().session_info(ids)))(sess_ids)
        found = (discovered or _all_terminals)([s for s in sess_ids if s])
    except Exception:                       # OpenCode data is a bonus: never let it stop status reporting
        info, found = {}, []
    try:                                                    # sessions that are no longer running anywhere (resume candidates)
        past_list = (past or _all_past)([s for s in sess_ids if s] + [d.get("session") for d in found if d.get("session")])[:40]
    except Exception:
        past_list = []
    since, cache = st.setdefault("since", {}), st.setdefault("lines", {})
    panes, seen = [], set()
    busy = st.setdefault("running", running.Watch()).look({p["pane_id"]: (p.get("agent"), pane_sid(p), p.get("cwd") or "") for p in snap.get("panes", []) if p.get("pane_id")},
                                                          helpers=opencode_scan.subagents)
    models = st.setdefault("models", chatmodel.Watch()).look({p["pane_id"]: (p.get("agent"), pane_sid(p), p.get("cwd") or "") for p in snap.get("panes", []) if p.get("pane_id")})
    for p in snap.get("panes", []):
        pid = p.get("pane_id")
        if not pid or p.get("restore_error"):
            continue
        status = p.get("agent_status") if p.get("agent_status") in STATUSES else "unknown"
        if pid not in since or since[pid][0] != status:
            since[pid] = (status, now)
        key = screen_key(p, status, now)
        if pid not in cache or cache[pid][0] != key:
            txt = reader(pid)
            cache[pid] = (key, tail_lines(txt), tail_lines(txt, SCREEN_LINES))
        seen.add(pid)
        pane = {"pane_id": pid, "workspace_id": p.get("workspace_id") or "", "agent": p.get("agent") or "shell",
                "agent_status": status, "cwd": p.get("cwd") or "", "foreground_cwd": p.get("foreground_cwd") or p.get("cwd") or "",
                "title": (p.get("terminal_title_stripped") or p.get("terminal_title") or "")[:120],
                "since_s": int(now - since[pid][1]), "last_lines": cache[pid][1], "screen": cache[pid][2]}
        stop = plan_limit(p, status, cache[pid][2], since[pid][1], st)
        if stop:
            pane["limit"] = stop
        if p.get("agent") and p.get("cwd"):
            try:
                import gitview
                ch = gitview.changes_cached(p.get("cwd"), now)      # background, cached: never slows a report
            except Exception:
                ch = None
            if ch:
                pane["changes"] = ch
        main = groups.main_folder(p.get("cwd")) if p.get("agent") else ""
        if main:
            pane["main"] = main
        sid = pane_sid(p)
        if sid:
            pane["session_id"] = str(sid)[:80]        # survives the trip so the hub can tell a pane from its view-only twin
        if p.get("session_unclear"):
            pane["session_unclear"] = True            # which chat is on this screen can't be told: later tasks must wait
        if sid in info:
            pane["session"] = info[sid]
        if pid in busy:
            pane["running"] = busy[pid]
        if pid in models:
            pane["model"] = models[pid]
        pc = st.setdefault("prompts", {})
        if status != "blocked" or p.get("agent") not in agents.FULL:
            watch_asks(p, None)
            pc.pop(pid, None)                                    # a new wait must never show the last one's question; other tools' questions are never read
        else:                                                    # read the permission prompt here, where the screen is
            pkey = (key, int(now // PROMPT_REREAD_S))            # herdr's revision does not always move, so re-read a waiting screen every few seconds
            if pid not in pc or pc[pid][0] != pkey:
                try:
                    pc[pid] = (pkey, (prompt_reader or _prompt_of)(pid))
                except Exception:
                    pc[pid] = (pkey, None)
            if pc[pid][1]:
                pane["prompt"] = pc[pid][1]
                watch_asks(p, pc[pid][1])
        panes.append(pane)
    for gone in set(since) - seen:
        since.pop(gone, None)
        cache.pop(gone, None)
        st.get("prompts", {}).pop(gone, None)
    ws = [{"workspace_id": w["workspace_id"], "label": w.get("label") or w["workspace_id"], "number": w.get("number") or 99}
          for w in snap.get("workspaces", []) if w.get("workspace_id")]
    return {"machine": machine, "herdr_version": str(snap.get("version", ""))[:20], "panes": panes, "workspaces": ws,
            "build": computers.build(),
            "control": bool(control), "create": bool(create), "projects_home": projects.default_parent(os.path.expanduser("~")), "discovered": found, "windows": herdr_windows() if snap.get("panes") else None, "past": past_list,
            "usage": _usage(st, now), "usage_other": _usage_other(st, now), "tools": _tools(st, now), "previews": _previews_report(st, now), "services": (servicestatus.collect() + homecheck.WATCH.notes())[:servicestatus.MAX_NOTES], "addr": _addr(st, now), "hw": _hw(st, now), "disks": _disks(st, now)}


PROMPT_REREAD_S = 4


def screen_key(p, status, now):
    """While this stays the same, a pane's screen needn't be read again. herdr's revision alone won't do: some versions leave it at 0
    for good, and the first line of a turn ("1s, 18 tokens") then stood there until the turn was over."""
    if not p.get("agent"):
        return (int(now // 5),)                                  # a plain terminal's revision never moves
    return (p.get("revision"), status, int(now // (3 if status == "working" else 20)))


def _clean_session(s):
    if not isinstance(s, dict):
        return None
    try:
        return {"title": str(s.get("title") or "")[:120], "model": str(s.get("model") or "")[:60] or None,
                "tokens": max(0, int(s.get("tokens") or 0)), "updated": int(s.get("updated") or 0),
                "subagents": max(0, int(s.get("subagents") or 0))}
    except (TypeError, ValueError):
        return None


def run_steps(runner, pane, steps):
    """Answer a question: arrow keys, typed text, Enter, in order; stop at the first failure."""
    import time as _t
    res = None
    for kind, val in steps:
        ok, res = runner("pane", "send-keys", pane, *val) if kind == "keys" else runner("pane", "send-text", pane, val)
        if not ok:
            return ok, res
        _t.sleep(0.15)
    return True, res


def _clean_prompt(x):
    """A permission prompt reported by a reporter: validated so the hub never relays odd shapes to a person or a manager."""
    try:
        if not isinstance(x, dict) or not re.match(r"^[0-9a-f]{12}$", str(x["sig"])):
            return None
        sel = x.get("selected")
        out = {"summary": [str(t)[:600] for t in x["summary"][:12]], "options": [str(t)[:300] for t in x["options"][:9]],
               "selected": sel if isinstance(sel, int) and 0 <= sel < 9 else None, "sig": str(x["sig"]),
               "axis": x.get("axis") if x.get("axis") in ("v", "h") else "h", "agent": str(x.get("agent", ""))[:20]}
        if isinstance(x.get("labels"), list):
            out["labels"] = [str(t)[:300] for t in x["labels"][:9]]
        if x.get("kind") == "question":
            free = x.get("free")
            out.update(kind="question", descs=[str(t)[:600] for t in (x.get("descs") or [])[:9]],
                       free=free if isinstance(free, int) and 0 <= free < len(out["options"]) else None)
            out.update({k: True for k in ("multi", "tabs", "review", "done", "folded") if x.get(k) is True})
            if x.get("multi") is True:
                out["checked"] = [i for i in (x.get("checked") or [])[:9] if isinstance(i, int) and 0 <= i < len(out["options"])]
        return out
    except (KeyError, TypeError, AttributeError):
        return None


def _clean_past(items):
    out = []
    for x in (items or [])[:40]:
        try:
            if (x.get("tool") or "opencode") not in RESUME:             # only their own records can be carried on
                continue
            if not re.match(r"^(?:ses_[A-Za-z0-9]{6,40}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", str(x["id"])):
                continue
            out.append({"id": str(x["id"]), "title": str(x.get("title") or "")[:120], "cwd": str(x.get("cwd") or "")[:200],
                        "updated": max(0, int(x.get("updated") or 0)), "tokens": max(0, int(x.get("tokens") or 0)), "model": (str(x.get("model") or "")[:60] or None),
                        "tool": x.get("tool") or "opencode"})
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def _clean_usage(u):
    """Token usage pushed by a reporter, forced into plain bounded numbers."""
    try:
        n = lambda v: max(0, min(int(v or 0), 10**13))      # noqa: E731
        t = u["totals"]
        return {"skipped": n(u.get("skipped")), "totals": {k: n(t.get(k)) for k in ("sessions", "input", "output", "reasoning", "cache_read", "cache_write")}, "since": max(1, min(int(u.get("since") or 30), 400)),
                "days": [{"d": str(x["d"])[:10], "in": n(x.get("in")), "out": n(x.get("out")), "reason": n(x.get("reason")), "cache": n(x.get("cache")), "msgs": n(x.get("msgs"))}
                         for x in (u.get("days") or [])[:400] if re.match(r"^\d{4}-\d{2}-\d{2}$", str(x.get("d", "")))],
                "models": [{"model": str(x["model"])[:60], "tokens": n(x.get("tokens"))} for x in (u.get("models") or [])[:8]],
                "projects": [{"cwd": str(x["cwd"])[:200], "tokens": n(x.get("tokens"))} for x in (u.get("projects") or [])[:8]]}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _clean_usage_other(u):
    """Claude Code / Codex usage pushed by a reporter: only those two tools, each cleaned like OpenCode usage."""
    if not isinstance(u, dict):
        return None
    out = {k: _clean_usage(u[k]) for k in ("claude", "codex") if k in u}
    return {k: v for k, v in out.items() if v} or None


def fit_json(r, limit=56000):
    """JSON of a transcript read that fits in one reply: the oldest messages go first, then long texts are shortened. Never cut mid-JSON."""
    out = json.dumps(r)
    msgs = list(r.get("messages") or []) if isinstance(r, dict) else []
    while len(out) > limit and len(msgs) > 1:
        msgs = msgs[max(1, len(msgs) // 4):]
        out = json.dumps(dict(r, messages=msgs, more=True))
    if len(out) > limit and msgs:
        for m in msgs:
            for it in m.get("items") or []:
                if isinstance(it.get("text"), str):
                    it["text"] = it["text"][:2000]
        out = json.dumps(dict(r, messages=msgs, more=True))
    return out if len(out) <= limit else json.dumps({"error": "this transcript is too large to send", "tool": r.get("tool") if isinstance(r, dict) else None})


def _clean_changes(c):
    """A folder's change count pushed by a reporter: small numbers and short ids only."""
    if not isinstance(c, dict):
        return None
    try:
        n = lambda k: max(0, min(10 ** 9, int(c.get(k) or 0)))
        sig, head = str(c.get("sig") or "")[:12], str(c.get("head") or "")[:12]
        if not re.match(r"^[0-9a-f]*$", sig + head):
            return None
        return {"files": n("files"), "add": n("add"), "del": n("del"), "commits_today": n("commits_today"), "head": head, "sig": sig,
                "top": str(c.get("top") or "")[:200]}
    except (TypeError, ValueError):
        return None


def _clean_limit(x):
    t = x.get("until") if isinstance(x, dict) else None
    return {"until": float(t), "auto": x.get("auto") is True} if isinstance(t, (int, float)) and not isinstance(t, bool) and 0 < t < 1e11 else None


UNCLEAR = "It isn't clear which chat is open in that terminal, so none is shown."
WRONG_CHAT = "Not sent: another chat is open in that terminal now. Look at it first, then send again."
UNCLEAR_SEND = "Not sent: it isn't clear which chat is open in that terminal. Look at its screen."


def chat_on_screen(p, panes, home=None, db=None):
    """(session id or None, whether it can't be told) of the chat a pane shows. `panes`: every pane, because a chat belongs to one."""
    tool, sid = p.get("agent") or "", (p.get("agent_session") or {}).get("value")
    if sid or p.get("session_unclear"):
        return sid or None, not sid
    if tool == "claude":
        return transcripts.claude_pane_session(p.get("pane_id"), home), False
    if tool == "opencode":
        try:
            mine = [x for x in panes if x.get("agent") == "opencode"]
            return (opencode_scan.pane_sessions(mine, db=db) if db else _scan().pane_sessions(mine)).get(p.get("pane_id")), False
        except Exception:
            return None, False
    if tool == "codex":                                         # no name in its title yet: the one chat of its folder written since it was started
        cwd = p.get("cwd") or ""
        ids, some = transcripts.codex_since(cwd, _pane_began(p.get("pane_id")), home)
        alone = sum(x.get("agent") == "codex" and x.get("cwd") == cwd for x in panes) <= 1
        return (ids[0], False) if alone and len(ids) == 1 else (None, some)
    return None, False


def _pane_began(pane):
    """When the program in front of a pane was started, or None."""
    try:
        d = json.loads(_herdr("pane", "process-info", "--pane", pane, timeout=5))["result"]
        d = d.get("process_info") or d
        pid = int(d["foreground_processes"][0]["pid"])
        out = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        days, _, rest = out.rpartition("-")
        secs = 0
        for x in rest.split(":"):
            secs = secs * 60 + int(x)
        return time.time() - secs - int(days or 0) * 86400 - 2
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
        return None


def refuse_chat(p, panes, session, home=None, db=None):
    """Why a message meant for `session` may not be typed into this pane, or None. Nobody said which chat: nothing to check."""
    if not session:
        return None
    sid, _ = chat_on_screen(p or {}, panes, home, db)
    return None if sid == session else WRONG_CHAT if sid else UNCLEAR_SEND


def session_record(p, home=None):
    """The file a Claude or Codex pane keeps its conversation in, or None."""
    tool, sid, cwd = p.get("agent"), (p.get("agent_session") or {}).get("value"), p.get("cwd") or ""
    if tool == "claude":
        return None if p.get("session_unclear") else transcripts.claude_file(sid or transcripts.claude_pane_session(p.get("pane_id"), home), cwd, home)
    return transcripts.codex_file(sid, cwd, home) if tool == "codex" else None


def plan_limit(p, status, lines, since, st, home=None):
    """The plan limit a pane stopped at (limits.look), or None. The time on its screen counts from when that was said: the age
    of its record knows that better than this program, which may have started later."""
    if p.get("agent") not in ("claude", "codex") or status == "working" or not any("limit" in x for x in lines):
        return None
    seen, key = st.setdefault("limits", {}), (tuple(lines), since)
    hit = seen.get(p["pane_id"])
    if not hit or hit[0] != key:
        began = since
        try:
            f = session_record(p, home) if limits.until(lines, since) else None
            began = min(since, os.path.getmtime(f)) if f else since
        except Exception:
            pass
        hit = seen[p["pane_id"]] = (key, limits.look(lines, began))
    return hit[1]


CLEAN_WHY = {"v": ""}          # why the last clean_machine() refused a payload (sent back to the reporter, so mismatches are visible)


def _clean_home(x):
    return x if isinstance(x, str) and re.fullmatch(r"~(/[^/\0\n]{1,120}){1,8}", x) and ".." not in x.split("/") else "~/Projects"


def clean_machine(d):
    """Validate a payload pushed by another machine. Returns a cleaned dict or None."""
    try:
        if not NAME_RE.match(d["machine"]):
            return None
        panes = []
        for p in d["panes"][:100]:
            if not ID_RE.match(str(p["pane_id"])):
                continue
            panes.append({
                "pane_id": str(p["pane_id"]), "workspace_id": str(p.get("workspace_id", ""))[:32],
                "agent": str(p.get("agent", "shell"))[:20],
                "agent_status": p.get("agent_status") if p.get("agent_status") in STATUSES else "unknown",
                "cwd": str(p.get("cwd", ""))[:200], "foreground_cwd": str(p.get("foreground_cwd") or p.get("cwd") or "")[:200],
                "title": str(p.get("title", ""))[:120],
                "since_s": max(0, int(p.get("since_s", 0))),
                "last_lines": [str(x)[:200] for x in (p.get("last_lines") or [])[:3]],
                "screen": [str(x)[:200] for x in (p.get("screen") or [])[:SCREEN_LINES]]})
            if _clean_session(p.get("session")):
                panes[-1]["session"] = _clean_session(p["session"])
            if _clean_limit(p.get("limit")):
                panes[-1]["limit"] = _clean_limit(p["limit"])
            if running.clean(p.get("running")):
                panes[-1]["running"] = running.clean(p["running"])
            if chatmodel.clean(p.get("model")):
                panes[-1]["model"] = p["model"]
            sid = str(p.get("session_id") or "")[:80]
            if re.match(r"^[A-Za-z0-9_.:-]{1,80}$", sid):
                panes[-1]["session_id"] = sid
            if p.get("session_unclear") is True:
                panes[-1]["session_unclear"] = True
            if panes[-1]["agent"] in agents.FULL and _clean_prompt(p.get("prompt")):      # an older reporter reads every tool's screen
                panes[-1]["prompt"] = _clean_prompt(p["prompt"])
            if isinstance(p.get("main"), str) and p["main"].startswith("/") and p["main"].isprintable():
                panes[-1]["main"] = p["main"][:1000]                 # the checkout its git worktree belongs to
            if _clean_changes(p.get("changes")):
                panes[-1]["changes"] = _clean_changes(p["changes"])
        ws = [{"workspace_id": str(w["workspace_id"])[:32], "label": str(w.get("label", ""))[:60], "number": int(w.get("number", 99))}
              for w in (d.get("workspaces") or [])[:30]]
        disc = []
        for x in (d.get("discovered") or [])[:30]:
            if (x.get("tool") or "opencode") not in agents.FULL:
                continue
            s = _clean_session(x) or {}
            did = str(x.get("id") or "")
            if not re.match(r"^oc:[A-Za-z0-9_.:-]{1,40}$", did):
                did = "oc:" + str(int(x["pid"]))
            sid = str(x.get("session") or "")[:80]
            disc.append({"id": did, "pid": int(x.get("pid") or 0), "cwd": str(x.get("cwd", ""))[:200],
                         "tool": x.get("tool") or "opencode",
                         "status": x.get("status") if x.get("status") in ("working", "idle", "blocked") else "idle",
                         **({"session": sid} if re.match(r"^[A-Za-z0-9_.:-]{1,80}$", sid) else {}), **s})
        return {"machine": d["machine"], "herdr_version": str(d.get("herdr_version", ""))[:20], "panes": panes, "workspaces": ws,
                "build": computers.clean_build(d.get("build")),
                "control": bool(d.get("control")), "create": bool(d.get("create")), "projects_home": _clean_home(d.get("projects_home")), "discovered": disc,
                "windows": d["windows"] if isinstance(d.get("windows"), int) and 0 <= d["windows"] < 100 else None, "past": _clean_past(d.get("past")), "usage": _clean_usage(d.get("usage")), "usage_other": _clean_usage_other(d.get("usage_other")), "tools": toolinfo.clean(d.get("tools")) if d.get("tools") else None, "previews": previews.clean_report(d.get("previews")), "services": servicestatus.clean_report(d.get("services")), "hw": hwstats.clean(d.get("hw")), "disks": diskstats.clean(d.get("disks")),
                "addr": str(d.get("addr") or "") if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", str(d.get("addr") or "")) else ""}
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        import traceback
        tb = traceback.extract_tb(e.__traceback__)[-1]
        CLEAN_WHY["v"] = f"{type(e).__name__}: {str(e)[:80]} (at {os.path.basename(tb.filename)}:{tb.lineno} {tb.name})"
        return None


ALLOWED_KEYS = {"esc", "ctrl+c"}
# What the live terminal may press from the God View: navigation and editing keys and a few control keys, never alt or function keys. Typed text goes through send_text.
TERM_KEYS = ALLOWED_KEYS | {"enter", "tab", "backspace", "up", "down", "left", "right", "ctrl+d", "ctrl+l", "ctrl+a", "ctrl+e", "ctrl+u", "ctrl+w", "ctrl+r", "ctrl+z", "ctrl+k"}
# The desk page types into a terminal the way a keyboard would, so it needs the rest of a keyboard: every Ctrl and Alt letter, modified
# arrows and the editing keys herdr knows (each name checked against herdr 0.9). Still the person's own keystrokes, still blocked-prompt guarded.
TERM_KEYS = TERM_KEYS | {f"{m}+{c}" for m in ("ctrl", "alt") for c in "abcdefghijklmnopqrstuvwxyz"} \
    | {f"{m}+{d}" for m in ("ctrl", "alt", "shift") for d in ("up", "down", "left", "right")} \
    | {"shift+tab", "shift+enter", "alt+enter", "alt+backspace", "ctrl+backspace", "ctrl+space", "ctrl+_", "ctrl+]", "ctrl+\\", "space"}
TERM_TEXT_MAX = 2000


def codex_waiting(pane):
    """The questions the Codex in this pane has open, from its own record. Only looked up when its screen says there are some."""
    p = next((x for x in (snapshot_from_herdr() or {}).get("panes", []) if x.get("pane_id") == pane), None)
    return transcripts.codex_waiting((p.get("agent_session") or {}).get("value"), p.get("cwd") or "") if p and p.get("agent") == "codex" else []


def answer_question(runner, pane, pr, args, look=None, read=None):
    """Answer a question with one of its options or typed words. Returns (ok, message)."""
    choice, index, text = args.get("choice"), args.get("index"), args.get("text")
    look = look or (lambda: _herdr("pane", "read", pane, "--source", "visible", "--lines", "60", timeout=8) or "")

    def press(steps):
        got = run_steps(runner, pane, steps)
        time.sleep(0.35)                                        # it draws a moment later
        return got
    if pr.get("folded"):
        return prompts.answer_codex(pr, choice, index, text, press, look)
    steps, why = prompts.keys_for_answer(pr, choice, index, text, args.get("indexes"))
    if not steps:
        return False, why
    read = read or (lambda: _prompt_of(pane))
    if pr.get("multi"):
        some = [index] if choice == "option" else [i for i in (args.get("indexes") if choice == "options" else pr.get("checked")) or [] if i != pr.get("free")]
        ok, said = prompts.answer_several(pr, some, text if choice != "option" else None, press, read)
    else:
        ok, said = prompts.answer_checked(pr, steps, press, read)
    if ok:
        prompts.finish_answer(pr, press, look)
    return ok, said


def _claude_chat(pane):
    snap = snapshot_from_herdr() or {}
    p = next((x for x in snap.get("panes", []) if x.get("pane_id") == pane), None)
    return chat_on_screen(p, snap["panes"])[0] if p else None


def watch_asks(p, pr):
    """Compare what a Claude's screen asks with what its hook said, while that trial runs. Never in the way of anything."""
    try:
        if p.get("agent") != "claude" or not asks.mode():
            return
        sid = (p.get("agent_session") or {}).get("value")
        if pr:
            asks.compare(p["pane_id"], pr, sid)
        elif p.get("agent_status") not in ("blocked", "unknown"):
            asks.settle(p["pane_id"], sid)
    except Exception:
        pass


def answer_choice(runner, pane, pr, choice, read=None):
    """Answer a permission prompt; the highlight is looked at once more before Enter. Returns (ok, said)."""
    if asks.mode() == "answer" and pr.get("agent") == "claude":  # Claude Code's own hook, when it is there for exactly this question
        said = asks.through_hook(pane, pr, choice, read or (lambda: _prompt_of(pane)), _claude_chat(pane))
        if said:
            return said
    keys, why = prompts.keys_for_choice(pr, choice)
    if not keys:
        return False, why
    return prompts.answer_checked(pr, [("keys", keys)], lambda steps: run_steps(runner, pane, steps), read or (lambda: _prompt_of(pane)))


def reads_questions(pane):
    """Only the tools whose screens prompts.py knows: in any other one something that looks like Allow could mean anything."""
    return any(p.get("pane_id") == pane and p.get("agent") in agents.FULL for p in (snapshot_from_herdr() or {}).get("panes") or [])


def _prompt_of(pane):
    plain = _herdr("pane", "read", pane, "--source", "visible", "--lines", "40", timeout=8)
    ansi = _herdr("pane", "read", pane, "--source", "visible", "--lines", "40", "--ansi", timeout=8)
    return prompts.parse_prompt(plain, ansi, lambda: codex_waiting(pane)) if isinstance(plain, str) and isinstance(ansi, str) else None


def change_signature():
    """A cheap fingerprint of what matters right now (~7 ms): every agent's pane, state and title, the pane list, workspace names.
    The reporter checks it every second and reports at once when it changes, instead of waiting for its next round."""
    out = _herdr("api", "snapshot", timeout=5)
    try:
        snap = mark_waiting(json.loads(out)["result"]["snapshot"])
    except (TypeError, ValueError, KeyError):
        return None
    return (tuple(sorted((a.get("pane_id"), a.get("agent_status"), a.get("terminal_title")) for a in snap.get("agents") or [])),
            tuple(sorted(p.get("pane_id") for p in snap.get("panes") or [])),
            tuple(sorted((w.get("workspace_id"), w.get("label")) for w in snap.get("workspaces") or [])))     # a rename shows at once too


def wait_for_change(interval, sig, check=None, sleep=time.sleep, clock=time.time, step=1.0):
    """Sleep up to `interval` seconds, returning early (True) as soon as the signature differs from `sig`."""
    check = check or change_signature
    end = clock() + interval
    while clock() < end:
        sleep(min(step, max(0.0, end - clock())))
        now = check()
        if now is not None and sig is not None and now != sig:
            return True
    return False


def _herdr_json(*args):
    """Run a herdr command and return its parsed JSON; raise with herdr's own message if it fails."""
    p = herdr_cli.run(*args, timeout=120)
    if p.returncode != 0:
        raise RuntimeError(f"herdr {' '.join(args[:2])} failed: {(p.stderr or p.stdout).strip()[:200]}")
    try:
        return json.loads(p.stdout)
    except ValueError:
        return p.stdout.strip()


def _section(text, want, limit=8):
    """Lines under the first heading whose words include `want` (e.g. 'now'), up to the next heading of the same or higher level."""
    out, level = [], None
    for line in text.splitlines():
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            if level is not None and len(m.group(1)) <= level:
                break
            if level is None and want in re.findall(r"[a-z]+", m.group(2).lower()):
                level = len(m.group(1))
            continue
        if level is not None and line.strip():
            out.append(re.sub(r"^\s*[-*+]\s+(\[[ xX]\]\s+)?", "• ", line.rstrip())[:200])
            if len(out) >= limit:
                break
    return out


def notes_in(cwd):
    """What a project says it's doing: BACKLOG.md's Now section and PROGRESS.md's newest entry. Read-only, small files only."""
    out = {"now": [], "progress": [], "has": False}
    if not cwd or not os.path.isdir(cwd):
        return out
    for name in ("BACKLOG.md", "PROGRESS.md"):
        try:
            with open(os.path.join(cwd, name), errors="replace") as f:
                text = f.read(30000)
        except OSError:
            continue
        out["has"] = True
        if name == "BACKLOG.md":
            out["now"] = _section(text, "now")
        else:
            heads = [i for i, l in enumerate(text.splitlines()) if re.match(r"^#{2,6}\s", l)]
            if heads:
                lines = text.splitlines()
                end = next((i for i in heads if i > heads[0]), len(lines))
                out["progress"] = [lines[heads[0]].lstrip("# ").strip()[:120]] + [
                    re.sub(r"^\s*[-*+]\s+", "• ", l.rstrip())[:200] for l in lines[heads[0] + 1:end] if l.strip()][:5]
    return out


def read_notes(pane, snap=None):
    """read_notes op: the notes of the folder that pane works in (the folder comes from herdr, never from the request)."""
    snap = snap if snap is not None else (snapshot_from_herdr() or {})
    p = next((x for x in snap.get("panes", []) if x.get("pane_id") == pane), None)
    if not p:
        return False, "no such pane on this machine"
    return True, json.dumps(notes_in(p.get("cwd") or ""))


def _project_op(op, args, home=None, herdr=None, progress=None):
    """list_dirs / create_project / add_session / projects_home / move_project on this computer. Returns (ok, message): the message is JSON on success."""
    home = home or os.path.expanduser("~")
    try:
        if op == "list_dirs":
            return True, json.dumps(projects.list_dirs(str(args.get("path") or ""), home))
        if op == "projects_home":
            return True, json.dumps({"folder": projects.set_default_parent(args.get("path"), home)})
        if op == "move_project":
            return True, json.dumps(projects.move(args, home=home, herdr=herdr or (_herdr_json if shutil.which("herdr") else None)))
        if not shutil.which("herdr") and herdr is None:
            return False, "herdr is not installed on this computer"
        if op == "add_session":
            return True, json.dumps(projects.add_session(args, herdr=herdr or _herdr_json, progress=progress))
        return True, json.dumps(projects.create(args, home=home, herdr=herdr or _herdr_json, progress=progress))
    except projects.ProjectError as e:
        return False, str(e)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)[:300]


RESUME = {"claude": "claude --resume {}", "codex": "codex resume {}", "opencode": "opencode --session {}", "agy": "agy --conversation {}", "pi": "pi --session {}",
          "copilot": "copilot --resume={}", "qwen": "qwen --resume {}", "grok": "grok --resume {}", "kimi": "kimi --session session_{}"}


def resume_session(sid, herdr=None, past=None, sleep=time.sleep):
    """resume_session op: open a workspace in that session's folder and continue it there. The folder and the tool come from this
    computer's own records, never from the request. Returns (ok, message): the message is JSON on success."""
    herdr = herdr or _herdr_json
    try:
        running = {(p.get("agent_session") or {}).get("value") for p in otherchats.pi_id(herdr("pane", "list")["result"].get("panes", []))}
        rec = next((x for x in _clean_past((past or _all_past)([s for s in running if s])) if x["id"] == sid), None)
        if not rec:
            return False, "that session is running already, or not on that computer's list any more"
        if rec["tool"] in otherchats.LOCKS and otherchats.open_now(rec["tool"], sid) is not False:
            return False, "that chat is open in a terminal already, or God View can't tell"
        if not os.path.isdir(rec["cwd"]):
            return False, "its folder no longer exists: " + rec["cwd"]
        label = clean_label(rec["title"][:40]) or os.path.basename(rec["cwd"]) or "resumed"
        ws = herdr("workspace", "create", "--cwd", rec["cwd"], "--label", label, "--no-focus")["result"]
        pane = ws["root_pane"]["pane_id"]
        sleep(1.0)                                            # the new shell needs a moment before it is at a prompt
        herdr("pane", "run", pane, RESUME[rec["tool"]].format(sid))
        return True, json.dumps({"pane": pane, "cwd": rec["cwd"]})
    except (RuntimeError, OSError, KeyError, subprocess.TimeoutExpired) as e:
        return False, str(e)[:300]


OPENER_FILE = os.path.expanduser("~/.local/share/godview/open-herdr.command")
ITERM_APP = "/Applications/iTerm.app"


def _osa(script, run=None, timeout=8):
    """Run one AppleScript; -> (ok, stdout, stderr). Never raises."""
    try:
        p = (run or subprocess.run)(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
        return getattr(p, "returncode", 1) == 0, str(getattr(p, "stdout", "") or ""), str(getattr(p, "stderr", "") or "")
    except subprocess.TimeoutExpired:
        return False, "", "timed out"                               # usually macOS waiting on its "wants access to control" dialog
    except OSError:
        return False, "", ""


def _app_running(name, run=None):
    try:
        return (run or subprocess.run)(["pgrep", "-xq", name], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _use_iterm(run=None):
    """iTerm2 when it is running, or installed and Terminal is not running; otherwise Terminal."""
    if _app_running("iTerm2", run):
        return True
    return os.path.isdir(ITERM_APP) and not _app_running("Terminal", run)


def herdr_ttys(ps_lines=None):
    """{"windows": [tty, ...] of full herdr windows, "attached": {terminal_id: tty}} for `herdr terminal attach <id>`
    tabs (what herdr-auto opens: one tab showing exactly one pane). ttys like "ttys004"."""
    if ps_lines is None:
        try:
            ps_lines = subprocess.run(["ps", "-axo", "tty=,command="], capture_output=True, text=True, timeout=5).stdout.splitlines()
        except (OSError, subprocess.TimeoutExpired):
            ps_lines = []
    out = {"windows": [], "attached": {}}
    for ln in ps_lines:
        parts = ln.split()
        if len(parts) < 2 or parts[0] in ("??", "?") or os.path.basename(parts[1]) != "herdr":
            continue
        argv = parts[1:]
        if len(argv) >= 4 and argv[1] == "terminal" and argv[2] == "attach":
            tid = [x for x in argv[3:] if not x.startswith("-")]
            if tid:
                out["attached"][tid[0]] = parts[0]
        elif _is_window(argv):
            out["windows"].append(parts[0])
    return out


def _raise_tty(ttys, run=None):
    """Bring the iTerm2 or Terminal window/tab whose terminal is one of these ttys to the front. -> (ok, error text)."""
    if not ttys:
        return False, ""
    lst = ", ".join('"/dev/%s"' % t for t in ttys if re.match(r"^[A-Za-z0-9/]+$", t))
    if not lst:
        return False, ""
    errs = ""
    if _app_running("iTerm2", run):
        ok, out, err = _osa('tell application "iTerm2"\n repeat with w in windows\n repeat with t in tabs of w\n repeat with s in sessions of t\n'
                            ' if {tty of s} is in {' + lst + '} then\n select w\n tell t to select\n tell s to select\n activate\n return "ok"\n end if\n'
                            ' end repeat\n end repeat\n end repeat\n end tell\n return "none"', run)
        if ok and "ok" in out:
            return True, ""
        errs += err
    if _app_running("Terminal", run):
        ok, out, err = _osa('tell application "Terminal"\n repeat with w in windows\n repeat with t in tabs of w\n'
                            ' if {tty of t} is in {' + lst + '} then\n set selected of t to true\n set index of w to 1\n activate\n return "ok"\n end if\n'
                            ' end repeat\n end repeat\n end tell\n return "none"', run)
        if ok and "ok" in out:
            return True, ""
        errs += err
    return False, errs


def _not_allowed(err):
    e = str(err).lower()
    if "not authorized" in e:                                     # AppleScript error -1743: TCC has not been granted (or was denied)
        return ("macOS will not let this reporter raise the window: allow python to control iTerm (or Terminal) — the one-time dialog "
                "on that Mac, or System Settings → Privacy & Security → Automation — then jump again")
    if "timed out" in e:                                          # the first time, macOS holds the script until someone answers its dialog
        return "macOS is asking on that Mac whether python may control iTerm (or Terminal): click Allow there, then jump again"
    return ""


def _open_herdr_window(run=None, terminal_id=None):
    """Open a terminal window on this computer (macOS): iTerm2 when it is there, else Terminal. With a terminal_id it shows
    exactly that one pane (`herdr terminal attach`, the way herdr-auto does), so no other herdr window changes; without one
    it opens full herdr."""
    one = bool(terminal_id and re.match(r"^[A-Za-z0-9_-]+$", str(terminal_id)))
    attach = ("herdr terminal attach %s\n" % terminal_id) if one else "herdr\n"
    # herdr ends an attach with status 1 when its session simply finishes; only a quick failure is worth keeping on screen
    done = ("(( code == 0 || SECONDS > 5 )) && { echo; echo 'the session ended'; sleep 1; exit 0; }\n" if one else "(( code == 0 )) && exit 0\n")
    try:
        os.makedirs(os.path.dirname(OPENER_FILE), exist_ok=True)
        with open(OPENER_FILE, "w") as f:
            f.write("#!/bin/zsh -l\n# Opens herdr in this window. If herdr fails, the window stays open so you can see why.\n"
                    + attach + "code=$?\n" + done + "echo\necho \"herdr exited with status $code. Press Return to close this window.\"\nread -r _\n")
        os.chmod(OPENER_FILE, 0o755)
    except OSError:
        return False, "could not write the opener file"
    if _use_iterm(run):
        ok, _out, err = _osa('tell application "iTerm2"\n create window with default profile command "' + OPENER_FILE + '"\n activate\n end tell', run, timeout=10)
        if ok:
            return True, "opened an iTerm window showing it"
        if _not_allowed(err):
            return False, _not_allowed(err)
    try:
        p = (run or subprocess.run)(["open", "-a", "Terminal", OPENER_FILE], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False, "could not open a terminal window"
    return (True, "opened a Terminal window showing it") if p.returncode == 0 else (False, "could not open a terminal window")


def _raise_terminal(title, cwd=None, run=None, ttys=None):
    """Bring the window showing herdr to the front (macOS): first by tty (iTerm2 or Terminal), then — Terminal only —
    by title, since a Terminal herdr window's title carries the pane's folder. Best effort: a failed raise never fails
    the jump, but a macOS permission refusal is named so the person can click Allow."""
    ok, err = _raise_tty(ttys or [], run)
    if ok:
        return True, "raised"
    def esc(s):
        return str(s or "").replace("\\", "\\\\").replace('"', '\\"')[:80]
    folder = os.path.basename(str(cwd or "").rstrip("/"))
    raised = False
    if _app_running("Terminal", run):
        for frag in ([f": {folder}"] if folder else []) + ["herdr"]:
            raised, _o, e = _osa('tell application "Terminal" to set index of (first window whose name contains "' + esc(frag) + '") to 1', run)
            err += e
            if raised:
                _osa('tell application "Terminal" to activate', run)
                break
    if raised:
        return True, "raised"
    return False, _not_allowed(err) or "no window on that screen shows it"


def focus_terminal(pane, snap=None, focus=None, windows=None, raise_win=None, open_win=None, platform=None, ttys=None):
    """Jump to a pane on this computer, the way a person sitting here would, without ever flipping herdr's shared view
    (every full herdr window shows the same thing, so moving it would move all of them):
    1. a tab already showing exactly this pane (`herdr terminal attach`, from herdr-auto or an earlier jump) → raise it;
    2. otherwise open a window (iTerm2, else Terminal) showing just this pane.
    On Linux there is no window to raise: the pane's tab is focused in herdr. `windows` is accepted for old callers.
    Returns (ok, message)."""
    snap = snapshot_from_herdr() if snap is None else snap
    p = next((x for x in (snap or {}).get("panes", []) if x.get("pane_id") == pane), None)
    if not p:
        return False, "no such pane on this machine"
    tab = str(p.get("tab_id") or "")
    if not tab:
        return False, "that terminal has no herdr tab to focus"
    title = str(p.get("terminal_title") or p.get("terminal_title_stripped") or pane)
    if (platform or sys.platform) != "darwin":
        if focus is None:
            def focus(tab_id):                                         # noqa: F811
                return (True, "ok") if _herdr("tab", "focus", tab_id, timeout=8) is not None else (False, "herdr could not focus that tab")
        ok, msg = focus(tab)
        return (True, "focused its tab in herdr (raising a window only works on a Mac)") if ok else (False, msg)
    tt = herdr_ttys() if ttys is None else ttys
    mine = (tt.get("attached") or {}).get(str(p.get("terminal_id") or ""))
    if mine:
        ok_r, msg_r = (raise_win or _raise_terminal)(title, p.get("foreground_cwd") or p.get("cwd"), ttys=[mine])
        return (True, "brought " + title[:60] + " to the front") if ok_r else (True, "it is open in its own tab, but " + msg_r)
    ok2, msg2 = (open_win or _open_herdr_window)(terminal_id=p.get("terminal_id"))
    return (True, msg2) if ok2 else (True, "could not show it: " + msg2)


def clean_label(label):
    """A session name as typed: printable, single line, 1-60 characters after trimming; else ''."""
    if not isinstance(label, str):
        return ""
    label = " ".join(label.split())
    return label if 0 < len(label) <= 60 and label.isprintable() else ""


PHOTO_ID = re.compile(r"^[A-Za-z0-9_-]{8,40}$")
PHOTO_PART = 120_000                   # bytes of a photo in one command
PHOTO_MAX = 6_000_000
PHOTO_KEEP_S = 14 * 86400


def photo_kind(head):
    """"jpg" or "png" by how the file begins, or None."""
    return "jpg" if head.startswith(b"\xff\xd8\xff") else "png" if head.startswith(b"\x89PNG\r\n\x1a\n") else None


def save_photo(pid, at, data, last, home=None):
    """Put one part of a photo from the app where this computer's agents can read it: ~/.cache/godview/photos, only for this
    user, for two weeks. `at` is where the part belongs. Returns (ok, the photo's path once it is whole)."""
    if not isinstance(pid, str) or not PHOTO_ID.match(pid) or not isinstance(at, int) or not data or at < 0 or at + len(data) > PHOTO_MAX:
        return False, "bad photo"
    folder = os.path.join(home or os.path.expanduser("~"), ".cache", "godview", "photos")
    part = os.path.join(folder, pid + ".part")
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if at == 0:
            if not photo_kind(data):
                return False, "only JPEG and PNG photos"
            for f in os.listdir(folder):                         # our own old ones
                p = os.path.join(folder, f)
                if f.endswith((".jpg", ".png", ".part")) and time.time() - os.lstat(p).st_mtime > PHOTO_KEEP_S:
                    os.unlink(p)
            if os.path.lexists(part):
                os.unlink(part)
        fd = os.open(part, os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if at == 0 else 0), 0o600)
        with os.fdopen(fd, "r+b") as f:
            if f.seek(0, 2) != at:
                return False, "a part of the photo is missing: send it again"
            f.write(data)
            f.seek(0)
            kind = photo_kind(f.read(16))
        if not last:
            return True, "ok"
        path = os.path.join(folder, f"{pid}.{kind}")
        os.replace(part, path)
        return True, path
    except OSError as e:
        return False, f"the photo could not be saved: {e.strerror}"


MENU_S = 0.3


def needs_a_pause(text, agent):
    """OpenCode opens its menu while a / command is typed. Enter in the same moment is lost, and the command stays in its box."""
    return agent == "opencode" and text.startswith("/") and "\n" not in text


ENDER = ending.Ender()            # wrap-ups in progress on this computer (End runs in the background: a wrap-up can take minutes)


def _pane_session(pane):
    """The agent session id herdr knows for a pane, or ''."""
    out = _herdr("pane", "get", pane, timeout=8)
    try:
        return str((json.loads(out)["result"]["pane"].get("agent_session") or {}).get("value") or "")
    except (TypeError, ValueError, KeyError, AttributeError):
        return ""


def _pane_procs(pane):
    """{"shell_pid", "pids"} of the processes inside a pane: its shell and what runs in front."""
    out = _herdr("pane", "process-info", "--pane", pane, timeout=8)
    try:
        info = json.loads(out)["result"]["process_info"]
        return {"shell_pid": info.get("shell_pid"), "pids": [p["pid"] for p in info.get("foreground_processes") or [] if isinstance(p.get("pid"), int)]}
    except (TypeError, ValueError, KeyError, AttributeError):
        return {"shell_pid": None, "pids": []}


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class _EndingOps:
    """What ending.py needs, from herdr and the system. Tests pass their own."""

    def __init__(self, runner, status_of=None):
        self.runner, self.status = runner, (status_of or _pane_status)

    session = staticmethod(_pane_session)
    procs = staticmethod(_pane_procs)
    alive = staticmethod(_alive)

    @staticmethod
    def kill(pid, sig):
        try:
            os.kill(pid, sig)
        except OSError:
            pass

    def send(self, pane, text):
        return self.runner("pane", "run", pane, text)

    def keys(self, pane, *keys):
        return self.runner("pane", "send-keys", pane, *keys)

    def close(self, pane):
        return self.runner("pane", "close", pane)


def _pane_agent(pane):
    p = next((x for x in (snapshot_from_herdr() or {}).get("panes", []) if x.get("pane_id") == pane), None)
    return (p or {}).get("agent") or ""


def execute(cmd, runner=None, status_of=None, prompt_of=None, allow_control=True, allow_create=False, home=None, herdr=None, agent_of=None, ops=None, herdr_snapshot=None):
    """Carry out one command from the hub on this computer. Only what a human could do from the God View:
    send a message, or interrupt with esc / ctrl+c. Returns (ok, message). The caller must only call this when --allow-control is on."""
    runner = runner or (lambda *a: (lambda out: (True, out.strip() or "ok") if out is not None else (False, "herdr failed"))(_herdr(*a, timeout=15)))
    try:
        op, args = cmd["op"], cmd["args"]
        if op == "read_notes":                                                          # read-only: a project's BACKLOG Now / newest PROGRESS
            pane = str((args or {}).get("pane") or "")
            return read_notes(pane) if ID_RE.match(pane) else (False, "bad pane id")
        if op == "read_past":                                                           # read-only: a past session's chat (for handing it to another agent)
            if not allow_control:
                return False, "reading chats is not enabled on that computer (start its reporter with --allow-control)"
            a = args if isinstance(args, dict) else {}
            tool, sid, cwd = str(a.get("tool") or ""), str(a.get("session") or ""), str(a.get("cwd") or "")
            home_ = os.path.realpath(os.path.expanduser("~"))
            if tool not in agents.CHATS or not transcripts.SAFE_ID.match(sid):
                return False, "bad session"
            if cwd and not (os.path.realpath(cwd) == home_ or os.path.realpath(cwd).startswith(home_ + os.sep)):
                return False, "not a folder under the home folder"
            if tool == "opencode":
                conv = opencode_scan.conversation(sid, before=a.get("before") if isinstance(a.get("before"), int) else None, limit=60)
                return (True, fit_json(conv)) if conv and conv.get("messages") else (False, "transcript not found yet")
            before = a.get("before")
            return True, fit_json(transcripts.read(tool, sid, cwd, before=before if isinstance(before, int) and not isinstance(before, bool) and before >= 0 else None))
        if op == "search_chats":                                                        # read-only: words in what was said in any session here
            if not allow_control:
                return False, "reading chats is not enabled on that computer (start its reporter with --allow-control)"
            return True, json.dumps(chatsearch.search(str((args or {}).get("q") or "")))
        if op == "resume_session":                                                      # carry on a session that ended here, in a new workspace
            if not allow_create:
                return False, "starting sessions is not enabled on that computer (start its reporter with --allow-create)"
            return resume_session(str((args or {}).get("session") or ""), herdr=herdr)
        if op in files.LOOK | files.CHANGE:                                             # this computer's files, for the app (see files.py)
            if not allow_control:
                return False, "looking at files is not enabled on that computer (start its reporter with --allow-control)"
            if op in files.CHANGE and not allow_create:
                return False, "changing files is not enabled on that computer (start its reporter with --allow-create)"
            ok, said = files.run(op, args if isinstance(args, dict) else {}, home)
            return ok, json.dumps(said) if ok else said
        if op in ("list_dirs", "create_project", "add_session", "projects_home", "move_project"):                        # making projects is its own permission, separate from controlling agents
            if not allow_create:
                return False, "creating projects is not enabled on that computer (start its reporter with --allow-create)"
            return _project_op(op, args if isinstance(args, dict) else {}, home, herdr)
        if op == "git_worktree":                                                        # an idea build's own checkout under ~/idea-builds (creating folders: --allow-create)
            if not allow_create:
                return False, "creating projects is not enabled on that computer (start its reporter with --allow-create)"
            top = gitview.toplevel(os.path.expanduser(str(args.get("path") or "")))
            home_ = os.path.realpath(os.path.expanduser("~"))
            if not top or not os.path.realpath(top).startswith(home_ + os.sep):
                return False, "not a repository under the home folder"
            if args.get("kind") == "session":                                           # an isolated session (gv N): gv/<tool>-<time> under ~/gv-worktrees
                return gitview.session_worktree(top, str(args.get("tool") or ""))
            return gitview.add_worktree(top, str(args.get("branch") or ""), str(args.get("name") or ""))
        if op == "update_here":                                                         # bring this computer's own copy of God View up to date, from where it was cloned
            if not allow_create:
                return False, "updating is not enabled on that computer (start its reporter with --allow-create)"
            return computers.update_here()
        if op == "worktree_setup":                                                      # the setup commands a person approved here, in a worktree that was just made
            if not allow_create:
                return False, "creating projects is not enabled on that computer (start its reporter with --allow-create)"
            return True, json.dumps(wtsetup.begin(str(args.get("path") or "")))
        pane = str(args["pane"])
    except (KeyError, TypeError):
        return False, "bad command"
    if not allow_control:
        return False, "controlling agents is not enabled on that computer (start its reporter with --allow-control)"
    if not ID_RE.match(pane):
        return False, "bad pane id"
    if op == "put_photo":                                            # one part of a photo from the app, for an agent here to look at
        try:
            data = base64.b64decode(args.get("data") or "", validate=True)
        except (ValueError, TypeError):
            return False, "bad photo"
        return save_photo(args.get("id"), args.get("at"), data, args.get("last") is True, home)
    if op == "send_prompt":
        text = args.get("text")
        if not isinstance(text, str) or not text or len(text) > 20000:
            return False, "bad text"
        status = (status_of or _pane_status)(pane)
        if status == "blocked":
            return False, "agent is waiting on a permission prompt: answer it first"
        if status is None:
            return False, "no such pane on this machine"
        if args.get("session"):                                 # which chat the person was reading: typed only if that one is on the screen
            panes = ((herdr_snapshot or snapshot_from_herdr)() or {}).get("panes", [])
            why = refuse_chat(next((x for x in panes if x.get("pane_id") == pane), None), panes, args["session"], home)
            if why:
                return False, why
        if needs_a_pause(text, (agent_of or _pane_agent)(pane) if text.startswith("/") else ""):
            ok, out = runner("pane", "send-text", pane, text)
            time.sleep(MENU_S)
            return runner("pane", "send-keys", pane, "enter") if ok else (ok, out)
        return runner("pane", "run", pane, text)
    if op == "close_pane":                                      # remove an agent: closes its terminal, which ends the process (its conversation stays in OpenCode's history)
        if (status_of or _pane_status)(pane) is None:
            return False, "no such pane on this machine"
        return runner("pane", "close", pane)
    if op == "rename_session":                                  # name one session: the hub keeps the name (per pane), so a second session in the same workspace keeps its own
        label = clean_label(args.get("label"))
        if not label:
            return False, "a name is 1-60 printable characters"
        if (status_of or _pane_status)(pane) is None:
            return False, "no such pane on this machine"
        return True, "named"
    if op in ("end_agent", "force_end_agent"):                  # End: wrap up, then close. Force end: Esc, Ctrl+C, close, stop what is left (two steps, see ending.py)
        return ending.run(op, args, ops or _EndingOps(runner, status_of), ENDER)
    if op == "focus_terminal":                                  # jump to a terminal: bring its tab and its window to the front; nothing is typed, nothing is closed
        return focus_terminal(pane)
    if op == "permission":                                      # answered only if the prompt on screen is still the one the person saw
        choice, sig = args.get("choice"), args.get("sig")
        if choice not in ("once", "reject", "option", "options", "text") or not isinstance(sig, str):
            return False, "only once, reject, or (for a question) an option or a typed answer"
        if prompt_of is None and not reads_questions(pane):
            return False, "God View can't read this tool's questions. Answer it in its terminal."
        pr = (prompt_of or _prompt_of)(pane)
        if not pr:
            return False, "No permission prompt is showing in that pane any more."
        if pr["sig"] != sig:
            return False, "The prompt changed since you looked. Review it and try again."
        why = prompts.risk(pr)
        if why and choice != "reject" and args.get("sure") is not True:
            options, i = pr.get("options") or [], args.get("index")
            rejected = choice == "option" and isinstance(i, int) and 0 <= i < len(options) and options[i] == "Reject"
            if not rejected:
                return False, f"This {why}. It needs a second yes."
        if choice in ("option", "options", "text"):
            return answer_question(runner, pane, pr, args, read=lambda: (prompt_of or _prompt_of)(pane))
        return answer_choice(runner, pane, pr, choice, lambda: (prompt_of or _prompt_of)(pane))
    if op == "undo_turn":                                           # what taking back its last turn would do; with the `sign` of that answer, do it
        read = herdr or _herdr
        ok, said = undo.run((agent_of or _pane_agent)(pane), (status_of or _pane_status)(pane), args, lambda: read("pane", "read", pane, "--source", "visible", "--lines", "60", timeout=8),
                            lambda *keys: runner("pane", "send-keys", pane, *keys), lambda text: runner("pane", "send-text", pane, text))
        return ok, json.dumps(said) if ok else said
    if op == "send_keys":
        keys = args.get("keys")
        if not isinstance(keys, list) or not keys or len(keys) > 12 or not set(keys) <= TERM_KEYS:
            return False, "that key is not allowed from the God View"
        if not set(keys) <= ALLOWED_KEYS and args.get("ack") is not True and (status_of or _pane_status)(pane) == "blocked":
            return False, "agent is waiting on a permission prompt: Enter or arrows could approve it, so answer it from its card"
        return runner("pane", "send-keys", pane, *keys)
    if op == "send_text":                                            # typed characters for the live terminal: no Enter added
        text = args.get("text")
        if not isinstance(text, str) or not text or len(text) > TERM_TEXT_MAX:
            return False, "bad text"
        if args.get("ack") is not True and (status_of or _pane_status)(pane) == "blocked":
            return False, "agent is waiting on a permission prompt: answer it first"
        return runner("pane", "send-text", pane, text)
    if op in ("preview_start", "preview_stop", "preview_restart", "preview_reset"):   # a project's app on this computer, by name only: the command comes from this computer's own config
        name = str(args.get("name") or "")
        if not previews.NAME_RE.match(name):
            return False, "bad preview name"
        pv = _previews()
        ok, msg = {"preview_start": pv.start, "preview_stop": pv.stop, "preview_restart": pv.restart, "preview_reset": pv.reset}[op](name)
        st = {}
        _PREVIEWS["resumed"] = True
        return ok, msg
    if op == "list_pulls":                                          # open pull requests, through this computer's own gh
        return True, json.dumps(pulls.listing() or {"none": True})
    if op == "merge_pull":                                          # merge one you looked at, for the commit you saw
        return pulls.merge(args.get("repo"), args.get("number"), args.get("head"))
    if op == "pull_failing":                                        # why the checks of one of your pull requests failed, read-only
        ok, said = checkback.failing(args.get("repo"), args.get("number"))
        return ok, json.dumps(said) if ok else said
    if op in ("list_pictures", "get_picture"):                      # pictures the agent in this pane made (read-only, see pictures.py)
        p = next((x for x in (snapshot_from_herdr() or {}).get("panes", []) if x.get("pane_id") == pane), None)
        if not p or not p.get("agent"):
            return False, "no such agent on this machine"
        if op == "list_pictures":
            return True, json.dumps(pictures.listing(p.get("cwd") or "", session_record(p, home), home))
        ok, said = pictures.part(args.get("path"), args.get("at"), p.get("cwd") or "", session_record(p, home), home)
        return ok, json.dumps(said) if ok else said
    if op == "list_sites":                                          # the web sites being built on this computer
        return True, json.dumps({"sites": sites.running(home)})
    if op == "open_site":                                           # let one device on your tailnet reach one of them for a while
        port, who = args.get("port"), args.get("who")
        if not isinstance(port, int) or isinstance(port, bool) or not isinstance(who, str):
            return False, "bad request"
        ok, said = sites.DOORS.open(port, who)
        return (True, json.dumps({"url": said})) if ok else (False, said)
    if op in ("git_commit", "git_pull", "git_push"):                 # the same three actions as on the hub's own computer; never forced, never outside the home folder
        top = gitview.toplevel(args.get("path") or "")
        home = os.path.realpath(os.path.expanduser("~"))
        if not top or not os.path.realpath(top).startswith(home + os.sep):
            return False, "not a repository under the home folder"
        return {"git_commit": lambda: gitview.commit_all(top, args.get("message")), "git_pull": lambda: gitview.pull_ff(top), "git_push": lambda: gitview.push_current(top)}[op]()
    if op in ("pull_plan", "pull_open", "issue_list", "issue_read"):  # an agent branch as a pull request (planned, then opened after a person agreed); open issues, read-only
        top = gitview.toplevel(args.get("path") or "")
        home = os.path.realpath(os.path.expanduser("~"))
        if not top or not os.path.realpath(top).startswith(home + os.sep):
            return False, "not a repository under the home folder"
        ok, said = ghwork.run(op, top, args)
        return ok, json.dumps(said) if ok else said
    if op in ("git_branch_diff", "git_merge", "git_set_aside"):      # an agent branch: review it, merge it into main (no push), or set it aside (renamed, kept)
        top = gitview.toplevel(args.get("path") or "")
        home = os.path.realpath(os.path.expanduser("~"))
        if not top or not os.path.realpath(top).startswith(home + os.sep):
            return False, "not a repository under the home folder"
        br = str(args.get("branch") or "")
        if op == "git_branch_diff":
            txt = gitview.branch_diff(top, br)
            return (True, txt) if txt is not None else (False, "no such agent branch")
        return (gitview.merge_branch if op == "git_merge" else gitview.set_aside)(top, br)
    if op == "subagents":                                            # what the subagents of an OpenCode agent are doing (read-only)
        snap = snapshot_from_herdr() or {}
        panes = snap.get("panes", [])
        sid = next(((p.get("agent_session") or {}).get("value") for p in panes if p.get("pane_id") == pane), None)
        if not sid:
            try:
                sid = _scan().pane_sessions([p for p in panes if p.get("agent") == "opencode"]).get(pane)
            except Exception:
                sid = None
        return (True, json.dumps(opencode_scan.subagents(sid)))
    if op in ("git_show", "git_diff"):                               # read-only views of a repository under the home folder
        top = gitview.toplevel(args.get("path") or "")
        home = os.path.realpath(os.path.expanduser("~"))
        if not top or not os.path.realpath(top).startswith(home + os.sep):
            return False, "not a repository under the home folder"
        txt = gitview.show_commit(top, args.get("rev")) if op == "git_show" else gitview.worktree_diff(top)
        return (True, txt) if txt is not None else (False, "no such commit")
    if op == "notify_text":                                          # one short text to the person, through Hermes on this computer, to the ONE recipient
        return send_text(args.get("text"))                           # saved here in ~/.config/godview/notify.json: the hub cannot choose who gets it
    if op == "project_brief":                                        # README start, file list, recent commits: for brainstorming ideas (read-only)
        top = gitview.toplevel(args.get("path") or "")
        home = os.path.realpath(os.path.expanduser("~"))
        if not top or not os.path.realpath(top).startswith(home + os.sep):
            return False, "not a repository under the home folder"
        return True, gitview.project_brief(top)
    if op == "read_chat":                                            # the pane's Claude / Codex / OpenCode transcript as chat messages (read-only, no tool output)
        snap = snapshot_from_herdr() or {}
        panes = snap.get("panes", [])
        p = next((x for x in panes if x.get("pane_id") == pane), None)
        if not p:
            return False, "no such pane on this machine"
        sid, unclear = chat_on_screen(p, panes, home)
        if unclear:
            return True, fit_json({"error": UNCLEAR, "unclear": True, "tool": p.get("agent") or ""})
        if (p.get("agent") or "") == "opencode":
            conv = opencode_scan.conversation(sid, args.get("before") if isinstance(args.get("before"), int) else None, limit=40, turn=True) if sid else {}
            if not sid or not conv:
                return True, fit_json({"error": "no OpenCode session found for that pane" if not sid else "transcript not found yet", "tool": "opencode"})
            return True, fit_json(dict(conv, tool="opencode", replace=True, messages=[dict(m, at=m.get("time")) for m in conv.get("messages") or []]))
        since, before = args.get("since"), args.get("before")
        r = transcripts.read(p.get("agent") or "", sid, p.get("cwd") or "",
                             since=int(since) if isinstance(since, int) and since >= 0 else None,
                             before=before if isinstance(before, int) and before >= 0 else None)
        return True, fit_json(r)
    if op == "read_commands":                                        # the / commands this pane's agent offers: names and one-line descriptions
        p = next((x for x in (snapshot_from_herdr() or {}).get("panes", []) if x.get("pane_id") == pane), None)
        return (True, fit_json(agentcmds.commands(p.get("agent") or "", p.get("cwd") or "", home))) if p else (False, "no such pane on this machine")
    if op == "read_screen":                                          # what the terminal shows right now
        out = _herdr("pane", "read", pane, "--source", "visible", "--lines", "60", "--ansi", timeout=8)      # with colours; the page keeps only colour codes
        if not isinstance(out, str):
            out = _herdr("pane", "read", pane, "--source", "visible", "--lines", "60", timeout=8)
        return (True, out[-40000:]) if isinstance(out, str) else (False, "no such pane on this machine")
    return False, f"op '{op}' is not allowed"


NOTIFY_FILE = os.path.expanduser("~/.config/godview/notify.json")
HERMES_ENV = os.path.expanduser("~/.hermes/.env")


SEND_FILTER_DEFAULT = "~/.config/godview/send-filter.py"


def send_filter_path():
    """An optional program that may hold back a routine text: GODVIEW_SEND_FILTER, else
    ~/.config/godview/send-filter.py if this computer has it. None = send everything."""
    p = os.path.expanduser(os.environ.get("GODVIEW_SEND_FILTER") or SEND_FILTER_DEFAULT)
    return p if os.path.isfile(p) else None


def send_filtered(address, msg, helper=None, run=subprocess.run):
    """True when the filter says this one should not go out ("paused"). Any trouble with the filter: send as usual."""
    helper = helper or send_filter_path()
    if not helper:
        return False
    try:
        r = run(["/usr/bin/python3", "-I", "-B", helper, "filter", address], input=msg, text=True, capture_output=True, timeout=3)
        return r.stdout.strip() == "paused"
    except (OSError, subprocess.SubprocessError):
        return False


def _bluebubbles_post(address, msg, env_file=None, opener=None):
    """Send through the BlueBubbles server Hermes uses (its URL and password are read from ~/.hermes/.env here, never sent anywhere else)."""
    import urllib.parse
    import urllib.request
    try:
        env = dict(re.findall(r"^(BLUEBUBBLES_[A-Z_]+)=(.*)$", open(env_file or HERMES_ENV).read(), re.M))
    except OSError:
        return False, "no Hermes settings on this computer"
    url = env.get("BLUEBUBBLES_SERVER_URL", "").strip().strip("\"'")
    pw = env.get("BLUEBUBBLES_PASSWORD", "").strip().strip("\"'")
    host = urllib.parse.urlparse(url).hostname
    if not url or not pw or host not in ("127.0.0.1", "localhost", "::1"):
        return False, "BlueBubbles is not set up on this computer's loopback"
    if env_file is None and opener is None and send_filtered(address, msg):
        return True, "routine notice suppressed"
    body = json.dumps({"chatGuid": "any;-;" + address, "tempGuid": f"temp-{time.time()}", "message": msg}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/api/v1/message/text?password=" + urllib.parse.quote(pw, safe=""), data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=40) as r:
            d = json.loads(r.read(4000) or b"{}")
    except Exception as e:                                           # noqa: BLE001
        return False, "BlueBubbles send failed: " + str(e)[:120]
    return (True, "sent") if d.get("status") == 200 else (False, "BlueBubbles answered: " + str(d.get("message") or d.get("error"))[:120])


def send_text(text, run=subprocess.run, cfg_file=None, post=None):
    """A text to the recipient saved on this computer (notify.json). Returns (ok, message)."""
    try:
        target = json.load(open(cfg_file or NOTIFY_FILE)).get("target")
    except (OSError, ValueError):
        return False, "texting is not set up on this computer (~/.config/godview/notify.json)"
    if not isinstance(target, str) or not re.match(r"^[a-z]+:[A-Za-z0-9;+_.@#:-]{3,80}$", target):
        return False, "bad recipient in notify.json"
    msg = " ".join(str(text or "").split())[:300]
    if not msg:
        return False, "empty text"
    platform, address = target.split(":", 1)
    if platform == "bluebubbles":                                    # hermes send would open a second BlueBubbles listener next to the running gateway
        return (post or _bluebubbles_post)(address, msg)
    exe = shutil.which("hermes") or os.path.expanduser("~/.local/bin/hermes")
    try:
        p = run([exe, "send", "-t", target, "-q", msg], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return False, "hermes send failed: " + str(e)[:120]
    return (True, "sent") if p.returncode == 0 else (False, "hermes send failed: " + (p.stderr or p.stdout).strip()[:160])


def _pane_status(pane):
    snap = snapshot_from_herdr() or {}
    return next((p.get("agent_status") for p in snap.get("panes", []) if p.get("pane_id") == pane), None)
