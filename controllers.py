"""Registry of controller backends (the "brain" that manages the view) plus the runner's reported status.

Config lives in controllers.json (falls back to controllers.example.json). Secrets never go in it:
backends name an environment variable that the runner reads. The selected backend is stored in
controller_state.json. Standard library only.
"""
import json
import re
import threading
import time
from collections import deque

BUILTIN = [
    {"id": "none", "kind": "none", "label": "Nobody (manual)",
     "note": "No agent manages. You act from the God View."},
    {"id": "external", "kind": "external", "label": "External agent",
     "note": "An agent connects on its own with the agent key (see /agent.md). Nothing is launched."},
]
KINDS = {"none", "external", "command", "http"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
PUBLIC_FIELDS = ("id", "kind", "label", "note")
DEFAULT_WAKES = 30


class Registry:
    def __init__(self, config_paths, state_path, clock=time.time):
        self._paths = list(config_paths)
        self._state = state_path
        self._clock = clock
        self._lock = threading.Lock()
        self._runner = None
        self._reports = deque(maxlen=10)

    def backends(self):
        out, seen = [dict(b) for b in BUILTIN], {b["id"] for b in BUILTIN}
        for p in self._paths:
            try:
                data = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            for b in data.get("backends", []) if isinstance(data, dict) else []:
                if (isinstance(b, dict) and isinstance(b.get("id"), str) and ID_RE.match(b["id"])
                        and b.get("kind") in KINDS and b["id"] not in seen):
                    seen.add(b["id"])
                    out.append(b)
            break
        return out

    def public(self):
        return [{k: b.get(k) for k in PUBLIC_FIELDS if b.get(k) is not None} for b in self.backends()]

    def get(self, bid):
        return next((b for b in self.backends() if b["id"] == bid), None)

    def active(self):
        try:
            bid = json.loads(self._state.read_text()).get("active")
        except (OSError, ValueError, AttributeError):
            bid = None
        return bid if isinstance(bid, str) and self.get(bid) else "none"

    def _read_state(self):
        try:
            d = json.loads(self._state.read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def select(self, bid):
        if not isinstance(bid, str) or not self.get(bid):
            return False
        self._state.write_text(json.dumps({**self._read_state(), "active": bid}))
        return True

    def limits(self):
        """Pause switch and the most times per hour the brain may be woken (0 = no limit). A person sets these; the runner obeys."""
        d = self._read_state()
        try:
            cap = int(d.get("max_wakes_per_hour", DEFAULT_WAKES))
        except (TypeError, ValueError):
            cap = DEFAULT_WAKES
        return {"paused": bool(d.get("paused")), "max_wakes_per_hour": max(0, min(cap, 500))}

    def set_limits(self, paused=None, max_wakes=None):
        d = self._read_state()
        if paused is not None:
            d["paused"] = bool(paused)
        if max_wakes is not None:
            d["max_wakes_per_hour"] = max(0, min(int(max_wakes), 500))
        self._state.write_text(json.dumps(d))
        return self.limits()

    REQUEST_LIFE_S = 900              # an unanswered request expires: a brain that wakes up late must not act on an old instruction

    def ask(self, note=""):
        """A person asks the brain to look right now, with an optional instruction. The runner answers it once. Returns the request."""
        import secrets
        d = self._read_state()
        d["request"] = {"id": secrets.token_hex(4), "t": self._clock(), "note": " ".join(str(note or "").split())[:600]}
        self._state.write_text(json.dumps(d))
        return self.pending_request()

    def pending_request(self):
        r = self._read_state().get("request")
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or self._clock() - float(r.get("t") or 0) > self.REQUEST_LIFE_S:
            return None
        return {"id": r["id"], "note": str(r.get("note") or "")[:600], "age": int(self._clock() - float(r.get("t") or 0))}

    def runner_report(self, d):
        d = d if isinstance(d, dict) else {}
        clip = lambda v, n: str(v)[:n] if v is not None else None   # noqa: E731
        with self._lock:
            self._runner = {"t": self._clock(), "state": clip(d.get("state"), 40), "backend": clip(d.get("backend"), 40),
                            "last": clip(d.get("last"), 400), "error": clip(d.get("error"), 300)}
            if d.get("report"):
                self._reports.appendleft({"t": self._clock(), "backend": clip(d.get("backend"), 40), "text": clip(d["report"], 400)})

    def runner_status(self):
        with self._lock:
            if not self._runner:
                return None
            r = dict(self._runner)
        r["age"] = int(self._clock() - r.pop("t"))
        return r

    def reports(self):
        with self._lock:
            return [dict(r, age=int(self._clock() - r["t"])) for r in self._reports]
