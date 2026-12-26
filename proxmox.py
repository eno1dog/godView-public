"""Restart the LLM box (a Proxmox VM) from the hub.

Human only: the server exposes it behind the page token, never to the agent key, so a manager brain or a text-driven
agent cannot reboot the box. Config lives in proxmox.json (gitignored; see proxmox.example.json). The API token is read from
an environment variable and is never stored, logged or returned. The Proxmox certificate is pinned by fingerprint
(Proxmox uses a self-signed one), so nothing is accepted blindly.
"""
import hashlib
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

COOLDOWN_S = 600          # one restart per box per 10 minutes, whoever asks
MODES = {"reboot": "reboot", "reset": "reset", "start": "start"}   # reboot = graceful (ACPI), reset = hard power cycle, start = it was stopped
MAX_PER_DAY = 3           # the unattended recovery gives up after this many tries in 24 h and leaves it to a person


class ProxmoxError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


class Proxmox:
    def __init__(self, path, env=None, opener=None, clock=time.time):
        self.path, self._env, self._opener, self._clock = Path(path), env, opener, clock
        self._last = {}                      # vmid -> time of the last restart
        self._lock = threading.Lock()

    # ---- config -----------------------------------------------------------------
    def config(self):
        try:
            c = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None
        need = ("host", "node", "vmid", "token_id", "token_env")
        if not isinstance(c, dict) or any(not c.get(k) for k in need):
            return None
        c = dict(c)
        c["vmid"] = int(c["vmid"])
        c["kind"] = "lxc" if c.get("kind") == "lxc" else "qemu"
        c["port"] = int(c.get("port") or 8006)
        return c

    def _token(self, c):
        env = self._env if self._env is not None else __import__("os").environ
        return (env.get(c["token_env"]) or "").strip()

    def public(self):
        """What the page may see: where it points and whether it can work. Never the token."""
        c = self.config()
        if not c:
            return {"configured": False, "why": "proxmox.json is missing or incomplete (copy proxmox.example.json)"}
        ready = bool(self._token(c)) and bool(c.get("fingerprint"))
        why = "" if ready else ("set the %s variable on the hub" % c["token_env"] if not self._token(c) else "pin the certificate: add its sha256 fingerprint")
        return {"configured": True, "ready": ready, "why": why, "host": c["host"], "node": c["node"], "vmid": c["vmid"], "label": c.get("label") or "LLM box",
                "kind": c["kind"], "cooldown_s": COOLDOWN_S}

    # ---- http -------------------------------------------------------------------
    def _call(self, c, method, path):
        url = "https://%s:%d/api2/json%s" % (c["host"], c["port"], path)
        req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None,
                                     headers={"Authorization": "PVEAPIToken=%s=%s" % (c["token_id"], self._token(c))})
        try:
            op = self._opener or self._pinned_opener(c)
            with op(req, 10) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            raise ProxmoxError(502, "Proxmox answered %d (%s)" % (e.code, "bad token or no permission" if e.code in (401, 403) else "see its log"))
        except (OSError, ValueError) as e:
            raise ProxmoxError(502, "cannot reach Proxmox: %s" % (str(e)[:80] or type(e).__name__))

    def _pinned_opener(self, c):
        want = c["fingerprint"].replace(":", "").lower()
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE        # replaced by the pin below: we compare the exact certificate

        def open_(req, timeout):
            host, port = c["host"], c["port"]
            with socket.create_connection((host, port), timeout=timeout) as raw, ctx.wrap_socket(raw, server_hostname=host) as s:
                got = hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest()
            if got != want:
                raise OSError("certificate does not match the pinned fingerprint")
            return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)).open(req, timeout=timeout)
        return open_

    def _ready(self):
        c = self.config()
        if not c:
            raise ProxmoxError(409, "not configured")
        if not self._token(c):
            raise ProxmoxError(409, "the %s variable is not set on the hub" % c["token_env"])
        if not c.get("fingerprint") and self._opener is None:
            raise ProxmoxError(409, "the certificate fingerprint is not pinned")
        return c

    # ---- actions ----------------------------------------------------------------
    def status(self):
        c = self._ready()
        d = self._call(c, "GET", "/nodes/%s/%s/%d/status/current" % (c["node"], c["kind"], c["vmid"])).get("data") or {}
        return {"state": d.get("status") or "unknown", "uptime": d.get("uptime"), "name": d.get("name")}

    def restart(self, confirm, mode="reboot"):
        c = self._ready()
        if str(confirm).strip() != str(c["vmid"]):
            raise ProxmoxError(400, "to confirm, send the VM id (%d)" % c["vmid"])
        return self._act(c, mode)

    def _act(self, c, mode):
        if mode not in MODES:
            raise ProxmoxError(400, "mode is reboot (graceful), reset (hard) or start")
        with self._lock:
            wait = COOLDOWN_S - (self._clock() - self._last.get(c["vmid"], -1e9))
            if wait > 0:
                raise ProxmoxError(429, "restarted recently: wait %d s" % int(wait))
            self._last[c["vmid"]] = self._clock()       # reserved before the call so two clicks cannot both go
        try:
            self._call(c, "POST", "/nodes/%s/%s/%d/status/%s" % (c["node"], c["kind"], c["vmid"], MODES[mode]))
        except ProxmoxError:
            with self._lock:
                self._last.pop(c["vmid"], None)         # a failed call does not use up the cooldown
            raise
        return {"ok": True, "mode": mode, "vmid": c["vmid"]}

    # ---- unattended recovery ----------------------------------------------------
    def recover(self, silent_s, reachable):
        """Called every minute by the hub with how long the LLM box's VM has been silent and whether its address answers. When it is
        really gone (silent past `offline_min` AND the address does not answer) it climbs one step at a time: start if it is stopped,
        else a graceful reboot, then a hard reset, never faster than every `step_min`, never more than MAX_PER_DAY times a day.
        Returns what it did ("start", "reboot", "reset"), "gave up" once, or None."""
        c = self.config()
        if not c or not self._token(c) or not (c.get("fingerprint") or self._opener):
            return None
        w = c.get("watch") or {}
        if not w.get("enabled"):
            return None
        st = self._rec = getattr(self, "_rec", {"step": 0, "last": 0.0, "day": []})
        if reachable == "up" or silent_s < int(w.get("offline_min", 20)) * 60:
            st["step"] = 0                                   # healthy (or not gone long enough): the ladder starts over
            return None
        now = self._clock()
        st["day"] = [t for t in st["day"] if now - t < 86400]
        if now - st["last"] < int(w.get("step_min", 15)) * 60:
            return None
        if len(st["day"]) >= MAX_PER_DAY:
            if st["step"] != -1:
                st["step"] = -1
                return "gave up"
            return None
        try:
            state = self.status()["state"]
        except ProxmoxError:
            state = "unknown"
        mode = "start" if state == "stopped" else ("reboot" if st["step"] == 0 else "reset")
        try:
            with self._lock:
                self._last.pop(c["vmid"], None)
            self._act(c, mode)
        except ProxmoxError:
            st["last"] = now                                 # a failed try waits a step too
            return None
        st["last"] = now
        st["day"].append(now)
        st["step"] = 1
        return mode
