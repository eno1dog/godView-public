"""Can this computer be left alone? For one you leave running at home and reach from elsewhere. Standard library only; it reads, never changes.

Switched on per computer with a file, ~/.config/godview/always-on (its text doesn't matter): most laptops are meant to sleep.
Then the reporter (and the hub, for its own computer) sends these as service notes, which the God View shows and raises an alert for
when one turns warn or bad:
- power: on the mains or on battery
- sleep: may it fall asleep while plugged in
- disk: how much is free
- Claude, Codex: signed in, and until when (from `claude auth status` and `codex login status`; no key or credentials file is opened)
- Tailscale: when this computer's key ends
- restart: a Mac with FileVault waits for a password after a restart
"""
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

FLAG = Path.home() / ".config" / "godview" / "always-on"
EVERY_S = 300
DAY = 86400
TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def _run(args, timeout=15):
    """(exit code, what it printed), or (None, "") when it can't be run."""
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout + p.stderr
    except (OSError, subprocess.SubprocessError):
        return None, ""


def find(name):
    """Where a tool is. Services often start with a short PATH, so the usual places count too."""
    more = [str(Path.home() / x) for x in (".local/bin", ".npm-global/bin", ".bun/bin", "bin")] + ["/opt/homebrew/bin", "/usr/local/bin"]
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(more))


def _note(name, state, text):
    return {"name": name, "state": state, "text": text}


def _when(text):
    """Seconds since 1970 of an ISO time such as 2027-01-25T01:34:49.189Z, or None."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", str(text or ""))
    try:
        return datetime.strptime(m[1], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp() if m else None
    except ValueError:
        return None


def _until(name, end, now, warn_days, what):
    left = end - now
    day = time.strftime("%b %d", time.localtime(end)).replace(" 0", " ")
    if left <= 0:
        return _note(name, "bad", f"{what} ended on {day}")
    n = int(left // DAY)
    return _note(name, "warn" if left < warn_days * DAY else "ok", f"{what} until {day} ({n} day{'' if n == 1 else 's'})")


def power(run=_run):
    code, out = run(["pmset", "-g", "batt"])
    if code != 0 or "InternalBattery" not in out:
        return None                                                     # no battery: it is on the mains or it is off
    pct = re.search(r"(\d+)%", out)
    pct = int(pct[1]) if pct else None
    if "'AC Power'" in out:
        return _note("power", "ok", "plugged in" + (f", battery {pct}%" if pct is not None else ""))
    return _note("power", "bad", "running on battery" + (f", {pct}% left" if pct is not None else ""))


def sleep(run=_run):
    code, out = run(["pmset", "-g", "custom"])
    ac = out.split("AC Power:", 1)[1] if code == 0 and "AC Power:" in out else ""
    m = re.search(r"^\s*sleep\s+(\d+)", ac, re.M)
    if not m:
        return None
    if m[1] == "0":
        return _note("sleep", "ok", "stays awake while plugged in")
    return _note("sleep", "warn", f"may sleep after {m[1]} min, even plugged in. To stop that: sudo pmset -c sleep 0")


def disk(usage=None):
    try:
        du = usage or shutil.disk_usage("/System/Volumes/Data" if os.path.isdir("/System/Volumes/Data") else "/")
    except OSError:
        return None
    free = du.free / 1e9
    return _note("disk space", "bad" if free < 5 else "warn" if free < 20 else "ok", f"{free:.0f} GB free")


def claude(now, run=_run, which=find):
    exe = which("claude")
    if not exe:
        return None
    code, out = run([exe, "auth", "status"])
    try:
        d = json.loads(out[out.index("{"):out.rindex("}") + 1])
    except ValueError:
        return None                                                     # an older Claude Code, or it couldn't start: say nothing rather than guess
    if d.get("loggedIn") is False:
        return _note("Claude login", "bad", "signed out. In Claude Code there: /login")
    end = _when(d.get("loginExpiresAt"))
    return _until("Claude login", end, now, 4, "signed in") if end else _note("Claude login", "ok", "signed in") if d.get("loggedIn") else None


def codex(run=_run, which=find):
    exe = which("codex")
    if not exe:
        return None
    code, out = run([exe, "login", "status"])
    if re.search(r"not logged in", out, re.I):
        return _note("Codex login", "bad", "signed out. There: codex login")
    return _note("Codex login", "ok", "signed in") if code == 0 and re.search(r"logged in", out, re.I) else None


def tailscale(now, run=_run, which=find):
    exe = which("tailscale") or (TAILSCALE_APP if os.path.exists(TAILSCALE_APP) else None)
    if not exe:
        return None
    code, out = run([exe, "status", "--json"])
    try:
        d = json.loads(out[out.index("{"):out.rindex("}") + 1])
    except ValueError:
        return None
    if d.get("BackendState") not in (None, "Running"):
        return _note("Tailscale", "bad", "not connected")
    me = d.get("Self") or {}
    if me.get("Expired"):
        return _note("Tailscale", "bad", "its key has ended: sign in again")
    end = _when(me.get("KeyExpiry"))
    return _until("Tailscale", end, now, 30, "its key works") if end else _note("Tailscale", "ok", "its key doesn't end")


def restart(run=_run):
    code, out = run(["fdesetup", "status"])
    return _note("restart", "info", "after a restart it waits for its password (FileVault)") if code == 0 and "FileVault is On" in out else None


def collect(now=None, mac=None):
    """All notes that apply to this computer. One that fails is left out."""
    now = now if now is not None else time.time()
    mac = platform.system() == "Darwin" if mac is None else mac
    out = []
    for check in ([power, sleep] if mac else []) + [disk, lambda: claude(now), codex, lambda: tailscale(now)] + ([restart] if mac else []):
        try:
            row = check()
        except Exception:
            row = None
        if row:
            out.append(dict(row, t=now))
    return out


class Watch:
    """The newest notes, looked up in the background so that a slow command never holds up a report."""

    def __init__(self, flag=None, collect=collect):
        self.flag, self._collect = Path(flag or FLAG), collect
        self._at, self._rows, self._busy, self._lock = 0.0, [], False, threading.Lock()

    def notes(self, now=None):
        now = now if now is not None else time.time()
        if not self.flag.exists():
            self._at, self._rows = 0.0, []
            return []
        with self._lock:
            start = now - self._at >= EVERY_S and not self._busy
            self._busy = self._busy or start
        if start:
            threading.Thread(target=self._look, daemon=True).start()
        return [dict(r) for r in self._rows]

    def _look(self):
        try:
            rows = self._collect()
        except Exception:
            rows = self._rows
        with self._lock:
            self._rows, self._at, self._busy = rows, time.time(), False


WATCH = Watch()
