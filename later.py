"""Tasks the app queued for a session, sent by the hub once the session is free.

One at a time, only to a session that is idle or done, never to one waiting on the person. A task leaves the queue before it
is sent, and goes back only when it certainly wasn't typed, so it is never typed twice. A session id can be given to another
session later: a task whose session ended, or whose place was taken by another one, stays, marked, and is not sent. The mark
goes away only when the very same session is back (the agent's own session id says so). Nothing but a person removes a task.
A task can have a time before which it isn't sent. One that carries on after a plan limit goes away when the session was busy again before.
Every id is remembered after its task is gone, with whether somebody took it off, also over a restart: gv hands its own queue
over to this one, and asks again when an answer got lost.
"""
import json
import os
import secrets
import threading
from pathlib import Path

MAX_EACH = 20                   # tasks for one session
MAX_PANES = 100
AHEAD_S = 60 * 86400             # how far ahead a task can be set
TEXT_MAX = 4000
KNOWN_MAX = 500                 # ids remembered after their task is gone, so a repeated request can't queue it twice
GAP_S = 30                      # after sending one, before the next: it needs time to start working
FREE = ("idle", "done")
MOVED = "another session has its place now"
ENDED = "that session ended"
GONE_S = 90                      # missing this long, while its computer reports: it has ended


class LaterError(ValueError):
    pass


