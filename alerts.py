"""Optional phone alerts: when an agent needs you or a loop stops, the hub sends one short message to a push URL YOU choose (for example an ntfy.sh topic).

Standard library only. Off until you set a URL. Nothing is sent anywhere else. By default the message is generic ("An agent needs you"); names of agents and
workspaces are included only if you turn that on. Terminal text, prompts and file contents are never sent. A message is a POST with the text as its body,
which is what ntfy.sh and similar services accept.
"""
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

EVENTS = ("blocked", "loop", "computer", "service", "idea", "review")
DEDUPE_S = 600                 # the same agent needing you again within this long does not buzz again
MAX_PER_HOUR = 20


class AlertError(ValueError):
    pass


def validate_url(u):
    u = str(u or "").strip()
    pu = urllib.parse.urlparse(u)
    local = pu.hostname in ("localhost", "127.0.0.1", "::1")
    if len(u) > 300 or not pu.hostname or pu.username or pu.password or not (pu.scheme == "https" or (pu.scheme == "http" and local)):
        raise AlertError("use an https:// URL (for example https://ntfy.sh/your-long-random-topic)")
    return u


def _clip(s, n):
    return re.sub(r"[\r\n\t]+", " ", str(s))[:n]


class Alerts:
    def __init__(self, path, post=None, clock=time.time, background=True):
        self.path, self.clock, self.background = Path(path), clock, background
        self._post = post or self._http_post
        self._lock = threading.Lock()
        self._seen = {}        # dedupe key -> time
        self._sent = []        # times of recent sends
        self.last = {"t": None, "ok": None, "error": None}
        self.relay = None      # relay(machine, title, text): a text through Hermes on that computer (config "relay": machine name)

    # ---- config
    def config(self):
        try:
            d = json.loads(self.path.read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def public(self):
        c = self.config()
        host = urllib.parse.urlparse(c.get("url", "")).hostname if c.get("url") else None
        return {"enabled": bool(c.get("url") or c.get("relay")), "host": host or (f"text via {c['relay']}" if c.get("relay") else None), "include_names": bool(c.get("include_names")), "silent_minutes": self.silent_minutes(),
                "events": [e for e in c.get("events", list(EVENTS)) if e in EVENTS], "last": dict(self.last)}

    def silent_minutes(self):
        """How long a computer may stay silent before the hub raises an alert (1 to 1440 minutes, default 5)."""
        try:
            return max(1, min(int(self.config().get("silent_minutes", 5)), 1440))
        except (TypeError, ValueError):
            return 5

    def set(self, url=None, include_names=None, events=None, clear=False, silent_minutes=None):
        c = {} if clear else self.config()
        if silent_minutes is not None and not clear:
            c["silent_minutes"] = max(1, min(int(silent_minutes), 1440))
        if url is not None and not clear:
            c["url"] = validate_url(url)
        if include_names is not None:
            c["include_names"] = bool(include_names)
        if events is not None:
            c["events"] = [e for e in events if e in EVENTS]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(c)
        fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent))
        try:
            try:
                os.fchmod(fd, 0o600)           # the URL is the secret
            except OSError:
                pass
            with os.fdopen(fd, "w") as f:
                f.write(payload)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return self.public()

    # ---- sending
    @staticmethod
    def _http_post(url, title, text):
        req = urllib.request.Request(url, data=text.encode("utf-8"), method="POST", headers={"Title": title, "Content-Type": "text/plain; charset=utf-8", "User-Agent": "godview-alerts"})
        with urllib.request.urlopen(req, timeout=8) as r:
            r.read(200)

    def _deliver(self, url, title, text):
        try:
            self._post(url, title, text)
            self.last = {"t": self.clock(), "ok": True, "error": None}
            return True
        except Exception as e:                  # a dead push service must never hurt the hub
            self.last = {"t": self.clock(), "ok": False, "error": _clip(e, 120)}
            return False

    def _reserve_locked(self, key, now, force=False):
        if not force:
            if now - self._seen.get(key, -1e9) < DEDUPE_S:
                return None
            self._sent = [t for t in self._sent if now - t < 3600]
            if len(self._sent) >= MAX_PER_HOUR:
                return None
        self._seen[key] = now
        self._seen = {k: v for k, v in self._seen.items() if now - v < 3600}
        self._sent.append(now)
        return {"key": key, "now": now}

    def _release_locked(self, token):
        if not token:
            return
        key, now = token.get("key"), token.get("now")
        if self._seen.get(key) == now:
            self._seen.pop(key, None)
        for i in range(len(self._sent) - 1, -1, -1):
            if self._sent[i] == now:
                self._sent.pop(i)
                break

    def notify(self, event, key, name="", workspace="", detail="", force=False, generic=""):
        """Queue one alert. Returns True if it was sent (or started sending)."""
        c = self.config()
        relay = c.get("relay") if self.relay and isinstance(c.get("relay"), str) else None
        if not (c.get("url") or relay) or (not force and event not in c.get("events", list(EVENTS))):
            return False
        now = self.clock()
        with self._lock:
            token = self._reserve_locked(key, now, force=force)
            if token is None:
                return False
        names = bool(c.get("include_names"))
        who = " · ".join(x for x in (_clip(name, 50), _clip(workspace, 40)) if x) if names else ""
        text = {"blocked": (who + " needs you" if who else "An agent needs you"), "loop": (who + ": " if who else "") + (_clip(detail, 100) or "a self-improvement loop changed"),
                "computer": (_clip(detail, 140) if names else generic) or "A computer stopped reporting", "service": (_clip(detail, 140) if names else generic) or "A service needs attention",
                "idea": (_clip(detail, 240) if names else generic) or "New ideas are waiting in the God View",
                "review": (_clip(detail, 200) if names else generic) or "An agent branch is ready to review"}.get(event, "God View") if not force else detail
        title = "God View"
        targets = ([lambda: self._deliver(c["url"], title, text)] if c.get("url") else []) + ([lambda: self._relay_send(relay, title, text)] if relay else [])
        if not targets:
            with self._lock:
                self._release_locked(token)
            return False

        def run_targets():
            ok_any = False
            for target in targets:
                try:
                    if target():
                        ok_any = True
                except Exception:              # noqa: BLE001 - one dead target must not stop the others
                    pass
            if not ok_any:                     # nothing was delivered: allow a later retry (dedupe/ cap slots are given back)
                with self._lock:
                    self._release_locked(token)
            return ok_any

        if self.background:
            threading.Thread(target=run_targets, daemon=True).start()
        else:
            run_targets()
        return True

    def _relay_send(self, machine, title, text):
        try:
            ok, msg = self.relay(machine, title, text)
            self.last = {"t": self.clock(), "ok": bool(ok), "error": None if ok else _clip(msg, 120)}
            return bool(ok)
        except Exception as e:                  # noqa: BLE001
            self.last = {"t": self.clock(), "ok": False, "error": _clip(e, 120)}
            return False

    def test(self):
        c = self.config()
        if not (c.get("url") or (c.get("relay") and self.relay)):
            raise AlertError("set a push URL first")
        if c.get("url"):
            self._deliver(c["url"], "God View", "Test alert: your phone is connected.")
        if c.get("relay") and self.relay:
            self._relay_send(c["relay"], "God View", "Test from the God View: texts from it reach you here.")
        return self.public()
