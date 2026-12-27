"""End an agent from the God View. Standard library only; everything that touches herdr or the system is passed in, so it is testable.

end    The kind way: ask the agent to wrap up (log what it did, update the backlog, commit, never push), wait until it has stopped,
       then close its terminal. Runs in the background, because a wrap-up can take minutes. It never closes an agent that waits
       on a permission prompt (someone has to answer that first) and it gives up after END_WAIT_S, leaving the agent open.
force  The hard way, for an agent that is stuck or ignoring you: Esc, Esc, Ctrl+C, Ctrl+C, close the terminal, and if a process of
       that terminal is still alive afterwards, stop it (SIGTERM, then SIGKILL). It is a two-step: the first call only says what
       it would do and returns a `sign` (a hash of the pane, its agent session and its processes); the second call must carry
       that sign and goes ahead only if the pane still runs the very same thing. Pane ids get reused, so this is what stops a
       "force end" meant for one agent from landing on the next one that takes its place.

`ops` is the adapter the caller builds (the reporter, or the hub for its own panes):
    status(pane)   -> "working" | "idle" | "done" | "blocked" | "unknown" | None (no such pane)
    session(pane)  -> the agent's session id, or ""
    procs(pane)    -> {"shell_pid": int|None, "pids": [pid, ...]}, the pane's own processes
    send(pane, text) / keys(pane, *keys) / close(pane) -> (ok, message)
    alive(pid) -> bool;  kill(pid, signal_number) -> None
"""
import hashlib
import os
import signal
import threading
import time

WRAP_UP = ("Let's wrap up for now. Please: 1) add a dated entry at the top of PROGRESS.md (make it if it's missing): what you did, "
           "what's left, anything I should know; 2) update BACKLOG.md: finished items to Done, the next step at the top of Now; "
           "3) commit your work with a clear message (do not push); 4) then stop, and tell me in two lines where things stand.")

END_WAIT_S = 300          # a wrap-up that has not finished by now is left open
POLL_S = 2.0
IGNORED_S = 25            # idle this long after the request and never seen working: it did not take the request
SETTLE_POLLS = 2          # idle on this many looks in a row counts as finished


