"""Check for a newer godView and install it, for a copy that was made with git (install.sh, or a git clone). Standard library only.

It talks only to the git remote this copy was cloned from: when asked, and once a day unless `check_updates` is off. It never discards your changes.
A hub that `godctl install hub` keeps running is restarted on the new code; for anything else it says what to restart."""
import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _git(root, *args, timeout=60):
    # never ask for a password: this also runs in the background, under gv's screen (its own session has no terminal to ask in)
    p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                       start_new_session=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()


def status(root=None, fetch=True):
    """What an update would bring: {"ok", "why", "branch", "current", "behind", "ahead", "new": [subject lines], "dirty", "remote"}.
    ok is False when this copy can't be checked (not a git copy, no remote, no network); `why` says so in a sentence."""
    root = Path(root or ROOT)
    out = {"ok": False, "why": "", "branch": "", "current": "", "behind": 0, "ahead": 0, "new": [], "dirty": False, "remote": ""}
    try:
        rc, top, _ = _git(root, "rev-parse", "--show-toplevel")
        if rc != 0 or Path(top).resolve() != root.resolve():
            out["why"] = "this copy was not made with git, so it can't update itself: run install.sh again"
            return out
        out["current"] = _git(root, "rev-parse", "--short", "HEAD")[1]
        out["branch"] = _git(root, "rev-parse", "--abbrev-ref", "HEAD")[1]
        out["remote"] = _git(root, "config", "--get", "remote.origin.url")[1]
        up = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        if up[0] != 0:
            out["why"] = f"the branch {out['branch']} doesn't follow a remote branch"
            return out
        if fetch:
            rc, _, err = _git(root, "fetch", "--quiet", timeout=60)
            if rc != 0:
                out["why"] = "could not reach the remote: " + (err.splitlines()[-1] if err else "fetch failed")
                return out
        out["dirty"] = bool(_git(root, "status", "--porcelain", "--untracked-files=no")[1])
        rc, counts, _ = _git(root, "rev-list", "--left-right", "--count", "@{u}...HEAD")
        behind, ahead = (int(x) for x in counts.split())
        out.update(behind=behind, ahead=ahead, ok=True)
        if behind:
            out["new"] = _git(root, "log", "--format=%s", "-n", "30", "HEAD..@{u}")[1].splitlines()
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        out["why"] = f"could not check: {type(e).__name__}"
    return out


def apply(root=None, restart=True):
    """Bring this copy up to date with a fast-forward only. restart=False leaves the running hub and reporter to the caller. {"ok", "why", "updated", "from", "to", "restart"}."""
    root = Path(root or ROOT)
    s = status(root)
    r = {"ok": False, "why": s["why"], "updated": False, "from": s["current"], "to": s["current"], "restart": []}
    if not s["ok"]:
        return r
    if not s["behind"]:
        r.update(ok=True, why="already up to date")
        return r
    if s["dirty"]:
        r["why"] = "you have uncommitted changes in this copy; commit or stash them, then update"
        return r
    if s["ahead"]:
        r["why"] = "this copy has commits the remote doesn't, so it can't be fast-forwarded: update it by hand with git"
        return r
    rc, _, err = _git(root, "pull", "--ff-only", "--quiet", timeout=120)
    if rc != 0:
        r["why"] = "the update did not apply: " + (err.splitlines()[-1] if err else "git pull failed")
        return r
    hub = beacon = None
    if restart and root.resolve() == ROOT:
        import service
        hub = service.restart_hub()
        beacon = service.restart_beacon()
    r.update(ok=True, updated=True, hub={True: "restarted", False: "did not come back: run godctl install hub"}.get(hub, "not kept running by godView"), why=f"updated to {_git(root, 'rev-parse', '--short', 'HEAD')[1]}", to=_git(root, "rev-parse", "--short", "HEAD")[1],
             restart=([] if hub else ["restart the hub (godview-hub) if this computer runs it"]) + ([] if beacon else ["restart the beacon if it runs here (re-run godctl install beacon, or restart its service)"]) + ["reopen gv"])
    return r


class Watch:
    """Looks for a newer godView in the background. `look()` is "" | "update" (one can be installed here) | "restart" (it is installed, but the
    program that asks still runs the older code). Call it often: it asks the remote once a day, and an hour later if that failed."""
    DAY, RETRY = 86400, 3600

    def __init__(self, root=None, clock=time.time, asked=0):
        self.root, self.clock, self.next = Path(root or ROOT), clock, float(asked or 0) + self.DAY
        self.asked = float(asked or 0)
        self.started = self._head()

    def _head(self):
        try:
            rc, head, _ = _git(self.root, "rev-parse", "HEAD")
            return head if rc == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def look(self, ask=True):
        now = self.clock()
        fetch = ask and now >= self.next
        s = status(self.root, fetch=fetch)
        if fetch:
            self.next = now + (self.DAY if s["ok"] else self.RETRY)
            if s["ok"]:
                self.asked = now
            else:
                s = status(self.root, fetch=False)
        if not s["ok"]:
            return ""
        try:
            if self.started and _git(self.root, "diff", "--name-only", self.started, "HEAD", "--", "gv", "*.py")[1]:      # notes and docs need no restart
                return "restart"
        except (OSError, subprocess.SubprocessError):
            pass
        return "update" if ask and s["behind"] and not s["ahead"] and not s["dirty"] else ""
