"""The computers that report to this hub: which ones, removing one for good, and bringing one up to date. Standard library only.

Each computer has a key made from its name. Removing one raises the number that goes into its key: the old key never works again, and if the same
computer joins later it gets a new one. The list of numbers is the only thing kept."""
import json
import os
import re
import secrets
import shlex
import subprocess
import threading
import time
from pathlib import Path

try:
    import updater
except ImportError:            # a bundle: it has no git copy to look at or to update
    updater = None

HOST = re.compile(r"^(?:[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}@)?[A-Za-z0-9][A-Za-z0-9.:-]{0,120}$")


class Keys:
    def __init__(self, path):
        self.path, self._lock, self.broken = Path(path), threading.Lock(), False
        self._n = {}
        try:
            d = json.loads(self.path.read_text())
            if not isinstance(d, dict) or not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in d.values()):
                raise ValueError("not a list of numbers")
            self._n = d
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.broken = True                # who was removed isn't known any more: nobody gets in until a person looks

    def number(self, name):
        return self._n.get(name, 0)

    def remove(self, name):
        with self._lock:
            if self.broken:
                raise OSError("removed.json can't be read")
            new = {**self._n, name: self.number(name) + 1}
            tmp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                json.dump(new, f)
            os.replace(tmp, self.path)        # save first: what isn't on disk would be undone by a restart
            self._n = new


_BUILD = {"t": 0.0, "v": None}


def build(now=None, root=None):
    """{"at": this copy's commit, "git": it can update itself} for a report; looked up once in ten minutes. Never asks the network."""
    now = now or time.time()
    if _BUILD["v"] is None or now - _BUILD["t"] > 600:
        s = updater.status(root, fetch=False) if updater else {"current": "", "ok": False}
        _BUILD.update(t=now, v={"at": s["current"], "git": bool(s["ok"])})
    return _BUILD["v"]


def clean_build(x):
    if not isinstance(x, dict) or not re.match(r"^[0-9a-f]{0,40}$", str(x.get("at") or "")):
        return None
    return {"at": str(x.get("at") or "")[:12], "git": x.get("git") is True}


_AGE = {}


def compare(at, root=None):
    """How a computer's version stands next to this hub's: "same", "older", "newer" or "" (not known)."""
    mine = build(root=root)["at"]
    if not at or not mine or not updater:
        return ""
    if at == mine or at.startswith(mine) or mine.startswith(at):
        return "same"
    key = (at, mine)
    if key not in _AGE:
        root = Path(root or updater.ROOT)
        try:
            inside = lambda a, b: updater._git(root, "merge-base", "--is-ancestor", a, b)[0] == 0        # noqa: E731
            _AGE[key] = "older" if inside(at, mine) else "newer" if inside(mine, at) else ""
        except (OSError, subprocess.SubprocessError):
            return ""
    return _AGE[key]


def update_here(later=6):
    """Bring this computer's own copy up to date from where it was cloned, for the hub. The reporter restarts a few seconds after it answered.
    Returns (ok, text). Never discards changes; agents keep running."""
    import service
    if not updater:
        return False, "this copy was not made with git, so it can't update itself: get the new one from the hub"
    if not service.our_beacon():
        return False, "its reporter isn't kept running by godctl, so it can't restart itself: update it there by hand"
    r = updater.apply(restart=False)
    if not r["ok"]:
        return False, r["why"]
    if not r["updated"]:
        return True, r["why"]

    def again():
        service.restart_hub()
        service.restart_beacon()
    t = threading.Timer(later, again)
    t.daemon = True
    t.start()
    return True, r["why"] + "; its reporter restarts now"


def add_over_ssh(host, command, name="", watch=False, yes=False, ask=input, out=print, run=subprocess.run):
    """Run the joining command on another computer through ssh, in this terminal, so ssh and the installer can ask what they need to. 0 when it worked."""
    if not HOST.match(host or ""):
        out("Give the computer as you would type it after ssh, for example  sam@192.168.1.20")
        return 2
    there = command + (f" --machine {shlex.quote(name)}" if name else "") + (" --watch" if watch else "")
    out(f"On {host}, through ssh, this runs:\n\n  {there}\n\nIt installs God View there and joins it to this hub" + (", which may only look at its agents." if watch else ". The hub can then start, message and answer agents there."))
    if not yes:
        try:
            if ask(f"\nDo this on {host}? [y/N] ").strip().lower() != "y":
                out("Nothing was done.")
                return 1
        except (EOFError, KeyboardInterrupt):
            return 1
    try:
        rc = run(["ssh", "-t", "--", host, there]).returncode
    except OSError as e:
        out(f"ssh could not start: {e.strerror or e}")
        return 1
    out(f"\n{host} should show up in the list in a moment." if rc == 0 else f"\nIt did not finish on {host} (ssh ended with {rc}). Nothing else was changed here; the code stops working in 15 minutes at the latest.")
    return 0 if rc == 0 else 1