class Ender:
    """The wrap-ups that are in progress on this computer: {pane: {"phase", "t"}}. Phases: wrapping up, ended, left open: <why>."""

    def __init__(self, clock=time.time, sleep=time.sleep, spawn=None):
        self.clock, self.sleep = clock, sleep
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._lock, self._jobs = threading.Lock(), {}

    def view(self):
        with self._lock:
            return {k: dict(v) for k, v in self._jobs.items()}

    def _set(self, pane, phase):
        with self._lock:
            self._jobs[pane] = {"phase": phase, "t": self.clock()}
            for k in [k for k, v in self._jobs.items() if self.clock() - v["t"] > 3600]:
                del self._jobs[k]

    def busy(self, pane):
        with self._lock:
            return (self._jobs.get(pane) or {}).get("phase") == "wrapping up"

    def end(self, pane, ops):
        """Ask it to wrap up and close it when it is done. Returns (ok, message) at once; the rest happens in the background."""
        st = ops.status(pane)
        if st is None:
            return False, "no such pane on this machine"
        if st == "blocked":
            return False, "it is waiting on a permission prompt: answer that first (or use force end)"
        if st == "unknown":                                                         # a plain terminal: the wrap-up sentence would be typed into a shell as a command
            return False, "that is a plain terminal, not an agent: close it, or force end it"
        if self.busy(pane):
            return True, "already wrapping up: it closes when the agent is done"
        ok, msg = ops.send(pane, WRAP_UP)
        if not ok:
            return False, msg
        self._set(pane, "wrapping up")
        self.spawn(lambda: self._finish(pane, ops))
        return True, "asked to wrap up: it closes by itself when the agent has stopped (up to %d min)" % (END_WAIT_S // 60)

    def _finish(self, pane, ops):
        start = self.clock()
        saw_work, idle = False, 0
        try:
            while True:
                st = ops.status(pane)
                if st is None:
                    return self._set(pane, "ended")                                   # somebody closed it meanwhile
                if st == "blocked":
                    return self._set(pane, "left open: it asked for a permission")
                if st == "working":
                    saw_work, idle = True, 0
                elif st in ("idle", "done") and (saw_work or self.clock() - start >= IGNORED_S):
                    idle += 1
                    if idle >= SETTLE_POLLS:
                        break
                if self.clock() - start > END_WAIT_S:
                    return self._set(pane, "left open: it was still working after %d minutes" % (END_WAIT_S // 60))
                self.sleep(POLL_S)
            ok, msg = ops.close(pane)
            self._set(pane, "ended" if ok else "left open: could not close it (%s)" % str(msg)[:80])
        except Exception as e:                                                       # a background job must never die silently
            self._set(pane, "left open: %s" % str(e)[:80])


def sign_of(pane, ops):
    """What the pane runs right now, as a short token. A change in the agent session or in any process changes it."""
    p = ops.procs(pane) or {}
    raw = "|".join([pane, ops.session(pane) or "", str(p.get("shell_pid") or ""), ",".join(str(x) for x in sorted(p.get("pids") or []))])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def describe(pane, ops):
    """Step one of a force end: (True, {"what": plain words, "sign": token}) or (False, why)."""
    st = ops.status(pane)
    if st is None:
        return False, "no such pane on this machine"
    p = ops.procs(pane) or {}
    n = len(p.get("pids") or [])
    still = ("%d process%s still running there" % (n, "" if n == 1 else "es")) if n else "anything still running there"
    what = ("Force end this agent now: press Esc and Ctrl+C in it, close its terminal and stop %s. Its current step is cut off; "
            "whatever it already saved or committed stays as it is on disk." % still)
    return True, {"what": what, "sign": sign_of(pane, ops), "status": st}


def force(pane, sign, ops, sleep=time.sleep):
    """Step two: do it, but only if the pane still runs what the sign was made from. Returns (ok, message)."""
    st = ops.status(pane)
    if st is None:
        return False, "no such pane on this machine"
    if not isinstance(sign, str) or not sign:
        return False, "ask what a force end would do first, then send back its sign"
    if sign != sign_of(pane, ops):
        return False, "that pane runs something else now than when you looked: look again before forcing it"
    procs = ops.procs(pane) or {}
    pids = [x for x in ([procs.get("shell_pid")] + list(procs.get("pids") or [])) if isinstance(x, int) and x > 1 and x != os.getpid()]
    for keys in (("esc",), ("esc",), ("ctrl+c",), ("ctrl+c",)):
        ops.keys(pane, *keys)
        sleep(0.4)
    ok, msg = ops.close(pane)
    for _ in range(10):
        if ops.status(pane) is None:
            break
        sleep(0.5)
    left = [x for x in pids if ops.alive(x)]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for x in left:
            ops.kill(x, sig)
        if not left:
            break
        sleep(1.5)
        left = [x for x in left if ops.alive(x)]
    gone = ops.status(pane) is None
    if left:
        return False, "closed the terminal, but process%s %s would not stop" % ("" if len(left) == 1 else "es", ", ".join(str(x) for x in left))
    if not gone:
        return False, "stopped it, but herdr still lists the pane (%s)" % str(msg)[:80]
    return True, "forced it to end: terminal closed" + ("" if len(pids) == 0 else ", %d process%s gone" % (len(pids), "" if len(pids) == 1 else "es"))


def run(op, args, ops, ender):
    """The reporter's entry point for end_agent and force_end_agent. Returns (ok, message); for the first step of force_end_agent the
    message is JSON {"what", "sign", "status"}."""
    import json
    pane = str((args or {}).get("pane") or "")
    if op == "end_agent":
        return ender.end(pane, ops)
    if op == "force_end_agent":
        sign = (args or {}).get("sign")
        if not sign:
            ok, d = describe(pane, ops)
            return (True, json.dumps(d)) if ok else (False, d)
        return force(pane, sign, ops)
    return False, f"op '{op}' is not allowed"
