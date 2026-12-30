"""What still runs in the background of a chat: commands it left running and helper agents it sent off. Standard library only.

Claude Code writes both down in the session's own record: when one starts, what it is called, and a notification when it ends. OpenCode's
helpers are sessions of their own (see opencode_scan.subagents). Read-only, and only names and times: never what a command printed.

`Watch().look(...)` is called again and again, so each record is read once to its end and after that only where it grew.
"""
import json
import os
import re
from pathlib import Path

import transcripts

TAIL = 16_000_000                # first look: only the end of a long record; what began before that isn't known
STEP = 24_000_000                # one look never reads more than this
MOST = 12                        # shown for one chat
CALLS = 400                      # calls remembered until their answer comes
MARKS = (b'"tool_use"', b'"toolUseResult"', b"<task-notification>")
ENDED = re.compile(r"<task-id>([\w.-]{1,80})</task-id>.*?<status>\w+</status>", re.S)
HELPERS = ("Agent", "Task")
STOPS = ("TaskStop", "KillShell", "KillBash")


def _short(s):
    s = " ".join(transcripts.redact(str(s or "")).split())
    return s[:100] + ("…" if len(s) > 100 else "")


def clean(jobs):
    """What a reporter says about one chat, checked: [{"id", "kind", "what", "t"}]."""
    out = []
    for j in jobs if isinstance(jobs, list) else []:
        if isinstance(j, dict) and j.get("kind") in ("agent", "command") and re.match(r"^[\w.:-]{1,80}$", str(j.get("id") or "")):
            t = j.get("t")
            out.append({"id": str(j["id"]), "kind": j["kind"], "what": _short(j.get("what")),
                        "t": float(t) if isinstance(t, (int, float)) and not isinstance(t, bool) and 0 <= t < 1e11 else None})
    return out[:MOST]


class _Record:
    """One session's record, read as far as it goes."""

    def __init__(self):
        self.at, self.ino, self.jobs, self.calls = None, None, {}, {}

    def read(self, f):
        st = os.stat(f)
        if self.at is None or st.st_ino != self.ino or st.st_size < self.at:      # new here, or another file under the same name
            self.jobs, self.calls, self.ino = {}, {}, st.st_ino
            self.at, skip = max(0, st.st_size - TAIL), st.st_size > TAIL
        else:
            skip = False
        if st.st_size == self.at:
            return
        with open(f, "rb") as fh:
            fh.seek(self.at)
            body = fh.read(STEP)
        end = body.rfind(b"\n") + 1                       # a line that is still being written waits for the next look
        if not end and len(body) == STEP:
            end = len(body)
        self.at += end
        for n, raw in enumerate(body[:end].split(b"\n")):
            if (n or not skip) and any(m in raw for m in MARKS):
                try:
                    self.take(json.loads(raw))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue

    def take(self, r):
        if r.get("isSidechain"):                          # a helper's own steps
            return
        t = (transcripts._ms(r.get("timestamp")) or 0) / 1000
        m = r.get("message") if isinstance(r.get("message"), dict) else {}
        parts = [x for x in m.get("content") if isinstance(x, dict)] if isinstance(m.get("content"), list) else []
        if r.get("type") == "assistant":
            for x in parts:
                if x.get("type") == "tool_use" and x.get("id"):
                    a = x.get("input") if isinstance(x.get("input"), dict) else {}
                    if x.get("name") in STOPS:
                        self.jobs.pop(str(a.get("task_id") or a.get("shell_id") or a.get("bash_id") or ""), None)
                        continue
                    self.calls[x["id"]] = a.get("description") or a.get("command") or x.get("name")
                    if x.get("name") in HELPERS:         # until its answer comes, the chat waits for it
                        self.jobs[x["id"]] = {"kind": "agent", "what": self.calls[x["id"]], "t": t}
            while len(self.calls) > CALLS:
                self.calls.pop(next(iter(self.calls)))
            return
        asked = [str(x["tool_use_id"]) for x in parts if x.get("type") == "tool_result" and x.get("tool_use_id")]
        for call in asked:
            self.jobs.pop(call, None)
        got = r.get("toolUseResult")
        if asked and isinstance(got, dict):
            what = next((self.calls[c] for c in asked if c in self.calls), None)
            if got.get("backgroundTaskId"):
                self.jobs[str(got["backgroundTaskId"])] = {"kind": "command", "what": what or "a command", "t": t}
            elif got.get("agentId") and (got.get("isAsync") or got.get("status") == "async_launched"):
                self.jobs[str(got["agentId"])] = {"kind": "agent", "what": got.get("description") or what or "a helper", "t": t}
            return
        if asked:
            return
        for text in _notes(r, m):
            for gone in ENDED.findall(text):
                self.jobs.pop(gone, None)


def _notes(r, m):
    """Where Claude Code writes that something ended. Not the words of a person or an agent that only talk about it."""
    a = r.get("attachment") if isinstance(r.get("attachment"), dict) else {}
    for c in (r.get("content") if r.get("type") == "queue-operation" else None, a.get("prompt"), m.get("content") if r.get("type") == "user" else None):
        texts = [c] if isinstance(c, str) else [x.get("text") for x in c if isinstance(x, dict)] if isinstance(c, list) else []
        for s in texts:
            if isinstance(s, str):
                yield from re.findall(r"<task-notification>.*?</task-notification>", s, re.S)


class Watch:
    def __init__(self, home=None):
        self.home, self.records = Path(home) if home else None, {}

    def _began(self):
        """{session id: when the Claude Code that has it open was started, in seconds}. What it ran before that is gone."""
        out = {}
        for f in ((self.home or Path.home()) / ".claude" / "sessions").glob("*.json"):
            try:
                d = json.loads(f.read_text())
                sid, t = str(d["sessionId"]), float(d["startedAt"]) / 1000
                out[sid] = max(t, out.get(sid, 0))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return out

    def look(self, chats, helpers=None):
        """`chats`: {pane: (tool, session id, folder)}. {pane: [{"id", "kind", "what", "t"}]}, oldest first, only for chats that have some."""
        out, began, seen = {}, None, set()
        for pane, (tool, sid, cwd) in chats.items():
            if tool == "claude" and sid:
                seen.add(sid)
                try:
                    f = transcripts.claude_file(sid, cwd, self.home)
                    if not f:
                        continue
                    rec = self.records.setdefault(sid, _Record())
                    rec.read(f)
                except OSError:
                    continue
                if rec.jobs:
                    began = self._began() if began is None else began
                    rec.jobs = {k: j for k, j in rec.jobs.items() if j["t"] >= began.get(sid, 0) - 5}
                jobs = [{"id": k, **j} for k, j in rec.jobs.items()]
            elif tool == "opencode" and sid and helpers:
                try:
                    kids = (helpers(sid) or {}).get("children") or []
                except Exception:                         # a hint must never hurt a report
                    continue
                jobs = [{"id": k["id"], "kind": "agent", "what": k.get("title") or k.get("task") or "a helper", "t": None} for k in kids if k.get("working")]
            else:
                continue
            jobs = clean(sorted(jobs, key=lambda j: j["t"] or 0)[-MOST:])
            if jobs:
                out[pane] = jobs
        self.records = {k: v for k, v in self.records.items() if k in seen}
        return out
