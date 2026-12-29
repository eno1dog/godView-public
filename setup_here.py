"""godctl init: get God View running on one computer. Creates the keys, changes nothing else, starts nothing. Standard library only."""
import os
import shutil
import sys
from pathlib import Path

import godclient


def command(name):
    """How to run one of God View's programs here: its installed command, or the file beside this one."""
    if os.environ.get("GODVIEW_INSTALLED"):
        return name
    here = Path(__file__).resolve().parent
    return {"godview-hub": f"python3 '{here / 'server.py'}'"}.get(name, f"'{here / name}'")


def checks(which=shutil.which, version=sys.version_info):
    """[(ok, required, text)]"""
    return [(tuple(version[:2]) >= (3, 9), True, "Python 3.9 or newer"),
            (bool(which("git")), True, "git"),
            (bool(which("herdr")), False, "herdr (https://herdr.dev) runs the agents; without it this computer can only be the hub"),
            (any(which(t) for t in ("claude", "codex", "opencode")), False, "at least one agent: claude, codex or opencode"),
            (bool(which("tailscale")), False, "Tailscale or another private network, only needed for more than one computer")]


HERDR = "curl -fsSL https://herdr.dev/install.sh | sh"


def run(port=8787, out=print, which=shutil.which):
    rows = checks(which)
    for ok, required, text in rows:
        out(f"  {'ok     ' if ok else 'MISSING' if required else 'not yet'}  {text}")
    if any(required and not ok for ok, required, _ in rows):
        out("\nInstall what is missing, then run this again.")
        return 1
    import server
    problem = server.data_problem()
    if problem:
        out("\n" + problem)
        return 1
    server.load_agent_key()
    hub, gv, ctl = command("godview-hub"), command("gv"), command("godctl")
    steps = [f"{gv}\n       it offers to start the hub and keep it running, then shows your agents. In a browser: http://127.0.0.1:{port}/godview" if port == 8787 else
             f"{ctl} install hub --port {port}\n       starts the hub now and at every login; then open http://127.0.0.1:{port}/godview",
             "herdr\n       start your agents in here (claude, codex, ...): they show up by themselves. Do this in another window"]
    if not which("herdr"):
        steps.insert(0, f"{HERDR}\n       herdr runs your agents. Without it there is nothing to see on this computer")
    out(f"""
Keys are in {godclient.data_dir()} (agent.key and brain.key stay here; never share them).

What to do now:
""" + "\n".join(f"  {i}. {s}" for i, s in enumerate(steps, 1)))
    if os.environ.get("GODVIEW_INSTALLED"):
        out(f"""
On this computer there is no password: any program or user on it can control your agents through the hub.
Never open the hub to the internet. More computers, passwords and phones: DEPLOY.md in {Path(__file__).resolve().parent}""")
        return 0
    out(f"""
On this computer there is no password: any program or user on it can control your agents through the hub.
If you share this computer, run  {hub} --set-password  and start the hub with --auth.

To add another computer:
  - set a password, then start the hub with  --bind YOUR-TAILSCALE-IP
  - on the hub:       {ctl} bundle reporter       and copy the .tgz and beacon.key over
  - on the computer:  ./godctl install beacon --hub http://HUB-IP:{port} --key-file ~/.config/godview/beacon.key --machine NAME
Never open the hub to the internet. DEPLOY.md has the details.""")
    return 0
