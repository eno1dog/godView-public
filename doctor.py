"""godctl doctor: is everything on this computer as it should be? In plain words, each problem with what fixes it. Standard library only.

Looking changes nothing. fix() does two things, and only after a yes: herdr's own add-ons for the agents that are installed (they tell which chat a
terminal shows, and when an agent waits), and a status line for Claude Code that keeps its plan limits. undo() takes back what fix() did.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import agents
import herdr_cli

HERE = Path(__file__).resolve().parent
HERDR_NAME = {"agy": "antigravity-cli"}                  # where herdr's add-on has another name than herdr's agent
OK, NOTE, BAD = "ok", "note", "problem"
OLDEST_HERDR = (0, 9, 3)                                 # what God View is tested with


def _herdr(*args, timeout=15):
    try:
        p = herdr_cli.run(*args, timeout=timeout)
        return p.returncode == 0, (p.stdout or p.stderr or "").strip()
    except (OSError, subprocess.SubprocessError):
        return False, ""


def installed(which=shutil.which):
    return [k[0] for k in agents.KINDS if k[5] and which(k[5])]


def add_ons(herdr=None):
    """{herdr's name: "current", "not installed", "needs repair"...} as herdr says it, or {} when it can't."""
    ok, said = (herdr or _herdr)("integration", "status")
    return {m[1]: m[2].strip() for m in re.finditer(r"^([\w-]+)(?: \([a-z ]+\))?: ([a-z ]+)", said, re.M)} if ok else {}


def missing_add_ons(have, tools):
    """The installed agents whose add-on herdr has, but which isn't there or isn't right."""
    return [t for t in tools if have.get(HERDR_NAME.get(t, t), "current") != "current"]


# ---------- Claude Code's plan limits
def _settings(home):
    return Path(home) / ".claude" / "settings.json"


def _memo(home):
    return Path(home) / ".config" / "godview" / "doctor.json"


def _load(path):
    try:
        d = json.loads(Path(path).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, d, mode=0o600):
    path = Path(os.path.realpath(path))                  # settings kept elsewhere through a link stay there
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        os.chmod(tmp, mode)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(d, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def our_line():
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(HERE / 'claude_status.py'))}"


def limits_kept(home, now=None):
    try:
        return (now or time.time()) - json.loads((Path(home) / ".cache" / "gv" / "claude-limits.json").read_text())["t"] < 14 * 86400
    except (OSError, ValueError, KeyError, TypeError):
        return False


def status_line_on(home):
    """Put God View's status line in Claude Code's settings; the one that was there still runs. Returns what was done."""
    file = _settings(home)
    if file.exists():
        try:
            d, mode = json.loads(file.read_text()), file.stat().st_mode & 0o777
            if not isinstance(d, dict):
                raise ValueError
        except ValueError:
            raise RuntimeError("~/.claude/settings.json can't be read as JSON, so it was left alone") from None
        backup = file.with_name("settings.json.before-godview")
        if not backup.exists():
            shutil.copy2(file, backup)
    else:
        d, mode = {}, 0o600
    was = d.get("statusLine")
    if isinstance(was, dict) and "claude_status.py" in str(was.get("command")):
        return "Claude Code's plan limits: set up already"
    _save(_memo(home), {**_load(_memo(home)), "status_line": was})
    _save(file, {**d, "statusLine": {**(was if isinstance(was, dict) else {}), "type": "command", "command": our_line()}}, mode)
    return "Claude Code's plan limits are kept from its next answer on" + (" (your own status line still shows)" if was else "")


def status_line_off(home):
    d, memo = _load(_settings(home)), _load(_memo(home))
    if "claude_status.py" not in str((d.get("statusLine") or {}).get("command") if isinstance(d.get("statusLine"), dict) else ""):
        return False
    d.pop("statusLine")
    if memo.get("status_line"):
        d["statusLine"] = memo["status_line"]
    _save(_settings(home), d, _settings(home).stat().st_mode & 0o777)
    _save(_memo(home), {k: v for k, v in memo.items() if k != "status_line"})
    return True


# ---------- looking
def look(home=None, which=shutil.which, herdr=None, hub=None, tailscale=None, now=None):
    """[(OK / NOTE / BAD, what, what to do about it or "")]. `hub()`: what the hub or reporter says; `tailscale()`: this computer's address there."""
    home, rows, herdr = home or str(Path.home()), [], herdr or _herdr
    add = lambda state, what, fix="": rows.append((state, what, fix))                # noqa: E731
    tools = installed(which)
    if tools:
        add(OK, "agents installed: " + ", ".join(agents.name(t) for t in tools))
    else:
        add(BAD, "no coding agent is installed", "install one, for example Claude Code: https://claude.com/claude-code")
    if not which("herdr"):
        add(BAD, "herdr, which runs the agents, is not installed", "godctl setup")
        have = {}
    else:
        _, said = herdr("--version")
        v = re.search(r"(\d+)\.(\d+)\.(\d+)", said)
        running, _ = herdr("api", "snapshot")
        if not running:
            add(BAD, "herdr is installed, but doesn't answer", "type  herdr  in a terminal to see why, or run  godctl setup")
        elif v and tuple(map(int, v.groups())) < OLDEST_HERDR:
            add(NOTE, f"herdr {v[0]} runs; God View is tested with {'.'.join(map(str, OLDEST_HERDR))} and newer", "herdr update  (when no agent is busy)")
        else:
            add(OK, f"herdr{' ' + v[0] if v else ''} runs")
        have = add_ons(herdr)
        bad = missing_add_ons(have, tools)
        if bad:
            add(NOTE, "herdr's add-on is missing or broken for " + ", ".join(agents.name(t) for t in bad) + ", so God View can be unsure which chat a terminal shows", "godctl doctor --fix")
        elif have and tools:
            add(OK, "herdr's add-ons are in place")
    if hub:
        rows.append(hub())
    if "claude" in tools:
        if limits_kept(home, now):
            add(OK, "Claude Code's plan limits are kept")
        elif "claude_status.py" in _settings_line(home):
            add(NOTE, "Claude Code's plan limits: none seen yet", "they come with Claude's next answer (only a Claude plan has them, not an API key)")
        else:
            add(NOTE, "Claude Code's plan limits are not shown: Claude tells them only to its status line", "godctl doctor --fix")
    if tailscale:
        ip = tailscale()
        add(OK if ip else NOTE, "Tailscale is connected" if ip else "Tailscale is not connected", "" if ip else "only needed for your phone and other computers: https://tailscale.com/download")
    return rows


def _settings_line(home):
    x = _load(_settings(home)).get("statusLine")
    return str(x.get("command")) if isinstance(x, dict) else ""


def hub_row():
    """How this computer takes part: it has the hub, it reports to one, or neither."""
    import service
    if service.answers():
        return (OK, f"the hub runs: http://127.0.0.1:{service.HUB_PORT}/godview", "") if service.our_hub() is not None else \
            (OK, f"a hub runs here: http://127.0.0.1:{service.HUB_PORT}/godview (not set up by this copy of God View, so whether it starts by itself is up to you)", "")
    if service.our_hub() is not None:
        return BAD, "the hub is set up, but doesn't answer", "godctl setup"
    if service.beacon_file().exists():
        return OK, "this computer reports to a hub on another computer", ""
    return BAD, "there is no hub here, and this computer doesn't report to one", "godctl setup"


def say(rows, out=print):
    mark = {OK: "ok     ", NOTE: "note   ", BAD: "PROBLEM"}
    for state, what, fix in rows:
        out(f"  {mark[state]}  {what}" + (f"\n             → {fix}" if fix else ""))
    n = sum(r[0] == BAD for r in rows)
    out("\nEverything needed is in place." if not n else f"\n{n} problem{'s' if n > 1 else ''} to fix.")
    return 1 if n else 0


# ---------- fixing
def todo(home=None, which=shutil.which, herdr=None):
    """(agents that need herdr's add-on, whether Claude's limits aren't kept)"""
    home, tools = home or str(Path.home()), installed(which)
    return missing_add_ons(add_ons(herdr), tools) if which("herdr") else [], "claude" in tools and not limits_kept(home) and "claude_status.py" not in _settings_line(home)


def fix(yes=False, home=None, which=shutil.which, herdr=None, ask=input, out=print):
    """Ask once, then do both. Returns how many steps failed, or None when nothing was done."""
    home, herdr = home or str(Path.home()), herdr or _herdr
    need, limits = todo(home, which, herdr)
    if not need and not limits:
        return None
    out("\nTwo small additions make God View surer of what it shows:" if need and limits else "\nOne small addition makes God View surer of what it shows:")
    if need:
        out("  · herdr's own add-on for " + ", ".join(agents.name(t) for t in need) + ": it tells which chat a terminal shows and when the agent waits (in that agent's own settings)")
    if limits:
        out("  · a status line for Claude Code that keeps its plan limits on this computer (in ~/.claude/settings.json; one you have still shows)")
    out("To take it back:  godctl doctor --undo")
    if not yes:
        try:
            if ask("Do this now? [Y/n] ").strip().lower() not in ("", "y", "yes"):
                out("Left as it is. Later:  godctl doctor --fix")
                return None
        except (EOFError, KeyboardInterrupt):
            out("\nLeft as it is. Later:  godctl doctor --fix")
            return None
    bad = 0
    for t in need:
        there = add_ons(herdr).get(HERDR_NAME.get(t, t))
        ok, said = herdr("integration", "install", HERDR_NAME.get(t, t), timeout=60)
        bad += not ok
        out(f"  ok      {agents.name(t)}: herdr's add-on is in place, for agents started from now on" if ok else f"  FAILED  {agents.name(t)}: {said[:200] or 'herdr did not say why'}")
        if ok and there == "not installed":              # only what wasn't there at all is ours to take away again
            memo = _load(_memo(home))
            _save(_memo(home), {**memo, "add_ons": sorted({*(memo.get("add_ons") or []), t})})
    if limits:
        try:
            out(f"  ok      {status_line_on(home)}")
        except (OSError, RuntimeError) as e:
            bad += 1
            out(f"  FAILED  {e}")
    return bad


def undo(home=None, herdr=None, out=print):
    home, did, herdr = home or str(Path.home()), False, herdr or _herdr
    if status_line_off(home):
        did = True
        out("  undone  Claude Code's status line is as it was")
    memo = _load(_memo(home))
    for t in memo.get("add_ons") or []:
        ok, said = herdr("integration", "uninstall", HERDR_NAME.get(t, t), timeout=60)
        out(f"  undone  herdr's add-on for {agents.name(t)}" if ok else f"  left    herdr's add-on for {agents.name(t)}: {said[:200]}")
        did = did or ok
        if ok:
            memo = {**memo, "add_ons": [x for x in memo["add_ons"] if x != t]}
            _save(_memo(home), memo)
    return did
