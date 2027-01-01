"""Setup commands for a new worktree: a project's .worktreesetup, one shell command per line (npm ci, make deps).

A file in a repository can be changed by anyone who can push to it, so nothing in it runs by itself. A person reads it on the computer it will run on
(`godctl worktree-setup FOLDER`) and says yes to that exact text. Any change needs a new yes. The yes stays on that computer.
Standard library only."""
import hashlib
import json
import os
import signal
import subprocess
import threading
import time

import gitview

NAME, MOST = ".worktreesetup", 4000
WAIT_S, LIMIT_S = 40, 900                     # how long a start waits for it, and when it is stopped
ROOT = "~/gv-worktrees"


def store():
    return os.path.expanduser("~/.config/godview/worktree-setup.json")


def _yes():
    try:
        with open(store(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _key(top):
    return os.path.realpath(gitview.main_checkout(top))


def _sum(text):
    return hashlib.sha256(text.encode()).hexdigest()


def read(top):
    """(text, None), (None, None) when the project has none, or (None, why). What the main branch says: that is what a new worktree holds."""
    base = gitview.base_branch(top)
    mode = (gitview._git(top, "ls-tree", base, "--", NAME) or "").split(" ")[0] if base else ""
    if not mode:
        return None, None
    if mode not in ("100644", "100755"):
        return None, f"{NAME} is not a plain file"
    text = (gitview._git(top, "show", f"{base}:{NAME}") or "").replace("\r\n", "\n").strip("\n")
    if not text.strip():
        return None, None
    if len(text) > MOST:
        return None, f"{NAME} is longer than {MOST} characters"
    if any(not (c.isprintable() or c in "\n\t") for c in text):
        return None, f"{NAME} has characters that can't be seen, so it can't be read safely"
    return text, None


def approve(top, text):
    """Remember the yes to this text, for this project on this computer. None takes it back."""
    d = _yes()
    d.pop(_key(top), None)
    if text is not None:
        d[_key(top)] = _sum(text)
    path = store()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.chmod(path + ".new", 0o600)
    os.replace(path + ".new", path)


def approved(top, text):
    return _yes().get(_key(top)) == _sum(text)


def _log(wt):
    return os.path.join((gitview._git(wt, "rev-parse", "--absolute-git-dir") or "").strip() or wt, "godview-setup.log")      # git's own folder: never in the project


def _shell():
    sh = os.environ.get("SHELL") or ""
    return sh if os.path.basename(sh) in ("bash", "zsh", "sh") and os.path.isfile(sh) else "/bin/sh"


def begin(wt, wait=WAIT_S, limit=LIMIT_S, root=None):
    """Run the approved commands in a worktree that was just made. Returns {"state": none | unread | bad | running | ok | failed, "say"}."""
    real = os.path.realpath(os.path.expanduser(str(wt or "")))
    if not real.startswith(os.path.realpath(os.path.expanduser(root or ROOT)) + os.sep) or gitview.toplevel(real) != real or _key(real) == real:
        return {"state": "bad", "say": "setup commands only run in a worktree God View made"}
    text, why = read(real)
    if why:
        return {"state": "bad", "say": "its setup commands were not run: " + why}
    if not text:
        return {"state": "none", "say": ""}
    if not approved(real, text):
        return {"state": "unread", "say": f"its setup commands were not run: nobody has read them yet, or they changed. On that computer: godctl worktree-setup '{_key(real)}'"}
    log = _log(real)
    try:
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            out = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with out:
            p = subprocess.Popen([_shell(), "-l", "-c", "set -e\n" + text], cwd=real, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as e:
        return {"state": "failed", "say": f"its setup commands could not start: {e.strerror or e}"}
    began = time.time()

    def watch():
        try:
            p.wait(limit)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait()
        with open(log, "ab") as out:
            out.write(f"\n[setup {'done' if p.returncode == 0 else 'failed: %s' % p.returncode} after {int(time.time() - began)} s]\n".encode())
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    t.join(wait)
    if t.is_alive():
        return {"state": "running", "say": f"its setup commands are still running (log: {log})"}
    if p.returncode == 0:
        return {"state": "ok", "say": "ran its setup commands"}
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            last = next((ln.strip() for ln in reversed(f.read()[-4000:].splitlines()) if ln.strip() and not ln.startswith("[setup ")), "")
    except OSError:
        last = ""
    return {"state": "failed", "say": f"its setup commands failed: {last[:200] or 'no message'} (log: {log})"}


def main(folder=".", forget=False, ask=input, say=print):
    """godctl worktree-setup: show the commands and take a yes. Returns an exit code."""
    top = gitview.toplevel(os.path.abspath(os.path.expanduser(folder)))
    if not top:
        say("that is not a git repository")
        return 1
    if forget:
        approve(top, None)
        say("taken back: its setup commands won't run until you read them again")
        return 0
    text, why = read(top)
    if why:
        say(why)
        return 1
    if not text:
        say(f"no setup commands. Put them in {NAME} on the main branch of the project, one per line, and run this again.")
        return 0
    say(f"{_key(top)}\n\nIn every new copy God View makes of this project, these would run as you, on this computer:\n")
    for ln in text.splitlines():
        say("    " + ln)
    if approved(top, text):
        say("\nYou already said yes to exactly this. --forget takes it back.")
        return 0
    try:
        yes = ask("\nRun them from now on? [y/N] ").strip().lower() == "y"
    except (EOFError, KeyboardInterrupt):
        yes = False
    if yes:
        approve(top, text)
    say("yes, until they change" if yes else "no: they won't run")
    return 0
