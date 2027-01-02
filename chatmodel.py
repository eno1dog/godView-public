"""Which model an agent is talking with now, from the end of its own chat record. Standard library only; read-only.

Claude Code writes the model beside every answer, and Codex at the start of every turn. So after a change of model this names the new one
once the agent has answered (or begun a turn) with it. OpenCode's comes from its database, see opencode_scan.py.
"""
import json
import os
import re
from pathlib import Path

import transcripts

FIRST = 1_000_000                       # how much of the end is read at the first look at a chat; later only what is new
MARK = b'"model"'


def clean(x):
    """A model name from a record or another computer, or None."""
    return x if isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9][\w.:/@\[\]-]{0,59}", x, re.A) else None


def _said(tool, r):
    if not isinstance(r, dict) or r.get("isSidechain"):      # a helper may use another one
        return None
    if tool == "claude":
        m = r.get("message") if r.get("type") == "assistant" else None
    else:
        m = r.get("payload") if r.get("type") == "turn_context" else None
    return clean(m.get("model")) if isinstance(m, dict) else None      # "<synthetic>" is no model


class Watch:
    def __init__(self, home=None):
        self.home, self.seen, self.files = Path(home) if home else None, {}, {}

    def _file(self, key, cwd):
        f = self.files.get(key)                              # looking for it costs more than reading it
        return f if f and f.exists() else (transcripts.claude_file if key[0] == "claude" else transcripts.codex_file)(key[1], cwd, self.home)

    def _read(self, tool, f, old):
        st = os.stat(f)
        ino, at, model = old or (None, 0, None)
        fresh = ino != st.st_ino or st.st_size < at
        if fresh:
            at, model = max(0, st.st_size - FIRST), None
        elif st.st_size - at > FIRST:
            at = st.st_size - FIRST
        if st.st_size == at:
            return st.st_ino, at, model
        with open(f, "rb") as fh:
            fh.seek(at)
            body = fh.read(FIRST)
        end = body.rfind(b"\n") + 1                          # a line that is still being written waits for the next look
        for raw in reversed(body[:end].split(b"\n")):
            if MARK in raw:
                try:
                    found = _said(tool, json.loads(raw))
                except ValueError:                           # the first line may be cut in half
                    continue
                if found:
                    model = found
                    break
        return st.st_ino, at + end, model

    def look(self, chats):
        """`chats`: {pane: (tool, session id, folder)}. {pane: model}, only where it is known."""
        out, now = {}, {}
        for pane, (tool, sid, cwd) in chats.items():
            if tool not in ("claude", "codex") or not sid:
                continue
            key = (tool, sid)
            if key not in now:
                try:
                    f = self._file(key, cwd)
                    if not f:
                        continue
                    self.files[key] = Path(f)
                    now[key] = self._read(tool, f, self.seen.get(key))
                except OSError:
                    continue
            if now[key][2]:
                out[pane] = now[key][2]
        self.seen, self.files = now, {k: f for k, f in self.files.items() if k in now}
        return out