class Later:
    def __init__(self, path=None, changed=lambda: None):
        self.path, self.changed, self._lock = Path(path) if path else None, changed, threading.Lock()
        self._known = []                                      # ids of tasks that were queued before, oldest first
        self._cancelled = []                                  # those of them that somebody took off, or that were called off before they came
        self._out, self._off = {}, set()                      # pane -> id being typed right now; ids called off while they were
        self._q, self._sent = {}, {}                          # pane -> {"cwd", "tasks": [{id, text, t, why, sid}]}; pane -> when the last one went
        self._seen, self._away = set(), {}                    # panes there at the last look; pane -> since when it was missing though its computer reported
        try:
            d = json.loads(self.path.read_text()) if self.path else {}
            if isinstance(d.get("queue"), dict) and isinstance(d.get("known"), list):      # before this, the file was the queue alone
                self._cancelled = [str(x) for x in d.get("cancelled") or []][-KNOWN_MAX:]
                self._known, d = [str(x) for x in d["known"]][-KNOWN_MAX:], d["queue"]
            self._q = {str(k): {"cwd": str(v["cwd"]), "tasks": [{"id": str(x["id"]), "text": str(x["text"]), "t": float(x["t"]), "why": x.get("why"), "sid": str(x.get("sid") or ""), "at": float(x.get("at") or 0), "limit": x.get("limit") is True} for x in v["tasks"]]}
                       for k, v in d.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self._q = {}

    def _save_locked(self):
        self._q = {k: v for k, v in self._q.items() if v["tasks"]}
        if self.path:
            tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
            try:
                with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                    json.dump({"queue": self._q, "known": self._known, "cancelled": self._cancelled}, f)
                os.replace(tmp, self.path)
            except OSError:
                tmp.unlink(missing_ok=True)
                raise

    def _change(self, work):
        """Do it, save it, and tell the devices. If it can't be saved, nothing changed."""
        with self._lock:
            old, known, cancelled = json.dumps(self._q), list(self._known), list(self._cancelled)
            out = work()
            try:
                self._save_locked()
            except OSError:
                self._q, self._known, self._cancelled = json.loads(old), known, cancelled
                raise
        self.changed()
        return out

    def add(self, pane, cwd, text, task_id, now, sid="", at=0, limit=False):
        """Queue `text`, not to be sent before `at`. The same id again is the same task, even after it was sent. Returns how many wait for that session."""
        if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
            raise LaterError(f"a task is 1-{TEXT_MAX} characters")
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 <= at <= now + AHEAD_S:
            raise LaterError("that time is too far ahead")

        def work():
            e = self._q.get(pane)
            if task_id in self._known or e and any(x["id"] == task_id for x in e["tasks"]):
                return len(e["tasks"]) if e else 0
            if e and len(e["tasks"]) >= MAX_EACH or not e and len(self._q) >= MAX_PANES:
                raise LaterError("too many tasks are waiting already")
            if not e:                                         # its session is there right now
                self._seen.add(pane)
                self._away.pop(pane, None)
            e = e or self._q.setdefault(pane, {"cwd": cwd, "tasks": []})
            if e["cwd"] != cwd:                               # the older ones were for a session that is gone
                for x in e["tasks"]:
                    x["why"] = MOVED
                e["cwd"] = cwd
            self._remember(task_id)
            e["tasks"].append({"id": task_id, "text": text, "t": now, "why": None, "sid": sid, "at": float(at), "limit": limit})
            return len(e["tasks"])
        return self._change(work)

    def _remember(self, task_id, cancelled=False):
        if task_id not in self._known:
            self._known = [*self._known, task_id][-KNOWN_MAX:]
        if cancelled and task_id not in self._cancelled:
            self._cancelled = [*self._cancelled, task_id][-KNOWN_MAX:]

    def state(self, task_id):
        """What became of this task: "queued", "sent" (or on its way), "cancelled", or None for one never seen."""
        with self._lock:
            if any(x["id"] == task_id for e in self._q.values() for x in e["tasks"]):
                return "queued"
            return "cancelled" if task_id in self._cancelled else "sent" if task_id in self._known else None

    def was_sent(self, task_id):
        """It was typed without ever being in this queue: never queue it."""
        self._change(lambda: self._remember(task_id))

    def remove(self, pane, task_id=None):
        """Take one task off the queue, or all of that session's. False when there was nothing to take off.
        An id never seen is remembered: its task may still be on the way here, and must not run then."""
        def work():
            e = self._q.get(pane) or {"tasks": []}
            if self._out.get(pane) and task_id in (None, self._out[pane]):
                self._off.add(self._out[pane])                # being typed: if that fails, it doesn't come back
            if task_id and task_id not in self._known:
                self._remember(task_id, cancelled=True)
            for x in e["tasks"]:
                if task_id in (None, x["id"]):
                    self._remember(x["id"], cancelled=True)
            left = [x for x in e["tasks"] if task_id and x["id"] != task_id]
            was, e["tasks"] = len(e["tasks"]), left
            return len(left) < was
        return self._change(work)

    def view(self):
        with self._lock:
            return {k: [{n: x[n] for n in ("id", "text", "t", "why")} | ({"at": x["at"]} if x.get("at") else {}) | ({"limit": True} if x.get("limit") else {}) for x in v["tasks"]] for k, v in self._q.items()}

    def __bool__(self):
        with self._lock:
            return bool(self._q)

    def _look(self, rows, now, reporting):
        """Mark the tasks whose session is gone, and unmark those whose session is certainly back."""
        def judge():
            for k, e in self._q.items():
                away = self._away.get(k)
                if k not in rows:
                    if k.rpartition("/")[0] in reporting:
                        if away is None or k in self._seen:
                            away = self._away[k] = now
                        if now - away >= GONE_S:
                            for x in e["tasks"]:
                                x["why"] = x["why"] or ENDED
                    self._seen.discard(k)                     # its computer is silent: nothing can be concluded
                    continue
                cwd, sid = rows[k][1], rows[k][2] if len(rows[k]) > 2 else ""
                for x in e["tasks"]:
                    if x["why"]:
                        if x["why"] == ENDED and sid and x["sid"] == sid:
                            x["why"] = None
                    elif away is not None and x["t"] <= away:           # it was gone in between: only the same session gets it
                        if sid and x["sid"] != sid:
                            x["why"] = MOVED
                        elif not sid and now - away >= GONE_S:
                            x["why"] = ENDED
                    elif sid and x["sid"] and x["sid"] != sid and k not in self._seen:      # nobody was looking: the hub restarted, or its computer was away
                        x["why"] = MOVED
                    elif sid:                                 # there all along: an agent's own /clear gives it a new id
                        x["sid"] = sid
                    if cwd and e["cwd"] and cwd != e["cwd"]:
                        x["why"] = x["why"] or MOVED
                if away is not None and (sid or now - away >= GONE_S):
                    self._away.pop(k)
                self._seen.add(k)
                if rows[k][0] == "working":                   # it goes on already
                    e["tasks"] = [x for x in e["tasks"] if not x.get("limit")]
            for e in self._q.values():                        # nobody wrote those: without their session they mean nothing
                e["tasks"] = [x for x in e["tasks"] if not (x.get("limit") and x["why"] in (ENDED, MOVED))]
        with self._lock:
            old, seen, away = json.dumps(self._q), set(self._seen), dict(self._away)
            judge()
            changed = json.dumps(self._q) != old
            if changed:
                try:
                    self._save_locked()
                except OSError:
                    self._q, self._seen, self._away = json.loads(old), seen, away
                    raise
        if changed:
            self.changed()

    def take(self, rows, now, reporting=()):
        """The next (pane, task) to send, already off the queue, or None. rows: {pane: (status, cwd, the agent's session id)} of the
        sessions there are. reporting: the computers ("" is this one) whose list is known right now."""
        self._look(rows, now, reporting)

        def next_locked():
            for k, e in self._q.items():
                if k in rows and rows[k][0] in FREE and now - self._sent.get(k, -GAP_S) >= GAP_S:
                    held = self._away.get(k)                  # it was gone and doesn't say yet which session it is
                    x = next((x for x in e["tasks"] if not x["why"] and (x.get("at") or 0) <= now and (held is None or x["t"] > held)), None)
                    if x:
                        return k, x
        with self._lock:
            if not next_locked():
                return None

        def work():
            got = next_locked()
            if got:
                self._q[got[0]]["tasks"].remove(got[1])
                self._sent[got[0]] = now
                self._off.discard(self._out.get(got[0]))
                self._out[got[0]] = got[1]["id"]
            return got
        got = self._change(work)
        return got and (got[0], got[1], rows[got[0]][1])

    def put_back(self, pane, cwd, task):
        """It certainly wasn't typed: first in line again, unless it was called off meanwhile."""
        def work():
            self._out.pop(pane, None)
            if task["id"] in self._off:
                self._off.discard(task["id"])
                return self._remember(task["id"], cancelled=True)
            self._q.setdefault(pane, {"cwd": cwd, "tasks": []})["tasks"].insert(0, task)
        self._change(work)
