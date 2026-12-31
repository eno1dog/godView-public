"""A time limit for one agent: after so many minutes of work it is stopped (Esc) and the person hears of it. Standard library only.

Only time spent working counts, over several turns, not waiting or being idle. A limit belongs to the chat it was set for: another chat in
the same terminal is never stopped by it. It works once, then it is over: what happens next is the person's to say.
"""
import json
import threading
import time

LEAST, MOST = 5, 24 * 60                                 # minutes
STEP_S = 90                                              # a longer gap between two looks (the hub was off, the computer slept) doesn't count


class Budgets:
    def __init__(self, file=None, save=None):
        self.file, self.save, self.lock, self.d = file, save, threading.RLock(), {}
        try:
            d = json.loads(file.read_text()) if file else {}
            self.d = {k: v for k, v in d.items() if isinstance(v, dict) and isinstance(v.get("minutes"), int) and isinstance(v.get("session"), str)
                      and isinstance(v.get("used"), (int, float))}
        except (OSError, ValueError, AttributeError):
            pass

    def _keep(self):
        if self.save:
            self.save(self.d)

    def set(self, key, minutes, session, now=None):
        """minutes 0 takes the limit away. ValueError says what is wrong."""
        if not isinstance(minutes, int) or isinstance(minutes, bool) or (minutes and not LEAST <= minutes <= MOST):
            raise ValueError(f"a limit is {LEAST} minutes to {MOST // 60} hours of work, or 0 for none")
        if minutes and not session:
            raise ValueError("God View can't tell which chat this terminal shows, so it can't set a limit for it")
        with self.lock:
            if minutes:
                self.d[key] = {"minutes": minutes, "session": session, "used": 0.0, "at": now or time.time(), "over": 0}
            else:
                self.d.pop(key, None)
            self._keep()

    def tick(self, rows, now=None):
        """rows: {id: (status, folder, session)}. Adds up the work since the last look; returns the ids that are over their limit now."""
        now, due, was = now or time.time(), [], json.dumps(self.d, sort_keys=True)
        with self.lock:
            for key, b in list(self.d.items()):
                gap, b["at"] = now - b["at"], now
                status, _, session = rows.get(key) or ("", "", "")
                if not status or status == "unknown" or not session:
                    continue                              # not seen, or not sure which chat it is: nothing counts and nothing happens
                if session != b["session"]:
                    del self.d[key]
                elif b["over"]:
                    if status == "working" and now - b["over"] > STEP_S:
                        del self.d[key]                   # the person let it go on
                elif status == "working":
                    b["used"] += gap if 0 < gap <= STEP_S else 0
                    if b["used"] >= b["minutes"] * 60:
                        due.append(key)
            if json.dumps(self.d, sort_keys=True) != was:
                self._keep()
        return due

    def stopped(self, key, now=None):
        with self.lock:
            if key in self.d:
                self.d[key]["over"] = now or time.time()
                self._keep()

    def view(self, key, session):
        b = self.d.get(key)
        return {"minutes": b["minutes"], "used": int(b["used"] // 60), "over": bool(b["over"])} if b and session == b["session"] else None
